"""Importa un Bundle FHIR R4 `collection` de censo a la base local.

Escribe en SQLite, directo. No llama al validador ontológico, ni al LLM, ni al
pipeline de cristalización. Un Patient con `name`, con demografía identificable
o con un identificador que no sea el seudónimo ``PA###`` detiene todo el
bundle: no se importa una parte.

La cama y el área van a `censo_ubicacion`, no a `episodio`. Esa tabla es el
contenedor de Weed y no tiene columnas de ubicación; una fila por episodio se
actualiza al reimportar. `paciente.nombre` recibe el mismo ``PA###`` que
`pseudonimo`, porque la columna es NOT NULL y el bundle no trae nombre.

Los infones quedan en estado ALERTA (o RUIDO si el recurso viene anulado):
nadie los validó, y marcarlos VALIDADO diría algo falso. La fecha clínica es
NULL cuando la hoja no la trae. La idempotencia es la tabla `fhir_mapeo`:
el mismo id FHIR actualiza la misma fila, y un `meta.lastUpdated` anterior
no reescribe.

`paciente.antecedentes` no se toca: es lo que alguien escribió en la ficha y lo
que Bayes cuenta. Los antecedentes de la bitácora quedan en `infon`, sin
validar, y se leen aparte.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fhir.resources.R4B import get_fhir_model_class
from pydantic import ValidationError

# `core` antes que `db`: db.store importa core, y core.terminology importa
# db.store. Entrando por db (como hace el CLI) el ciclo deja Database a medio
# definir. api/deps.py ya entra por core.
from .. import core as _core  # noqa: F401
from ..db.store import Database
from . import sistemas as S
from .almacen import AlmacenFHIR
from .modelos import FalloCerrado

SISTEMA_PSEUDONIMO = f"{S.CANONICA}/NamingSystem/pseudonimo-paciente"
SISTEMA_ENCUENTRO = f"{S.CANONICA}/NamingSystem/encuentro-bitacora"
SISTEMA_BITACORA = f"{S.CANONICA}/CodeSystem/bitacora"
EDAD_LOINC = "30525-0"
_ACTO = "http://terminology.hl7.org/CodeSystem/v3-ActCode"

_RE_PSEUDO = re.compile(r"^PA\d{3,}$")
_RE_CLAVE = re.compile(r"^PA\d{3,}-E\d+$")
_URN = re.compile(
    r"^urn:uuid:([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
_CLAVES_PACIENTE = frozenset(
    {"resourceType", "id", "meta", "identifier", "gender", "active"}
)
_TIPOS = frozenset(
    {
        "Patient",
        "Encounter",
        "Location",
        "Condition",
        "Observation",
        "MedicationRequest",
        "ServiceRequest",
        "Flag",
        "Provenance",
    }
)
_ESTADOS_ENC = frozenset(
    {
        "planned",
        "arrived",
        "triaged",
        "in-progress",
        "onleave",
        "finished",
        "cancelled",
        "entered-in-error",
        "unknown",
    }
)
_ESTADOS_OBS = frozenset(
    {
        "registered",
        "preliminary",
        "final",
        "amended",
        "corrected",
        "cancelled",
        "entered-in-error",
        "unknown",
    }
)
_OBS_RUIDO = frozenset({"cancelled", "entered-in-error"})
_OBS_EXTRA = frozenset(
    {
        "component",
        "hasMember",
        "derivedFrom",
        "interpretation",
        "referenceRange",
        "bodySite",
        "specimen",
        "device",
        "method",
    }
)
_PRESENTE = frozenset({"active", "recurrence", "relapse"})
_AUSENTE = frozenset({"inactive", "remission", "resolved"})
_CAMA = frozenset({"bd", "ro", "ve"})
_AREA = frozenset({"wa", "area", "wi", "lvl", "bu"})

TEXTO_TIC = "Importación de la bitácora de censo. No hay narrativa clínica."
RESUMEN_TIC = "Datos de censo sin validación ontológica."
RAZON_BASE = (
    "Importado de la bitácora de censo. No pasó el validador ontológico "
    "ni el pipeline; no es un hallazgo VALIDADO."
)
MOTIVO_ORDEN = "Importado de la bitácora de censo; no es una orden firmada en HolonMed."


class ImportacionRechazada(FalloCerrado):
    """El bundle no se importa. El mensaje no cita datos del paciente."""


def validar_nombre(valor: str) -> str:
    """Nombre declarado de quien aprueba. No se autentica: se exige que exista."""
    nombre = valor.strip()
    if (
        not nombre
        or len(nombre) > 120
        or any(c in nombre for c in "\r\n\t")
        or not any(c.isalpha() for c in nombre)
    ):
        raise ImportacionRechazada("El nombre de quien aprueba no es válido.")
    return nombre


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_fecha(valor: object, *, exigir_zona: bool) -> datetime:
    if not isinstance(valor, str) or not valor.strip():
        raise ImportacionRechazada("Una fecha está vacía.")
    texto = valor[:-1] + "+00:00" if valor.endswith("Z") else valor
    try:
        instante = datetime.fromisoformat(texto)
    except ValueError as exc:
        raise ImportacionRechazada("Una fecha no se pudo leer; no se aproxima.") from exc
    if exigir_zona and instante.tzinfo is None:
        raise ImportacionRechazada("Una fecha no trae zona horaria; no se supone UTC.")
    return instante


def _huella_de(canonico: Any) -> str:
    canon = json.dumps(
        canonico, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _huella(recurso: dict[str, Any]) -> str:
    return _huella_de(recurso)


def _last_updated(recurso: dict[str, Any]) -> str | None:
    meta = recurso.get("meta")
    if meta is None:
        return None
    if not isinstance(meta, dict):
        raise ImportacionRechazada("meta no es un objeto.")
    valor = meta.get("lastUpdated")
    if valor is None:
        return None
    _parse_fecha(valor, exigir_zona=True)
    if not isinstance(valor, str):
        raise ImportacionRechazada("meta.lastUpdated no es una fecha.")
    return valor


def _mas_reciente(recursos: list[dict[str, Any]]) -> str | None:
    fechas = [fecha for recurso in recursos if (fecha := _last_updated(recurso))]
    if not fechas:
        return None
    return max(fechas, key=lambda fecha: _parse_fecha(fecha, exigir_zona=True))


def _recursos_de_ubicacion(
    enc: dict[str, Any], indice: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """La Location de la cama y, si cuelga de otra, la del área.

    Entran en la huella del Encounter: un cambio de nombre que no toca el
    Encounter igual tiene que actualizar `censo_ubicacion`.
    """
    locs = enc.get("location") or []
    if not isinstance(locs, list) or len(locs) != 1 or not isinstance(locs[0], dict):
        return []
    ref = locs[0].get("location")
    if not isinstance(ref, dict) or not isinstance(ref.get("reference"), str):
        return []
    loc = indice.get(ref["reference"])
    if loc is None:
        return []
    deps = [loc]
    parte = loc.get("partOf")
    if isinstance(parte, dict) and isinstance(parte.get("reference"), str):
        padre = indice.get(parte["reference"])
        if padre is not None:
            deps.append(padre)
    return deps


@dataclass(frozen=True)
class _Rec:
    fhir_id: str
    tipo: str
    huella: str
    actualizado: str | None


def _rec(recurso: dict[str, Any]) -> _Rec:
    fhir_id = recurso.get("id")
    tipo = recurso.get("resourceType")
    if not isinstance(fhir_id, str) or not isinstance(tipo, str):
        raise ImportacionRechazada("Un recurso no trae id o resourceType.")
    return _Rec(fhir_id, tipo, _huella(recurso), _last_updated(recurso))


@dataclass(frozen=True)
class _Paciente:
    rec: _Rec
    pseudonimo: str
    sexo: str | None


@dataclass(frozen=True)
class _Edad:
    rec: _Rec
    pseudonimo: str
    edad: int | None
    ruido: bool


@dataclass(frozen=True)
class _Encuentro:
    rec: _Rec
    pseudonimo: str
    clave: str
    clase: str
    estado: str
    abierto: str
    cerrado: str | None
    motivo: str
    cama: str | None
    area: str | None


@dataclass(frozen=True)
class _Infon:
    rec: _Rec
    pseudonimo: str
    clave: str | None
    termino: str
    codigo: str | None
    sistema: str | None
    polaridad: str
    criterio: str
    estado: str
    valor: float | None
    unidad: str | None
    valor_texto: str | None
    fecha_clinica: str | None
    texto_origen: str
    razon: str
    # `Condition.verificationStatus` tal cual; None si no viene o no aplica.
    verificacion: str | None = None


@dataclass(frozen=True)
class _Orden:
    rec: _Rec
    pseudonimo: str
    clave: str | None
    termino: str
    codigo: str | None
    sistema: str | None
    texto_origen: str
    estado: str
    timestamp: str
    detalle: str


@dataclass(frozen=True)
class _Alerta:
    rec: _Rec
    pseudonimo: str
    codigo: str | None
    sistema: str | None
    texto: str
    estado: str


@dataclass(frozen=True)
class _Procedencia:
    rec: _Rec
    pseudonimo: str | None
    registrado: str
    actividad: str | None
    agente: str
    objetivos: str


@dataclass
class _Plan:
    pacientes: list[_Paciente] = field(default_factory=list)
    edades: list[_Edad] = field(default_factory=list)
    encuentros: list[_Encuentro] = field(default_factory=list)
    infones: list[_Infon] = field(default_factory=list)
    ordenes: list[_Orden] = field(default_factory=list)
    alertas: list[_Alerta] = field(default_factory=list)
    procedencias: list[_Procedencia] = field(default_factory=list)


@dataclass
class Informe:
    """Conteos de la importación. No lleva datos de paciente."""

    dry_run: int = 0
    creados: int = 0
    actualizados: int = 0
    sin_cambio: int = 0
    pacientes: int = 0
    episodios: int = 0
    infones: int = 0
    ordenes: int = 0
    alertas: int = 0
    procedencias: int = 0
    edades: int = 0
    auditoria_pendiente: int = 0

    def sumar(self, accion: str) -> None:
        if accion == "creado":
            self.creados += 1
        elif accion == "actualizado":
            self.actualizados += 1
        elif accion == "sin_cambio":
            self.sin_cambio += 1
        else:
            raise ImportacionRechazada("Conteo interno desconocido.")

    def como_dict(self) -> dict[str, int]:
        return {
            "dry_run": self.dry_run,
            "creados": self.creados,
            "actualizados": self.actualizados,
            "sin_cambio": self.sin_cambio,
            "pacientes": self.pacientes,
            "episodios": self.episodios,
            "infones": self.infones,
            "ordenes": self.ordenes,
            "alertas": self.alertas,
            "procedencias": self.procedencias,
            "edades": self.edades,
            "auditoria_pendiente": self.auditoria_pendiente,
        }


def _campos_invalidos(exc: ValidationError) -> str:
    vistos: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(parte) for parte in err.get("loc", ()))
        if loc and loc not in vistos:
            vistos.append(loc)
        if len(vistos) == 8:
            break
    return ", ".join(vistos) if vistos else "estructura"


def _validar_fhir(datos: dict[str, Any]) -> None:
    try:
        modelo = get_fhir_model_class("Bundle")
    except (KeyError, ValueError) as exc:
        raise ImportacionRechazada(
            "No está disponible el modelo FHIR del Bundle."
        ) from exc
    try:
        modelo.model_validate(datos)
    except ValidationError as exc:
        raise ImportacionRechazada(
            f"El Bundle no cumple la estructura FHIR R4 ({_campos_invalidos(exc)})."
        ) from exc


def _entradas(datos: dict[str, Any]) -> list[Any]:
    if datos.get("resourceType") != "Bundle":
        raise ImportacionRechazada("El archivo no es un Bundle FHIR.")
    if datos.get("type") != "collection":
        raise ImportacionRechazada("El Bundle no es de tipo collection.")
    entradas = datos.get("entry", [])
    if not isinstance(entradas, list):
        raise ImportacionRechazada("Bundle.entry no es una lista.")
    return entradas


def _indexar(entradas: list[Any]) -> dict[str, dict[str, Any]]:
    indice: dict[str, dict[str, Any]] = {}
    ids: set[str] = set()
    for entrada in entradas:
        if not isinstance(entrada, dict):
            raise ImportacionRechazada("Una entrada del Bundle no es un objeto.")
        full = entrada.get("fullUrl")
        recurso = entrada.get("resource")
        if not isinstance(full, str) or not isinstance(recurso, dict):
            raise ImportacionRechazada(
                "Una entrada no trae fullUrl urn:uuid coincidente con resource.id."
            )
        coincidencia = _URN.fullmatch(full)
        if coincidencia is None or recurso.get("id") != coincidencia.group(1):
            raise ImportacionRechazada(
                "Una entrada no trae fullUrl urn:uuid coincidente con resource.id."
            )
        uuid = coincidencia.group(1)
        if full in indice or uuid in ids:
            raise ImportacionRechazada("Hay dos entradas con el mismo id.")
        tipo = recurso.get("resourceType")
        if not isinstance(tipo, str) or tipo not in _TIPOS:
            nombre = tipo if isinstance(tipo, str) and tipo else "sin tipo"
            raise ImportacionRechazada(
                f"El Bundle trae un recurso {nombre} que este importador no guarda."
            )
        indice[full] = recurso
        ids.add(uuid)
    return indice


def _revisar_paciente_crudo(recurso: dict[str, Any]) -> None:
    if "name" in recurso:
        raise ImportacionRechazada(
            "Un Patient trae `name`. El censo sólo admite el seudónimo; no se importa nada."
        )
    sobran = set(recurso) - _CLAVES_PACIENTE
    if sobran:
        lista = ", ".join(sorted(str(clave) for clave in sobran))
        raise ImportacionRechazada(
            f"Un Patient trae elementos que no se importan ({lista})."
        )
    if recurso.get("active") is False:
        raise ImportacionRechazada(
            "Un Patient figura inactive y no hay donde guardarlo sin tratarlo como activo."
        )


def _exigir_referencias(nodo: Any, indice: dict[str, dict[str, Any]]) -> None:
    if isinstance(nodo, dict):
        ref = nodo.get("reference")
        if isinstance(ref, str):
            if _URN.fullmatch(ref) is None:
                raise ImportacionRechazada("Una referencia interna no es urn:uuid.")
            if ref not in indice:
                raise ImportacionRechazada(
                    "Una referencia urn:uuid no resuelve dentro del Bundle."
                )
        for valor in nodo.values():
            _exigir_referencias(valor, indice)
    elif isinstance(nodo, list):
        for item in nodo:
            _exigir_referencias(item, indice)


def _resolver(
    indice: dict[str, dict[str, Any]], ref: str, tipo: str | None
) -> dict[str, Any]:
    if _URN.fullmatch(ref) is None or ref not in indice:
        raise ImportacionRechazada(
            "Una referencia urn:uuid no resuelve dentro del Bundle."
        )
    recurso = indice[ref]
    if tipo is not None and recurso.get("resourceType") != tipo:
        raise ImportacionRechazada(
            "Una referencia no apunta al tipo de recurso esperado."
        )
    return recurso


def _referencia(nodo: dict[str, Any], campo: str) -> str:
    valor = nodo.get(campo)
    if not isinstance(valor, dict) or not isinstance(valor.get("reference"), str):
        raise ImportacionRechazada("Falta una referencia obligatoria.")
    return str(valor["reference"])


def _pseudonimo(paciente: dict[str, Any]) -> str:
    ident = paciente.get("identifier")
    if not isinstance(ident, list) or len(ident) != 1 or not isinstance(ident[0], dict):
        raise ImportacionRechazada(
            "Un Patient debe traer exactamente un identificador, el seudónimo."
        )
    unico = ident[0]
    if set(unico) - {"system", "value", "use"}:
        raise ImportacionRechazada(
            "Un identificador del Patient trae elementos distintos del sistema y el valor."
        )
    valor = unico.get("value")
    if unico.get("system") != SISTEMA_PSEUDONIMO or not isinstance(valor, str):
        raise ImportacionRechazada(
            "Un Patient trae un identificador que no es el seudónimo PA###."
        )
    if _RE_PSEUDO.fullmatch(valor) is None:
        raise ImportacionRechazada(
            "Un Patient trae un identificador que no es el seudónimo PA###."
        )
    return valor


def _sexo(paciente: dict[str, Any]) -> str | None:
    if paciente.get("gender") is None:
        return None
    sexo = paciente["gender"]
    if sexo not in {"male", "female", "other", "unknown"}:
        raise ImportacionRechazada(
            "El sexo del Patient no es un código FHIR administrativo."
        )
    return str(sexo)


def _etiqueta(cc: dict[str, Any]) -> tuple[str | None, str | None, str]:
    text = cc.get("text") if isinstance(cc.get("text"), str) else None
    codings = cc.get("coding") or []
    if not isinstance(codings, list):
        raise ImportacionRechazada("Un coding no es una lista.")
    if len(codings) > 1:
        raise ImportacionRechazada("Un código trae más de un coding; no se elige.")
    if len(codings) == 1:
        coding = codings[0]
        if not isinstance(coding, dict):
            raise ImportacionRechazada("Un coding no es un objeto.")
        codigo = coding.get("code")
        sistema = coding.get("system")
        display = (
            coding.get("display") if isinstance(coding.get("display"), str) else None
        )
        if (codigo is not None and not isinstance(codigo, str)) or (
            sistema is not None and not isinstance(sistema, str)
        ):
            raise ImportacionRechazada("Un coding trae code o system que no es texto.")
        if codigo and not sistema:
            raise ImportacionRechazada("Un coding trae code sin system.")
        # Si la hoja nombra el código con sus palabras y no coinciden con el
        # display del sistema, el término es el de la hoja: es lo que se
        # escribió. El code y el system se guardan aparte, intactos, y de
        # ellos sale el nombre oficial cuando haga falta.
        texto = text or display
        if not texto:
            raise ImportacionRechazada(
                "Un código no trae texto legible; no se usa el code como nombre."
            )
        return codigo, sistema, texto
    if text:
        return None, None, text
    raise ImportacionRechazada("Un recurso no trae coding ni text.")


def _notas(recurso: dict[str, Any]) -> str:
    if recurso.get("note") is None:
        return ""
    notas = recurso["note"]
    if not isinstance(notas, list):
        raise ImportacionRechazada("note no es una lista.")
    textos: list[str] = []
    for nota in notas:
        if not isinstance(nota, dict) or not isinstance(nota.get("text"), str):
            raise ImportacionRechazada("Una note no trae text.")
        textos.append(nota["text"])
    return "\n".join(textos)


def _citar(termino: str, notas: str) -> str:
    return f"{termino}\n{notas}" if notas else termino


def _unidad(vq: dict[str, Any]) -> str | None:
    """La unidad declarada, o None si la hoja no trae ninguna.

    None no se completa con la unidad habitual del analito: un protocolo que
    declara unidad no aplica ningún tramo a un valor sin ella
    (`Signo.evaluar_valor`), y eso es lo que se quiere.
    """
    system = vq.get("system")
    if system is None and vq.get("code") is None and vq.get("unit") is None:
        return None
    code = vq.get("code")
    unit = vq.get("unit")
    if system not in (None, S.UCUM):
        raise ImportacionRechazada("La unidad no está en UCUM; no se convierte.")
    if (code is not None and not isinstance(code, str)) or (
        unit is not None and not isinstance(unit, str)
    ):
        raise ImportacionRechazada("La unidad no es texto.")
    if code and unit and code != unit:
        raise ImportacionRechazada("La unidad declarada dos veces no coincide.")
    if system == S.UCUM and not code:
        raise ImportacionRechazada("La unidad UCUM no trae code.")
    elegido = code or unit
    if not isinstance(elegido, str) or not elegido:
        raise ImportacionRechazada("La unidad declarada está vacía.")
    return elegido


def _physical(loc: dict[str, Any]) -> str:
    pt = loc.get("physicalType")
    if not isinstance(pt, dict):
        raise ImportacionRechazada("La Location no dice si es cama o área.")
    codings = pt.get("coding") or []
    if (
        not isinstance(codings, list)
        or len(codings) != 1
        or not isinstance(codings[0], dict)
    ):
        raise ImportacionRechazada("La Location no dice si es cama o área.")
    codigo = codings[0].get("code")
    if not isinstance(codigo, str):
        raise ImportacionRechazada("La Location no dice si es cama o área.")
    return codigo


def _cama_area(
    indice: dict[str, dict[str, Any]], loc: dict[str, Any]
) -> tuple[str | None, str | None]:
    nombre = loc.get("name")
    if not isinstance(nombre, str) or not nombre.strip():
        raise ImportacionRechazada("Una Location no trae nombre.")
    if loc.get("partOf") is not None:
        padre = _resolver(indice, _referencia(loc, "partOf"), "Location")
        area = padre.get("name")
        if not isinstance(area, str) or not area.strip():
            raise ImportacionRechazada("La Location del área no trae nombre.")
        return nombre.strip(), area.strip()
    tipo = _physical(loc)
    if tipo in _CAMA:
        return nombre.strip(), None
    if tipo in _AREA:
        return None, nombre.strip()
    raise ImportacionRechazada("La Location no dice si es cama o área.")


def _ubicacion(
    enc: dict[str, Any], indice: dict[str, dict[str, Any]]
) -> tuple[str | None, str | None]:
    locs = enc.get("location") or []
    if not isinstance(locs, list):
        raise ImportacionRechazada("Encounter.location no es una lista.")
    if not locs:
        return None, None
    if len(locs) != 1 or not isinstance(locs[0], dict):
        raise ImportacionRechazada(
            "El Encounter trae más de una localización; no se elige."
        )
    loc = _resolver(indice, _referencia(locs[0], "location"), "Location")
    return _cama_area(indice, loc)


def _periodo(enc: dict[str, Any]) -> tuple[str, str | None]:
    period = enc.get("period")
    if not isinstance(period, dict) or not isinstance(period.get("start"), str):
        raise ImportacionRechazada(
            "Un Encounter no trae period.start; no se inventa el ingreso."
        )
    inicio = period["start"]
    _parse_fecha(inicio, exigir_zona=False)
    fin = period.get("end")
    if fin is not None and not isinstance(fin, str):
        raise ImportacionRechazada("Un Encounter trae period.end ilegible.")
    if isinstance(fin, str):
        _parse_fecha(fin, exigir_zona=False)
    estado = enc.get("status")
    if estado not in _ESTADOS_ENC:
        raise ImportacionRechazada("El estado del Encounter no se reconoce.")
    if estado == "finished" and not isinstance(fin, str):
        raise ImportacionRechazada("Un Encounter finished no trae period.end.")
    if estado == "in-progress" and isinstance(fin, str):
        raise ImportacionRechazada("Un Encounter in-progress trae period.end.")
    return inicio, fin if isinstance(fin, str) else None


def _clase(enc: dict[str, Any]) -> str:
    clase = enc.get("class")
    if (
        not isinstance(clase, dict)
        or clase.get("system") != _ACTO
        or clase.get("code") not in {"IMP", "EMER"}
    ):
        raise ImportacionRechazada(
            "La clase del Encounter no es IMP o EMER de v3-ActCode."
        )
    return str(clase["code"])


def _motivo(enc: dict[str, Any]) -> str:
    reasons = enc.get("reasonCode") or []
    if not isinstance(reasons, list):
        raise ImportacionRechazada("Encounter.reasonCode no es una lista.")
    if not reasons:
        return ""
    if len(reasons) != 1 or not isinstance(reasons[0], dict):
        raise ImportacionRechazada("El Encounter trae más de un motivo; no se elige.")
    _, _, texto = _etiqueta(reasons[0])
    return texto


def _clave_encuentro(enc: dict[str, Any], pseudo: str) -> str:
    ident = enc.get("identifier")
    if not isinstance(ident, list) or len(ident) != 1 or not isinstance(ident[0], dict):
        raise ImportacionRechazada(
            "El Encounter debe traer exactamente el identificador de la bitácora."
        )
    unico = ident[0]
    valor = unico.get("value")
    if unico.get("system") != SISTEMA_ENCUENTRO or not isinstance(valor, str):
        raise ImportacionRechazada(
            "El identificador del Encounter no es el de la bitácora."
        )
    if _RE_CLAVE.fullmatch(valor) is None or valor.split("-", 1)[0] != pseudo:
        raise ImportacionRechazada(
            "La clave del Encounter no corresponde al seudónimo del Patient."
        )
    return valor


def _paciente_de(recurso: dict[str, Any], indice: dict[str, dict[str, Any]]) -> str:
    paciente = _resolver(indice, _referencia(recurso, "subject"), "Patient")
    return _pseudonimo(paciente)


def _clave_de(
    recurso: dict[str, Any], indice: dict[str, dict[str, Any]], *, obligatoria: bool
) -> str | None:
    if recurso.get("encounter") is None:
        if obligatoria:
            raise ImportacionRechazada(
                "Un diagnóstico del encuentro no referencia Encounter."
            )
        return None
    enc = _resolver(indice, _referencia(recurso, "encounter"), "Encounter")
    pseudo_enc = _paciente_de(enc, indice)
    if pseudo_enc != _paciente_de(recurso, indice):
        raise ImportacionRechazada("El Encounter no es del mismo Patient que el recurso.")
    return _clave_encuentro(enc, pseudo_enc)


def _es_edad(obs: dict[str, Any]) -> bool:
    code = obs.get("code")
    if not isinstance(code, dict):
        return False
    codings = code.get("coding") or []
    if not isinstance(codings, list):
        return False
    return any(
        isinstance(c, dict) and c.get("system") == S.LOINC and c.get("code") == EDAD_LOINC
        for c in codings
    )


def _status_obs(obs: dict[str, Any]) -> str:
    status = obs.get("status")
    if status not in _ESTADOS_OBS:
        raise ImportacionRechazada("El estado de una Observation no se reconoce.")
    return str(status)


def _rechazar_extras_obs(obs: dict[str, Any], *, edad: bool = False) -> None:
    sobran = set(_OBS_EXTRA.intersection(obs))
    if edad and "component" in sobran:
        # La hoja escribe «N años M meses»: el componente de meses se revisa
        # y se acepta, sin cambiar los años enteros que van a la ficha.
        _meses_de_edad(obs)
        sobran.discard("component")
    if sobran:
        lista = ", ".join(sorted(sobran))
        raise ImportacionRechazada(
            f"Una Observation trae elementos que este importador no guarda ({lista})."
        )
    if obs.get("dataAbsentReason") is not None and any(
        clave.startswith("value") and obs.get(clave) is not None for clave in obs
    ):
        raise ImportacionRechazada(
            "Una Observation trae valor y a la vez lo declara ausente; no se elige."
        )


def _meses_de_edad(obs: dict[str, Any]) -> int:
    """Los meses que acompañan a los años de una edad.

    Sólo se acepta un componente en UCUM `mo`, entero, de 0 a 11, junto a una
    edad de al menos un año. Con 0 años los meses son la edad entera, y
    guardar 0 años en la ficha la falsearía: eso se rechaza.
    """
    componentes = obs.get("component")
    if not isinstance(componentes, list) or len(componentes) != 1:
        raise ImportacionRechazada("La edad trae más de un componente; no se elige.")
    comp = componentes[0]
    vq = comp.get("valueQuantity") if isinstance(comp, dict) else None
    if not isinstance(vq, dict) or vq.get("comparator") or _unidad(vq) != "mo":
        raise ImportacionRechazada("El componente de la edad no son meses (UCUM mo).")
    meses = vq.get("value")
    if (
        isinstance(meses, bool)
        or not isinstance(meses, (int, float))
        or not float(meses).is_integer()
        or not 0 <= meses < 12
    ):
        raise ImportacionRechazada("Los meses de la edad no son un entero de 0 a 11.")
    anios = (obs.get("valueQuantity") or {}).get("value")
    if not isinstance(anios, (int, float)) or isinstance(anios, bool) or anios < 1:
        raise ImportacionRechazada(
            "Una edad de menos de un año trae los meses aparte; no se guarda como 0 años."
        )
    return int(meses)


def _sin_resultado(obs: dict[str, Any]) -> str | None:
    """Por qué una Observation no trae valor, o None si lo trae.

    Un laboratorio sin valor se guarda como pedido sin resultado: no se le
    pone un valor ni se descarta. El motivo declarado (dataAbsentReason) se
    copia tal cual.
    """
    if any(clave.startswith("value") and obs.get(clave) is not None for clave in obs):
        return None
    ausente = obs.get("dataAbsentReason")
    if ausente is None:
        return "La hoja no trae resultado."
    if not isinstance(ausente, dict):
        raise ImportacionRechazada("dataAbsentReason no es un código.")
    codigo, _, texto = _etiqueta_o_codigo(ausente)
    return f"La hoja declara el resultado ausente ({texto or codigo})."


def _etiqueta_o_codigo(cc: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """Como `_etiqueta`, pero un código sin texto se devuelve como código.

    Sirve para códigos administrativos (motivo de ausencia, actividad de una
    Provenance), no para términos clínicos: ahí un code sin nombre se rechaza.
    """
    codings = cc.get("coding") or []
    if isinstance(cc.get("text"), str) or (
        isinstance(codings, list)
        and len(codings) == 1
        and isinstance(codings[0], dict)
        and isinstance(codings[0].get("display"), str)
    ):
        return _etiqueta(cc)
    if (
        not isinstance(codings, list)
        or len(codings) != 1
        or not isinstance(codings[0], dict)
        or not isinstance(codings[0].get("code"), str)
        or not isinstance(codings[0].get("system"), str)
    ):
        raise ImportacionRechazada(
            "Un código administrativo no trae un solo coding legible."
        )
    return str(codings[0]["code"]), str(codings[0]["system"]), None


def _fecha_obs(obs: dict[str, Any]) -> str | None:
    claves = (
        "effectiveDateTime",
        "effectiveInstant",
        "effectivePeriod",
        "effectiveTiming",
    )
    presentes = [clave for clave in claves if obs.get(clave) is not None]
    if not presentes:
        return None
    if presentes != ["effectiveDateTime"] or not isinstance(
        obs.get("effectiveDateTime"), str
    ):
        raise ImportacionRechazada(
            "Una Observation no trae la fecha como effectiveDateTime; no se elige otro campo."
        )
    _parse_fecha(obs["effectiveDateTime"], exigir_zona=False)
    return str(obs["effectiveDateTime"])


def _fecha_onset(cond: dict[str, Any]) -> str | None:
    claves = ("onsetDateTime", "onsetAge", "onsetPeriod", "onsetRange", "onsetString")
    presentes = [clave for clave in claves if cond.get(clave) is not None]
    if any(
        clave.startswith("abatement") and cond.get(clave) is not None for clave in cond
    ):
        raise ImportacionRechazada(
            "Una Condition trae abatement; no se interpreta como polaridad."
        )
    if not presentes:
        return None
    if presentes != ["onsetDateTime"] or not isinstance(cond.get("onsetDateTime"), str):
        raise ImportacionRechazada(
            "Una Condition no trae la fecha como onsetDateTime; no se elige otro campo."
        )
    _parse_fecha(cond["onsetDateTime"], exigir_zona=False)
    return str(cond["onsetDateTime"])


def _valor_lab(obs: dict[str, Any]) -> tuple[float | None, str | None, str | None]:
    presentes = [
        clave for clave in obs if clave.startswith("value") and obs[clave] is not None
    ]
    if presentes == ["valueString"]:
        texto = obs["valueString"]
        if not isinstance(texto, str):
            raise ImportacionRechazada("valueString no es texto.")
        return None, None, texto
    if presentes == ["valueQuantity"] and isinstance(obs.get("valueQuantity"), dict):
        vq = obs["valueQuantity"]
        numero = vq.get("value")
        if isinstance(numero, bool) or not isinstance(numero, (int, float)):
            raise ImportacionRechazada("El valor numérico no es un número.")
        comparador = vq.get("comparator")
        if comparador is not None:
            # «<0.5» no es 0.5: no va a la columna numérica, que se lee como
            # exacta. Se conserva entero como texto, con el signo y la unidad.
            if comparador not in {"<", "<=", ">=", ">"}:
                raise ImportacionRechazada(
                    "El comparator de una Observation no se reconoce."
                )
            unidad = _unidad(vq)
            texto = f"{comparador}{numero:g}" + (f" {unidad}" if unidad else "")
            return None, None, texto
        return float(numero), _unidad(vq), None
    if len(presentes) > 1:
        raise ImportacionRechazada("Una Observation trae más de un value[x].")
    raise ImportacionRechazada("Una Observation no trae valueQuantity ni valueString.")


def _edad_de(obs: dict[str, Any]) -> tuple[int | None, bool]:
    status = _status_obs(obs)
    if status in _OBS_RUIDO:
        return None, True
    vq = obs.get("valueQuantity")
    if not isinstance(vq, dict) or vq.get("comparator"):
        raise ImportacionRechazada(
            "La edad no trae valueQuantity en años enteros (UCUM a)."
        )
    numero = vq.get("value")
    if isinstance(numero, bool) or not isinstance(numero, (int, float)):
        raise ImportacionRechazada(
            "La edad no trae valueQuantity en años enteros (UCUM a)."
        )
    if isinstance(numero, float) and not numero.is_integer():
        raise ImportacionRechazada(
            "La edad no es un número entero de años; no se redondea."
        )
    if _unidad(vq) != "a":
        raise ImportacionRechazada("La edad no está en UCUM 'a'; no se convierte.")
    return int(numero), False


def _codigo_unico(nodo: dict[str, Any] | None, sistema: str) -> str:
    if not isinstance(nodo, dict):
        raise ImportacionRechazada("Falta un código obligatorio.")
    codings = nodo.get("coding") or []
    if (
        not isinstance(codings, list)
        or len(codings) != 1
        or not isinstance(codings[0], dict)
    ):
        raise ImportacionRechazada("Un código obligatorio no tiene un solo coding.")
    coding = codings[0]
    if coding.get("system") != sistema or not isinstance(coding.get("code"), str):
        raise ImportacionRechazada("Un código obligatorio no usa el sistema esperado.")
    return str(coding["code"])


def _categoria(cond: dict[str, Any]) -> str:
    cats = cond.get("category")
    if not isinstance(cats, list) or len(cats) != 1 or not isinstance(cats[0], dict):
        raise ImportacionRechazada(
            "La Condition no declara una sola categoría; no se decide si es "
            "diagnóstico o antecedente."
        )
    codigo = _codigo_unico(cats[0], S.CATEGORIA_CONDICION)
    if codigo not in {"encounter-diagnosis", "problem-list-item"}:
        raise ImportacionRechazada(
            "La categoría de la Condition no es diagnóstico del encuentro ni antecedente."
        )
    return codigo


def _clinical(cond: dict[str, Any]) -> str:
    codigo = _codigo_unico(cond.get("clinicalStatus"), S.CLINICO)
    if codigo not in _PRESENTE | _AUSENTE:
        raise ImportacionRechazada("El clinicalStatus de una Condition no se reconoce.")
    return codigo


def _verification(cond: dict[str, Any]) -> str | None:
    if cond.get("verificationStatus") is None:
        return None
    return _codigo_unico(cond.get("verificationStatus"), S.VERIFICACION)


def _razon_obs(status: str) -> tuple[str, str]:
    if status in _OBS_RUIDO:
        return "RUIDO", f"{RAZON_BASE} Observation.status={status}."
    extra = " Observation.status=unknown." if status == "unknown" else ""
    return "ALERTA", RAZON_BASE + extra


def _estado_orden(status: object) -> str:
    if status in {"active", "on-hold", "draft"}:
        return "pendiente"
    if status == "completed":
        return "cumplida"
    if status in {"cancelled", "stopped", "entered-in-error", "revoked"}:
        return "anulada"
    raise ImportacionRechazada(
        "El estado de una orden no se puede registrar sin cambiarlo de sentido."
    )


def _intent(recurso: dict[str, Any]) -> str:
    intent = recurso.get("intent")
    if not isinstance(intent, str) or not intent:
        raise ImportacionRechazada("Una orden no trae intent.")
    return intent


def _pauta(med: dict[str, Any]) -> list[str] | None:
    if med.get("dosageInstruction") is None:
        return None
    instrucciones = med["dosageInstruction"]
    if not isinstance(instrucciones, list):
        raise ImportacionRechazada("La pauta de una medicación no es una lista.")
    textos: list[str] = []
    for item in instrucciones:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise ImportacionRechazada("Una pauta no trae text; no se redacta una dosis.")
        if not item["text"].strip():
            raise ImportacionRechazada("Una pauta no trae text; no se redacta una dosis.")
        textos.append(item["text"].strip())
    return textos


def _momento_orden(recurso: dict[str, Any], ahora: str) -> tuple[str, str]:
    authored = recurso.get("authoredOn")
    if isinstance(authored, str):
        _parse_fecha(authored, exigir_zona=False)
        return authored, "authoredOn"
    return ahora, "importacion"


def _ocurrencia(recurso: dict[str, Any]) -> str | None:
    claves = ("occurrenceDateTime", "occurrencePeriod", "occurrenceTiming")
    presentes = [clave for clave in claves if recurso.get(clave) is not None]
    if not presentes:
        return None
    if presentes != ["occurrenceDateTime"] or not isinstance(
        recurso.get("occurrenceDateTime"), str
    ):
        raise ImportacionRechazada(
            "Una orden no trae la ocurrencia como occurrenceDateTime; no se elige otro campo."
        )
    _parse_fecha(recurso["occurrenceDateTime"], exigir_zona=False)
    return str(recurso["occurrenceDateTime"])


def _preparar(datos: dict[str, Any], ahora: str) -> _Plan:
    entradas = _entradas(datos)
    indice = _indexar(entradas)
    for recurso in indice.values():
        if recurso.get("resourceType") == "Patient":
            _revisar_paciente_crudo(recurso)
        _exigir_referencias(recurso, indice)
    _validar_fhir(datos)

    plan = _Plan()
    vistos_pseudo: set[str] = set()
    vistos_clave: set[str] = set()
    vistos_edad: set[str] = set()

    for recurso in indice.values():
        tipo = recurso["resourceType"]
        if tipo == "Location":
            continue
        rec = _rec(recurso)
        if tipo == "Patient":
            pseudo = _pseudonimo(recurso)
            if pseudo in vistos_pseudo:
                raise ImportacionRechazada("Hay dos Patient con el mismo seudónimo.")
            vistos_pseudo.add(pseudo)
            plan.pacientes.append(_Paciente(rec, pseudo, _sexo(recurso)))
            continue
        if tipo == "Provenance":
            plan.procedencias.append(_procedencia(recurso, indice, rec))
            continue
        pseudo = _paciente_de(recurso, indice)
        if tipo == "Encounter":
            deps = [recurso, *_recursos_de_ubicacion(recurso, indice)]
            rec = _Rec(
                str(recurso["id"]),
                "Encounter",
                _huella_de(deps),
                _mas_reciente(deps),
            )
            clave = _clave_encuentro(recurso, pseudo)
            if clave in vistos_clave:
                raise ImportacionRechazada("Hay dos Encounter con la misma clave.")
            vistos_clave.add(clave)
            inicio, fin = _periodo(recurso)
            cama, area = _ubicacion(recurso, indice)
            plan.encuentros.append(
                _Encuentro(
                    rec,
                    pseudo,
                    clave,
                    _clase(recurso),
                    str(recurso["status"]),
                    inicio,
                    fin,
                    _motivo(recurso),
                    cama,
                    area,
                )
            )
            continue
        if tipo == "Observation":
            _rechazar_extras_obs(recurso, edad=_es_edad(recurso))
            if _es_edad(recurso):
                codings = recurso["code"]["coding"]
                if not isinstance(codings, list) or len(codings) != 1:
                    raise ImportacionRechazada(
                        "La Observation de edad trae más de un coding; no se elige."
                    )
                if pseudo in vistos_edad:
                    raise ImportacionRechazada(
                        "Hay más de una Observation de edad para un Patient."
                    )
                vistos_edad.add(pseudo)
                edad, ruido = _edad_de(recurso)
                plan.edades.append(_Edad(rec, pseudo, edad, ruido))
                continue
            plan.infones.append(_infon_lab(recurso, indice, rec, pseudo))
            continue
        if tipo == "Condition":
            plan.infones.append(_infon_condicion(recurso, indice, rec, pseudo))
            continue
        if tipo == "MedicationRequest":
            plan.ordenes.append(_orden_med(recurso, indice, rec, pseudo, ahora))
            continue
        if tipo == "ServiceRequest":
            plan.ordenes.append(_orden_servicio(recurso, indice, rec, pseudo, ahora))
            continue
        if tipo == "Flag":
            plan.alertas.append(_alerta(recurso, indice, rec, pseudo))
            continue
        raise ImportacionRechazada(
            f"El Bundle trae un recurso {tipo} que este importador no guarda."
        )
    return plan


def _infon_lab(
    obs: dict[str, Any],
    indice: dict[str, dict[str, Any]],
    rec: _Rec,
    pseudo: str,
) -> _Infon:
    code = obs.get("code")
    if not isinstance(code, dict):
        raise ImportacionRechazada("Una Observation no trae code.")
    codigo, sistema, texto = _etiqueta(code)
    status = _status_obs(obs)
    estado, razon = _razon_obs(status)
    criterio = "laboratorio"
    sin_resultado = _sin_resultado(obs)
    if sin_resultado is not None:
        # Pedido sin resultado: ni valor ni texto, y un criterio propio para
        # que nadie lo lea como un resultado.
        valor, unidad, valor_texto = None, None, None
        criterio = "laboratorio-sin-resultado"
        razon = f"{razon} {sin_resultado}"
    else:
        # Un resultado anulado puede traer el valor: se guarda, marcado RUIDO.
        valor, unidad, valor_texto = _valor_lab(obs)
        if valor is not None and unidad is None:
            razon = f"{razon} La hoja no declara la unidad; no se supone ninguna."
    fecha = _fecha_obs(obs)
    return _Infon(
        rec,
        pseudo,
        _clave_de(obs, indice, obligatoria=False),
        texto,
        codigo,
        sistema,
        "presente",
        criterio,
        estado,
        valor,
        unidad,
        valor_texto,
        fecha,
        _citar(texto, _notas(obs)),
        razon,
    )


def _infon_condicion(
    cond: dict[str, Any],
    indice: dict[str, dict[str, Any]],
    rec: _Rec,
    pseudo: str,
) -> _Infon:
    code = cond.get("code")
    if not isinstance(code, dict):
        raise ImportacionRechazada("Una Condition no trae code.")
    codigo, sistema, texto = _etiqueta(code)
    categoria = _categoria(cond)
    clave = _clave_de(cond, indice, obligatoria=categoria == "encounter-diagnosis")
    verificacion = _verification(cond)
    estado = "RUIDO" if verificacion == "entered-in-error" else "ALERTA"
    razon = RAZON_BASE
    if verificacion == "entered-in-error":
        razon = f"{RAZON_BASE} verificationStatus=entered-in-error."
    elif verificacion == "refuted":
        razon = (
            f"{RAZON_BASE} verificationStatus=refuted: la hoja lo da por descartado; "
            "se guarda como ausente."
        )
    criterio = "antecedente" if categoria == "problem-list-item" else "diagnostico-activo"
    if cond.get("clinicalStatus") is None and categoria == "problem-list-item":
        # La hoja lista el antecedente sin decir si sigue activo o se
        # resolvió. Se guarda como mencionado, con un criterio propio. No se
        # supone activo ni resuelto.
        clinico = None
        criterio = "antecedente-sin-estado"
        razon = f"{razon} La hoja no declara si el antecedente está activo o resuelto."
    else:
        clinico = _clinical(cond)
    # Un diagnóstico descartado no está presente aunque el clinicalStatus lo diga.
    presente = verificacion != "refuted" and (clinico is None or clinico in _PRESENTE)
    return _Infon(
        rec,
        pseudo,
        clave,
        texto,
        codigo,
        sistema,
        "presente" if presente else "ausente",
        criterio,
        estado,
        None,
        None,
        None,
        _fecha_onset(cond),
        _citar(texto, _notas(cond)),
        razon,
        verificacion,
    )


def _orden_med(
    med: dict[str, Any],
    indice: dict[str, dict[str, Any]],
    rec: _Rec,
    pseudo: str,
    ahora: str,
) -> _Orden:
    if med.get("medicationReference") is not None and isinstance(
        med.get("medicationCodeableConcept"), dict
    ):
        raise ImportacionRechazada(
            "Una MedicationRequest trae código y referencia; no se elige."
        )
    if not isinstance(med.get("medicationCodeableConcept"), dict):
        raise ImportacionRechazada(
            "Una MedicationRequest no trae medicationCodeableConcept; no se resuelve una referencia."
        )
    codigo, sistema, texto = _etiqueta(med["medicationCodeableConcept"])
    timestamp, origen_fecha = _momento_orden(med, ahora)
    detalle: dict[str, Any] = {
        "tipo": "medicacion",
        "intent": _intent(med),
        "fecha": origen_fecha,
    }
    pauta = _pauta(med)
    if pauta is not None:
        detalle["pauta"] = pauta
    ocurrencia = _ocurrencia(med)
    if ocurrencia is not None:
        detalle["ocurrencia"] = ocurrencia
    return _Orden(
        rec,
        pseudo,
        _clave_de(med, indice, obligatoria=False),
        texto,
        codigo,
        sistema,
        _citar(texto, _notas(med)),
        _estado_orden(med.get("status")),
        timestamp,
        json.dumps(detalle, ensure_ascii=False, sort_keys=True),
    )


def _orden_servicio(
    pedido: dict[str, Any],
    indice: dict[str, dict[str, Any]],
    rec: _Rec,
    pseudo: str,
    ahora: str,
) -> _Orden:
    if not isinstance(pedido.get("code"), dict):
        raise ImportacionRechazada("Una ServiceRequest no trae code.")
    codigo, sistema, texto = _etiqueta(pedido["code"])
    timestamp, origen_fecha = _momento_orden(pedido, ahora)
    detalle: dict[str, Any] = {
        "tipo": "servicio",
        "intent": _intent(pedido),
        "fecha": origen_fecha,
    }
    ocurrencia = _ocurrencia(pedido)
    if ocurrencia is not None:
        detalle["ocurrencia"] = ocurrencia
    return _Orden(
        rec,
        pseudo,
        _clave_de(pedido, indice, obligatoria=False),
        texto,
        codigo,
        sistema,
        _citar(texto, _notas(pedido)),
        _estado_orden(pedido.get("status")),
        timestamp,
        json.dumps(detalle, ensure_ascii=False, sort_keys=True),
    )


def _alerta(
    flag: dict[str, Any],
    indice: dict[str, dict[str, Any]],
    rec: _Rec,
    pseudo: str,
) -> _Alerta:
    if flag.get("period") is not None:
        raise ImportacionRechazada("Un Flag trae period y no hay donde guardarlo.")
    if not isinstance(flag.get("code"), dict):
        raise ImportacionRechazada("Un Flag no trae code.")
    codigo, sistema, texto = _etiqueta(flag["code"])
    estado = flag.get("status")
    if estado not in {"active", "inactive", "entered-in-error"}:
        raise ImportacionRechazada("El estado de un Flag no se reconoce.")
    _paciente_de(flag, indice)
    return _Alerta(rec, pseudo, codigo, sistema, texto, str(estado))


def _procedencia(
    prov: dict[str, Any], indice: dict[str, dict[str, Any]], rec: _Rec
) -> _Procedencia:
    targets = prov.get("target")
    if not isinstance(targets, list) or not targets:
        raise ImportacionRechazada("Una Provenance no trae target.")
    objetivos: list[str] = []
    pseudos: set[str] = set()
    for target in targets:
        if not isinstance(target, dict) or not isinstance(target.get("reference"), str):
            raise ImportacionRechazada("Un target de Provenance no es urn:uuid.")
        recurso = _resolver(indice, target["reference"], None)
        objetivos.append(str(recurso["id"]))
        if recurso.get("resourceType") == "Patient":
            pseudos.add(_pseudonimo(recurso))
        elif isinstance(recurso.get("subject"), dict):
            pseudos.add(_paciente_de(recurso, indice))
    if len(pseudos) > 1:
        raise ImportacionRechazada("Una Provenance apunta a más de un paciente.")
    agentes = prov.get("agent")
    if not isinstance(agentes, list) or not agentes:
        raise ImportacionRechazada("Una Provenance no trae agent.")
    nombres: list[str] = []
    for agente in agentes:
        if not isinstance(agente, dict) or not isinstance(agente.get("who"), dict):
            raise ImportacionRechazada("Un agente de Provenance no trae who.")
        who = agente["who"]
        if isinstance(who.get("reference"), str):
            resuelto = _resolver(indice, who["reference"], None)
            nombres.append(f"{resuelto['resourceType']}/{resuelto['id']}")
        elif isinstance(who.get("display"), str) and who["display"].strip():
            nombres.append(who["display"].strip())
        else:
            raise ImportacionRechazada(
                "Un agente de Provenance no trae display ni referencia."
            )
    actividad = None
    if isinstance(prov.get("activity"), dict):
        codigo, sistema, texto = _etiqueta_o_codigo(prov["activity"])
        # Una actividad sin texto se guarda como el código tal cual.
        actividad = texto or f"{sistema}|{codigo}"
    registrado = prov.get("recorded")
    if not isinstance(registrado, str):
        raise ImportacionRechazada("Una Provenance no trae recorded.")
    _parse_fecha(registrado, exigir_zona=True)
    return _Procedencia(
        rec,
        next(iter(pseudos)) if pseudos else None,
        registrado,
        actividad,
        json.dumps(nombres, ensure_ascii=False),
        json.dumps(objetivos, ensure_ascii=False),
    )


def _id_nuevo(cursor: sqlite3.Cursor) -> str:
    if not isinstance(cursor.lastrowid, int):
        raise ImportacionRechazada("La base no devolvió el id de la fila escrita.")
    return str(cursor.lastrowid)


def _decidir(cx: sqlite3.Connection, rec: _Rec, tabla: str) -> tuple[str, str | None]:
    fila = cx.execute(
        "SELECT * FROM fhir_mapeo WHERE fhir_id = ?", (rec.fhir_id,)
    ).fetchone()
    if fila is None:
        return "creado", None
    if fila["tabla"] != tabla or fila["tipo_recurso"] != rec.tipo:
        raise ImportacionRechazada(
            "Un recurso ya importado cambió de tipo; no se reasigna."
        )
    if fila["huella"] == rec.huella:
        return "sin_cambio", str(fila["fila_id"])
    guardado = fila["actualizado"]
    if guardado and not rec.actualizado:
        raise ImportacionRechazada(
            "Un recurso ya importado tiene fecha y el Bundle no; no se sabe si es más nuevo."
        )
    if guardado and rec.actualizado:
        anterior = _parse_fecha(guardado, exigir_zona=True)
        entrante = _parse_fecha(rec.actualizado, exigir_zona=True)
        if entrante < anterior:
            raise ImportacionRechazada(
                "Un recurso del Bundle es anterior al ya importado; no se reescribe."
            )
        # La misma marca con otro contenido se aplica: una Location puede
        # cambiar de nombre sin que el Encounter traiga un instante posterior.
    return "actualizado", str(fila["fila_id"])


def _guardar_mapeo(
    cx: sqlite3.Connection, rec: _Rec, tabla: str, fila_id: str, ahora: str
) -> None:
    cx.execute(
        """INSERT INTO fhir_mapeo
               (fhir_id, tipo_recurso, tabla, fila_id, huella, actualizado, importado)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(fhir_id) DO UPDATE SET
               huella = excluded.huella,
               actualizado = excluded.actualizado,
               importado = excluded.importado,
               fila_id = excluded.fila_id,
               tabla = excluded.tabla,
               tipo_recurso = excluded.tipo_recurso""",
        (rec.fhir_id, rec.tipo, tabla, fila_id, rec.huella, rec.actualizado, ahora),
    )


def _insertar_tic(
    cx: sqlite3.Connection,
    paciente_id: str,
    episodio_id: int | None,
    ahora: str,
    actor: str | None,
) -> str:
    cursor = cx.execute(
        """INSERT INTO tic (
               paciente_id, timestamp, origen, tipo, episodio_id, actor,
               skill, texto_original, resumen
           ) VALUES (?, ?, 'bitacora', 'evolucion', ?, ?, 'bitacora', ?, ?)""",
        (paciente_id, ahora, episodio_id, actor, TEXTO_TIC, RESUMEN_TIC),
    )
    return _id_nuevo(cursor)


def _tic_paciente(
    cx: sqlite3.Connection, paciente_id: str, ahora: str, actor: str | None
) -> str:
    filas = cx.execute(
        """SELECT id FROM tic
            WHERE paciente_id = ? AND origen = 'bitacora' AND episodio_id IS NULL""",
        (paciente_id,),
    ).fetchall()
    if len(filas) > 1:
        raise ImportacionRechazada("Hay más de un tic de bitácora fuera de episodio.")
    if len(filas) == 1:
        return str(filas[0]["id"])
    return _insertar_tic(cx, paciente_id, None, ahora, actor)


def _aplicar(
    cx: sqlite3.Connection,
    plan: _Plan,
    *,
    ahora: str,
    actor: str | None,
    informe: Informe,
) -> None:
    tics_episodio: dict[str, str] = {}
    for paciente in plan.pacientes:
        _aplicar_paciente(cx, paciente, ahora, informe)
    for edad in plan.edades:
        _aplicar_edad(cx, edad, ahora, informe)
    for encuentro in plan.encuentros:
        _aplicar_encuentro(cx, encuentro, ahora, actor, informe, tics_episodio)
    for infon in plan.infones:
        _aplicar_infon(cx, infon, ahora, actor, informe, tics_episodio)
    for orden in plan.ordenes:
        _aplicar_orden(cx, orden, ahora, actor, informe, tics_episodio)
    for alerta in plan.alertas:
        _aplicar_alerta(cx, alerta, ahora, informe)
    for procedencia in plan.procedencias:
        _aplicar_procedencia(cx, procedencia, ahora, informe)


def _aplicar_paciente(
    cx: sqlite3.Connection, plan: _Paciente, ahora: str, informe: Informe
) -> None:
    accion, fila = _decidir(cx, plan.rec, "paciente")
    informe.sumar(accion)
    informe.pacientes += 1
    if accion == "sin_cambio":
        return
    if accion == "creado":
        ya = cx.execute(
            "SELECT 1 FROM paciente WHERE id = ?", (plan.pseudonimo,)
        ).fetchone()
        if ya is not None:
            raise ImportacionRechazada(
                "Ya existe un paciente con ese seudónimo que no proviene de esta importación."
            )
        cx.execute(
            """INSERT INTO paciente (id, nombre, pseudonimo, sexo, antecedentes, creado)
               VALUES (?, ?, ?, ?, '', ?)""",
            (plan.pseudonimo, plan.pseudonimo, plan.pseudonimo, plan.sexo, ahora),
        )
    else:
        if fila != plan.pseudonimo:
            raise ImportacionRechazada(
                "El seudónimo de un Patient ya importado cambió; no se reasigna."
            )
        cx.execute(
            "UPDATE paciente SET sexo = ? WHERE id = ?", (plan.sexo, plan.pseudonimo)
        )
    _guardar_mapeo(cx, plan.rec, "paciente", plan.pseudonimo, ahora)


def _aplicar_edad(
    cx: sqlite3.Connection, plan: _Edad, ahora: str, informe: Informe
) -> None:
    accion, _fila = _decidir(cx, plan.rec, "paciente_edad")
    informe.sumar(accion)
    informe.edades += 1
    if accion == "sin_cambio":
        return
    if plan.ruido or plan.edad is None:
        cursor = cx.execute(
            "UPDATE paciente SET edad = NULL WHERE id = ?", (plan.pseudonimo,)
        )
    else:
        cursor = cx.execute(
            "UPDATE paciente SET edad = ? WHERE id = ?", (plan.edad, plan.pseudonimo)
        )
    if cursor.rowcount != 1:
        raise ImportacionRechazada("La edad no encuentra al Patient en la base.")
    _guardar_mapeo(cx, plan.rec, "paciente_edad", plan.pseudonimo, ahora)


def _aplicar_encuentro(
    cx: sqlite3.Connection,
    plan: _Encuentro,
    ahora: str,
    actor: str | None,
    informe: Informe,
    tics: dict[str, str],
) -> None:
    accion, fila = _decidir(cx, plan.rec, "episodio")
    informe.sumar(accion)
    informe.episodios += 1
    if accion == "sin_cambio":
        if fila is None:
            raise ImportacionRechazada("El mapeo del Encounter no tiene fila.")
        _recordar_episodio(cx, plan.clave, fila, tics)
        return
    if accion == "creado":
        _exigir_paciente(cx, plan.pseudonimo)
        ocupada = cx.execute(
            "SELECT 1 FROM episodio WHERE clave = ?", (plan.clave,)
        ).fetchone()
        if ocupada is not None:
            raise ImportacionRechazada(
                "La clave de encuentro ya pertenece a otro episodio."
            )
        cursor = cx.execute(
            """INSERT INTO episodio
                   (paciente_id, abierto, cerrado, motivo, alcance_base, clave)
               VALUES (?, ?, ?, ?, 'episodica', ?)""",
            (plan.pseudonimo, plan.abierto, plan.cerrado, plan.motivo, plan.clave),
        )
        episodio = _id_nuevo(cursor)
        tic = _insertar_tic(cx, plan.pseudonimo, int(episodio), ahora, actor)
        cx.execute(
            """INSERT INTO censo_ubicacion (episodio_id, tic_id, clase, estado, cama, area)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (int(episodio), int(tic), plan.clase, plan.estado, plan.cama, plan.area),
        )
        _guardar_mapeo(cx, plan.rec, "episodio", episodio, ahora)
        tics[plan.clave] = tic
        return
    if fila is None:
        raise ImportacionRechazada("El mapeo del Encounter no tiene fila.")
    dueño = cx.execute(
        "SELECT paciente_id FROM episodio WHERE id = ?", (int(fila),)
    ).fetchone()
    if dueño is None or dueño["paciente_id"] != plan.pseudonimo:
        raise ImportacionRechazada(
            "Un Encounter ya importado cambió de paciente; no se reasigna."
        )
    otro = cx.execute(
        "SELECT 1 FROM episodio WHERE clave = ? AND id != ?", (plan.clave, int(fila))
    ).fetchone()
    if otro is not None:
        raise ImportacionRechazada("La clave de encuentro ya pertenece a otro episodio.")
    cx.execute(
        """UPDATE episodio
              SET abierto = ?, cerrado = ?, motivo = ?, clave = ?, alcance_base = 'episodica'
            WHERE id = ?""",
        (plan.abierto, plan.cerrado, plan.motivo, plan.clave, int(fila)),
    )
    cx.execute(
        """UPDATE censo_ubicacion
              SET clase = ?, estado = ?, cama = ?, area = ?
            WHERE episodio_id = ?""",
        (plan.clase, plan.estado, plan.cama, plan.area, int(fila)),
    )
    _guardar_mapeo(cx, plan.rec, "episodio", fila, ahora)
    _recordar_episodio(cx, plan.clave, fila, tics)


