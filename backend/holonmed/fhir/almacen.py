"""El almacén FHIR propio de HolonMed: separado del expediente, append-only.

Aquí viven las propuestas (RiskAssessment, Observation de Φ, Provenance,
acciones en borrador) y la auditoría. Lo leen sólo HolonMed y quien revisa la
propuesta, autenticado por el expediente (D4d-7) y para el paciente de su
sesión (D4d-11); cualquier otra lectura se deniega y queda registrada. Cada
escritura y cada lectura deja un `AuditEvent`, que también es append-only:
la base rechaza UPDATE y DELETE con disparadores, no por convención.

Ningún token pasa por aquí: el almacén recibe un `Revisor`, que no lo lleva.
"""

import json
import sqlite3
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, NoReturn

from . import sistemas as S
from .modelos import AccesoDenegado, FalloCerrado, Revisor, SinSesion
from .recursos import Paquete, Recurso, ref, validar


class _Sistema:
    """HolonMed como lector: un objeto, no un nombre.

    Antes era la cadena 'HolonMed', y cualquiera que se presentara con ese
    nombre pasaba sin control. Ahora es este único objeto, que ninguna ruta de
    la API importa ni puede construir desde una petición.
    """

    __slots__ = ()
    nombre = "HolonMed"

    def __repr__(self) -> str:
        return self.nombre


HOLONMED = _Sistema()
Lector = _Sistema | Revisor
SIN_IDENTIDAD = "(sin identidad autenticada)"

