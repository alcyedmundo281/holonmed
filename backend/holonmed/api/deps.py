"""Contenedor de dependencias de la aplicación.

Los componentes se construyen una sola vez al arrancar y se comparten. Las
rutas los reciben por inyección, lo que permite sustituirlos por dobles en
los tests.
"""

import logging

import httpx
from fastapi import Request

from ..config import Settings, get_settings
from ..core import (
    AntigenPresentingCell,
    ClinicalVerifier,
    CrystallizationPipeline,
    OntologyValidator,
    SkillManager,
    TerminologyIndex,
    VocabularyLoader,
)
from ..db import (
    CitaRepo,
    Database,
    DocumentoRepo,
    EpisodioRepo,
    GraphRepo,
    PacienteRepo,
    TicRepo,
)
from ..facturacion import (
    CargoRepo,
    Conciliador,
    EjecucionRepo,
    ExtractorOperativo,
    OrdenRepo,
    ProponedorOrdenes,
    Tarifario,
    TarifarioRepo,
)
from ..fhir.almacen import AlmacenFHIR
from ..fhir.sesion import RegistroSesiones
from ..llm import OllamaClient
from ..models import (
    PropuestaCita,
    PropuestaPaciente,
    PropuestaTic,
    RespuestaLibre,
)
from ..services import PrescriptionService, SchedulingService
from ..services.propuestas import Propuestas
from ..services.propuestas_receta import PropuestasReceta

logger = logging.getLogger(__name__)


class AppContext:
    """Todo el estado vivo de la aplicación, en un solo sitio."""

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

        self.llm = OllamaClient(self.settings)
        self.database = Database(self.settings.db_path)

        self.grafo = GraphRepo(self.database)
        self.pacientes = PacienteRepo(self.database)
        self.tics = TicRepo(self.database, self.grafo)
        self.episodios = EpisodioRepo(self.database)
        self.citas = CitaRepo(self.database)
        self.documentos = DocumentoRepo(self.database)

        # --- Facturación ---
        self.ordenes = OrdenRepo(self.database)
        self.ejecuciones = EjecucionRepo(self.database)
        self.cargos = CargoRepo(self.database)
        self.tarifas = TarifarioRepo(self.database)
        self.conciliador = Conciliador(
            self.ordenes,
            self.ejecuciones,
            self.cargos,
            self.tarifas,
            sistema_tarifario=self.settings.sistema_tarifario,
        )
        self._preparar_tarifario()

        self.terminologia = TerminologyIndex(self.database, self.grafo)
        self._preparar_vocabulario()

        self.skills = SkillManager(self.settings)
        # Depende de los protocolos, así que va después de cargarlos: cada
        # rol declara en el suyo qué campos exige su registro.
        self.registros = ExtractorOperativo(self.skills, self.llm, self.settings)
        self.proponedor = ProponedorOrdenes(
            self.skills, self.llm, self.terminologia, self.settings
        )
        self.validador = OntologyValidator(self.terminologia, self.llm, self.settings)
        self.verificador = ClinicalVerifier(self.llm, self.settings)

        self.pipeline = CrystallizationPipeline(
            llm=self.llm,
            skills=self.skills,
            validador=self.validador,
            verificador=self.verificador,
            bayes=AntigenPresentingCell(),
            settings=self.settings,
        )

        self.recetas = PrescriptionService(self.settings)
        self.propuestas_receta = PropuestasReceta()
        self.propuestas_cita: Propuestas[PropuestaCita] = Propuestas()
        self.propuestas_paciente: Propuestas[PropuestaPaciente] = Propuestas()
        self.propuestas_tic: Propuestas[PropuestaTic] = Propuestas()
        self.respuestas_libres: Propuestas[RespuestaLibre] = Propuestas()
        self.agenda = SchedulingService(self.citas)

        # --- SMART on FHIR (fase 4d) ---
        # Las sesiones de revisión y sus tokens viven sólo aquí, en memoria:
        # un reinicio crea un registro vacío (D4d-6).
        self.sesiones_smart = RegistroSesiones()
        # Sólo las pruebas lo cambian, por un servidor de mentira.
        self.fhir_transporte: httpx.BaseTransport | None = None
        self._almacen_fhir: AlmacenFHIR | None = None

    @property
    def almacen_fhir(self) -> AlmacenFHIR:
        """El almacén FHIR, abierto la primera vez que alguien lo usa."""
        if self._almacen_fhir is None:
            self._almacen_fhir = AlmacenFHIR(self.settings.fhir_almacen_path)
        return self._almacen_fhir

    def _preparar_vocabulario(self) -> None:
        """Carga el vocabulario semilla si la base está vacía.

        Que el sistema sea utilizable recién clonado, sin descargas ni
        licencias, es un requisito y no una comodidad: sin vocabulario el
        validador no puede rechazar nada, y un validador que lo acepta todo
        es peor que no tener validador.
        """
        if not self.settings.autocargar_semilla:
            return
        if self.terminologia.disponible():
            return
        try:
            cargador = VocabularyLoader(self.database)
            n = cargador.cargar_semilla(self.settings.vocabulario_semilla)
            if n:
                logger.info("Vocabulario semilla cargado: %d conceptos", n)
        except Exception:  # noqa: BLE001 — sin vocabulario se arranca igual
            logger.exception("No se pudo cargar el vocabulario semilla")

    def _preparar_tarifario(self) -> None:
        """Carga el tarifario de demostración si no hay ninguno.

        Mismo criterio que con el vocabulario semilla: el circuito debe
        poder recorrerse recién clonado el repositorio. Los importes son
        inventados y el catálogo real lo aporta cada hospital.
        """
        if not self.settings.autocargar_tarifario or self.tarifas.sistemas():
            return
        try:
            Tarifario(self.database).cargar_json(self.settings.tarifario_demo)
        except Exception:  # noqa: BLE001 — sin tarifario se arranca igual
            logger.exception("No se pudo cargar el tarifario de demostración")

    async def cerrar(self) -> None:
        await self.llm.close()
        self.database.cerrar()

    def estado(self) -> dict:
        return {
            "base_datos": {
                "conectada": self.database.disponible,
                "ruta": str(self.database.ruta),
                "error": self.database.error,
                "estadisticas": self.database.estadisticas(),
            },
            "vocabulario": {
                "disponible": self.terminologia.disponible(),
                "sistemas": self.terminologia.sistemas_cargados(),
            },
            "skills": self.skills.listar(),
            "tarifarios": self.tarifas.sistemas(),
        }


def get_context(request: Request) -> AppContext:
    return request.app.state.context