def _recordar_episodio(
    cx: sqlite3.Connection, clave: str, episodio: str, tics: dict[str, str]
) -> None:
    ubic = cx.execute(
        "SELECT tic_id FROM censo_ubicacion WHERE episodio_id = ?", (int(episodio),)
    ).fetchone()
    if ubic is None:
        raise ImportacionRechazada(
            "El episodio importado no tiene su ubicación de censo."
        )
    tics[clave] = str(ubic["tic_id"])


def _exigir_paciente(cx: sqlite3.Connection, pseudo: str) -> None:
    if cx.execute("SELECT 1 FROM paciente WHERE id = ?", (pseudo,)).fetchone() is None:
        raise ImportacionRechazada(
            "Un recurso apunta a un Patient que no está en el Bundle."
        )


def _tic_de(
    cx: sqlite3.Connection,
    pseudo: str,
    clave: str | None,
    ahora: str,
    actor: str | None,
    tics: dict[str, str],
) -> str:
    if clave is None:
        return _tic_paciente(cx, pseudo, ahora, actor)
    tic = tics.get(clave)
    if tic is None:
        raise ImportacionRechazada("Un dato de encuentro no encuentra su episodio.")
    return tic


def _momento_infon(fecha: str | None, ahora: str) -> tuple[str, str | None]:
    if fecha is None:
        return ahora, None
    return fecha, fecha


