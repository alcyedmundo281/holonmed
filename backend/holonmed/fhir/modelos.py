"""Lo que el adaptador acepta: una propuesta de HolonMed, entera y explícita.

Cada campo que un recurso FHIR necesita llega declarado. Nada se completa por
defecto: un modelo que no valida es una propuesta que no se escribe.
"""

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .. import __version__


class FalloCerrado(Exception):
    """El adaptador se detiene y dice por qué (regla 3 de AGENTS.md)."""


class AccesoDenegado(FalloCerrado):
    """Alguien que no es HolonMed ni quien revisa quiso leer el almacén."""


class SinSesion(FalloCerrado):
    """No hay una persona autenticada por el expediente (D4d-10)."""


TipoPropuesta = Literal["hallazgo", "hipotesis"]
EstadoPropuesto = Literal["differential", "provisional", "confirmed", "refuted"]
# Las reglas de la sección 3 de la propuesta, con nombre estable.
Regla = Literal[
    "hallazgo-bajo-umbral",  # 1: el hallazgo se queda como problema
    "abduccion",  # 2: nace una hipótesis
    "cruce-umbral",  # 3: propuesta de pasar a confirmed
    "exclusion-absoluta",  # 4: propuesta de pasar a refuted
    "bajo-umbral-inferior",  # 4: propuesta de pasar a refuted
]

# Qué estado puede proponer cada regla. Es la tabla de la sección 3.
ESTADOS_POR_REGLA: dict[str, frozenset[str]] = {
    "hallazgo-bajo-umbral": frozenset({"provisional"}),
    "abduccion": frozenset({"differential", "provisional"}),
    "cruce-umbral": frozenset({"confirmed"}),
    "exclusion-absoluta": frozenset({"refuted"}),
    "bajo-umbral-inferior": frozenset({"refuted"}),
}
# Las reglas que cambian una Condition que ya está en el expediente.
REGLAS_DE_TRANSICION = frozenset(
    {"cruce-umbral", "exclusion-absoluta", "bajo-umbral-inferior"}
)

_REFERENCIA = re.compile(r"^[A-Z][A-Za-z]+/[A-Za-z0-9\-.]{1,64}$")


def _instante(valor: str) -> str:
    try:
        momento = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"'{valor}' no es un instante ISO 8601") from exc
    if momento.tzinfo is None:
        # FHIR exige zona en `instant`, y suponer la local sería inventarla.
        raise ValueError(f"'{valor}' no declara zona horaria")
    return valor


def _referencia(valor: str, tipo: str | None = None) -> str:
    if not _REFERENCIA.match(valor):
        raise ValueError(f"'{valor}' no es una referencia FHIR relativa (Tipo/id)")
    if tipo is not None and not valor.startswith(f"{tipo}/"):
        raise ValueError(f"'{valor}' no es una referencia a {tipo}")
    return valor


def _nombre(valor: str) -> str:
    nombre = valor.strip()
    if not any(c.isalpha() for c in nombre):
        raise ValueError("Hace falta el nombre de una persona")
    if nombre.casefold() == "holonmed":
        # Es el nombre del agente del sistema: una persona no puede usarlo.
        raise ValueError("'HolonMed' no es el nombre de una persona")
    return nombre


