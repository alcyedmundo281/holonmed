"""El flujo SMART on FHIR de quien revisa: inicio, retorno, sesión y cierre.

Es el servicio en el borde que aporta identidad (AGENTS.md, «Arquitectura
obligatoria»). Las comprobaciones son de `fhir/smart.py`; aquí sólo se pone la
red, la cookie y la auditoría. `/api/chat` no importa este módulo.

Lanzamiento independiente (D4d-3): un lanzamiento desde el expediente, con
`iss` o `launch`, se rechaza. El token se canjea aquí, en el backend, y no sale
de su memoria: el navegador recibe un id de sesión en una cookie HttpOnly,
SameSite=Strict, Secure salvo en localhost, que caduca con el token. Cada POST
exige además la cabecera CSRF de la sesión.

Un solo proceso: con varios, una sesión abierta en uno no existe en otro, y
las rutas se niegan desde el principio.
"""

import re
from datetime import datetime, timezone
from typing import Any, NoReturn
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from ...fhir import smart
from ...fhir.modelos import FalloCerrado
from ...fhir.sesion import SesionRevision
from ..deps import AppContext, get_context

router = APIRouter(prefix="/api/smart", tags=["smart"])

COOKIE_SESION = "holonmed_sesion"
COOKIE_INICIO = "holonmed_smart_inicio"
CABECERA_CSRF = "X-HolonMed-CSRF"
_ERROR_OAUTH = re.compile(r"^[a-z_]{1,64}$")


