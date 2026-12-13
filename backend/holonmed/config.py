"""Configuración central de HolonMed.

Todo valor ajustable vive aquí y se lee del entorno (o de `.env`). Ningún
módulo debe leer `os.environ` por su cuenta: así hay un único sitio donde
auditar qué configura el sistema, algo que importa cuando los umbrales que
ajustas son de seguridad clínica.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

RAIZ = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HOLONMED_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- LLM ---------------------------------------------------------
    # Qué protocolo habla el servidor local de modelos:
    #   ollama — API nativa de Ollama (/api/generate).
    #   openai — API compatible con OpenAI (/v1/chat/completions), que
    #            sirven llama.cpp (`llama-server`) y LM Studio.
    # El procesamiento sigue siendo local: ambos hosts son 127.0.0.1.
    llm_backend: Literal["ollama", "openai"] = "ollama"
    ollama_host: str = "http://127.0.0.1:11434"
    openai_host: str = "http://127.0.0.1:8080"
    model_clinical: str = "gemma2:9b"
    model_router: str = "llama3"
    temperature: float = 0.0
    llm_timeout_fast: float = 30.0
    llm_timeout_slow: float = 120.0

    # --- Almacenamiento ----------------------------------------------
    # SQLite embebido: un único archivo, sin servidor. Ciframos el disco,
    # no el motor.
    db_path: Path = RAIZ / "data" / "holonmed.db"

    # --- FHIR (docs/PROPUESTA-FHIR.md) --------------------------------
    # El almacén FHIR propio de HolonMed: otro archivo, separado de la base de
    # trabajo y del expediente. Ahí viven las propuestas y su auditoría.
    fhir_almacen_path: Path = RAIZ / "data" / "fhir_almacen.db"
    # El servidor FHIR del expediente. Sin valor por defecto a propósito: si no
    # está configurado, nada se escribe en ningún expediente (fallo cerrado).
    fhir_expediente_url: str | None = None
    fhir_timeout: float = 15.0

    # --- SMART on FHIR (docs/PROPUESTA-SMART-4d.md) -------------------
    # Cliente público con PKCE (D4d-5): no hay secreto de cliente que guardar.
    # Sin valor por defecto a propósito: si falta cualquiera de los dos, o la
    # URL del expediente, no hay ruta al expediente ni sesión de revisión, y
    # el sistema arranca igual (fallo cerrado).
    smart_client_id: str | None = None
    smart_redirect_uri: str | None = None
    # Margen de reloj, en segundos, para `exp` e `iat` del id_token.
    smart_margen_reloj: int = Field(default=120, ge=0, le=600)
    # Cuántos procesos sirven la API. Lo fija uvicorn (WEB_CONCURRENCY); se lee
    # aquí sólo para negarse: la sesión de revisión vive en la memoria de un
    # proceso, y con más de uno las rutas SMART fallan cerradas.
    procesos_api: int = Field(default=1, ge=1, validation_alias="WEB_CONCURRENCY")

    @property
    def smart_configurado(self) -> bool:
        return bool(
            self.fhir_expediente_url and self.smart_client_id and self.smart_redirect_uri
        )

    # --- Vocabulario --------------------------------------------------
    # El semilla es contenido propio y se carga solo. Cualquier otra
    # terminología se importa con scripts/importar_terminologia.py.
    vocabulario_semilla: Path = RAIZ / "data" / "vocabulario_semilla.json"
    autocargar_semilla: bool = True

    # --- Presentación del protocolo al modelo ------------------------
    # Cómo se le renderiza al modelo el conocimiento estructurado:
    #   minimo    — sólo la prosa. El modelo NO ve los cortes y los inventa.
    #   prosa     — los cortes redactados como texto corrido.
    #   etiquetas — los cortes delimitados en atributos.
    #
    # Medido sobre 3 ejecuciones (docs/VALIDACION.md): 'minimo' inventó el
    # corte en 9 de 15 auditorías; 'prosa' y 'etiquetas' acertaron las 12,
    # sin ninguna invención. Entre esas dos no hubo diferencia medible, así
    # que gana 'prosa' por gastar menos contexto y suprimir menos la
    # extracción.
    formato_protocolo: str = "prosa"

    # --- Quién elige la hipótesis ------------------------------------
    # False: la elige el prompt de triaje y la competencia sólo mide, que
    # es como corría hasta el ciclo 7.
    # True: la elige la competencia abductiva sobre el grafo del paciente.
    #
    # VIENE EN False A PROPÓSITO, y no porque la inversión esté a medias.
    # El diseño pone una precondición que hoy NO está satisfecha: «antes de
    # sustituir el prompt por esa regla hay que saber cuánto se equivoca».
    # Esa cifra la produce `TicRepo.acuerdo_del_triaje()` sobre el
    # histórico, y no hay histórico todavía. Encenderlo sin ella sería
    # cambiar el mecanismo que elige el diagnóstico apoyándose en una
    # intuición, que es exactamente lo que el paso 2 existía para evitar.
    #
    # Apagado NO se pierde la medición: el triaje y la competencia siguen
    # corriendo los dos y `triaje_coincide` se registra en cualquiera de
    # los dos modos. De ahí sale el número que autoriza el cambio.
    #
    # Para encenderlo: HOLONMED_ABDUCCION_DECIDE=true
    abduccion_decide: bool = False

    # --- Facturación --------------------------------------------------
    # Qué catálogo de precios se usa. Cada hospital o aseguradora carga el
    # suyo con scripts/importar_tarifario.py; 'demo' trae importes
    # inventados para que el circuito funcione recién clonado.
    sistema_tarifario: str = "demo"
    tarifario_demo: Path = RAIZ / "data" / "tarifario_demo.json"
    autocargar_tarifario: bool = True

    # --- Umbrales del validador (seguridad clínica) ------------------
    threshold_validated: float = 85.0
    threshold_alert: float = 75.0
    threshold_audit: float = 60.0
    threshold_hint_fuzzy: float = 92.0
    threshold_fuzzy_fallback: float = 92.0

    # --- API ---------------------------------------------------------
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    # Sirve el tutorial en `/tutorial`. Apagado por defecto: la página escribe
    # tics y no debe quedar servida sobre la base de trabajo. Lo enciende
    # `scripts/demo.py`, con una base desechable.
    modo_demo: bool = False

    # --- Rutas -------------------------------------------------------
    skills_dir: Path = RAIZ / "skills"
    # La base de datos definida —fase 1 de Weed— vive declarada, como los
    # protocolos. Un directorio aparte porque son cosas distintas: la skill
    # dice cómo se razona sobre una hipótesis, la base dice qué se averigua
    # siempre, antes de que haya ninguna hipótesis.
    base_dir: Path = RAIZ / "base"
    docs_dir: Path = RAIZ / "generated_docs"

    @property
    def llm_host(self) -> str:
        return self.openai_host if self.llm_backend == "openai" else self.ollama_host

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, v):
        if isinstance(v, str):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
