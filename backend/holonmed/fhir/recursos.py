"""Propuesta → recursos FHIR R4. Puro: sin red, sin disco y sin reloj.

Cada recurso se valida contra los modelos de `fhir.resources` antes de
devolverse. Esos modelos son los de R4B, que en los recursos que se usan aquí
tienen la misma estructura que R4 (4.0.1); no comprueban los valores de los
códigos, así que los estados se fijan en este módulo y no llegan de fuera.
"""

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from fhir.resources.R4B import get_fhir_model_class
from pydantic import ValidationError

from ..core.entrada_no_confiable import detectar_instrucciones
from . import sistemas as S
from .modelos import (
    AccionPropuesta,
    Codigo,
    Evidencia,
    FalloCerrado,
    Propuesta,
)

Recurso = dict[str, Any]

_ESPACIO = uuid.UUID("6f1d2c1e-4a8b-5e1f-9a3c-7b2d0c4e5f60")


def validar(recurso: Recurso) -> Recurso:
    """Comprueba la estructura FHIR del recurso. Si no valida, se detiene."""
    tipo = recurso.get("resourceType")
    try:
        modelo = get_fhir_model_class(str(tipo))
    except (KeyError, ValueError) as exc:
        raise FalloCerrado(f"'{tipo}' no es un tipo de recurso FHIR") from exc
    try:
        modelo.model_validate(recurso)
    except ValidationError as exc:
        raise FalloCerrado(f"El {tipo} generado no valida: {exc}") from exc
    return recurso


def concepto(codigo: Codigo) -> Recurso:
    coding: Recurso = {"system": S.uri_de_sistema(codigo.sistema), "code": codigo.codigo}
    if codigo.texto:
        coding["display"] = codigo.texto
    return {"coding": [coding]}


def _etiqueta(codigo: str) -> Recurso:
    return {"system": S.CS_ETIQUETA, "code": codigo}


def ref(recurso: Recurso) -> str:
    return f"{recurso['resourceType']}/{recurso['id']}"


@dataclass
class Paquete:
    """Todo lo que una propuesta deja en el almacén de HolonMed."""

    propuesta_id: str
    dispositivo: Recurso
    riesgo: Recurso
    observaciones: list[Recurso] = field(default_factory=list)
    phi: Recurso | None = None
    acciones: list[Recurso] = field(default_factory=list)
    procedencia: Recurso | None = None

    def recursos(self) -> list[Recurso]:
        salida = [self.dispositivo, *self.observaciones, self.riesgo]
        if self.phi is not None:
            salida.append(self.phi)
        salida.extend(self.acciones)
        if self.procedencia is not None:
            salida.append(self.procedencia)
        return salida


