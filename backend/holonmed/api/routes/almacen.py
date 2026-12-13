"""Las propuestas del almacén FHIR y su aprobación, para quien está autenticado.

Quien lee y quien aprueba sale siempre de la sesión SMART (D4d-7): ninguna
ruta acepta un lector, un revisor ni un nombre en la petición. Sólo se ven las
propuestas asignadas a esa persona para el paciente de su sesión (D4d-11), y
aprobar escribe en el expediente con su token (D4d-2). `/api/chat` no importa
este módulo.
"""

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ...fhir.expediente import EscritorExpediente
from ...fhir.modelos import AccesoDenegado, Aprobacion, FalloCerrado, SinSesion
from ..deps import AppContext, get_context
from .smart import exigir_configuracion, exigir_csrf, exigir_sesion

router = APIRouter(prefix="/api/fhir", tags=["fhir"])


class CuerpoAprobacion(BaseModel):
    """Qué se aprueba. Quién, no: eso lo dice la sesión."""

    model_config = ConfigDict(extra="forbid")

    acciones: list[str] = Field(default_factory=list)
    condicion: str | None = None


@router.get("/propuestas")
def listar(request: Request, ctx: AppContext = Depends(get_context)) -> list[dict]:
    exigir_configuracion(ctx)
    sesion = exigir_sesion(request, ctx)
    return ctx.almacen_fhir.propuestas(sesion.revisor)


@router.get("/propuestas/{propuesta_id}")
def ver(
    propuesta_id: str, request: Request, ctx: AppContext = Depends(get_context)
) -> dict[str, Any]:
    exigir_configuracion(ctx)
    sesion = exigir_sesion(request, ctx)
    try:
        return ctx.almacen_fhir.propuesta(propuesta_id, sesion.revisor)
    except AccesoDenegado as exc:
        raise HTTPException(403, str(exc)) from exc
    except FalloCerrado as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/propuestas/{propuesta_id}/aprobar")
def aprobar(
    propuesta_id: str,
    cuerpo: CuerpoAprobacion,
    request: Request,
    ctx: AppContext = Depends(get_context),
) -> dict[str, Any]:
    """Escribe en el expediente lo aprobado, con el token de quien aprueba."""
    exigir_configuracion(ctx)
    sesion = exigir_sesion(request, ctx)
    exigir_csrf(request, ctx, sesion)
    ahora = ctx.sesiones_smart.ahora()
    try:
        aprobacion = Aprobacion(
            propuesta_id=propuesta_id,
            instante=datetime.fromtimestamp(ahora, timezone.utc).isoformat(
                timespec="seconds"
            ),
            acciones=cuerpo.acciones,
            condicion=cuerpo.condicion,
        )
    except ValueError as exc:
        raise HTTPException(422, "La aprobación no es válida") from exc
    escritor = EscritorExpediente(
        ctx.settings.fhir_expediente_url,
        ctx.almacen_fhir,
        timeout=ctx.settings.fhir_timeout,
        transporte=ctx.fhir_transporte,
    )
    try:
        ubicaciones = escritor.escribir(aprobacion, sesion, ahora=ahora)
    except SinSesion as exc:
        raise HTTPException(401, str(exc)) from exc
    except AccesoDenegado as exc:
        raise HTTPException(403, str(exc)) from exc
    except FalloCerrado as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"propuesta_id": propuesta_id, "escrito": ubicaciones}