Accion = Literal["C", "R", "U", "D", "E"]

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS recurso (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo         TEXT NOT NULL,
    id           TEXT NOT NULL,
    propuesta_id TEXT,
    json         TEXT NOT NULL,
    registrado   TEXT NOT NULL,
    UNIQUE (tipo, id)
);
CREATE TABLE IF NOT EXISTS propuesta (
    propuesta_id TEXT PRIMARY KEY,
    paciente     TEXT NOT NULL,
    revisor      TEXT NOT NULL,
    riesgo       TEXT NOT NULL,
    regla        TEXT NOT NULL,
    creada       TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS recurso_sin_update BEFORE UPDATE ON recurso
BEGIN SELECT RAISE(ABORT, 'almacen FHIR append-only'); END;
CREATE TRIGGER IF NOT EXISTS recurso_sin_delete BEFORE DELETE ON recurso
BEGIN SELECT RAISE(ABORT, 'almacen FHIR append-only'); END;
CREATE TRIGGER IF NOT EXISTS propuesta_sin_update BEFORE UPDATE ON propuesta
BEGIN SELECT RAISE(ABORT, 'almacen FHIR append-only'); END;
CREATE TRIGGER IF NOT EXISTS propuesta_sin_delete BEFORE DELETE ON propuesta
BEGIN SELECT RAISE(ABORT, 'almacen FHIR append-only'); END;
"""


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _agente(quien: Lector | None) -> Recurso:
    if quien is None:
        return {"who": {"display": SIN_IDENTIDAD}, "name": SIN_IDENTIDAD}
    if isinstance(quien, _Sistema):
        return {"who": {"display": quien.nombre}, "name": quien.nombre}
    return {
        "who": {"reference": quien.fhir_user, "display": quien.nombre},
        "name": quien.nombre,
    }


class AlmacenFHIR:
    def __init__(self, ruta: Path | str, reloj: Callable[[], str] = _ahora):
        self.ruta = Path(ruta)
        self._reloj = reloj
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        with self._cx() as cx:
            cx.executescript(_ESQUEMA)

    @contextmanager
    def _cx(self) -> Iterator[sqlite3.Connection]:
        cx = sqlite3.connect(self.ruta, timeout=15.0)
        cx.row_factory = sqlite3.Row
        try:
            with cx:
                yield cx
        finally:
            cx.close()

    # --- Auditoría --------------------------------------------------------

    def _auditar(
        self,
        cx: sqlite3.Connection,
        accion: Accion,
        agente: Lector | None,
        entidades: list[str],
        *,
        exito: bool = True,
        motivo: str | None = None,
        propuesta_id: str | None = None,
        identificadores: list[str] | None = None,
        tipo: tuple[str, str] = (S.TIPO_AUDITORIA, "rest"),
        subtipo: str | None = None,
        detalle: dict[str, str] | None = None,
    ) -> Recurso:
        evento: Recurso = {
            "resourceType": "AuditEvent",
            "id": str(uuid.uuid4()),
            "meta": {"tag": [{"system": S.CS_ETIQUETA, "code": S.ETIQUETA_AUDITORIA}]},
            "type": {"system": tipo[0], "code": tipo[1]},
            "subtype": [
                {
                    "system": S.INTERACCION,
                    "code": subtipo
                    or {"C": "create", "R": "read", "U": "update"}.get(
                        accion, "operation"
                    ),
                }
            ],
            "action": accion,
            "recorded": self._reloj(),
            # 0 = éxito, 4 = fallo menor (p. ej. acceso denegado).
            "outcome": "0" if exito else "4",
            "agent": [{**_agente(agente), "requestor": True}],
            "source": {"observer": {"display": HOLONMED.nombre}},
        }
        if motivo:
            evento["outcomeDesc"] = motivo
        ents: list[Recurso] = [{"what": {"reference": r}} for r in entidades]
        ents += [
            {"what": {"identifier": {"system": S.ID_ALMACEN, "value": i}}}
            for i in identificadores or []
        ]
        if detalle:
            # Datos de la autenticación, nunca un valor de token (sección 7).
            ents.append(
                {
                    "what": {"display": "Autenticación SMART"},
                    "detail": [{"type": k, "valueString": v} for k, v in detalle.items()],
                }
            )
        if ents:
            evento["entity"] = ents
        validar(evento)
        self._insertar(cx, evento, propuesta_id)
        if not exito:
            # Un fallo se registra aunque quien llama vaya a lanzar después: la
            # excepción revierte la transacción, y sin este commit la lectura
            # denegada desaparecería de la auditoría.
            cx.commit()
        return evento

    def _insertar(
        self, cx: sqlite3.Connection, recurso: Recurso, propuesta_id: str | None
    ) -> None:
        cx.execute(
            "INSERT INTO recurso (tipo, id, propuesta_id, json, registrado) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                recurso["resourceType"],
                recurso["id"],
                propuesta_id,
                json.dumps(recurso, ensure_ascii=False, sort_keys=True),
                self._reloj(),
            ),
        )

    # --- Escritura ---------------------------------------------------------

    def guardar(
        self,
        paquete: Paquete,
        *,
        paciente: str,
        regla: str,
        revisor: Revisor | None,
    ) -> str:
        """Guarda una propuesta entera, o nada. Devuelve su id.

        D4d-10: sin una persona autenticada no hay revisor, y sin revisor la
        propuesta no se crea. El paciente de la propuesta debe ser, letra por
        letra, el que el expediente puso en contexto en esa sesión: sin un
        enlace declarado entre el id local y el del expediente, no se supone.
        """
        with self._cx() as cx:
            if not isinstance(revisor, Revisor):
                motivo = (
                    "Sin sesión SMART autenticada no hay revisor, y la propuesta "
                    "no se crea (D4d-10)"
                )
                self._auditar(
                    cx,
                    "C",
                    None,
                    [],
                    exito=False,
                    motivo=motivo,
                    identificadores=[paquete.propuesta_id],
                )
                raise SinSesion(motivo)
            if paciente != revisor.paciente:
                motivo = (
                    "El paciente de la propuesta no es el que el expediente puso en "
                    "contexto en esta sesión"
                )
                self._auditar(
                    cx,
                    "C",
                    revisor,
                    [],
                    exito=False,
                    motivo=motivo,
                    identificadores=[paquete.propuesta_id],
                )
                raise FalloCerrado(motivo)
            if cx.execute(
                "SELECT 1 FROM propuesta WHERE propuesta_id = ?", (paquete.propuesta_id,)
            ).fetchone():
                raise FalloCerrado(
                    f"La propuesta {paquete.propuesta_id} ya está en el almacén"
                )
            for recurso in paquete.recursos():
                if (
                    recurso["resourceType"] == "Device"
                    and cx.execute(
                        "SELECT 1 FROM recurso WHERE tipo = 'Device' AND id = ?",
                        (recurso["id"],),
                    ).fetchone()
                ):
                    continue  # el mismo HolonMed, la misma versión
                self._insertar(cx, recurso, paquete.propuesta_id)
            cx.execute(
                "INSERT INTO propuesta VALUES (?, ?, ?, ?, ?, ?)",
                (
                    paquete.propuesta_id,
                    paciente,
                    revisor.fhir_user,
                    ref(paquete.riesgo),
                    regla,
                    self._reloj(),
                ),
            )
            self._auditar(
                cx,
                "C",
                HOLONMED,
                [ref(r) for r in paquete.recursos()],
                propuesta_id=paquete.propuesta_id,
            )
        return paquete.propuesta_id

    def registrar_en_expediente(
        self,
        propuesta_id: str,
        revisor: Revisor | None,
        entidades: list[str],
        *,
        exito: bool,
        motivo: str | None = None,
    ) -> None:
        """Deja constancia de lo que se escribió (o se intentó) en el expediente."""
        with self._cx() as cx:
            self._auditar(
                cx,
                "C",
                revisor,
                entidades,
                exito=exito,
                motivo=motivo,
                propuesta_id=propuesta_id,
                identificadores=[propuesta_id],
            )

    def registrar_lectura_expediente(
        self,
        revisor: Revisor | None,
        referencia: str,
        *,
        exito: bool,
        motivo: str | None = None,
        propuesta_id: str | None = None,
    ) -> None:
        """Una lectura hecha en el expediente con el token de quien revisa.

        La auditoría incluye lecturas (AGENTS.md), también las que no son del
        almacén: la ficha del Practitioner y la Condition que se va a cambiar.
        """
        with self._cx() as cx:
            self._auditar(
                cx,
                "R",
                revisor,
                [referencia],
                exito=exito,
                motivo=motivo,
                propuesta_id=propuesta_id,
            )

    def registrar_autenticacion(
        self,
        *,
        exito: bool,
        revisor: Revisor | None = None,
        motivo: str | None = None,
        detalle: dict[str, str] | None = None,
    ) -> None:
        """Una autenticación SMART, lograda o denegada (sección 7).

        `detalle` lleva fhirUser, emisor, client_id, scopes, paciente,
        instantes: lo que describe la autenticación. Nunca un token.
        """
        with self._cx() as cx:
            self._auditar(
                cx,
                "E",
                revisor,
                [],
                exito=exito,
                motivo=motivo,
                tipo=(S.TIPO_DICOM, S.AUTENTICACION_USUARIO),
                subtipo=None,
                detalle=detalle,
            )

    def registrar_fallo(
        self, motivo: str, *, revisor: Revisor | None = None, accion: Accion = "E"
    ) -> None:
        """Un alto de la sección 9 que no es ni lectura ni escritura concreta."""
        with self._cx() as cx:
            self._auditar(cx, accion, revisor, [], exito=False, motivo=motivo)

    def registrar_importacion(
        self,
        *,
        exito: bool,
        conteos: dict[str, int],
        motivo: str | None = None,
        aprobado_por: str | None = None,
        operacion: str = "importar-fhir",
    ) -> None:
        """Audita una importación de censo. Sólo conteos: ningún dato clínico.

        El agente es HolonMed. Quien aprueba, si vino declarado, queda en el
        detalle y no como `Practitioner`: el nombre no está autenticado.
        """
        detalle = {clave: str(valor) for clave, valor in sorted(conteos.items())}
        detalle["operacion"] = operacion
        if aprobado_por:
            detalle["aprobado_por"] = aprobado_por
        with self._cx() as cx:
            self._auditar(
                cx,
                "E",
                HOLONMED,
                [],
                exito=exito,
                motivo=motivo or "Importación de un Bundle de censo",
                subtipo="operation",
                detalle=detalle,
            )

    # --- Lectura -----------------------------------------------------------

    def _denegar(
        self,
        cx: sqlite3.Connection,
        lector: object,
        motivo: str,
        que: Sequence[str],
        propuesta_id: str | None,
    ) -> NoReturn:
        quien = lector if isinstance(lector, (_Sistema, Revisor)) else None
        self._auditar(
            cx,
            "R",
            quien,
            list(que),
            exito=False,
            motivo=motivo,
            propuesta_id=propuesta_id,
        )
        raise AccesoDenegado(motivo)

    def _autorizar(
        self,
        cx: sqlite3.Connection,
        propuesta_id: str | None,
        lector: object,
        que: list[str],
    ) -> None:
        if lector is HOLONMED:
            return
        if not isinstance(lector, Revisor):
            self._denegar(
                cx,
                lector,
                "Sólo HolonMed y quien revisa la propuesta, autenticado por el "
                "expediente, leen el almacén",
                que,
                propuesta_id,
            )
        fila = None
        if propuesta_id is not None:
            fila = cx.execute(
                "SELECT revisor, paciente FROM propuesta WHERE propuesta_id = ?",
                (propuesta_id,),
            ).fetchone()
        if fila is None or fila["revisor"] != lector.fhir_user:
            self._denegar(
                cx,
                lector,
                "Sólo quien revisa la propuesta la lee; mostrarla a otra persona es "
                "publicar y exige aprobación nombrada",
                que,
                propuesta_id,
            )
        elif fila["paciente"] != lector.paciente:
            self._denegar(
                cx,
                lector,
                "La propuesta es de otro paciente que el de la sesión (D4d-11)",
                que,
                propuesta_id,
            )

    def leer(self, referencia: str, lector: Lector) -> Recurso:
        """Un recurso por su referencia. Toda lectura queda auditada."""
        tipo, _, id_ = referencia.partition("/")
        with self._cx() as cx:
            fila = cx.execute(
                "SELECT json, propuesta_id FROM recurso WHERE tipo = ? AND id = ?",
                (tipo, id_),
            ).fetchone()
            if fila is None:
                self._auditar(
                    cx,
                    "R",
                    lector if isinstance(lector, (_Sistema, Revisor)) else None,
                    [referencia],
                    exito=False,
                    motivo="No existe en el almacén",
                )
                raise FalloCerrado(f"{referencia} no está en el almacén")
            if tipo == "AuditEvent":
                self._autorizar(cx, None, lector, [referencia])
            self._autorizar(cx, fila["propuesta_id"], lector, [referencia])
            self._auditar(
                cx, "R", lector, [referencia], propuesta_id=fila["propuesta_id"]
            )
            recurso: Recurso = json.loads(fila["json"])
            return recurso

    def propuesta(self, propuesta_id: str, lector: Lector) -> dict[str, object]:
        """La propuesta entera, con sus recursos, para quien la revisa."""
        with self._cx() as cx:
            meta = cx.execute(
                "SELECT * FROM propuesta WHERE propuesta_id = ?", (propuesta_id,)
            ).fetchone()
            if meta is None:
                self._auditar(
                    cx,
                    "R",
                    lector if isinstance(lector, (_Sistema, Revisor)) else None,
                    [],
                    exito=False,
                    motivo="Propuesta inexistente",
                    identificadores=[propuesta_id],
                )
                raise FalloCerrado(f"La propuesta {propuesta_id} no existe")
            filas = cx.execute(
                "SELECT json FROM recurso WHERE propuesta_id = ? "
                "AND tipo != 'AuditEvent' ORDER BY seq",
                (propuesta_id,),
            ).fetchall()
            recursos = [json.loads(f["json"]) for f in filas]
            refs = [ref(r) for r in recursos]
            self._autorizar(cx, propuesta_id, lector, refs)
            self._auditar(cx, "R", lector, refs, propuesta_id=propuesta_id)
            return {
                "propuesta_id": propuesta_id,
                "paciente": meta["paciente"],
                "revisor": meta["revisor"],
                "regla": meta["regla"],
                "riesgo": meta["riesgo"],
                "recursos": recursos,
            }

    def propuestas(self, lector: Lector) -> list[dict[str, str]]:
        """Las propuestas de quien revisa para el paciente de su sesión (D4d-11)."""
        with self._cx() as cx:
            if not isinstance(lector, Revisor):
                self._denegar(
                    cx,
                    lector,
                    "Listar propuestas exige una sesión autenticada",
                    [],
                    None,
                )
            filas = cx.execute(
                "SELECT propuesta_id, paciente, regla, riesgo, creada FROM propuesta "
                "WHERE revisor = ? AND paciente = ? ORDER BY creada, propuesta_id",
                (lector.fhir_user, lector.paciente),
            ).fetchall()
            resultado = [dict(f) for f in filas]
            self._auditar(
                cx,
                "R",
                lector,
                [],
                motivo="Lista de propuestas del paciente en contexto",
                identificadores=[f["propuesta_id"] for f in resultado],
            )
            return resultado

    def auditoria(self, lector: Lector) -> list[Recurso]:
        """Los AuditEvent, en orden. Sólo HolonMed los lee, y también se audita."""
        with self._cx() as cx:
            if lector is not HOLONMED:
                self._denegar(
                    cx, lector, "Sólo HolonMed lee la auditoría del almacén", [], None
                )
            filas = cx.execute(
                "SELECT json FROM recurso WHERE tipo = 'AuditEvent' ORDER BY seq"
            ).fetchall()
            eventos = [json.loads(f["json"]) for f in filas]
            self._auditar(cx, "R", lector, [], motivo="Lectura de la auditoría")
            return eventos
