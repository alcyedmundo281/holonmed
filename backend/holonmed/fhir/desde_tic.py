"""ResultadoTic → Propuesta. Sólo traduce lo que el tic ya decidió.

No calcula umbrales ni elige estados por su cuenta: la regla sale de lo que
el núcleo ya produjo (el veto del criterio publicado, la promoción, la
competencia abductiva). Lo que el tic no dice, no se supone.
"""

from ..core.skills import Skill
from ..models import EstadoDimension, Polaridad, ResultadoTic
from .modelos import (
    AccionPropuesta,
    Codigo,
    Evidencia,
    FalloCerrado,
    Phi,
    Propuesta,
    Revisor,
    SinSesion,
)


def _codigo_de_condicion(skill: Skill) -> Codigo:
    codigos = (skill.condicion or {}).get("codigos") or {}
    nombre = (skill.condicion or {}).get("nombre") or skill.titulo
    # Se prefiere SNOMED si el protocolo lo declara; si no, el vocabulario.
    for sistema in ("snomed", "holonmed"):
        if codigos.get(sistema):
            return Codigo(
                sistema=sistema, codigo=str(codigos[sistema]), texto=str(nombre)
            )
    raise FalloCerrado(
        f"El protocolo '{skill.nombre}' no declara el código de su condición: "
        "la hipótesis no tendría `prediction.outcome`"
    )


def propuesta_desde_tic(
    tic: ResultadoTic,
    skill: Skill,
    *,
    revisor: Revisor | None,
    instante: str,
    version_vocabulario: str,
    referencias: dict[str, str] | None = None,
) -> Propuesta:
    """La propuesta de hipótesis de un tic.

    `referencias` mapea un término a la Observation del expediente que lo
    registra; los términos que no estén ahí salieron de la narrativa del tic y
    entran como texto libre.

    `revisor` es quien está autenticado por el expediente al generar la
    propuesta (D4d-10); sin él no hay propuesta. El paciente del tic debe ser
    exactamente el que el expediente puso en contexto: mientras no exista un
    enlace declarado entre el id local y el del expediente, otro id no se
    traduce ni se supone.
    """
    if not isinstance(revisor, Revisor):
        raise SinSesion(
            "Sin sesión SMART autenticada no hay revisor, y la propuesta no se crea"
        )
    paciente = f"Patient/{tic.paciente_id}"
    if paciente != revisor.paciente:
        raise FalloCerrado(
            "El paciente del tic no es el que el expediente puso en contexto en "
            "esta sesión"
        )
    referencias = referencias or {}
    if tic.instrucciones_detectadas:
        raise FalloCerrado(
            "El texto del tic trae instrucciones dirigidas al sistema: no se propone nada"
        )
    if tic.aviso_protocolo:
        raise FalloCerrado(f"El protocolo está mal declarado: {tic.aviso_protocolo}")
    inferencia = tic.inferencia
    if inferencia is None:
        raise FalloCerrado("El tic no tiene probabilidad posterior que proponer")
    if tic.skill_activa != skill.nombre:
        raise FalloCerrado(f"El tic corrió '{tic.skill_activa}', no '{skill.nombre}'")
    concepto = _codigo_de_condicion(skill)

    def evidencia(
        termino: str,
        codigo: str | None,
        sistema: str | None,
        polaridad: Polaridad,
        lr: float | None,
        efectivo: str,
        valor: float | None,
        unidad: str | None,
    ) -> Evidencia:
        if not codigo or not sistema:
            raise FalloCerrado(
                f"El hallazgo '{termino}' no tiene código: no entra en basis"
            )
        ref = referencias.get(termino)
        return Evidencia(
            concepto=Codigo(sistema=sistema, codigo=codigo, texto=termino),
            polaridad="ausente" if polaridad is Polaridad.AUSENTE else "presente",
            lr=lr,
            efectivo=efectivo,
            valor=valor,
            unidad=unidad,
            origen="expediente" if ref else "texto_libre",
            referencia=ref,
        )

    elementos = [
        evidencia(
            e.termino,
            e.codigo,
            e.sistema,
            e.polaridad,
            e.lr,
            e.timestamp,
            e.valor,
            e.unidad,
        )
        for e in inferencia.evidencia_aplicada
    ]
    # Protocolos categóricos (MDS, Atlanta…): no hay LR, pero Φ sí midió qué
    # hallazgos concuerdan o contradicen. Entran en basis sin LR.
    vistos = {e.termino for e in inferencia.evidencia_aplicada}
    validados = {i.termino: i for i in tic.infones_validados}
    if tic.acoplamiento is not None:
        for comp in tic.acoplamiento.componentes:
            if comp.estado not in (EstadoDimension.CONCUERDA, EstadoDimension.CONTRADICE):
                continue
            if not comp.infon or comp.infon in vistos or comp.infon not in validados:
                continue
            i = validados[comp.infon]
            vistos.add(comp.infon)
            elementos.append(
                evidencia(
                    i.termino,
                    i.codigo,
                    i.sistema,
                    i.polaridad,
                    None,
                    i.timestamp,
                    i.valor,
                    i.unidad,
                )
            )
    if not elementos:
        raise FalloCerrado(
            "Ningún hallazgo validado movió la probabilidad: una propuesta sin "
            "basis no se puede auditar"
        )

    veredicto = tic.veredicto_declarado
    promocion = tic.promocion
    if (
        veredicto is not None
        and veredicto.veto is not None
        and (veredicto.veto.tipo == "exclusion_absoluta")
    ):
        regla, estado = "exclusion-absoluta", "refuted"
    elif promocion is not None and promocion.promueve:
        regla, estado = "cruce-umbral", "confirmed"
    else:
        regla = "abduccion"
        estado = "differential" if len(tic.competencia) > 1 else "provisional"

    # Las únicas acciones: las que la tupla de promoción del protocolo propone.
    acciones = []
    for p in promocion.propuestas if promocion is not None else []:
        if not p.codigo or not p.sistema:
            raise FalloCerrado(f"La prueba propuesta '{p.termino}' no tiene código")
        acciones.append(
            AccionPropuesta(
                tipo="ServiceRequest",
                concepto=Codigo(sistema=p.sistema, codigo=p.codigo, texto=p.termino),
                protocolo=skill.nombre,
                protocolo_version=skill.version,
            )
        )

    phi = None
    if tic.acoplamiento is not None:
        phi = Phi(valor=tic.acoplamiento.phi_legible)

    return Propuesta(
        paciente=paciente,
        tipo="hipotesis",
        concepto=concepto,
        estado_propuesto=estado,  # type: ignore[arg-type]
        regla=regla,  # type: ignore[arg-type]
        probabilidad_posterior=inferencia.probabilidad_porcentaje / 100,
        probabilidad_previa=inferencia.probabilidad_previa / 100,
        protocolo=skill.nombre,
        protocolo_version=tic.skill_version or skill.version,
        evidencia=elementos,
        phi=phi,
        acciones=acciones,
        revisor=revisor.fhir_user,
        instante=instante,
        version_vocabulario=version_vocabulario,
    )