def _falta_verificacion(cx: sqlite3.Connection, plan: _Infon, fila: str | None) -> bool:
    """Una fila importada antes de que existiera `infon.verificacion`.

    El recurso no cambió, así que su huella coincide; sin esto, un `refuted`
    ya importado seguiría como presente para siempre.
    """
    if plan.verificacion is None or fila is None:
        return False
    guardada = cx.execute(
        "SELECT 1 FROM infon WHERE id = ? AND verificacion IS NULL", (int(fila),)
    ).fetchone()
    return guardada is not None


def _aplicar_infon(
    cx: sqlite3.Connection,
    plan: _Infon,
    ahora: str,
    actor: str | None,
    informe: Informe,
    tics: dict[str, str],
) -> None:
    accion, fila = _decidir(cx, plan.rec, "infon")
    if accion == "sin_cambio" and _falta_verificacion(cx, plan, fila):
        accion = "actualizado"
    informe.sumar(accion)
    informe.infones += 1
    if accion == "sin_cambio":
        return
    _exigir_paciente(cx, plan.pseudonimo)
    tic = _tic_de(cx, plan.pseudonimo, plan.clave, ahora, actor, tics)
    timestamp, fecha = _momento_infon(plan.fecha_clinica, ahora)
    valores = (
        int(tic),
        timestamp,
        plan.texto_origen,
        plan.termino,
        plan.termino,
        plan.polaridad,
        "sin_declarar",
        plan.criterio,
        plan.valor,
        plan.unidad,
        plan.valor_texto,
        fecha,
        plan.codigo,
        plan.sistema,
        plan.estado,
        0,
        0,
        0,
        plan.razon,
        "bitacora",
        plan.verificacion,
    )
    if fila is None and accion != "creado":
        raise ImportacionRechazada("El mapeo del infón no tiene fila.")
    if accion == "creado":
        cursor = cx.execute(
            """INSERT INTO infon (
                   tic_id, paciente_id, timestamp, texto_origen, termino_propuesto, termino,
                   polaridad, procedencia, criterio, valor, unidad, valor_texto, fecha_clinica,
                   codigo, sistema, estado, confianza, score_ontologico, score_logico,
                   razon_auditoria, origen_skill, verificacion
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (int(tic), plan.pseudonimo, *valores[1:]),
        )
        _guardar_mapeo(cx, plan.rec, "infon", _id_nuevo(cursor), ahora)
        return
    if fila is None:
        raise ImportacionRechazada("El mapeo del infón no tiene fila.")
    dueño = cx.execute(
        "SELECT paciente_id FROM infon WHERE id = ?", (int(fila),)
    ).fetchone()
    if dueño is None or dueño["paciente_id"] != plan.pseudonimo:
        raise ImportacionRechazada(
            "Un recurso ya importado cambió de paciente; no se reasigna."
        )
    cx.execute(
        """UPDATE infon SET
               tic_id = ?, timestamp = ?, texto_origen = ?, termino_propuesto = ?, termino = ?,
               polaridad = ?, procedencia = 'sin_declarar', criterio = ?, valor = ?, unidad = ?,
               valor_texto = ?, fecha_clinica = ?, codigo = ?, sistema = ?, estado = ?,
               confianza = 0, score_ontologico = 0, score_logico = 0,
               razon_auditoria = ?, origen_skill = 'bitacora', verificacion = ?
           WHERE id = ?""",
        (
            int(tic),
            timestamp,
            plan.texto_origen,
            plan.termino,
            plan.termino,
            plan.polaridad,
            plan.criterio,
            plan.valor,
            plan.unidad,
            plan.valor_texto,
            fecha,
            plan.codigo,
            plan.sistema,
            plan.estado,
            plan.razon,
            plan.verificacion,
            int(fila),
        ),
    )
    _guardar_mapeo(cx, plan.rec, "infon", fila, ahora)


def _aplicar_orden(
    cx: sqlite3.Connection,
    plan: _Orden,
    ahora: str,
    actor: str | None,
    informe: Informe,
    tics: dict[str, str],
) -> None:
    accion, fila = _decidir(cx, plan.rec, "orden")
    informe.sumar(accion)
    informe.ordenes += 1
    if accion == "sin_cambio":
        return
    _exigir_paciente(cx, plan.pseudonimo)
    tic = _tic_de(cx, plan.pseudonimo, plan.clave, ahora, actor, tics)
    if accion == "creado":
        cursor = cx.execute(
            """INSERT INTO orden (
                   paciente_id, tic_id, timestamp, termino, codigo, sistema, texto_origen,
                   prescriptor, solicitante, motivo, detalle, estado, origen
               ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'bitacora', ?, ?, ?, 'bitacora')""",
            (
                plan.pseudonimo,
                int(tic),
                plan.timestamp,
                plan.termino,
                plan.codigo,
                plan.sistema,
                plan.texto_origen,
                MOTIVO_ORDEN,
                plan.detalle,
                plan.estado,
            ),
        )
        _guardar_mapeo(cx, plan.rec, "orden", _id_nuevo(cursor), ahora)
        return
    if fila is None:
        raise ImportacionRechazada("El mapeo de la orden no tiene fila.")
    dueño = cx.execute(
        "SELECT paciente_id FROM orden WHERE id = ?", (int(fila),)
    ).fetchone()
    if dueño is None or dueño["paciente_id"] != plan.pseudonimo:
        raise ImportacionRechazada(
            "Un recurso ya importado cambió de paciente; no se reasigna."
        )
    cx.execute(
        """UPDATE orden SET
               tic_id = ?, timestamp = ?, termino = ?, codigo = ?, sistema = ?,
               texto_origen = ?, prescriptor = NULL, solicitante = 'bitacora',
               motivo = ?, detalle = ?, estado = ?, origen = 'bitacora'
           WHERE id = ?""",
        (
            int(tic),
            plan.timestamp,
            plan.termino,
            plan.codigo,
            plan.sistema,
            plan.texto_origen,
            MOTIVO_ORDEN,
            plan.detalle,
            plan.estado,
            int(fila),
        ),
    )
    _guardar_mapeo(cx, plan.rec, "orden", fila, ahora)


def _aplicar_alerta(
    cx: sqlite3.Connection, plan: _Alerta, ahora: str, informe: Informe
) -> None:
    accion, fila = _decidir(cx, plan.rec, "alerta_paciente")
    informe.sumar(accion)
    informe.alertas += 1
    if accion == "sin_cambio":
        return
    _exigir_paciente(cx, plan.pseudonimo)
    if accion == "creado":
        cursor = cx.execute(
            """INSERT INTO alerta_paciente (paciente_id, codigo, sistema, texto, estado)
               VALUES (?, ?, ?, ?, ?)""",
            (plan.pseudonimo, plan.codigo, plan.sistema, plan.texto, plan.estado),
        )
        _guardar_mapeo(cx, plan.rec, "alerta_paciente", _id_nuevo(cursor), ahora)
        return
    if fila is None:
        raise ImportacionRechazada("El mapeo de la alerta no tiene fila.")
    dueño = cx.execute(
        "SELECT paciente_id FROM alerta_paciente WHERE id = ?", (int(fila),)
    ).fetchone()
    if dueño is None or dueño["paciente_id"] != plan.pseudonimo:
        raise ImportacionRechazada(
            "Un recurso ya importado cambió de paciente; no se reasigna."
        )
    cx.execute(
        """UPDATE alerta_paciente
              SET codigo = ?, sistema = ?, texto = ?, estado = ?
            WHERE id = ?""",
        (plan.codigo, plan.sistema, plan.texto, plan.estado, int(fila)),
    )
    _guardar_mapeo(cx, plan.rec, "alerta_paciente", fila, ahora)


def _aplicar_procedencia(
    cx: sqlite3.Connection, plan: _Procedencia, ahora: str, informe: Informe
) -> None:
    accion, fila = _decidir(cx, plan.rec, "procedencia_fhir")
    informe.sumar(accion)
    informe.procedencias += 1
    if accion == "sin_cambio":
        return
    if plan.pseudonimo is not None:
        _exigir_paciente(cx, plan.pseudonimo)
    if accion == "creado":
        cursor = cx.execute(
            """INSERT INTO procedencia_fhir
                   (paciente_id, registrado, actividad, agente, objetivos)
               VALUES (?, ?, ?, ?, ?)""",
            (
                plan.pseudonimo,
                plan.registrado,
                plan.actividad,
                plan.agente,
                plan.objetivos,
            ),
        )
        _guardar_mapeo(cx, plan.rec, "procedencia_fhir", _id_nuevo(cursor), ahora)
        return
    if fila is None:
        raise ImportacionRechazada("El mapeo de la procedencia no tiene fila.")
    cx.execute(
        """UPDATE procedencia_fhir
              SET paciente_id = ?, registrado = ?, actividad = ?, agente = ?, objetivos = ?
            WHERE id = ?""",
        (
            plan.pseudonimo,
            plan.registrado,
            plan.actividad,
            plan.agente,
            plan.objetivos,
            int(fila),
        ),
    )
    _guardar_mapeo(cx, plan.rec, "procedencia_fhir", fila, ahora)


def _encolar_en(
    cx: sqlite3.Connection,
    *,
    exito: bool,
    conteos: dict[str, int],
    motivo: str | None,
    aprobado_por: str | None,
    ahora: str,
    operacion: str = "importar-fhir",
) -> None:
    cx.execute(
        """INSERT INTO auditoria_importacion
               (exito, conteos, motivo, aprobado_por, creada, operacion)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            int(exito),
            json.dumps(conteos, sort_keys=True),
            motivo,
            aprobado_por,
            ahora,
            operacion,
        ),
    )