def construir(propuesta: Propuesta) -> Paquete:
    """Traduce una propuesta a sus recursos, o se detiene diciendo por qué.

    Los id son deterministas: la misma propuesta da siempre los mismos
    recursos, y volver a guardarla no duplica nada en silencio.
    """
    huella = json.dumps(propuesta.model_dump(mode="json"), sort_keys=True)
    propuesta_id = str(uuid.uuid5(_ESPACIO, huella))

    def nuevo_id(rol: str) -> str:
        return str(uuid.uuid5(_ESPACIO, f"{propuesta_id}:{rol}"))

    dispositivo = _dispositivo(propuesta)
    disp_ref = ref(dispositivo)

    observaciones: list[Recurso] = []
    basis: list[str] = []
    for n, ev in enumerate(propuesta.evidencia):
        if ev.origen == "expediente":
            assert ev.referencia is not None  # lo garantiza el modelo
            basis.append(ev.referencia)
        else:
            obs = _observacion_de_texto(ev, propuesta, nuevo_id(f"obs:{n}"), disp_ref)
            observaciones.append(validar(obs))
            basis.append(ref(obs))

    riesgo = validar(_riesgo(propuesta, nuevo_id("riesgo"), basis, disp_ref))
    riesgo_ref = ref(riesgo)

    phi = None
    if propuesta.phi is not None:
        phi = validar(
            {
                "resourceType": "Observation",
                "id": nuevo_id("phi"),
                "meta": {
                    "profile": [S.PERFIL_PHI],
                    "tag": [_etiqueta(S.ETIQUETA_PROPUESTA)],
                },
                "status": "final",
                "category": [
                    {
                        "coding": [
                            {"system": S.CS_CATEGORIA, "code": S.CATEGORIA_ANALITICA}
                        ]
                    }
                ],
                "code": {
                    "coding": [
                        {"system": S.CS_ACOPLAMIENTO, "code": S.CODIGO_ACOPLAMIENTO}
                    ]
                },
                "subject": {"reference": propuesta.paciente},
                "focus": [{"reference": riesgo_ref}],
                "effectiveDateTime": propuesta.instante,
                "valueQuantity": {
                    "value": propuesta.phi.valor,
                    "unit": "1",
                    "system": S.UCUM,
                    "code": "1",
                },
                "derivedFrom": [
                    {"reference": r} for r in (propuesta.phi.derivado_de or basis)
                ],
                "device": {"reference": disp_ref},
            }
        )

    acciones = [
        validar(_accion(a, propuesta, nuevo_id(f"accion:{n}"), riesgo_ref))
        for n, a in enumerate(propuesta.acciones)
    ]

    objetivos = [riesgo_ref, *(ref(o) for o in observaciones)]
    if phi is not None:
        objetivos.append(ref(phi))
    objetivos.extend(ref(a) for a in acciones)
    procedencia = validar(
        {
            "resourceType": "Provenance",
            "id": nuevo_id("procedencia"),
            "meta": {"tag": [_etiqueta(S.ETIQUETA_PROPUESTA)]},
            "target": [{"reference": r} for r in objetivos],
            "recorded": propuesta.instante,
            "activity": {
                "coding": [{"system": S.CS_REGLA, "code": propuesta.regla}],
                "text": f"{propuesta.protocolo} v{propuesta.protocolo_version}",
            },
            "agent": [
                {
                    "type": {"coding": [{"system": S.PARTICIPACION, "code": "author"}]},
                    "who": {"reference": disp_ref},
                }
            ],
            # El snapshot: lo que la propuesta tenía delante.
            "entity": [{"role": "source", "what": {"reference": r}} for r in basis],
        }
    )

    return Paquete(
        propuesta_id=propuesta_id,
        dispositivo=validar(dispositivo),
        riesgo=riesgo,
        observaciones=observaciones,
        phi=phi,
        acciones=acciones,
        procedencia=procedencia,
    )


def _dispositivo(propuesta: Propuesta) -> Recurso:
    clave = f"holonmed-{propuesta.version_holonmed}-{propuesta.version_vocabulario}"
    return {
        "resourceType": "Device",
        "id": str(uuid.uuid5(_ESPACIO, clave)),
        "deviceName": [{"name": "HolonMed", "type": "manufacturer-name"}],
        "version": [
            {"type": {"text": "holonmed"}, "value": propuesta.version_holonmed},
            {"type": {"text": "ethosemiotics"}, "value": propuesta.version_vocabulario},
        ],
    }


def _observacion_de_texto(
    ev: Evidencia, propuesta: Propuesta, id_: str, disp_ref: str
) -> Recurso:
    obs: Recurso = {
        "resourceType": "Observation",
        "id": id_,
        # Sale de una narrativa: alimenta el cálculo, nunca origina acciones.
        "meta": {
            "tag": [
                _etiqueta(S.ETIQUETA_PROPUESTA),
                _etiqueta(S.ETIQUETA_TEXTO_LIBRE),
            ]
        },
        "status": "preliminary",
        "code": concepto(ev.concepto),
        "subject": {"reference": propuesta.paciente},
        "effectiveDateTime": ev.efectivo,
        "device": {"reference": disp_ref},
    }
    if ev.valor is not None:
        cantidad: Recurso = {"value": ev.valor}
        if ev.unidad:
            cantidad["unit"] = ev.unidad
        obs["valueQuantity"] = cantidad
        if ev.polaridad == "ausente":
            raise FalloCerrado(
                f"'{ev.concepto.codigo}' trae un valor medido y polaridad ausente"
            )
    else:
        obs["valueBoolean"] = ev.polaridad == "presente"
    return obs