def _instante(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _segura(ctx: AppContext) -> bool:
    """Secure en la cookie salvo cuando HolonMed se sirve en localhost."""
    host = urlparse(ctx.settings.smart_redirect_uri or "").hostname or ""
    return host not in ("localhost", "127.0.0.1", "::1")


def denegar(
    ctx: AppContext,
    status: int,
    motivo: str,
    *,
    sesion: SesionRevision | None = None,
    autenticacion: bool = False,
) -> NoReturn:
    """Alto de la sección 9: se audita y se explica. Nunca lleva un token."""
    if autenticacion:
        ctx.almacen_fhir.registrar_autenticacion(
            exito=False,
            revisor=sesion.revisor if sesion else None,
            motivo=motivo,
            detalle={"client_id": ctx.settings.smart_client_id or "(sin configurar)"},
        )
    else:
        ctx.almacen_fhir.registrar_fallo(
            motivo, revisor=sesion.revisor if sesion else None
        )
    raise HTTPException(status, motivo)


def exigir_configuracion(ctx: AppContext) -> tuple[str, str, str]:
    s = ctx.settings
    if not s.smart_configurado:
        faltan = [
            nombre
            for nombre, valor in (
                ("HOLONMED_FHIR_EXPEDIENTE_URL", s.fhir_expediente_url),
                ("HOLONMED_SMART_CLIENT_ID", s.smart_client_id),
                ("HOLONMED_SMART_REDIRECT_URI", s.smart_redirect_uri),
            )
            if not valor
        ]
        denegar(
            ctx,
            503,
            f"Falta {', '.join(faltan)}: no hay ruta al expediente (fallo cerrado)",
        )
    if s.procesos_api != 1:
        denegar(
            ctx,
            503,
            "HolonMed corre en varios procesos: la sesión de revisión vive en la "
            "memoria de uno solo, así que no se abre ninguna",
        )
    assert s.fhir_expediente_url and s.smart_client_id and s.smart_redirect_uri
    return (
        smart.base_normalizada(s.fhir_expediente_url),
        s.smart_client_id,
        s.smart_redirect_uri,
    )


def _sin_lanzamiento_del_expediente(ctx: AppContext, request: Request) -> None:
    if "iss" in request.query_params or "launch" in request.query_params:
        denegar(
            ctx,
            400,
            "HolonMed no admite todavía lanzamientos desde el expediente (D4d-3)",
            autenticacion=True,
        )


def sesion_actual(request: Request, ctx: AppContext) -> SesionRevision | None:
    return ctx.sesiones_smart.obtener(request.cookies.get(COOKIE_SESION))


def exigir_sesion(request: Request, ctx: AppContext) -> SesionRevision:
    sesion = sesion_actual(request, ctx)
    if sesion is None:
        denegar(
            ctx,
            401,
            "Sin sesión SMART autenticada, o la sesión caducó: autentíquese con su "
            "cuenta del expediente",
        )
    return sesion


def exigir_csrf(request: Request, ctx: AppContext, sesion: SesionRevision) -> None:
    recibido = request.headers.get(CABECERA_CSRF) or ""
    if not recibido or not smart.iguales(recibido, sesion.csrf):
        denegar(
            ctx,
            403,
            f"Falta la cabecera {CABECERA_CSRF} de esta sesión, o no coincide",
            sesion=sesion,
        )


def _cliente(ctx: AppContext, **extra: Any) -> httpx.Client:
    return httpx.Client(
        timeout=ctx.settings.fhir_timeout, transport=ctx.fhir_transporte, **extra
    )


def _estado(sesion: SesionRevision) -> dict[str, Any]:
    r = sesion.revisor
    return {
        "fhirUser": r.fhir_user,
        "nombre": r.nombre,
        "paciente": r.paciente,
        "scopes": sorted(sesion.scopes),
        "autenticada": _instante(sesion.autenticada),
        "expira": _instante(sesion.expira),
        "csrf": sesion.csrf,
    }


@router.get("/inicio")
def inicio(request: Request, ctx: AppContext = Depends(get_context)) -> Response:
    """Lleva al navegador al servidor de autorización del expediente."""
    _sin_lanzamiento_del_expediente(ctx, request)
    base, client_id, redirect_uri = exigir_configuracion(ctx)
    try:
        with _cliente(ctx) as cliente:
            r = cliente.get(f"{base}/.well-known/smart-configuration")
        if r.status_code != 200:
            raise smart.FalloSmart(
                f"La configuración SMART del expediente no responde (HTTP {r.status_code})"
            )
        configuracion = smart.leer_configuracion(r.json())
    except (FalloCerrado, httpx.HTTPError, ValueError) as exc:
        motivo = str(exc) if isinstance(exc, FalloCerrado) else type(exc).__name__
        denegar(ctx, 502, motivo, autenticacion=True)
    peticion = smart.peticion_autorizacion(
        configuracion, client_id=client_id, redirect_uri=redirect_uri, aud=base
    )
    navegador = ctx.sesiones_smart.nueva_autorizacion(peticion, configuracion)
    respuesta = RedirectResponse(peticion.url, status_code=302)
    # Lax, no Strict: el retorno es una navegación que viene del servidor de
    # autorización, y una cookie Strict no viajaría en ella. Sólo ata el state
    # a este navegador y dura lo que la autorización.
    respuesta.set_cookie(
        COOKIE_INICIO,
        navegador,
        max_age=300,
        httponly=True,
        samesite="lax",
        secure=_segura(ctx),
        path="/api/smart",
    )
    return respuesta


@router.get("/retorno")
def retorno(request: Request, ctx: AppContext = Depends(get_context)) -> Response:
    """Canjea el código, comprueba todo y abre la sesión de revisión."""
    _sin_lanzamiento_del_expediente(ctx, request)
    base, client_id, redirect_uri = exigir_configuracion(ctx)
    q = request.query_params
    try:
        pendiente = ctx.sesiones_smart.consumir_autorizacion(
            q.get("state"), request.cookies.get(COOKIE_INICIO)
        )
    except smart.FalloSmart as exc:
        denegar(ctx, 400, str(exc), autenticacion=True)
    if "error" in q:
        codigo = q["error"] if _ERROR_OAUTH.match(q["error"]) else "error"
        denegar(
            ctx,
            400,
            f"El servidor de autorización devolvió un error: {codigo}",
            autenticacion=True,
        )
    code = q.get("code")
    if not code:
        denegar(ctx, 400, "El retorno no trae código de autorización", autenticacion=True)
    conf = pendiente.configuracion
    ahora = ctx.sesiones_smart.ahora()
    try:
        with _cliente(ctx) as cliente:
            r = cliente.post(
                conf.token_endpoint,
                data=smart.peticion_token(
                    code=code,
                    redirect_uri=redirect_uri,
                    client_id=client_id,
                    code_verifier=pendiente.code_verifier,
                ),
                headers={"Accept": "application/json"},
            )
            if r.status_code != 200:
                raise smart.FalloSmart(
                    f"El servidor de autorización no canjeó el código (HTTP {r.status_code})"
                )
            cuerpo = r.json()
            jwks = cliente.get(conf.jwks_uri)
            if jwks.status_code != 200:
                raise smart.FalloSmart(
                    f"El JWKS del servidor no responde (HTTP {jwks.status_code})"
                )
            token = smart.comprobar_respuesta_token(
                cuerpo,
                configuracion=conf,
                jwks=jwks.json(),
                base=base,
                client_id=client_id,
                nonce=pendiente.nonce,
                ahora=ahora,
                margen=ctx.settings.smart_margen_reloj,
            )
            ficha = cliente.get(
                f"{base}/{token.practitioner}",
                headers={
                    "Accept": "application/fhir+json",
                    "Authorization": f"Bearer {token.access_token}",
                },
            )
            ctx.almacen_fhir.registrar_lectura_expediente(
                None,
                token.fhir_user,
                exito=ficha.status_code == 200,
                motivo=None
                if ficha.status_code == 200
                else f"HTTP {ficha.status_code} al leer la ficha de quien se autentica",
            )
            if ficha.status_code != 200:
                raise smart.FalloSmart(
                    f"La ficha de quien aprueba no está en el expediente "
                    f"(HTTP {ficha.status_code})"
                )
            nombre = smart.comprobar_ficha(ficha.json(), token.practitioner)
    except (FalloCerrado, httpx.HTTPError, ValueError) as exc:
        # Nunca el texto de una excepción ajena: podría llevar lo que no debe.
        motivo = str(exc) if isinstance(exc, FalloCerrado) else type(exc).__name__
        denegar(ctx, 403, motivo, autenticacion=True)
    sesion = ctx.sesiones_smart.abrir(token, nombre=nombre, client_id=client_id)
    ctx.almacen_fhir.registrar_autenticacion(
        exito=True,
        revisor=sesion.revisor,
        detalle={
            "fhirUser": sesion.revisor.fhir_user,
            "nombre": nombre,
            "iss": sesion.iss,
            "client_id": client_id,
            "scope": " ".join(sorted(sesion.scopes)),
            "paciente": sesion.revisor.paciente,
            "autenticada": _instante(sesion.autenticada),
            "expira": _instante(sesion.expira),
        },
    )
    respuesta = JSONResponse(_estado(sesion))
    respuesta.set_cookie(
        COOKIE_SESION,
        sesion.id,
        max_age=max(1, int(sesion.expira - ahora)),
        httponly=True,
        samesite="strict",
        secure=_segura(ctx),
        path="/api",
    )
    respuesta.delete_cookie(COOKIE_INICIO, path="/api/smart")
    return respuesta


@router.get("/sesion")
def estado(request: Request, ctx: AppContext = Depends(get_context)) -> dict[str, Any]:
    """Quién está autenticado y para qué paciente. Nunca el token."""
    exigir_configuracion(ctx)
    return _estado(exigir_sesion(request, ctx))


@router.post("/cerrar")
def cerrar(request: Request, ctx: AppContext = Depends(get_context)) -> Response:
    sesion = exigir_sesion(request, ctx)
    exigir_csrf(request, ctx, sesion)
    ctx.sesiones_smart.cerrar(sesion.id)
    ctx.almacen_fhir.registrar_autenticacion(
        exito=True,
        revisor=sesion.revisor,
        motivo="Sesión de revisión cerrada; el token se descartó",
    )
    respuesta = JSONResponse({"cerrada": True})
    respuesta.delete_cookie(COOKIE_SESION, path="/api")
    return respuesta