def _entregar(cx: sqlite3.Connection, almacen: AlmacenFHIR | None) -> int:
    """Copia al almacén FHIR lo que sigue pendiente. No deshace lo clínico.

    Si el almacén no acepta una fila, se queda con `entregada` NULL y la
    siguiente importación vuelve a intentar. Un AuditEvent repetido, si el
    proceso muere entre la entrega y la marca, es preferible a uno perdido.
    """
    filas = cx.execute(
        "SELECT * FROM auditoria_importacion WHERE entregada IS NULL ORDER BY id"
    ).fetchall()
    if almacen is None:
        return len(filas)
    pendientes = 0
    for fila in filas:
        try:
            conteos = json.loads(fila["conteos"])
            if not isinstance(conteos, dict):
                raise TypeError
            almacen.registrar_importacion(
                exito=bool(fila["exito"]),
                conteos={str(clave): int(valor) for clave, valor in conteos.items()},
                motivo=fila["motivo"],
                aprobado_por=fila["aprobado_por"],
                operacion=fila["operacion"],
            )
        except (OSError, sqlite3.Error, FalloCerrado, TypeError, ValueError):
            pendientes += 1
            continue
        cx.execute(
            "UPDATE auditoria_importacion SET entregada = ? WHERE id = ?",
            (_ahora(), fila["id"]),
        )
        cx.commit()
    return pendientes