class _Estricto(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_PRACTITIONER_ABSOLUTO = re.compile(
    r"^https?://[^\s?#]+/Practitioner/[A-Za-z0-9\-.]{1,64}$"
)


def _fhir_user(valor: str) -> str:
    """El `fhirUser` de quien revisa: absoluto, para no confundir servidores.

    Un `Practitioner/<id>` relativo dentro del almacén no dice de qué
    expediente es; si cambiara `HOLONMED_FHIR_EXPEDIENTE_URL`, el mismo id
    podría ser otra persona.
    """
    if not _PRACTITIONER_ABSOLUTO.match(valor):
        raise ValueError(
            "El revisor es el fhirUser absoluto de un Practitioner del expediente"
        )
    return valor


class Revisor(_Estricto):
    """Quien revisa, autenticado por el expediente (D4d-7). Sin token.

    Lo construye la sesión de revisión a partir de una autenticación SMART
    comprobada; ninguna petición del navegador lo fija. El token no viaja aquí:
    el almacén nunca lo ve.
    """

    fhir_user: str
    practitioner: str
    nombre: str = Field(min_length=1)
    paciente: str

    _fhir_user = field_validator("fhir_user")(_fhir_user)
    _practitioner = field_validator("practitioner")(
        lambda v: _referencia(v, "Practitioner")
    )
    _paciente = field_validator("paciente")(lambda v: _referencia(v, "Patient"))

    @model_validator(mode="after")
    def _coherente(self) -> "Revisor":
        if not self.fhir_user.endswith("/" + self.practitioner):
            raise ValueError("fhir_user y practitioner no son la misma persona")
        return self


class Codigo(_Estricto):
    sistema: str = Field(min_length=1, description="'holonmed', 'snomed', … o su URI")
    codigo: str = Field(min_length=1)
    texto: str | None = None


class Evidencia(_Estricto):
    """Un elemento de `RiskAssessment.basis`."""

    concepto: Codigo
    polaridad: Literal["presente", "ausente"]
    lr: float | None = Field(
        default=None,
        gt=0,
        description="LR aplicado. None si el protocolo declara categorías, no cocientes",
    )
    efectivo: str = Field(description="Cuándo se observó")
    valor: float | None = None
    unidad: str | None = None
    # 'expediente': ya es una Observation de otro sistema, y se cita.
    # 'texto_libre': sale de una narrativa; el almacén crea la Observation y la
    # marca como dato no confiable.
    origen: Literal["expediente", "texto_libre"]
    referencia: str | None = None

    _efectivo = field_validator("efectivo")(_instante)

    @model_validator(mode="after")
    def _coherente(self) -> "Evidencia":
        if self.origen == "expediente":
            if self.referencia is None:
                raise ValueError("La evidencia del expediente necesita su referencia")
            _referencia(self.referencia, "Observation")
        elif self.referencia is not None:
            raise ValueError(
                "La evidencia de texto libre no trae referencia: la crea el almacén"
            )
        if self.unidad is not None and self.valor is None:
            raise ValueError("Una unidad sin valor no es una medición")
        return self


class Phi(_Estricto):
    valor: float = Field(ge=-1.0, le=1.0)
    # Vacío: el contexto usado es la propia evidencia de la propuesta.
    derivado_de: list[str] = Field(default_factory=list)

    @field_validator("derivado_de")
    @classmethod
    def _refs(cls, valores: list[str]) -> list[str]:
        return [_referencia(v) for v in valores]


class AccionPropuesta(_Estricto):
    """Una acción que el protocolo declara. Nunca sale del texto libre.

    Por eso exige el protocolo de origen y no admite ningún texto que no sea
    del protocolo: el canal de acción no recibe narrativa.
    """

    tipo: Literal["ServiceRequest", "Communication"]
    concepto: Codigo
    protocolo: str = Field(min_length=1)
    protocolo_version: str = Field(min_length=1)
    nota: str | None = Field(
        default=None, description="Texto del protocolo, no del paciente"
    )


class Propuesta(_Estricto):
    """Una salida de HolonMed lista para traducirse a FHIR."""

    paciente: str
    tipo: TipoPropuesta
    concepto: Codigo = Field(description="La hipótesis o el hallazgo propuesto")
    estado_propuesto: EstadoPropuesto
    regla: Regla
    probabilidad_posterior: float = Field(ge=0.0, le=1.0)
    probabilidad_previa: float | None = Field(default=None, ge=0.0, le=1.0)
    protocolo: str = Field(min_length=1)
    protocolo_version: str = Field(min_length=1)
    evidencia: list[Evidencia] = Field(min_length=1)
    phi: Phi | None = None
    acciones: list[AccionPropuesta] = Field(default_factory=list)
    revisor: str = Field(
        description="fhirUser absoluto de quien revisa: el único lector humano del almacén"
    )
    instante: str
    version_holonmed: str = __version__
    version_vocabulario: str = Field(min_length=1)

    _paciente = field_validator("paciente")(lambda v: _referencia(v, "Patient"))
    _revisor = field_validator("revisor")(_fhir_user)
    _instante = field_validator("instante")(_instante)

    @model_validator(mode="after")
    def _coherente(self) -> "Propuesta":
        if self.estado_propuesto not in ESTADOS_POR_REGLA[self.regla]:
            raise ValueError(
                f"La regla '{self.regla}' no propone '{self.estado_propuesto}'"
            )
        if (self.tipo == "hallazgo") != (self.regla == "hallazgo-bajo-umbral"):
            raise ValueError(
                "Un hallazgo se propone sólo con la regla 'hallazgo-bajo-umbral'"
            )
        return self


class Aprobacion(_Estricto):
    """La aprobación humana nombrada. Señala qué propuesta y quién; nada más.

    Las acciones no viajan solas con la `Condition`: cada una que deba pasar al
    expediente se nombra aquí por su id.
    """

    propuesta_id: str = Field(min_length=1)
    aprobado_por: str
    instante: str
    acciones: list[str] = Field(default_factory=list)
    # Sólo para las reglas de transición: la Condition que ya está en el
    # expediente y cuyo estado se cambia.
    condicion: str | None = None

    _aprobado_por = field_validator("aprobado_por")(_nombre)
    _instante = field_validator("instante")(_instante)

    @field_validator("condicion")
    @classmethod
    def _cond(cls, valor: str | None) -> str | None:
        return None if valor is None else _referencia(valor, "Condition")
