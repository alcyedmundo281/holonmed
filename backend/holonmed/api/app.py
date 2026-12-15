"""Fábrica de la aplicación FastAPI."""

import logging
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .. import __version__
from ..config import Settings, get_settings
from ..core.estado_llm import diagnosticar_modelo
from ..core.triaje import IndiceNoDisponible
from .deps import AppContext
from .routes import (
    almacen,
    chat,
    clinical,
    confirmaciones,
    documents,
    episodios,
    facturacion,
    graph,
    importar_fhir,
    patients,
    recetas,
    smart,
    tutorial,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)

_PARAMETRO_SECRETO = re.compile(r"([?&](?:code|state)=)[^&\s]*")


def _ocultar(valor: object) -> object:
    # httpx pasa la URL como objeto, no como texto: se mira su forma escrita.
    if isinstance(valor, (int, float)) or valor is None:
        return valor
    texto = str(valor)
    oculto = _PARAMETRO_SECRETO.sub(r"\1[oculto]", texto)
    return valor if oculto == texto else oculto


class OcultarCodigoSmart(logging.Filter):
    """El registro de accesos no guarda el código de autorización ni el state.

    uvicorn escribe la ruta con su query, y el retorno SMART trae ahí `code`
    (regla 2 de AGENTS.md; sección 7 de PROPUESTA-SMART-4d.md).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_ocultar(a) for a in record.args)
        if isinstance(record.msg, str):
            record.msg = _PARAMETRO_SECRETO.sub(r"\1[oculto]", record.msg)
        return True


_FILTRO = OcultarCodigoSmart()
for _nombre in ("uvicorn.access", "uvicorn.error", "httpx"):
    if _FILTRO not in logging.getLogger(_nombre).filters:
        logging.getLogger(_nombre).addFilter(_FILTRO)

DESCRIPCION = """
Sistema de apoyo a la decisión clínica con validación ontológica.

Convierte narrativa clínica libre en **infones**: hallazgos atómicos
normalizados contra un vocabulario controlado y auditados en tres capas
antes de entrar en la historia del paciente.

Todo el procesamiento ocurre en local: Ollama para el razonamiento y
SQLite embebido para los datos. Ninguna narrativa clínica sale de la
máquina.

**No es un dispositivo médico.** Ninguna salida sustituye el juicio de un
profesional sanitario.
"""


def crear_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("Inicializando HolonMed…")
        app.state.context = AppContext(settings)
        estado = app.state.context.estado()
        logger.info("Base de datos: %s", estado["base_datos"])
        logger.info("Vocabulario: %s", estado["vocabulario"])
        logger.info("Skills: %s", ", ".join(estado["skills"]) or "ninguna")
        yield
        await app.state.context.cerrar()
        logger.info("HolonMed detenido")

    app = FastAPI(
        title="HolonMed",
        description=DESCRIPCION,
        version=__version__,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["*"],
    )

    # 503 y no `[]`: la lista vacía se leería como «ningún criterio se cumple».
    @app.exception_handler(IndiceNoDisponible)
    async def triaje_detenido(request: Request, exc: IndiceNoDisponible) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    app.include_router(clinical.router)
    app.include_router(episodios.router)
    app.include_router(chat.router)
    app.include_router(recetas.router)
    app.include_router(confirmaciones.router)
    app.include_router(patients.router)
    app.include_router(documents.router)
    app.include_router(graph.router)
    app.include_router(facturacion.router)
    # SMART on FHIR (fase 4d): fuera del alcance de /api/chat.
    app.include_router(smart.router)
    app.include_router(almacen.router)
    app.include_router(importar_fhir.router)
    if settings.modo_demo:
        app.include_router(tutorial.router)

    @app.get("/health", tags=["sistema"])
    async def health():
        ctx: AppContext = app.state.context
        estado = ctx.estado()
        # Que el servidor responda no basta: sin los modelos configurados,
        # decir "operativo" manda al usuario a depurar el sitio equivocado
        # cuando la primera consulta falle.
        responde, modelos = await ctx.llm.inventario()
        diagnostico = diagnosticar_modelo(
            responde=responde,
            modelos=modelos,
            requeridos=[settings.model_clinical, settings.model_router],
            backend=settings.llm_backend,
        )

        estado["llm"] = {
            "backend": settings.llm_backend,
            "estado": diagnostico.estado,
            "host": settings.llm_host,
            "disponible": responde,
            "modelos": modelos or [],
            "faltantes": diagnostico.faltantes,
            "configurados": {
                "clinico": settings.model_clinical,
                "router": settings.model_router,
            },
        }
        # El sistema es utilizable si puede razonar y validar. La base va
        # embebida, así que un fallo suyo es de disco, no de un servicio
        # ausente, y por eso no entra en este cálculo.
        estado["operativo"] = (
            diagnostico.estado == "conectado" and estado["vocabulario"]["disponible"]
        )
        return estado

    return app


app = crear_app()