def _auditar_fallo(
    db: Database,
    almacen: AlmacenFHIR | None,
    exc: ImportacionRechazada,
    aprobado_por: str | None,
    dry_run: bool,
) -> None:
    """Deja el rechazo en la cola local y, si puede, en el almacén FHIR.

    No hay datos clínicos que deshacer: esto corre cuando la importación no
    se escribió, o después de revertirla.
    """
    if dry_run or almacen is None or not db.disponible:
        return
    try:
        with db._escritura:
            cx = db.conexion()
            if cx.in_transaction:
                return
            cx.execute("BEGIN IMMEDIATE")
            try:
                _encolar_en(
                    cx,
                    exito=False,
                    conteos={},
                    motivo=str(exc),
                    aprobado_por=aprobado_por,
                    ahora=_ahora(),
                )
                cx.commit()
            except sqlite3.Error:
                cx.rollback()
                return
            _entregar(cx, almacen)
    except sqlite3.Error:
        return


def importar(
    datos: dict[str, Any],
    *,
    db: Database,
    almacen: AlmacenFHIR | None,
    dry_run: bool = False,
    aprobado_por: str | None = None,
    reloj: Callable[[], str] | None = None,
) -> Informe:
    """Valida el bundle y lo escribe, o no escribe nada.

    ``dry_run`` recorre la misma validación y deshace la transacción. Una
    escritura exige el nombre de quien aprueba y un almacén FHIR. El
    AuditEvent se encola en la misma transacción que los datos; si el
    almacén no lo acepta, la fila queda pendiente y la importación no se
    anuncia como fallida.
    """
    if not dry_run and aprobado_por is None:
        fallo = ImportacionRechazada("La importación exige el nombre de quien aprueba.")
        if db.disponible and almacen is not None:
            _auditar_fallo(db, almacen, fallo, None, dry_run=False)
        raise fallo
    if aprobado_por is not None:
        aprobado_por = validar_nombre(aprobado_por)
    if not dry_run and almacen is None:
        raise ImportacionRechazada(
            "No hay almacén FHIR para auditar la importación; no se escribe."
        )
    if not dry_run and db.disponible and almacen is not None:
        with db._escritura:
            _entregar(db.conexion(), almacen)
    ahora = (reloj or _ahora)()
    try:
        plan = _preparar(datos, ahora)
    except ImportacionRechazada as exc:
        _auditar_fallo(db, almacen, exc, aprobado_por, dry_run)
        raise
    if not db.disponible:
        fallo = ImportacionRechazada("La base local no está disponible.")
        _auditar_fallo(db, almacen, fallo, aprobado_por, dry_run)
        raise fallo

    informe = Informe(dry_run=int(dry_run))
    try:
        with db._escritura:
            cx = db.conexion()
            iniciada = False
            try:
                if cx.in_transaction:
                    raise ImportacionRechazada(
                        "La base tiene una transacción abierta; no se importa."
                    )
                cx.execute("BEGIN IMMEDIATE")
                iniciada = True
                _aplicar(cx, plan, ahora=ahora, actor=aprobado_por, informe=informe)
                if dry_run:
                    cx.rollback()
                else:
                    _encolar_en(
                        cx,
                        exito=True,
                        conteos=informe.como_dict(),
                        motivo=None,
                        aprobado_por=aprobado_por,
                        ahora=ahora,
                    )
                    cx.commit()
                    informe.auditoria_pendiente = _entregar(cx, almacen)
            except Exception:
                if iniciada:
                    cx.rollback()
                raise
    except ImportacionRechazada as exc:
        _auditar_fallo(db, almacen, exc, aprobado_por, dry_run)
        raise
    except sqlite3.Error as exc:
        fallo = ImportacionRechazada("No se pudo escribir la base local.")
        _auditar_fallo(db, almacen, fallo, aprobado_por, dry_run)
        raise fallo from exc
    return informe


