"""La única ruta del almacén de HolonMed al expediente.

Sólo se recorre con una `Aprobacion` de quien revisa la propuesta, autenticado
por el servidor de autorización del expediente (SMART on FHIR, fase 4d), y con
el token de esa persona: HolonMed no tiene credencial propia y nunca escribe
solo. Lo que se escribe lo afirma esa persona: la `Condition` (nueva, con
`recorder` y `asserter` = su `Practitioner`, o el cambio de estado de una
existente), las acciones que nombró una por una y un `Provenance` con su
`Practitioner` como `agent.who` y la propuesta de HolonMed como `entity`.

Sin `HOLONMED_FHIR_EXPEDIENTE_URL`, sin sesión, con el token caducado o con
scopes que no cubren la aprobación, no se escribe nada y queda auditado.
"""

import copy
import time
import uuid
from typing import Any

import httpx

from . import sistemas as S
from .almacen import AlmacenFHIR
from .modelos import (
    REGLAS_DE_TRANSICION,
    Aprobacion,
    FalloCerrado,
    Revisor,
    SinSesion,
)
from .recursos import Recurso, validar
from .sesion import SesionRevision
from .smart import base_normalizada, faltantes

_FHIR_JSON = "application/fhir+json"


def _por_ref(recursos: list[Recurso]) -> dict[str, Recurso]:
    return {f"{r['resourceType']}/{r['id']}": r for r in recursos}


def _ext(recurso: Recurso, url: str) -> Any:
    for e in recurso.get("extension", []):
        if e.get("url") == url:
            return e.get("valueCode")
    return None


def scopes_necesarios(propuesta: dict[str, Any], aprobacion: Aprobacion) -> set[str]:
    """Lo que esta aprobación concreta va a leer y escribir (sección 4)."""
    por_ref = _por_ref(list(propuesta["recursos"]))
    necesarios = {"patient/Provenance.c"}
    if aprobacion.condicion is not None:
        necesarios |= {"patient/Condition.r", "patient/Condition.u"}
    else:
        necesarios.add("patient/Condition.c")
    riesgo = por_ref.get(str(propuesta["riesgo"]), {})
    if any(b.get("reference") in por_ref for b in riesgo.get("basis", [])):
        necesarios.add("patient/Observation.c")
    for ref_accion in aprobacion.acciones:
        tipo = ref_accion.partition("/")[0]
        if tipo in ("ServiceRequest", "Communication"):
            necesarios.add(f"patient/{tipo}.c")
    return necesarios


