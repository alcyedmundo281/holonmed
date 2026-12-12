"""La única ruta del almacén de HolonMed al expediente.

Sólo se recorre con una `Aprobacion` nombrada de quien revisa la propuesta.
Lo que se escribe lo firma esa persona: la `Condition` (nueva, o el cambio de
estado de una existente), las acciones que nombró una por una y un
`Provenance` con ella como `agent` y la propuesta de HolonMed como `entity`.

Sin `HOLONMED_FHIR_EXPEDIENTE_URL` no hay expediente y no se escribe nada.
La identidad de quien aprueba es declarada, no autenticada: queda para la 4d
(SMART on FHIR), como dice la propuesta.
"""

import copy
import uuid
from typing import Any

import httpx

from . import sistemas as S
from .almacen import AlmacenFHIR
from .modelos import REGLAS_DE_TRANSICION, Aprobacion, FalloCerrado
from .recursos import Recurso, validar

_FHIR_JSON = "application/fhir+json"


def _por_ref(recursos: list[Recurso]) -> dict[str, Recurso]:
    return {f"{r['resourceType']}/{r['id']}": r for r in recursos}


def _ext(recurso: Recurso, url: str) -> Any:
    for e in recurso.get("extension", []):
        if e.get("url") == url:
            return e.get("valueCode")
    return None


def construir_transaccion(
    propuesta: dict[str, Any],
    aprobacion: Aprobacion,
    condicion_actual: Recurso | None = None,
) -> Recurso:
    """El Bundle `transaction` que se enviará al expediente. Puro.

    `propuesta` es lo que devuelve `AlmacenFHIR.propuesta`. Para una regla de
    transición, `condicion_actual` es la Condition tal como está hoy en el
    expediente, con su `meta.versionId`.
    """
    if aprobacion.propuesta_id != propuesta["propuesta_id"]:
        raise FalloCerrado("La aprobación es de otra propuesta")
    recursos: list[Recurso] = list(propuesta["recursos"])
    por_ref = _por_ref(recursos)
    riesgo = por_ref.get(str(propuesta["riesgo"]))
    if riesgo is None:
        raise FalloCerrado("La propuesta no tiene su RiskAssessment")
    estado = _ext(riesgo, S.EXT_ESTADO_PROPUESTO)
    regla = _ext(riesgo, S.EXT_REGLA)
    if not estado or not regla:
        raise FalloCerrado("El RiskAssessment no declara el estado o la regla propuestos")
    outcome = riesgo["prediction"][0]["outcome"]

    entradas: list[Recurso] = []
    urn: dict[str, str] = {}

    # Evidencia que sólo vive en el almacén (sacada de texto libre): viaja con
    # la Condition para que su `evidence` resuelva en el expediente.
    basis = [b["reference"] for b in riesgo.get("basis", [])]
    for b in basis:
        if b in por_ref:
            obs = copy.deepcopy(por_ref[b])
            obs.pop("id", None)
            obs.pop("device", None)
            urn[b] = f"urn:uuid:{uuid.uuid4()}"
            entradas.append(
                {
                    "fullUrl": urn[b],
                    "resource": obs,
                    "request": {"method": "POST", "url": "Observation"},
                }
            )
    evidencia = [{"detail": [{"reference": urn.get(b, b)} for b in basis]}]

    verificacion = {"coding": [{"system": S.VERIFICACION, "code": estado}]}
    if regla in REGLAS_DE_TRANSICION:
        if aprobacion.condicion is None or condicion_actual is None:
            raise FalloCerrado(
                f"La regla '{regla}' cambia una Condition existente: la aprobación "
                "debe nombrarla"
            )
        cond_ref = aprobacion.condicion
        if f"Condition/{condicion_actual.get('id')}" != cond_ref:
            raise FalloCerrado("La Condition leída no es la que nombra la aprobación")
        if condicion_actual.get("subject", {}).get("reference") != propuesta["paciente"]:
            raise FalloCerrado("La Condition del expediente es de otro paciente")
        codigos_actuales = {
            (c.get("system"), c.get("code"))
            for c in condicion_actual.get("code", {}).get("coding", [])
        }
        if not any(
            (c["system"], c["code"]) in codigos_actuales for c in outcome["coding"]
        ):
            raise FalloCerrado("La Condition del expediente no es la hipótesis propuesta")
        version = condicion_actual.get("meta", {}).get("versionId")
        if not version:
            raise FalloCerrado("La Condition del expediente no trae versionId")
        condicion = copy.deepcopy(condicion_actual)
        condicion.pop("meta", None)
        condicion["verificationStatus"] = verificacion
        condicion["evidence"] = [*condicion.get("evidence", []), *evidencia]
        cond_url = cond_ref
        entradas.append(
            {
                "fullUrl": cond_url,
                "resource": validar(condicion),
                # Si alguien la cambió desde que se leyó, el servidor rechaza.
                "request": {
                    "method": "PUT",
                    "url": cond_ref,
                    "ifMatch": f'W/"{version}"',
                },
            }
        )
    else:
        if aprobacion.condicion is not None:
            raise FalloCerrado(f"La regla '{regla}' crea una Condition; no cambia otra")
        cond_url = f"urn:uuid:{uuid.uuid4()}"
        condicion = {
            "resourceType": "Condition",
            "clinicalStatus": {"coding": [{"system": S.CLINICO, "code": "active"}]},
            "verificationStatus": verificacion,
            "category": [
                {
                    "coding": [
                        {"system": S.CATEGORIA_CONDICION, "code": "problem-list-item"}
                    ]
                }
            ],
            "code": outcome,
            "subject": {"reference": propuesta["paciente"]},
            "recordedDate": aprobacion.instante,
            "recorder": {"display": aprobacion.aprobado_por},
            "evidence": evidencia,
        }
        entradas.append(
            {
                "fullUrl": cond_url,
                "resource": validar(condicion),
                "request": {"method": "POST", "url": "Condition"},
            }
        )

    # Sólo las acciones nombradas en la aprobación, y sólo si son de esta
    # propuesta. Una que no exista detiene todo: aprobar algo que no se ve no
    # es aprobarlo.
    acciones_urls: list[str] = []
    for ref_accion in aprobacion.acciones:
        accion = por_ref.get(ref_accion)
        if accion is None or accion["resourceType"] not in (
            "ServiceRequest",
            "Communication",
        ):
            raise FalloCerrado(f"La acción {ref_accion} no es de esta propuesta")
        nueva = copy.deepcopy(accion)
        nueva.pop("id", None)
        nueva.pop("supportingInfo", None)
        nueva.pop("about", None)
        nueva.pop("reasonCode", None)
        nueva["reasonReference"] = [{"reference": cond_url}]
        url = f"urn:uuid:{uuid.uuid4()}"
        acciones_urls.append(url)
        entradas.append(
            {
                "fullUrl": url,
                "resource": validar(nueva),
                "request": {"method": "POST", "url": nueva["resourceType"]},
            }
        )

    procedencia = {
        "resourceType": "Provenance",
        "target": [{"reference": cond_url}, *({"reference": u} for u in acciones_urls)],
        "recorded": aprobacion.instante,
        "agent": [
            {
                "type": {"coding": [{"system": S.PARTICIPACION, "code": "verifier"}]},
                "who": {"display": aprobacion.aprobado_por},
            }
        ],
        "entity": [
            {
                "role": "source",
                "what": {
                    "identifier": {
                        "system": S.ID_ALMACEN,
                        "value": str(propuesta["riesgo"]),
                    },
                    "display": f"Propuesta de HolonMed {propuesta['propuesta_id']}",
                },
            }
        ],
    }
    entradas.append(
        {
            "fullUrl": f"urn:uuid:{uuid.uuid4()}",
            "resource": validar(procedencia),
            "request": {"method": "POST", "url": "Provenance"},
        }
    )
    return validar({"resourceType": "Bundle", "type": "transaction", "entry": entradas})