def importar_archivo(
    ruta: str | Path,
    *,
    db: str | Path | None = None,
    almacen: str | Path | None = None,
    dry_run: bool = False,
    aprobado_por: str | None = None,
) -> dict[str, int]:
    """Lee un archivo JSON y lo importa. La salida son sólo conteos."""
    from ..config import get_settings

    ajustes = get_settings()
    ruta_db = Path(db) if db is not None else ajustes.db_path
    ruta_almacen = Path(almacen) if almacen is not None else ajustes.fhir_almacen_path
    try:
        texto = Path(ruta).read_text(encoding="utf-8")
    except OSError as exc:
        raise ImportacionRechazada("No se pudo leer el archivo del Bundle.") from exc
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise ImportacionRechazada("El archivo no es JSON válido.") from exc
    if not isinstance(datos, dict):
        raise ImportacionRechazada("El archivo no es un Bundle FHIR.")
    base = Database(ruta_db)
    if not base.disponible:
        raise ImportacionRechazada("No se pudo abrir la base local.")
    try:
        fhir: AlmacenFHIR | None = None
        if not dry_run:
            try:
                fhir = AlmacenFHIR(ruta_almacen)
            except OSError as exc:
                raise ImportacionRechazada("No se pudo abrir el almacén FHIR.") from exc
        return importar(
            datos,
            db=base,
            almacen=fhir,
            dry_run=dry_run,
            aprobado_por=aprobado_por,
        ).como_dict()
    finally:
        base.cerrar()