def construir_transaccion(
    propuesta: dict[str, Any],
    aprobacion: Aprobacion,
    revisor: Revisor,
    condicion_actual: Recurso | None = None,
) -> Recurso:
    """El Bundle `transaction` que se enviará al expediente. Puro.

    `propuesta` es lo que devuelve `AlmacenFHIR.propuesta`. Para una regla de
    transición, `condicion_actual` es la Condition tal como está hoy en el
    expediente, con su `meta.versionId`.
    """
    if aprobacion.propuesta_id != propuesta["propuesta_id"]:
        raise FalloCerrado("La aprobación es de otra propuesta")
    # Quien afirma es el Practitioner autenticado, por referencia al propio
    # expediente; el nombre sale de su ficha, no de lo que escriba nadie.
    profesional = {"reference": revisor.practitioner, "display": revisor.nombre}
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
            "recorder": profesional,
            "asserter": profesional,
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
                "who": profesional,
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

    def _cliente(self, token: str) -> httpx.Client:
        assert self.url_base is not None
        return httpx.Client(
            base_url=self.url_base,
            timeout=self.timeout,
            transport=self._transporte,
            headers={
                "Accept": _FHIR_JSON,
                "Content-Type": _FHIR_JSON,
                "Authorization": f"Bearer {token}",
            },
        )

    def _alto(
        self, aprobacion: Aprobacion, revisor: Revisor | None, motivo: str
    ) -> FalloCerrado:
        self.almacen.registrar_en_expediente(
            aprobacion.propuesta_id, revisor, [], exito=False, motivo=motivo
        )
        return FalloCerrado(motivo)

    def escribir(
        self,
        aprobacion: Aprobacion,
        sesion: SesionRevision | None,
        *,
        ahora: float | None = None,
    ) -> list[str]:
        """Escribe lo aprobado. Devuelve las ubicaciones que creó el servidor."""
        ahora = time.time() if ahora is None else ahora
        revisor = sesion.revisor if sesion is not None else None
        if self.url_base is None:
            raise self._alto(
                aprobacion,
                revisor,
                "No hay expediente configurado (HOLONMED_FHIR_EXPEDIENTE_URL): "
                "no se escribe nada",
            )
        if sesion is None or revisor is None:
            motivo = "Sin sesión SMART autenticada no se aprueba nada"
            self.almacen.registrar_en_expediente(
                aprobacion.propuesta_id, None, [], exito=False, motivo=motivo
            )
            raise SinSesion(motivo)
        if not sesion.vigente(ahora):
            raise self._alto(
                aprobacion,
                revisor,
                "El token de la sesión caducó o se descartó: vuelva a autenticarse",
            )
        if not revisor.fhir_user.startswith(base_normalizada(self.url_base) + "/"):
            raise self._alto(
                aprobacion, revisor, "La sesión es de otro expediente que el configurado"
            )
        # Quien aprueba lee la propuesta como cualquiera: si no es quien la
        # revisa, o es de otro paciente que el de la sesión, el almacén lo
        # deniega y lo deja auditado.
        propuesta = self.almacen.propuesta(aprobacion.propuesta_id, revisor)
        if propuesta["paciente"] != revisor.paciente:
            raise self._alto(
                aprobacion,
                revisor,
                "El paciente del token no es el de la propuesta",
            )
        if propuesta["revisor"] != revisor.fhir_user:
            raise self._alto(
                aprobacion, revisor, "Quien aprueba no es quien revisa la propuesta"
            )
        falta = faltantes(sesion.scopes, scopes_necesarios(propuesta, aprobacion))
        if falta:
            raise self._alto(
                aprobacion,
                revisor,
                f"Los scopes concedidos no cubren esta aprobación; falta: {', '.join(falta)}",
            )
        try:
            with self._cliente(sesion.token(ahora)) as cliente:
                actual = None
                if aprobacion.condicion is not None:
                    r = cliente.get(f"/{aprobacion.condicion}")
                    ok = r.status_code == 200
                    self.almacen.registrar_lectura_expediente(
                        revisor,
                        f"{self.url_base}/{aprobacion.condicion}",
                        exito=ok,
                        motivo=None if ok else f"HTTP {r.status_code}",
                        propuesta_id=aprobacion.propuesta_id,
                    )
                    self._rechazado(sesion, r)
                    if not ok:
                        raise FalloCerrado(
                            f"El expediente no devolvió {aprobacion.condicion} "
                            f"(HTTP {r.status_code})"
                        )
                    actual = r.json()
                paquete = construir_transaccion(propuesta, aprobacion, revisor, actual)
                respuesta = cliente.post("/", json=paquete)
                self._rechazado(sesion, respuesta)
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
            # Nunca el texto de una excepción ajena: podría llevar lo que no debe.
            motivo = str(exc) if isinstance(exc, FalloCerrado) else type(exc).__name__
            self.almacen.registrar_en_expediente(
                aprobacion.propuesta_id, revisor, [], exito=False, motivo=motivo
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
            aprobacion.propuesta_id, revisor, refs, exito=True
        )
        return ubicaciones

    @staticmethod
    def _rechazado(sesion: SesionRevision, respuesta: httpx.Response) -> None:
        """Un 401 o 403 descarta el token: no hay otra credencial con que reintentar."""
        if respuesta.status_code in (401, 403):
            sesion.descartar()
            raise FalloCerrado(
                f"El expediente rechazó el token (HTTP {respuesta.status_code}); "
                "la sesión se cerró y no se reintenta"
            )