class EscritorExpediente:
    """Envía al servidor FHIR del expediente lo que una persona aprobó."""

    def __init__(
        self,
        url_base: str | None,
        almacen: AlmacenFHIR,
        *,
        timeout: float = 15.0,
        transporte: httpx.BaseTransport | None = None,
    ):
        self.url_base = url_base.rstrip("/") if url_base else None
        self.almacen = almacen
        self.timeout = timeout
        self._transporte = transporte

    def _cliente(self) -> httpx.Client:
        assert self.url_base is not None
        return httpx.Client(
            base_url=self.url_base,
            timeout=self.timeout,
            transport=self._transporte,
            headers={"Accept": _FHIR_JSON, "Content-Type": _FHIR_JSON},
        )

    def escribir(self, aprobacion: Aprobacion) -> list[str]:
        """Escribe lo aprobado. Devuelve las ubicaciones que creó el servidor."""
        if self.url_base is None:
            raise FalloCerrado(
                "No hay expediente configurado (HOLONMED_FHIR_EXPEDIENTE_URL): "
                "no se escribe nada"
            )
        # Quien aprueba lee la propuesta como cualquiera: si no es quien la
        # revisa, el almacén lo deniega y lo deja auditado.
        propuesta = self.almacen.propuesta(
            aprobacion.propuesta_id, aprobacion.aprobado_por
        )
        try:
            with self._cliente() as cliente:
                actual = None
                if aprobacion.condicion is not None:
                    r = cliente.get(f"/{aprobacion.condicion}")
                    if r.status_code != 200:
                        raise FalloCerrado(
                            f"El expediente no devolvió {aprobacion.condicion} "
                            f"(HTTP {r.status_code})"
                        )
                    actual = r.json()
                paquete = construir_transaccion(propuesta, aprobacion, actual)
                respuesta = cliente.post("/", json=paquete)
                if respuesta.status_code != 200:
                    raise FalloCerrado(
                        f"El expediente rechazó la transacción (HTTP {respuesta.status_code})"
                    )
                cuerpo = respuesta.json()
                ubicaciones = [
                    e.get("response", {}).get("location", "")
                    for e in cuerpo.get("entry", [])
                ]
                estados = [
                    str(e.get("response", {}).get("status", ""))
                    for e in cuerpo.get("entry", [])
                ]
                if len(estados) != len(paquete["entry"]) or not all(
                    s[:1] == "2" for s in estados
                ):
                    raise FalloCerrado("El expediente no confirmó todas las entradas")
        except (FalloCerrado, httpx.HTTPError, ValueError) as exc:
            motivo = str(exc) if isinstance(exc, FalloCerrado) else type(exc).__name__
            self.almacen.registrar_en_expediente(
                aprobacion.propuesta_id,
                aprobacion.aprobado_por,
                [],
                exito=False,
                motivo=motivo,
            )
            if isinstance(exc, FalloCerrado):
                raise
            raise FalloCerrado(f"No se pudo escribir en el expediente: {motivo}") from exc
        # Referencias absolutas: viven en otro servidor, no en el almacén.
        refs = []
        for u in ubicaciones:
            partes = u.split("/_history")[0].rstrip("/").split("/")
            if len(partes) >= 2:
                refs.append(f"{self.url_base}/{partes[-2]}/{partes[-1]}")
        self.almacen.registrar_en_expediente(
            aprobacion.propuesta_id, aprobacion.aprobado_por, refs, exito=True
        )
        return ubicaciones