def _riesgo(propuesta: Propuesta, id_: str, basis: list[str], disp_ref: str) -> Recurso:
    extensiones: list[Recurso] = [
        {"url": S.EXT_ESTADO_PROPUESTO, "valueCode": propuesta.estado_propuesto},
        {"url": S.EXT_REGLA, "valueCode": propuesta.regla},
    ]
    for r, ev in zip(basis, propuesta.evidencia, strict=True):
        # Un protocolo categórico no aplica LR: ese elemento de basis va sin
        # extensión. La polaridad no se repite: está en la Observation.
        if ev.lr is None:
            continue
        partes: list[Recurso] = [
            {"url": "basis", "valueReference": {"reference": r}},
            {"url": "likelihoodRatio", "valueDecimal": ev.lr},
        ]
        extensiones.append({"url": S.EXT_LR, "extension": partes})

    prediccion: Recurso = {
        "outcome": concepto(propuesta.concepto),
        "probabilityDecimal": propuesta.probabilidad_posterior,
        "rationale": (
            f"Propuesta de HolonMed ({propuesta.regla}): "
            f"verificationStatus '{propuesta.estado_propuesto}'. "
            "La decide una persona con aprobación nombrada."
        ),
    }
    recurso: Recurso = {
        "resourceType": "RiskAssessment",
        "id": id_,
        "meta": {
            "profile": [S.PERFIL_RIESGO],
            "tag": [_etiqueta(S.ETIQUETA_PROPUESTA)],
        },
        "extension": extensiones,
        # 'preliminary': es una propuesta, no una conclusión.
        "status": "preliminary",
        "method": {
            "coding": [{"system": S.CS_METODO, "code": "bayes-lr"}],
            "text": f"{propuesta.protocolo} v{propuesta.protocolo_version}",
        },
        "subject": {"reference": propuesta.paciente},
        "occurrenceDateTime": propuesta.instante,
        "performer": {"reference": disp_ref},
        "basis": [{"reference": r} for r in basis],
        "prediction": [prediccion],
    }
    if propuesta.probabilidad_previa is not None:
        recurso["note"] = [
            {"text": f"Probabilidad previa: {propuesta.probabilidad_previa:.4f}"}
        ]
    return recurso


def _accion(
    accion: AccionPropuesta, propuesta: Propuesta, id_: str, riesgo_ref: str
) -> Recurso:
    # El canal de acción no recibe texto con instrucciones, venga de donde
    # venga. La nota debería ser del protocolo; si suena a orden al sistema,
    # no se escribe.
    for texto in (accion.nota, accion.concepto.texto):
        if texto and detectar_instrucciones(texto):
            raise FalloCerrado(
                "La acción propuesta trae texto dirigido al sistema; no se genera"
            )
    comun: Recurso = {
        "id": id_,
        "meta": {"tag": [_etiqueta(S.ETIQUETA_PROPUESTA)]},
        "extension": [
            {
                "url": S.EXT_PROTOCOLO,
                "valueString": f"{accion.protocolo} v{accion.protocolo_version}",
            }
        ],
        "subject": {"reference": propuesta.paciente},
        "reasonCode": [concepto(propuesta.concepto)],
    }
    if accion.nota:
        comun["note"] = [{"text": accion.nota}]
    if accion.tipo == "ServiceRequest":
        return {
            "resourceType": "ServiceRequest",
            **comun,
            "status": "draft",
            "intent": "proposal",
            "code": concepto(accion.concepto),
            "authoredOn": propuesta.instante,
            "supportingInfo": [{"reference": riesgo_ref}],
        }
    # Communication en R4 no tiene `draft` ni `intent`: 'preparation' es su
    # estado de borrador. Ver la nota en docs/PROPUESTA-FHIR.md.
    return {
        "resourceType": "Communication",
        **comun,
        "status": "preparation",
        "topic": concepto(accion.concepto),
        "about": [{"reference": riesgo_ref}],
    }
