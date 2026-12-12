"""El almacén FHIR propio de HolonMed: separado del expediente, append-only.

Aquí viven las propuestas (RiskAssessment, Observation de Φ, Provenance,
acciones en borrador) y la auditoría. Lo leen sólo HolonMed y quien revisa la
propuesta; cualquier otra lectura se deniega y queda registrada. Cada
escritura y cada lectura deja un `AuditEvent`, que también es append-only:
la base rechaza UPDATE y DELETE con disparadores, no por convención.
"""

import json
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from . import sistemas as S
from .modelos import AccesoDenegado, FalloCerrado, _nombre
from .recursos import Paquete, Recurso, ref, validar

# El agente con el que HolonMed se identifica en la auditoría. Es el único
# lector que no es una persona.
HOLONMED = "HolonMed"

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


def _mismo(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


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
        agente: str,
        entidades: list[str],
        *,
        exito: bool = True,
        motivo: str | None = None,
        propuesta_id: str | None = None,
        identificadores: list[str] | None = None,
    ) -> Recurso:
        evento: Recurso = {
            "resourceType": "AuditEvent",
            "id": str(uuid.uuid4()),
            "meta": {"tag": [{"system": S.CS_ETIQUETA, "code": S.ETIQUETA_AUDITORIA}]},
            "type": {"system": S.TIPO_AUDITORIA, "code": "rest"},
            "subtype": [
                {
                    "system": S.INTERACCION,
                    "code": {"C": "create", "R": "read", "U": "update"}.get(
                        accion, "operation"
                    ),
                }
            ],
            "action": accion,
            "recorded": self._reloj(),
            # 0 = éxito, 4 = fallo menor (p. ej. acceso denegado).
            "outcome": "0" if exito else "4",
            "agent": [
                {
                    "who": {"display": agente},
                    "name": agente,
                    "requestor": True,
                }
            ],
            "source": {"observer": {"display": HOLONMED}},
        }
        if motivo:
            evento["outcomeDesc"] = motivo
        ents: list[Recurso] = [{"what": {"reference": r}} for r in entidades]
        ents += [
            {"what": {"identifier": {"system": S.ID_ALMACEN, "value": i}}}
            for i in identificadores or []
        ]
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
        self, paquete: Paquete, *, paciente: str, revisor: str, regla: str
    ) -> str:
        """Guarda una propuesta entera, o nada. Devuelve su id."""
        revisor = _nombre(revisor)
        with self._cx() as cx:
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
                    revisor,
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
        aprobado_por: str,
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
                aprobado_por,
                entidades,
                exito=exito,
                motivo=motivo,
                propuesta_id=propuesta_id,
                identificadores=[propuesta_id],
            )

    # --- Lectura -----------------------------------------------------------

    def _autorizar(
        self,
        cx: sqlite3.Connection,
        propuesta_id: str | None,
        lector: str,
        que: list[str],
    ) -> None:
        lector = lector.strip()
        if _mismo(lector, HOLONMED):
            return
        revisor = None
        if propuesta_id is not None:
            fila = cx.execute(
                "SELECT revisor FROM propuesta WHERE propuesta_id = ?", (propuesta_id,)
            ).fetchone()
            revisor = fila["revisor"] if fila else None
        if revisor is None or not lector or not _mismo(lector, revisor):
            motivo = (
                "Sólo HolonMed y quien revisa la propuesta leen el almacén; "
                "mostrarlo a otra persona es publicar y exige aprobación nombrada"
            )
            self._auditar(
                cx,
                "R",
                lector or "(sin nombre)",
                que,
                exito=False,
                motivo=motivo,
                propuesta_id=propuesta_id,
            )
            raise AccesoDenegado(motivo)

    def leer(self, referencia: str, lector: str) -> Recurso:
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
                    lector or "(sin nombre)",
                    [referencia],
                    exito=False,
                    motivo="No existe en el almacén",
                )
                raise FalloCerrado(f"{referencia} no está en el almacén")
            if tipo == "AuditEvent" and not _mismo(lector.strip(), HOLONMED):
                self._autorizar(cx, None, lector, [referencia])
            self._autorizar(cx, fila["propuesta_id"], lector, [referencia])
            self._auditar(
                cx, "R", lector, [referencia], propuesta_id=fila["propuesta_id"]
            )
            recurso: Recurso = json.loads(fila["json"])
            return recurso

    def propuesta(self, propuesta_id: str, lector: str) -> dict[str, object]:
        """La propuesta entera, con sus recursos, para quien la revisa."""
        with self._cx() as cx:
            meta = cx.execute(
                "SELECT * FROM propuesta WHERE propuesta_id = ?", (propuesta_id,)
            ).fetchone()
            if meta is None:
                self._auditar(
                    cx,
                    "R",
                    lector or "(sin nombre)",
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

    def auditoria(self, lector: str) -> list[Recurso]:
        """Los AuditEvent, en orden. Sólo HolonMed los lee, y también se audita."""
        with self._cx() as cx:
            self._autorizar(cx, None, lector, [])
            filas = cx.execute(
                "SELECT json FROM recurso WHERE tipo = 'AuditEvent' ORDER BY seq"
            ).fetchall()
            eventos = [json.loads(f["json"]) for f in filas]
            self._auditar(cx, "R", lector, [], motivo="Lectura de la auditoría")
            return eventos
