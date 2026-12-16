"""POST /api/fhir/importar: el Bundle de censo, sólo desde localhost.

No escribe en el expediente externo y no pasa por el pipeline. Quien aprueba
va en la cabecera `X-HolonMed-Aprobado-Por`: es un nombre declarado, no una
sesión SMART. La respuesta son conteos; el cuerpo del bundle no se devuelve.
"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from ...fhir.importar import ImportacionRechazada, importar, validar_nombre
from ...fhir.modelos import FalloCerrado
from ..deps import AppContext, get_context

router = APIRouter(prefix="/api/fhir", tags=["fhir"])

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
_PROXY = ("x-forwarded-for", "x-real-ip", "forwarded")
CABECERA_APROBACION = "x-holonmed-aprobado-por"


def _exigir_localhost(request: Request) -> None:
    for cabecera in _PROXY:
        if request.headers.get(cabecera):
            raise HTTPException(
                403, "La importación sólo se acepta desde localhost, sin proxy."
            )
    host = request.client.host if request.client is not None else None
    if host not in _LOOPBACK:
        raise HTTPException(403, "La importación sólo se acepta desde localhost.")


@router.post("/importar")
async def importar_bundle(
    request: Request,
    dry_run: bool = False,
    ctx: AppContext = Depends(get_context),
) -> dict[str, int]:
    _exigir_localhost(request)
    try:
        cuerpo: Any = await request.json()
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(422, "El cuerpo no es JSON.") from exc
    if not isinstance(cuerpo, dict):
        raise HTTPException(422, "El cuerpo no es un Bundle.")
    aprobado: str | None = None
    if not dry_run:
        crudo = request.headers.get(CABECERA_APROBACION)
        if crudo is None:
            raise HTTPException(422, "La importación exige el nombre de quien aprueba.")
        try:
            aprobado = validar_nombre(crudo)
        except ImportacionRechazada as exc:
            raise HTTPException(422, str(exc)) from exc
    if not ctx.database.disponible:
        raise HTTPException(503, "La base local no está disponible.")
    try:
        informe = importar(
            cuerpo,
            db=ctx.database,
            almacen=None if dry_run else ctx.almacen_fhir,
            dry_run=dry_run,
            aprobado_por=aprobado,
        )
    except ImportacionRechazada as exc:
        raise HTTPException(422, str(exc)) from exc
    except FalloCerrado as exc:
        raise HTTPException(422, str(exc)) from exc
    return informe.como_dict()
