"""Modelos de dominio de HolonMed.

El vocabulario es deliberado y viene de la teoría que sostiene el sistema:

* **Infón**: el átomo de verdad. Un hallazgo clínico único, normalizado
  contra SNOMED CT y auditado. Si no pasó el validador, sigue siendo un
  infón, pero marcado como ruido: el sistema nunca borra evidencia, la
  clasifica.
* **Holón**: la historia clínica como organismo. No es un formulario que
  se rellena, es un ente que crece absorbiendo infones a lo largo del
  tiempo. Cada consulta es un *tic* que lo hace crecer.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class OrigenTic(str, Enum):
    """Qué proceso produjo un tic.

    En un entorno clínico real la información no llega de un solo sitio: la
    consulta dicta una narrativa, el laboratorio devuelve un informe, la
    farmacia dispensa. Los tres alimentan la misma historia, pero no valen
    lo mismo ni se auditan igual, así que el origen tiene que quedar
    registrado en el dato y no deducirse del contexto.

    Es además la pieza sobre la que se apoyará el multiusuario: cuando haya
    autenticación, el origen saldrá del rol de quien escribe.
    """

    CONSULTA = "consulta"
    LABORATORIO = "laboratorio"
    FARMACIA = "farmacia"
    ENFERMERIA = "enfermeria"
    IMAGEN = "imagen"
    # El paciente es quien más variables conoce sobre su propio cuadro, y
    # hasta ahora no tenía por dónde entrar: los cinco actores de arriba
    # son todos del centro sanitario. Sin esta clave, un dato que trae el
    # enfermo se registra como si lo hubiera producido la consulta, y deja
    # de poder auditarse aparte.
    PACIENTE = "paciente"
    # HolonMed también produce documentos, sobre todo notas clínicas: la
    # síntesis periódica del holón es trabajo suyo, no del clínico.
    #
    # Que sea un actor con nombre propio y no un `OTRO` disfrazado es la
    # condición de la partida doble. Si lo que redacta el sistema entrara
    # bajo el origen de la consulta, los dos libros se habrían fundido en
    # uno y la discrepancia —que es el producto— dejaría de existir.
    #
    # Autor no es firmante. Lo que HolonMed redacta es un borrador hasta
    # que una persona nombrada lo firma, y la epicrisis además sale de la
    # institución. El sistema es minucioso; la responsabilidad es humana.
    HOLONMED = "holonmed"
    # Censo externo (Bundle collection). No asevera por el pipeline: el
    # importador escribe procedencia sin_declarar y marca el tic con esto.
    BITACORA = "bitacora"
    OTRO = "otro"


class TipoNota(str, Enum):
    """Qué clase de documento es un tic.

    Es un eje distinto de `OrigenTic`, y confundirlos era el error. El
    origen dice QUIÉN produjo el dato; el tipo dice QUÉ clase de documento
    es. Un laboratorio y un paciente pueden producir los dos una nota de
    evolución, y una misma consulta produce a veces la base y a veces una
    nota clínica.

    Los tres tipos son las tres primeras fases de Weed, en el orden en que
    ocurren:

    * `BASE` — la historia clínica completa. Weed insiste en que sea
      DEFINIDA y se obtenga siempre, porque la lista de problemas es un
      artefacto de la base: si no se define, la lista depende de dónde se
      formó quien preguntó y de cuántos ingresos hubo anoche.
    * `EVOLUCION` — la nota de evolución. Es el grueso del tráfico y no la
      escribe sólo el médico: un resultado de laboratorio solicitado es
      también una nota de evolución.
    * `CLINICA` — la nota clínica: el holón revelado en un instante. No es
      un documento aparte del holón, es su corte con fecha y firma.
    * `EPICRISIS` — la síntesis que cierra el episodio.

    La primera nota clínica y las intermedias son el MISMO tipo. Su
    diferencia es de posición —una no tiene predecesora— y la posición se
    lee del orden, no del tipo. Meterla aquí sería el mismo error que
    congelar el umbral dentro del nombre de un signo.

    La epicrisis sí es otra cosa, y por dos razones: cierra el episodio en
    vez de cortarlo, y es el único de los cuatro que sale de la institución.
    """

    BASE = "base"
    EVOLUCION = "evolucion"
    CLINICA = "clinica"
    EPICRISIS = "epicrisis"


class Polaridad(str, Enum):
    """Si el hallazgo está presente o consta explícitamente como ausente.

    La distinción no es cosmética: en un razonamiento bayesiano una prueba
    sensible negativa descarta con fuerza, y hasta ahora el sistema tiraba
    esa evidencia. El prompt de extracción decía literalmente «ignora los
    hallazgos negados», así que «lipasa normal» —que es la evidencia más
    potente en contra de una pancreatitis— no llegaba a ninguna parte.

    Hay un tercer caso que NO se representa aquí a propósito: que no conste
    nada. «No consta» no es «ausente». Tratarlos igual produciría falsos
    negativos con toda la confianza del mundo, así que la ausencia de
    mención simplemente no genera infón.
    """

    PRESENTE = "presente"
    AUSENTE = "ausente"


class EstadoInfon(str, Enum):
    """Veredicto del validador de tres capas."""

    VALIDADO = "VALIDADO"  # Ontología y lógica coinciden. Utilizable.
    ALERTA = "ALERTA"  # Acierto ontológico, duda lógica. Requiere ojo humano.
    RUIDO = "RUIDO"  # Descartado. Probable alucinación del modelo.


class SenalInstruccion(BaseModel):
    """Un trozo de la narrativa que le habla al sistema y no del paciente."""

    categoria: str
    fragmento: str = Field(
        description="Coincidencia sobre el texto aplanado: sin acentos y en minúsculas"
    )


class Infon(BaseModel):
    """El átomo de verdad: una afirmación clínica validada y trazable."""

    timestamp: str = Field(default_factory=_now)

    # Procedencia
    texto_origen: str = Field(description="Cita textual de la narrativa original")
    termino_propuesto: str = Field(description="Lo que el LLM extrajo, sin normalizar")

    # Normalización ontológica. El sistema de codificación es explícito
    # porque el vocabulario es intercambiable: puede ser el semilla del
    # proyecto, SNOMED CT si tienes licencia, o cualquier otro importado.
    termino: str = Field(description="Término preferente tras la normalización")
    polaridad: Polaridad = Polaridad.PRESENTE
    procedencia: str = Field(
        default="sin_declarar",
        description=(
            "Quién asevera este infón: 'subjetivo' lo expresó el paciente, "
            "'objetivo' lo observó el clínico o lo midió quien informa, "
            "'derivado' no lo aseveró nadie y se sigue de otros infones. "
            "Lo que clasifica es quién asevera, no el instrumento: una "
            "glucemia que el paciente refiere es subjetiva. 'sin_declarar' "
            "es el defecto: nadie lo dijo, y no se supone."
        ),
    )
    codigo: str | None = None
    sistema: str | None = Field(
        default=None, description="'holonmed' | 'snomed' | 'hpo' | …"
    )
    concepto_id: int | None = Field(
        default=None, description="Clave interna del concepto en el grafo"
    )
    cie10_code: str | None = None
    linaje_clinico: str | None = Field(
        default=None, description="Concepto padre en la jerarquía del grafo"
    )

    # Derivación: un infón de nivel 2 no se cita de la narrativa sino que
    # se deduce de otros infones mediante criterios de clasificación.
    derivado_de: list[str] = Field(
        default_factory=list,
        description="Términos que satisfacen los criterios, si es derivado",
    )
    criterio: str | None = Field(
        default=None, description="Criterio de clasificación que lo produjo"
    )

    # Veredicto y trazabilidad
    estado: EstadoInfon = EstadoInfon.RUIDO
    confianza: float = 0.0
    score_ontologico: float = 0.0
    score_logico: float = 0.0
    razon_auditoria: str = "No evaluado"
    origen_skill: str = "general_triage"

    # --- Potencia y acto ---------------------------------------------
    # Separado de `estado` a propósito. `estado` es el veredicto del
    # validador de tres capas —juicio de la máquina, con su traza y su
    # score—; esto es la ratificación humana. Fundirlos haría que
    # «validado» significara dos cosas distintas según quién leyera.
    acto: str | None = Field(
        default=None,
        description="'aceptado' | 'corregido' | 'rechazado'. `None` = potencial.",
    )
    actualizado_por: str | None = Field(
        default=None,
        description=(
            "Nombre de quien lo ratificó. El contrato exige aprobación humana "
            "nombrada: «alguien lo validó» no se puede auditar."
        ),
    )
    actualizado_en: str | None = None
    correccion: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Qué cambió al corregirlo: {campo: [antes, después]}. Es la materia "
            "prima de la tasa de corrección, que es la medida de cuánto se "
            "equivoca el sistema."
        ),
    )

    @property
    def es_valido(self) -> bool:
        """El validador de tres capas lo confirmó. NO es una ratificación."""
        return self.estado == EstadoInfon.VALIDADO

    @property
    def es_real(self) -> bool:
        """Un humano lo actualizó. Lo demás es potencia, por bien validada que esté."""
        return self.acto in ("aceptado", "corregido")

    # --- Serendipia ---------------------------------------------------
    # Un resultado que nadie pidió no es prueba de la hipótesis activa:
    # nadie lo eligió para ponerla a prueba. Abre un problema, que es otra
    # cosa. `False` es el defecto y el caso de todo lo escrito hasta hoy.
    abre_problema: bool = Field(
        default=False,
        description=(
            "Llegó sin orden que lo pidiera. Entra en la historia y en la "
            "lista de problemas, pero no cuenta como evidencia."
        ),
    )
    responde_a: str | None = Field(
        default=None, description="La orden a la que responde, si responde a alguna."
    )

    # --- Magnitud cuantitativa (Ciclo 11) ----------------------------
    valor: float | None = Field(
        default=None,
        description="Valor numérico medido cuando el hallazgo es cuantitativo.",
    )
    unidad: str | None = Field(
        default=None,
        description="Unidad en la que se expresó el valor medido.",
    )
    fecha_clinica: str | None = Field(
        default=None,
        description=(
            "Fecha clínica del dato, si consta. NULL cuando la fuente no la "
            "trae: no es el instante en que se importó y no se inventa."
        ),
    )
    valor_texto: str | None = Field(
        default=None,
        description="Valor no numérico. No se convierte a número.",
    )
    poblacion: str | None = Field(
        default=None,
        description="Estrato clínico o analítico declarado para el hallazgo.",
    )

    @property
    def confirma(self) -> bool:
        """Un hallazgo validado y presente. El que suma en la inferencia.

        Un hallazgo serendípico queda fuera, y no por desconfianza: contar
        como prueba de una hipótesis un dato recogido para otra cosa —o
        para nada— sería inflar el numerador de Bayes con evidencia que
        nadie eligió. Sigue en la historia y en la lista de problemas.
        """
        return (
            self.es_valido
            and self.polaridad is Polaridad.PRESENTE
            and not self.abre_problema
        )

    @property
    def descarta(self) -> bool:
        """Una ausencia documentada y validada. La que resta."""
        return self.es_valido and self.polaridad is Polaridad.AUSENTE

    @property
    def es_facturable(self) -> bool:
        """Un infón sólo sirve para facturar si está validado y mapea a CIE-10."""
        return self.es_valido and bool(self.cie10_code)


class EvidenciaAplicada(BaseModel):
    """Un hallazgo que movió la probabilidad, con su LR como número.

    Es lo mismo que una línea de `evidencia_utilizada`, sin pasar por texto.
    Existe para que un consumidor que necesita el LR —el adaptador FHIR, que
    lo lista por elemento de `basis`— no tenga que leerlo de una frase: un
    formato que cambia rompería el parseo en silencio.
    """

    termino: str
    codigo: str | None = None
    sistema: str | None = None
    polaridad: Polaridad
    lr: float
    signo: str = Field(description="El signo del protocolo por el que contó")
    valor: float | None = None
    unidad: str | None = None
    timestamp: str


class InferenciaBayesiana(BaseModel):
    """Salida del motor abductivo: una hipótesis con su razonamiento visible."""

    diagnostico: str
    probabilidad_porcentaje: float
    probabilidad_previa: float
    traza_logica: list[str] = Field(
        default_factory=list, description="Cómo se construyó la probabilidad a priori"
    )
    evidencia_utilizada: list[str] = Field(
        default_factory=list, description="Qué infones movieron la aguja y cuánto"
    )
    evidencia_aplicada: list[EvidenciaAplicada] = Field(
        default_factory=list,
        description="Lo mismo que `evidencia_utilizada`, estructurado",
    )

    @property
    def veredicto(self) -> str:
        # Una probabilidad que sólo viene del a priori no es una conclusión:
        # sin ningún hallazgo con LR que la haya movido, por alta que sea,
        # no se declara PROBABLE ni confirmada.
        if not self.evidencia_utilizada:
            return "BAJA_SOSPECHA"
        if self.probabilidad_porcentaje > 90:
            return "HIPOTESIS_CONFIRMADA"
        if self.probabilidad_porcentaje > 50:
            return "PROBABLE"
        return "BAJA_SOSPECHA"


class Veto(BaseModel):
    """Un corte duro: la hipótesis no se evalúa, se retira.

    No es una probabilidad baja, es una imposibilidad. Un paciente
    apendicectomizado no tiene poca probabilidad de apendicitis: tiene
    cero, y ninguna evidencia futura la actualiza. Por eso no puede
    expresarse como un likelihood ratio —un cociente de 0.001 deja una
    probabilidad pequeña pero distinta de cero— y necesita mecanismo
    propio.

    Se retira **con su motivo visible**, nunca en silencio: el sistema
    clasifica evidencia, no la borra, y el próximo clínico que lea el caso
    no debería tener que rehacer el razonamiento.
    """

    tipo: str = Field(description="'exclusion_absoluta' | 'tope_banderas'")
    motivo: str
    termino: str | None = None
    hipotesis: str = ""


class VeredictoDeclarado(BaseModel):
    """El conteo del criterio publicado: apoyos contra banderas rojas.

    Es el estándar reproducible —para eso lo escribe un panel— y se lee
    junto a la probabilidad y a Φ **sin fundirse con ellas**. Cuando el
    criterio contado y la aritmética discrepan, esa discrepancia es
    información clínica; reconciliarlas en un número la destruiría.
    """

    nivel: str | None = Field(default=None, description="El grado alcanzado, si alguno")
    apoyos: list[str] = Field(default_factory=list)
    banderas_rojas: list[str] = Field(default_factory=list)
    veto: Veto | None = None
    fuente: str = ""
    traza: list[str] = Field(default_factory=list)

    @property
    def sostiene(self) -> bool:
        return self.veto is None and self.nivel is not None


class EstadoDimension(str, Enum):
    """Qué hace el registro en una dimensión del espacio de hallazgos."""

    CONCUERDA = "concuerda"  # el registro dice lo que la hipótesis exige
    CONTRADICE = "contradice"  # el registro dice lo contrario
    SIN_MEDIR = "sin_medir"  # nadie lo ha mirado: no es ausencia, es vacío
    NO_SIMBOLIZADO = "no_simbolizado"  # hallazgo real que la hipótesis no explica


class VeredictoSemiotico(str, Enum):
    """Lectura del coeficiente de acoplamiento en bandas.

    Las bandas son presentación; la métrica es Φ, que es continuo. Se
    nombran para que el clínico no tenga que interpretar un decimal a
    solas, nunca para sustituirlo.
    """

    ARMONIA = "ARMONIA"  # la creencia es operable
    ACOPLAMIENTO_PARCIAL = "ACOPLAMIENTO_PARCIAL"  # encaja, pero queda por mirar
    INERCIA = "INERCIA"  # ortogonal: no toca este caso
    FRICCION = "FRICCION"  # el contexto empieza a disentir
    DESARMONIA = "DESARMONIA"  # el contexto la contradice


class ComponenteAcoplamiento(BaseModel):
    """Una dimensión del espacio, con lo que la hipótesis exige y lo que hay.

    Es la unidad de auditoría de Φ: un clínico puede recorrer la lista y
    discrepar de una línea concreta, igual que puede hacerlo con la traza
    bayesiana. Una métrica de armonía que no se pudiera impugnar punto por
    punto sería justamente el tipo de argumento que la métrica existe para
    detectar.
    """

    dimension: str
    rol: str = "apoyo"
    esperado: float = Field(description="hᵢ: ln(LR+) que exige el caso de libro")
    observado: float = Field(description="eᵢ: peso de evidencia que aporta el registro")
    estado: EstadoDimension
    detalle: str = ""
    infon: str | None = None
    confianza: float = 0.0

    @property
    def contribucion(self) -> float:
        """Lo que esta dimensión aporta al producto escalar h·e."""
        return round(self.esperado * self.observado, 4)


class Acoplamiento(BaseModel):
    """Coeficiente de Acoplamiento (Φ): armonía entre la hipótesis y el contexto.

    Φ ∈ [−1, +1] es el coseno del ángulo entre el caso de libro y el caso
    real en el espacio del peso de evidencia, atenuado por el anclaje α.
    Nunca modifica la `InferenciaBayesiana`: se lee junto a ella.
    """

    phi: float = Field(description="Φ ∈ [−1, +1]. Armonía con el contexto.")
    coseno: float = Field(description="cos(h,e) antes de aplicar el anclaje")
    phi_categorico: float | None = Field(
        default=None,
        description=(
            "Φ sobre TODOS los signos declarados, con peso ±1 en vez de ln(LR). "
            "Es la única lectura posible cuando el protocolo declara categorías y "
            "no cocientes, que es el caso de casi todos los criterios publicados."
        ),
    )
    coseno_categorico: float | None = Field(
        default=None,
        description=(
            "Φ categórico ANTES de α: el término homólogo de `coseno`, y el "
            "único que sirve para ordenar candidatas. `phi_categorico` ya lleva "
            "α dentro, así que ordenar por él ordena por calidad documental."
        ),
    )
    dimensiones_categoricas: int = 0

    # Los tres factores del coseno. No son cálculo nuevo: son `coseno`
    # partido, y su producto lo reconstruye. Se informan y NUNCA se
    # aplican — multiplicarlos otra vez contaría dos veces algo que ya
    # está dentro. Valen None cuando su definición no existe para este
    # caso, que no es lo mismo que valer cero.
    direccion: float | None = Field(
        default=None,
        description=(
            "cos(h_S, e_S): si lo que se ha mirado concuerda con la hipótesis. "
            "None cuando no se ha mirado ninguna dimensión declarada."
        ),
    )
    cobertura: float | None = Field(
        default=None,
        description=(
            "‖h_S‖²/‖h‖²: qué fracción de lo que la hipótesis AFIRMA se ha "
            "puesto a prueba. Es del lado h. None si el protocolo no declara LR."
        ),
    )
    explicacion: float | None = Field(
        default=None,
        description=(
            "‖e_S‖²/‖e‖²: qué fracción de lo que el paciente TIENE cae dentro "
            "de las dimensiones que la hipótesis declara. Es del lado e, y es "
            "el factor que cobra el resto no simbolizado. None si no hay "
            "vector observado."
        ),
    )

    # Los mismos tres, sobre la lectura de pesos unitarios. Su producto
    # reconstruye `coseno_categorico`, no `phi_categorico`.
    direccion_categorica: float | None = Field(
        default=None, description="Σeᵢ/m: de lo mirado, cuánto concuerda"
    )
    cobertura_categorica: float | None = Field(
        default=None, description="m/D: de lo declarado, cuánto se ha mirado"
    )
    explicacion_categorica: float | None = Field(
        default=None, description="m/(m+r): del registro, cuánto cae dentro"
    )

    anclaje: float = Field(description="α ∈ [0,1]: sujeción del argumento a lo medido")
    hipotesis: str

    veredicto: VeredictoSemiotico
    cuadrante: str = Field(description="Lectura conjunta de la probabilidad y Φ")

    componentes: list[ComponenteAcoplamiento] = Field(default_factory=list)
    resto_no_simbolizado: list[str] = Field(
        default_factory=list,
        description="Hallazgos validados que la hipótesis no explica",
    )
    indagacion: list[str] = Field(
        default_factory=list, description="Hacia dónde apunta la duda"
    )
    anclaje_detalle: dict[str, float] = Field(default_factory=dict)
    traza: list[str] = Field(default_factory=list)

    @property
    def peso_evidencia_declarado(self) -> float:
        """Σ eᵢ sobre las dimensiones que el protocolo declara.

        Ésta —y no la suma sobre el vector completo— es la cantidad que
        iguala `ln(odds posterior / odds previo)` del motor bayesiano. El
        resto no simbolizado queda fuera a propósito: su peso es una
        convención de este módulo, un número que Bayes nunca vio y con el
        que nunca operó.

        Existe como propiedad, y no como una suma escrita en el test, para
        que la invariante tenga un nombre en el código. Quien mañana
        cambie la escala del residuo verá que esta propiedad la excluye
        explícitamente, en vez de descubrir por sorpresa que rompió una
        identidad que sólo vivía en la documentación.
        """
        return sum(
            c.observado
            for c in self.componentes
            if c.estado is not EstadoDimension.NO_SIMBOLIZADO
        )

    @property
    def phi_legible(self) -> float:
        """El Φ que este protocolo permite leer de verdad.

        `phi` es la lectura ponderada, y para un protocolo que declara
        categorías y no cocientes vale 0 porque no hay vector que
        proyectar. Ese 0 no dice «ortogonal»: dice «aquí no se mide así».
        Las bandas ya lo saben —leen el categórico cuando la ponderada no
        existe— pero lo hacían con una variable local de `medir`, de modo
        que ninguna propiedad del modelo podía hacer lo mismo.

        El discriminante es `cobertura is None`, que es el que la
        competencia abductiva ya usa para decidir en qué unidad compara:
        vale None exactamente cuando el protocolo no declara ni un
        likelihood ratio.
        """
        if self.cobertura is None and self.phi_categorico is not None:
            return self.phi_categorico
        return self.phi

    @property
    def duda(self) -> bool:
        """Hay duda cuando la creencia ha perdido su armonía con el contexto.

        No es un umbral cosmético: por debajo del acoplamiento mínimo la
        hipótesis ha dejado de funcionar como regla de acción fiable, y eso
        es exactamente lo que debe reabrir la indagación.

        Se lee sobre `phi_legible` y no sobre `phi`. Sobre `phi` esta
        propiedad **mentía en la mayoría del índice**: un protocolo
        categórico con tres signos a favor de cuatro daba `veredicto =
        ARMONIA` y `duda = True` a la vez, que es una contradicción
        literal. Es el modo de fallo de `4421fa1` repetido en la propiedad
        que las bandas ya habían aprendido a evitar — y la razón de que
        nadie pudiera consumirla: MDS, Atlanta, Duke y ACR/EULAR declaran
        categorías, así que la duda saltaba siempre justo donde más
        importa.

        El 0.20 está escrito aquí y en `UMBRAL_ACOPLAMIENTO`. La
        duplicación no es un descuido: `models` no importa de `core`, para
        no cerrar un ciclo de importación. Lo que impide que se separen es
        `test_la_duda_usa_el_mismo_umbral_que_la_banda`, que compara los
        dos números.
        """
        return self.phi_legible < 0.20


class CausaDeLaDuda(str, Enum):
    """De qué clase es la duda, según qué factor de cos(h,e) la produjo.

    No son tres intensidades de lo mismo: son tres situaciones clínicas
    distintas, y cada una se resuelve por un camino distinto. Poder
    nombrarlas es lo que se ganó al partir el coseno en tres — el número
    fundido dice que la creencia no funciona y no dice por qué.
    """

    DIRECCION = "direccion"  # lo que se miró disiente: cambiar de hipótesis
    COBERTURA = "cobertura"  # casi nada se ha puesto a prueba: indagar
    EXPLICACION = "explicacion"  # no explica al paciente: volver a la abducción


class SinCandidatas(str, Enum):
    """Por qué el grafo no propuso ninguna hipótesis.

    Las tres salían por el mismo `return` y llegaban como el mismo `None`,
    y no son la misma situación ni se arreglan por el mismo sitio. Es la
    quinta vez que este repositorio encuentra la misma forma —`SIN_MEDIR`,
    `sin_ubicar`, `triaje_coincide`, `umbral_cumplido`— un None con dos
    sentidos dentro y el grave escondido en él.

    La tercera es la única que no es un diagnóstico del sistema sino un
    encargo: dice que este paciente tiene hallazgos que el catálogo no
    cubre, y nombra cuáles. Colapsada con las otras, la señal que manda a
    escribir un protocolo nuevo se lee igual que la que dice que el
    vocabulario se quedó corto.
    """

    NADA_VALIDADO = "nada_validado"
    """No se validó ni un hallazgo. La abducción no tuvo de qué partir.

    Es más fuerte que Φ=0, porque Φ=0 sale también con un protocolo sin
    cocientes o con uno irrelevante, y esto no sale por ninguna otra
    razón. Un tic que no valida nada y aun así produce algo con forma de
    diagnóstico es la alarma del tic.
    """

    SIN_CODIFICAR = "sin_codificar"
    """Hay hallazgos validados, pero el grafo no tiene por dónde empezar.

    O ninguno llegó con `concepto_id`, o los que llegaron no tienen
    cobertura en el grafo. Es un fallo del vocabulario, no del catálogo:
    el paciente sí dijo cosas y el sistema no supo codificarlas.
    """

    CATALOGO_NO_CUBRE = "catalogo_no_cubre"
    """Hay conceptos y ningún protocolo los cubre. **Es un encargo.**

    No dice que el sistema fallara: dice qué protocolo falta por escribir,
    y `conceptos_no_cubiertos` nombra cuáles. Es la señal de producto de
    las tres, y la que el ACV habría dado si la validación hubiera
    funcionado.
    """


class TrayectoriaDeLaCreencia(str, Enum):
    """Si la creencia se rompió o si nunca llegó a arraigar.

    Un Φ bajo hoy no dice cuál de las dos es, y no son la misma
    situación clínica. Peirce habla de la creencia **establecida** que la
    experiencia desbarata: eso es `SE_ROMPIO`, y significa que algo nuevo
    entró en el registro y dejó de encajar. `NUNCA_ARRAIGO` es una
    hipótesis que se viene midiendo y nunca funcionó — la indagación no
    se reabre, es que sigue abierta.

    No hay un tercer valor para «no hay tic anterior»: eso es `None`, y
    es la misma distinción que `medir` hace al devolver None en vez de un
    Φ de 0. Un enum que dijera «estable» sobre un primer tic afirmaría
    una trayectoria que nadie ha medido.
    """

    SE_ROMPIO = "se_rompio"  # venía por encima del mínimo y cayó
    NUNCA_ARRAIGO = "nunca_arraigo"  # ya estaba por debajo la vez anterior


class ReaperturaDeIndagacion(BaseModel):
    """Lo que la duda abre cuando la creencia deja de ser operable.

    Peirce cierra el ciclo aquí: la creencia falsa genera duda y por eso
    motiva nueva indagación. Hasta ahora `Acoplamiento.duda` existía y
    nadie la leía, de modo que el sistema calculaba que su hipótesis había
    dejado de funcionar y seguía adelante sin decirlo.

    No decide nada ni retira la hipótesis: eso es el veto, y es otra cosa.
    Dice que el argumento dejó de sostenerse, de qué clase es el fallo, y
    hacia dónde mirar.
    """

    hipotesis: str
    phi: float = Field(description="El Φ legible que quedó bajo el mínimo")
    causa: CausaDeLaDuda | None = Field(
        default=None,
        description=(
            "None cuando no hay ningún factor definido con el que responder: "
            "no es que ninguno falle, es que no hay con qué preguntarlo."
        ),
    )
    motivo: str = ""
    preguntas: list[str] = Field(
        default_factory=list,
        description="Hacia dónde indagar, heredado de `Acoplamiento.indagacion`",
    )
    alternativa: str | None = Field(
        default=None,
        description=(
            "La hipótesis que la competencia abductiva prefiere, si difiere de "
            "la que se estaba usando. Es la vuelta a la abducción hecha número."
        ),
    )

    # dΦ/dt: la fase 3. Sin esto la duda es una foto; con esto es un
    # movimiento, y el movimiento es lo que Peirce llama duda.
    phi_previo: float | None = Field(
        default=None,
        description=(
            "El Φ legible que esta misma hipótesis dio la última vez que se "
            "midió sobre este paciente. None si nunca se midió antes."
        ),
    )
    trayectoria: TrayectoriaDeLaCreencia | None = Field(
        default=None,
        description=(
            "None cuando no hay tic anterior con esta hipótesis: no es que la "
            "creencia esté estable, es que no hay con qué compararla."
        ),
    )

    traza: list[str] = Field(default_factory=list)


class CandidataAbductiva(BaseModel):
    """Un protocolo que compitió por explicar a este paciente, y con qué.

    La competencia **no decide nada todavía**: corre en paralelo al triaje
    para medir cuánto se equivoca el prompt antes de sustituirlo por nada.
    Las perdedoras se guardan a propósito — «se consideró diverticulitis y
    sacó 0.25» *es* la traza de auditoría, y sin ella el sistema mostraría
    una conclusión sin decir contra qué compitió.
    """

    skill: str
    clave: float | None = Field(
        default=None,
        description=(
            "El coseno por el que se ordena: el ponderado si el protocolo "
            "declara cocientes, el categórico si no. Los dos leen en la misma "
            "unidad, así que se comparan sin traducir."
        ),
    )
    lectura: str = Field(
        default="ponderada", description="De cuál de las dos salió `clave`"
    )
    anclaje: float = 0.0
    cobertura: float | None = None
    explicacion: float | None = None

    vetada: bool = False
    motivo_veto: str | None = None
    admitida: bool = Field(
        default=False, description="Ni vetada ni con α = 0: compite de verdad"
    )


class PropuestaPromocion(BaseModel):
    """Una prueba que la tupla propone pedir, con `solicitante = promocion`.

    No es una orden: es un borrador que entra por el mismo portón
    proponer/autorizar que el resto de las órdenes, y ninguna propuesta se
    convierte en orden sin la firma de una persona. Nace cuando la prueba
    sensible consta a favor y falta la específica — SnNOut ya no descartó,
    así que el paso siguiente es SpPIn.
    """

    termino: str
    codigo: str | None = None
    sistema: str | None = None
    rol: str = "prueba_especifica"
    solicitante: str = "promocion"
    motivo: str = ""


class Promocion(BaseModel):
    """¿Sigue siendo un problema, o ya es un diagnóstico?

    La cuarta pregunta, y ninguna de las otras tres la responde. Se lee junto
    a ellas y por separado: una probabilidad alta con la tupla incompleta es
    información clínica —dice que falta una prueba, no que falte evidencia— y
    fundirlas la destruiría.

    LA TUPLA COMO CONTROL DE FLUJO
    ------------------------------
    SnNOut y SpPIn no son sólo una compuerta de promoción: dicen qué hacer a
    continuación.

    * **Sensible negativa** — descarta ESA hipótesis. No se pide la
      específica: sería pedir una prueba confirmatoria para una línea que la
      prueba de descarte ya cerró. El paciente sigue con su problema, así que
      vuelve a la abducción (`vuelve_a_abduccion = True`).
    * **Sensible positiva** — no confirma. Si falta la específica, la propone
      con `solicitante = promocion` y su motivo, para que pase por el portón
      proponer/autorizar.
    """

    hipotesis: str
    promueve: bool

    exigido: dict[str, int] = Field(
        default_factory=dict, description="Cuántos de cada rol pide la tupla"
    )
    cumplido: dict[str, int] = Field(default_factory=dict)
    terminos: dict[str, list[str]] = Field(
        default_factory=dict, description="Qué hallazgo satisface cada rol"
    )
    faltan: dict[str, int] = Field(
        default_factory=dict, description="Lo que impide promover, por rol"
    )

    # Control de flujo (Ciclo 12): qué cerró la sensible negativa y qué
    # abre la sensible positiva cuando falta la específica.
    sensible_negativa: list[str] = Field(
        default_factory=list,
        description=(
            "Pruebas sensibles que constan en contra. Cierran esta línea y "
            "mandan de vuelta a la abducción sin pedir la específica."
        ),
    )
    vuelve_a_abduccion: bool = Field(
        default=False,
        description=(
            "True cuando una prueba sensible documentada negativa descarta "
            "esta línea: no cierra la indagación, cierra esta hipótesis y "
            "abre otra."
        ),
    )
    propuestas: list[PropuestaPromocion] = Field(
        default_factory=list,
        description=(
            "Pruebas específicas propuestas cuando la sensible es positiva y "
            "falta confirmar. No son órdenes hasta que alguien las firma."
        ),
    )

    umbral_postest: float | None = None
    probabilidad: float | None = None
    # None cuando el protocolo no declara umbral: no es «no lo cumple», es
    # que no hay umbral que cumplir.
    umbral_cumplido: bool | None = None

    fuente: str = ""
    traza: list[str] = Field(default_factory=list)

    @property
    def se_queda_como_problema(self) -> bool:
        """Lo que ocurre cuando la tupla no se completa, dicho con su nombre."""
        return not self.promueve


class ProblemaAgrupado(BaseModel):
    """Un problema clínico emparejado con un criterio diagnóstico consensuado."""

    termino: str
    codigo: str | None = None
    criterio_nombre: str
    rol: str = "apoyo"
    lr_positivo: float | None = None
    lr_negativo: float | None = None
    ref_pmid: str | None = None


class AgrupacionDiagnostica(BaseModel):
    """Agrupación de problemas bajo una construcción ontológica por consenso de expertos."""

    condicion_id: str = Field(description="Identificador de la condición (HM:xxxx)")
    condicion_nombre: str = Field(description="Nombre preferente de la condición")
    skill_nombre: str | None = Field(
        default=None, description="Protocolo asociado si existe"
    )
    consenso_nombre: str = Field(description="Nombre del criterio o escala de consenso")
    fuente: str = Field(description="Cita bibliográfica del consenso")
    pmid: str | None = Field(
        default=None, description="Identificador PubMed (PMID) del consenso"
    )
    tipo_criterio: str = Field(
        description="clasificacion | nucleo | escala | regla | tupla"
    )
    problemas_agrupados: list[ProblemaAgrupado] = Field(default_factory=list)
    criterios_satisfechos: list[str] = Field(default_factory=list)
    criterios_requeridos: int = 0
    criterios_pendientes: list[str] = Field(default_factory=list)
    cumplido: bool = False
    estado: str = "SOSPECHA"  # CUMPLIDO | PARCIAL | SOSPECHA
    score: float = 0.0
    explicacion: str = ""


class ProblemaEvolucion(BaseModel):
    """Un problema dentro de la nota de evolución.

    No tiene campos de análisis ni de plan, a propósito: los escribe el
    profesional y el sistema no tiene dónde ponerlos.
    """

    numero: int | None = Field(
        default=None,
        description="El de la lista de problemas. `None` si no está en ella.",
    )
    termino: str
    codigo: str | None = None
    subjetivo: list[str] = Field(default_factory=list)
    objetivo: list[str] = Field(default_factory=list)
    sin_clasificar: list[str] = Field(default_factory=list)
    derivado: list[str] = Field(default_factory=list)


class NegativoDocumentado(BaseModel):
    """Una ausencia validada. Es dato de la nota, no un problema."""

    termino: str
    cita: str
    procedencia: str = "sin_declarar"


class HallazgoFueraDeNota(BaseModel):
    """Lo que no entra en la nota y aun así tiene que verse."""

    termino: str
    cita: str
    estado: str


class NotaEvolucion(BaseModel):
    """La evolución SOAP por problema de un tic. Un borrador sin firma."""

    avisos: list[str] = Field(
        default_factory=list,
        description=(
            "Lo que cambia cómo se lee la nota. Va dentro de ella para que "
            "ninguna vista la enseñe sin el aviso."
        ),
    )
    problemas: list[ProblemaEvolucion] = Field(default_factory=list)
    negativos: list[NegativoDocumentado] = Field(default_factory=list)
    fuera_de_la_nota: list[HallazgoFueraDeNota] = Field(default_factory=list)
    texto: str = ""


class ResultadoTic(BaseModel):
    """Todo lo que produce un único ciclo de procesamiento (un *tic*)."""

    tic_id: str | None = None
    timestamp: str = Field(default_factory=_now)
    paciente_id: str
    texto_original: str

    origen: OrigenTic = OrigenTic.CONSULTA
    tipo: TipoNota = Field(
        default=TipoNota.EVOLUCION,
        description="Qué clase de documento es. Por defecto, nota de evolución.",
    )
    episodio_id: str | None = Field(
        default=None,
        description=(
            "El episodio al que pertenece. `None` en los tics anteriores a que "
            "existieran los episodios, y ahí se lee como «sin episodio "
            "declarado»: no se les inventa uno, porque agruparlos afirmaría "
            "que pertenecieron al mismo ingreso y nadie lo sabe."
        ),
    )
    ordinal_clinica: int | None = Field(
        default=None,
        description=(
            "El «2» de clínica-2. Lo asigna el almacén al escribirla, no quien "
            "la redacta: si dos sitios lo calcularan, un día diferirían."
        ),
    )
    actor: str | None = Field(
        default=None,
        description="Quién asertó estos datos. Sin autenticación es informativo.",
    )

    skill_activa: str
    skill_version: str | None = Field(
        default=None,
        description=(
            "La versión del protocolo que corrió, junto a su nombre. Es lo que "
            "convierte recomputar en auditar: sin ella, volver a pasar los "
            "infones de aquel día por el protocolo de hoy responde a otra "
            "pregunta que la que se quería hacer."
        ),
    )
    resumen: str = ""
    # Texto imperativo dirigido al sistema, detectado sin modelo en
    # `core/entrada_no_confiable.py`. Con una sola señal el tic no valida
    # nada. Vacío NO significa que el texto sea confiable.
    instrucciones_detectadas: list[SenalInstruccion] = Field(default_factory=list)
    # La nota de evolución se arma después de guardar, cuando la lista de
    # problemas ya puede numerar. `resumen` es texto libre del modelo y no
    # forma parte de ella.
    evolucion: NotaEvolucion | None = None
    infones: list[Infon] = Field(default_factory=list)
    # `Any` para no importar de core y crear un ciclo; en la práctica es
    # un ResultadoClasificacion.
    clasificacion: Any | None = None
    inferencia: InferenciaBayesiana | None = None
    # Segundo eje, independiente de la probabilidad: cuánto armoniza la
    # hipótesis con el resto del paciente. Se lee junto a `inferencia`,
    # nunca en lugar de ella.
    acoplamiento: Acoplamiento | None = None
    # El criterio publicado, contado. Se lee junto a `inferencia` y
    # `acoplamiento`, nunca fundido con ellos.
    veredicto_declarado: VeredictoDeclarado | None = None
    # Cuarta pregunta: si pasa de problema a diagnóstico, y qué pide a
    # continuación cuando la sensible es positiva o qué cierra cuando es
    # negativa.
    promocion: Promocion | None = None

    # La competencia abductiva, que hoy sólo MIDE. El protocolo que se usa
    # sigue siendo `skill_activa`, elegido por el prompt de triaje; esto
    # registra cuál habría elegido el grafo y si coinciden.
    competencia: list[CandidataAbductiva] = Field(default_factory=list)
    ganadora_abductiva: str | None = None
    triaje_coincide: bool | None = Field(
        default=None,
        description="None si no hubo competencia con la que comparar",
    )
    # TERCER ESTADO DEL MISMO EJE, y el grave.
    #
    # `triaje_coincide` a False dice que el grafo prefirió OTRA de las que
    # propuso: una discrepancia entre dos hipótesis que ambas venían a
    # cuento. Esto dice algo peor —que el grafo no propuso siquiera la que
    # el triaje eligió—, y hasta ahora los dos se contaban igual.
    #
    # Sólo MIDE. No cambia qué protocolo se usa.
    # Por qué el grafo no propuso nada, cuando no propuso nada. `None`
    # significa que SÍ propuso: la ausencia de causa es la presencia de
    # candidatas, y no un cuarto estado mudo.
    sin_candidatas: SinCandidatas | None = None
    conceptos_no_cubiertos: list[str] = Field(
        default_factory=list,
        description=(
            "Sólo con CATALOGO_NO_CUBRE: los conceptos validados que ningún "
            "protocolo del catálogo cubre. Es lo que convierte la causa en un "
            "encargo concreto en vez de en un aviso."
        ),
    )
    # Lo que eligió el prompt de triaje, aparte de `skill_activa`: con
    # `abduccion_decide` la competencia puede sustituir al protocolo activo, y
    # entonces el mensaje «el triaje eligió fuera del grafo» necesita nombrar
    # lo que eligió el triaje, no la ganadora.
    skill_triaje: str | None = None
    triaje_en_candidatas: bool | None = Field(
        default=None,
        description=(
            "Si el protocolo que eligió el triaje estaba entre las candidatas "
            "que el grafo propuso. False es el estado grave: el grafo no lo "
            "propuso siquiera. None cuando el grafo no propuso ninguna."
        ),
    )
    # El cierre del bucle: qué abre la duda cuando Φ dice que la creencia
    # dejó de ser operable. None cuando no hay duda que reabrir.
    reapertura: ReaperturaDeIndagacion | None = None

    todas_vetadas: str | None = Field(
        default=None,
        description=(
            "Se rellena cuando el grafo propuso candidatas y el veto las retiró "
            "TODAS. No es «no encontré hipótesis»: es que todo lo que este "
            "paciente sugiere es estructuralmente imposible, y eso o pide "
            "ampliar el ámbito o dice que los antecedentes están mal."
        ),
    )

    aviso_competencia: str | None = Field(
        default=None,
        description=(
            "Se dice en voz alta cuando la de mayor coseno quedó fuera por α: "
            "«encaja mejor y no puedo usarla porque su protocolo no cita». Si "
            "la compuerta actúa callada, el sistema trata otra cosa."
        ),
    )

    aviso_protocolo: str | None = Field(
        default=None,
        description=(
            "Se rellena cuando un protocolo de este tic declara mal una "
            "inclusión entre signos. Con él no se calculan probabilidad, "
            "veredicto, promoción ni Φ: su ausencia NO dice que no haya "
            "evidencia ni exclusiones. None si todos están bien declarados."
        ),
    )

    # --- Triaje determinista por criterios ontológicos (medsemiotics-db) ---
    aviso_triaje: str | None = Field(
        default=None,
        description=(
            "Se rellena cuando el triaje se detuvo, con el motivo. Entonces "
            "`agrupaciones_triage` vacía NO dice que ningún criterio se "
            "cumpla, sino que no se pudo mirar. None si el triaje corrió."
        ),
    )
    agrupaciones_triage: list[AgrupacionDiagnostica] = Field(
        default_factory=list,
        description=(
            "Agrupaciones diagnósticas de la lista de problemas del paciente "
            "evaluadas contra criterios ontológicos consensuados (Atlanta, MDS, "
            "Centor, etc.) procedentes de medsemiotics-db y sustentadas en PMID."
        ),
    )

    @property
    def infones_validados(self) -> list[Infon]:
        return [i for i in self.infones if i.es_valido]

    @property
    def infones_descartados(self) -> list[Infon]:
        return [i for i in self.infones if i.estado == EstadoInfon.RUIDO]


class HolonPaciente(BaseModel):
    """La historia clínica como organismo digital que crece por absorción."""

    paciente_id: str
    nombre: str = "Paciente"
    edad: int | None = None
    sexo: str | None = None
    telefono: str | None = None
    antecedentes: str = ""

    linea_tiempo: list[Infon] = Field(default_factory=list)
    # El Φ legible de cada hipótesis la última vez que se midió sobre este
    # paciente. Lo carga quien construye el holón, igual que `linea_tiempo`:
    # el pipeline no habla con la base de datos, y no va a empezar por aquí.
    phi_previo: dict[str, float] = Field(default_factory=dict)
    resumen_vivo: str = "Paciente nuevo sin antecedentes registrados."

    def absorber(self, nuevos: list[Infon]) -> None:
        """El crecimiento del holón: sólo se integra lo que fue validado."""
        self.linea_tiempo.extend(i for i in nuevos if i.es_valido)

    def presentes(self) -> list[Infon]:
        return [i for i in self.linea_tiempo if i.polaridad is Polaridad.PRESENTE]

    def metadatos_para_bayes(self, texto_actual: str = "") -> dict[str, Any]:
        """Contexto que alimenta la probabilidad a priori.

        Se consideran tres fuentes: los antecedentes registrados en la
        ficha, los hallazgos validados de visitas anteriores, y **la
        narrativa de hoy**.

        Incluir la narrativa actual no es opcional: en una primera
        consulta la ficha está vacía y los factores de riesgo sólo
        aparecen en el texto que el clínico acaba de escribir. Sin ella,
        un «bebedor de riesgo con litiasis biliar» arrancaría con la
        prevalencia de la población general.

        Limitación conocida: el emparejamiento de factores es por
        subcadena, y la negación se resuelve por ventana de texto (ver
        `core/bayes.py`), no por análisis. Es el precio de no meter otra
        llamada al modelo en el camino, y por eso la traza muestra siempre
        qué factor se aplicó o se suprimió, y con qué peso.

        LAS FUENTES SE SEPARAN CON UN SALTO DE LÍNEA, que corta el alcance de
        una negación. Unidas con espacios, un antecedente registrado que
        termina en «Sin fiebre» y una nota de hoy que empieza por
        «Alcoholismo crónico» se leían como «sin fiebre alcoholismo crónico»,
        y la negación de una fuente suprimía el factor afirmado en otra. Cada
        término histórico es también una fuente aparte, por la misma razón.
        """
        fuentes = [
            self.antecedentes,
            # Sólo lo presente: el término de una ausencia no lleva su «sin»
            # y entraría como factor de riesgo afirmado.
            *(i.termino for i in self.presentes()),
            texto_actual,
        ]
        contexto = "\n".join(f.strip() for f in fuentes if f and f.strip())
        return {
            "edad": self.edad,
            "sexo": self.sexo,
            "antecedentes": contexto.lower(),
        }


# --- DTOs de la API ---------------------------------------------------


class AntecedenteImportado(BaseModel):
    """Un antecedente de la bitácora de censo. Nadie lo validó."""

    id: int
    termino: str
    criterio: Literal["antecedente", "antecedente-sin-estado"]
    polaridad: Polaridad
    # `verificationStatus` tal cual lo trae la hoja; None si no lo trae.
    verificacion: str | None
    fecha_clinica: str | None


class CrystallizeRequest(BaseModel):
    texto: str = Field(min_length=1, description="Narrativa clínica en bruto")
    paciente_id: str = "default"
    skill: str | None = Field(
        default=None, description="Fuerza una skill y salta el triaje automático"
    )
    origen: OrigenTic = OrigenTic.CONSULTA
    actor: str | None = None


class ChatRequest(BaseModel):
    mensaje: str = Field(min_length=1)
    paciente_id: str = "default"


class RespuestaLibre(BaseModel):
    """Una respuesta libre del chat, guardada en memoria para poder corregirla."""

    propuesta_id: str = Field(default_factory=lambda: uuid4().hex)
    paciente_id: str
    texto: str


class PeticionCorreccion(BaseModel):
    """Pide corregir una respuesta que el servidor ya dio, no un texto suelto."""

    respuesta_id: str = Field(min_length=1)
    paciente_id: str = Field(min_length=1)
    instruccion: str = Field(default="", max_length=500)


class ItemReceta(BaseModel):
    """Un fármaco tal como se enseña para aprobar y como se escribe."""

    farmaco: str = Field(min_length=1)
    concentracion: str = ""
    indicaciones: str = ""


class PropuestaReceta(BaseModel):
    """Una receta redactada que todavía no existe en el registro."""

    propuesta_id: str = Field(default_factory=lambda: uuid4().hex)
    paciente_id: str
    paciente_nombre: str
    texto_original: str = Field(description="El mensaje tal como lo envió la persona")
    items: list[ItemReceta] = Field(min_length=1)
    indicaciones_generales: str = ""


class PropuestaCita(BaseModel):
    """Una cita redactada que todavía no está en la agenda."""

    propuesta_id: str = Field(default_factory=lambda: uuid4().hex)
    paciente_id: str
    paciente_nombre: str
    texto_original: str = Field(description="El mensaje tal como lo envió la persona")
    fecha_texto: str = Field(description="La fecha tal como está escrita en el mensaje")
    fecha: str = Field(description="Lo que se escribirá, en ISO y hora local")
    motivo: str = Field(min_length=1)


class PropuestaPaciente(BaseModel):
    """Un alta redactada: el paciente todavía no existe."""

    propuesta_id: str = Field(default_factory=lambda: uuid4().hex)
    texto_original: str
    nombre: str = Field(min_length=1)


class PropuestaTic(BaseModel):
    """Un tic procesado que todavía no está en la historia."""

    propuesta_id: str = Field(default_factory=lambda: uuid4().hex)
    paciente_id: str
    paciente_nombre: str
    huella_historia: str = Field(
        description="Resumen de la historia contra la que se calculó el tic"
    )
    tic: ResultadoTic


class ConfirmarAlta(BaseModel):
    """La aprobación. No admite contenido: sólo señala qué propuesta y quién."""

    model_config = ConfigDict(extra="forbid")

    propuesta_id: str = Field(min_length=1)
    confirmado_por: str = Field(description="Nombre declarado de quien aprueba")

    @field_validator("confirmado_por")
    @classmethod
    def _con_nombre(cls, valor: str) -> str:
        nombre = valor.strip()
        if not any(c.isalpha() for c in nombre):
            raise ValueError("La confirmación exige el nombre de quien aprueba")
        return nombre


class ConfirmarEnPaciente(ConfirmarAlta):
    """La aprobación de algo que se escribe sobre un paciente."""

    # Sin valor por defecto: la identidad del paciente no se presume.
    paciente_id: str = Field(min_length=1)


class ConfirmarReceta(ConfirmarEnPaciente):
    """La aprobación de una receta."""


class PacienteCreate(BaseModel):
    nombre: str = Field(min_length=1)
    edad: int | None = None
    sexo: str | None = None
    telefono: str | None = None
    antecedentes: str = ""


class CitaCreate(BaseModel):
    paciente_id: str
    fecha: str = Field(
        description="Día y hora, en la gramática cerrada de `core/cita.py`"
    )
    # Sin valor por defecto: un motivo que nadie dijo no se escribe.
    motivo: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
