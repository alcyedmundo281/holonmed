// Espejo de los modelos de `backend/holonmed/models.py`.
// Si cambias uno, cambia el otro.
//
// Eso último era hasta hoy una promesa escrita en un comentario, y se
// rompió: este archivo se quedó sin nueve campos de `Acoplamiento` y sin
// siete de `ResultadoTic` sin que nada protestara, porque un tipo que
// promete de menos no rompe la compilación. Ahora lo comprueba
// `backend/tests/test_contrato_frontend.py`, que compara los campos en
// los dos sentidos.
//
// Lo que se refleja es el JSON QUE VIAJA, no la clase de Python. La
// distinción importa porque en el backend hay valores derivados —`duda`,
// `phi_legible`, `InferenciaBayesiana.veredicto`, `cumple`— declarados
// como `@property` y no como campos, de modo que Pydantic **no los
// serializa**. Declararlos aquí sería una promesa que el servidor no
// cumple, y TypeScript la dejaría pasar hasta que algo leyera
// `undefined` en pantalla. Donde falta un derivado, el frontend lo
// calcula con los umbrales del final de este archivo.

export type EstadoInfon = 'VALIDADO' | 'ALERTA' | 'RUIDO';

/**
 * Si el hallazgo consta presente o consta ausente. No es un detalle de
 * presentación: invierte el sentido del dato, porque una ausencia
 * documentada resta peso de evidencia en vez de sumarlo.
 */
export type Polaridad = 'presente' | 'ausente';

/** Qué proceso del entorno clínico produjo un tic. */
export type OrigenTic =
  | 'consulta'
  | 'laboratorio'
  | 'farmacia'
  | 'enfermeria'
  | 'imagen'
  /** El paciente. Los otros cinco son todos del centro sanitario. */
  | 'paciente'
  /** El propio sistema, autor de notas clínicas. Autor no es firmante. */
  | 'holonmed'
  /** Censo externo importado. No es una aseveración del pipeline. */
  | 'bitacora'
  | 'otro';

/**
 * Qué clase de documento es un tic, que es un eje distinto de quién lo
 * produjo. Son las tres primeras fases de Weed en el orden en que ocurren:
 * la base definida, la nota de evolución, y la nota clínica —que no es un
 * documento aparte del holón, sino su corte con fecha y firma—, más la
 * epicrisis, que cierra el episodio en vez de cortarlo.
 *
 * La primera nota clínica y las intermedias son el mismo tipo: su
 * diferencia es de posición, y la posición se lee del orden.
 */
export type TipoNota = 'base' | 'evolucion' | 'clinica' | 'epicrisis';

/**
 * Qué hizo el humano con lo que el sistema propuso. `rechazado` no borra: lo
 * rechazado dice algo sobre el sistema, y esconderlo lo haría inauditable.
 */
export type Acto = 'aceptado' | 'corregido' | 'rechazado';

/** Quién asevera un infón. Weed: primero lo sintomático, luego lo objetivo. */
export type Procedencia = 'subjetivo' | 'objetivo' | 'derivado';

export interface Infon {
  timestamp: string;
  texto_origen: string;
  termino_propuesto: string;
  termino: string;
  polaridad: Polaridad;
  /**
   * Quién asevera este infón. Lo que clasifica es quién asevera, no el
   * instrumento: una glucemia que el paciente refiere es subjetiva, porque
   * nadie vio el aparato ni la lectura.
   */
  procedencia: Procedencia;
  /**
   * Potencia y acto. `acto: null` es el estado inicial correcto —el sistema
   * lo propuso y nadie lo ha ratificado—, no un hueco que rellenar. `estado`
   * es otra cosa: el veredicto del validador, que es juicio de la máquina.
   */
  acto: Acto | null;
  actualizado_por: string | null;
  actualizado_en: string | null;
  /** Qué cambió al corregirlo: `{ campo: [antes, después] }`. */
  correccion: Record<string, unknown>;
  /**
   * Serendipia: llegó sin orden que lo pidiera. Entra en la historia y en la
   * lista de problemas, pero **no cuenta como evidencia** de la hipótesis
   * activa: nadie lo eligió para ponerla a prueba.
   */
  abre_problema: boolean;
  /** La orden a la que responde, si responde a alguna. */
  responde_a: string | null;
  /** Valor numérico medido cuando el hallazgo es cuantitativo. */
  valor: number | null;
  /** Unidad en la que se expresó el valor medido. */
  unidad: string | null;
  /**
   * Fecha clínica del dato, si consta. `null` cuando la fuente no la trae:
   * no es el instante de la importación y no se inventa.
   */
  fecha_clinica: string | null;
  /** Valor no numérico. No se convierte a número. */
  valor_texto: string | null;
  /** Estrato clínico o analítico declarado para el hallazgo. */
  poblacion: string | null;
  codigo: string | null;
  sistema: string | null;
  concepto_id: number | null;
  cie10_code: string | null;
  linaje_clinico: string | null;
  /**
   * De qué hallazgos se dedujo éste. Un infón derivado —el trastorno que
   * acuña el clasificador— no es evidencia nueva: es la hipótesis misma,
   * y por eso Φ lo excluye de su vector.
   */
  derivado_de: string[];
  /** El criterio del protocolo que lo acuñó, si vino de uno. */
  criterio: string | null;
  estado: EstadoInfon;
  confianza: number;
  score_ontologico: number;
  score_logico: number;
  razon_auditoria: string;
  origen_skill: string;
}

export interface InferenciaBayesiana {
  diagnostico: string;
  probabilidad_porcentaje: number;
  probabilidad_previa: number;
  traza_logica: string[];
  evidencia_utilizada: string[];
  evidencia_aplicada: EvidenciaAplicada[];
}

/** Lo mismo que `evidencia_utilizada`, con el LR como número. */
export interface EvidenciaAplicada {
  termino: string;
  codigo: string | null;
  sistema: string | null;
  polaridad: Polaridad;
  lr: number;
  signo: string;
  valor: number | null;
  unidad: string | null;
  timestamp: string;
}

export type EstadoDimension =
  | 'concuerda'
  | 'contradice'
  | 'sin_medir'
  | 'no_simbolizado';

export type VeredictoSemiotico =
  | 'ARMONIA'
  | 'ACOPLAMIENTO_PARCIAL'
  | 'INERCIA'
  | 'FRICCION'
  | 'DESARMONIA';

export interface ComponenteAcoplamiento {
  dimension: string;
  rol: string;
  /** hᵢ: ln(LR+) que exige el caso de libro */
  esperado: number;
  /** eᵢ: peso de evidencia que aporta el registro */
  observado: number;
  estado: EstadoDimension;
  detalle: string;
  infon: string | null;
  confianza: number;
}

/**
 * Segundo eje de lectura, independiente de la probabilidad: cuánto
 * armoniza la hipótesis con el paciente entero. Se muestra junto a
 * `inferencia`, nunca en su lugar.
 */
export interface Acoplamiento {
  /** Φ ∈ [−1, +1]. Lectura ponderada: vale 0 si el protocolo no declara LR. */
  phi: number;
  coseno: number;

  /**
   * La lectura de ±1 sobre TODOS los signos declarados, que es la única
   * posible cuando el protocolo declara categorías y no cocientes — el
   * caso de casi todos los criterios publicados. `null` si no hay ni un
   * signo del que leerla.
   */
  phi_categorico: number | null;
  coseno_categorico: number | null;
  dimensiones_categoricas: number;

  /**
   * Los tres factores de `coseno`: `cos = dirección · √cobertura ·
   * √explicación`. Se informan para poder leer *por qué* salió ese
   * número, y **nunca se vuelven a aplicar**: ya están dentro de
   * `coseno`, así que multiplicar cualquiera otra vez lo contaría dos
   * veces.
   *
   * `null` no es 0. Sin ninguna dimensión a la vez declarada y medida no
   * hay ángulo del que hablar, de modo que `direccion` no vale 0: no
   * existe. `cobertura` en ese mismo caso **sí** vale 0, y es una
   * afirmación cierta — no se ha mirado nada de lo que la hipótesis
   * exige.
   *
   * Al mostrarlos: se publican redondeados a cuatro decimales mientras
   * el producto se calcula sin redondear, así que recomponer la
   * multiplicación en pantalla puede dar un número distinto de `coseno`
   * por un cuanto de redondeo. El que manda es `coseno`.
   */
  direccion: number | null;
  cobertura: number | null;
  explicacion: number | null;

  /** Los mismos tres, para la lectura categórica: Σeᵢ/m, m/D y m/(m+r). */
  direccion_categorica: number | null;
  cobertura_categorica: number | null;
  explicacion_categorica: number | null;

  /** α ∈ [0,1]: cuánto está anclado el argumento a lo medido. */
  anclaje: number;
  hipotesis: string;
  veredicto: VeredictoSemiotico;
  cuadrante: string;
  componentes: ComponenteAcoplamiento[];
  resto_no_simbolizado: string[];
  indagacion: string[];
  anclaje_detalle: Record<string, number>;
  traza: string[];
}

/**
 * Cuál de los tres factores rompió la creencia. No son tres intensidades
 * de lo mismo: cada una manda a un sitio distinto — `direccion` a cambiar
 * de hipótesis, `cobertura` a indagar, `explicacion` a volver a la
 * abducción.
 */
export type CausaDeLaDuda = 'direccion' | 'cobertura' | 'explicacion';

/**
 * Si la creencia se rompió o si nunca llegó a arraigar. Un Φ bajo hoy no
 * distingue las dos, y no son la misma situación clínica: `se_rompio` es
 * la creencia establecida que la experiencia desbarató —lo que la
 * disparó está en los hallazgos nuevos— y `nunca_arraigo` es una
 * hipótesis que se viene midiendo y nunca funcionó.
 *
 * No hay valor para «no hay tic anterior»: eso es `null`. Un literal que
 * dijera «estable» afirmaría una trayectoria que nadie ha medido.
 */
export type TrayectoriaDeLaCreencia = 'se_rompio' | 'nunca_arraigo';

/**
 * Lo que la duda abre cuando Φ dice que la creencia dejó de funcionar
 * como regla de acción. No retira la hipótesis —eso es el veto— ni
 * resuelve nada dentro del tic: la respuesta a lo que pregunta llega en
 * otro tic. Es la salida accionable.
 *
 * `null` en `ResultadoTic` significa que no hay duda que reabrir.
 */
export interface ReaperturaDeIndagacion {
  hipotesis: string;
  /** El Φ legible que quedó bajo el mínimo. */
  phi: number;
  /** `null` cuando no hay ningún factor definido con el que responder. */
  causa: CausaDeLaDuda | null;
  motivo: string;
  /** Hacia dónde indagar, heredado de `Acoplamiento.indagacion`. */
  preguntas: string[];
  /** La hipótesis que la abducción prefiere, si difiere de la que corrió. */
  alternativa: string | null;

  /**
   * dΦ/dt. `phi_previo` es lo que esta misma hipótesis dio la última vez
   * que se midió sobre este paciente, y `trayectoria` lo interpreta.
   * Ambos `null` si nunca se midió antes: no es que la creencia estuviera
   * estable, es que no hay con qué compararla.
   */
  phi_previo: number | null;
  trayectoria: TrayectoriaDeLaCreencia | null;

  traza: string[];
}

/** Una exclusión absoluta: no resta probabilidad, retira la hipótesis. */
export interface Veto {
  tipo: string;
  motivo: string;
  termino: string | null;
  hipotesis: string;
}

/**
 * El criterio publicado, contado. Se lee junto a `inferencia` y
 * `acoplamiento`, nunca fundido con ellos: cuando el criterio contado y
 * la aritmética discrepan, la discrepancia es información clínica.
 */
export interface VeredictoDeclarado {
  /** El grado de certeza alcanzado, o `null` si no alcanza ninguno. */
  nivel: string | null;
  apoyos: string[];
  banderas_rojas: string[];
  veto: Veto | null;
  fuente: string;
  traza: string[];
}

/**
 * Una hipótesis que compitió por explicar al paciente. Las perdedoras se
 * conservan: «se consideró diverticulitis y sacó 0.25» *es* la traza de
 * auditoría, y sin ella se muestra una conclusión sin decir contra qué
 * compitió.
 */
export interface CandidataAbductiva {
  skill: string;
  /** La clave de orden: el coseno de la lectura que este protocolo permite. */
  clave: number | null;
  lectura: string;
  anclaje: number;
  cobertura: number | null;
  explicacion: number | null;
  vetada: boolean;
  motivo_veto: string | null;
  /** Pasó la compuerta de α > 0. Sin procedencia, la hipótesis no compite. */
  admitida: boolean;
}

export type EstadoCriterio =
  | 'satisfecho'
  | 'descartado'
  | 'sin_confirmar'
  | 'sin_datos';

export interface Criterio {
  nombre: string;
  rol: string;
  satisface_si: string[];
}

export interface CriterioEvaluado {
  criterio: Criterio;
  estado: EstadoCriterio;
  /** Los infones que lo satisfacen o lo descartan. */
  por: Infon[];
}

/**
 * El veredicto de los criterios de clasificación, con su desglose.
 *
 * En el backend es un `@dataclass`, no un modelo Pydantic, así que sólo
 * viajan sus campos declarados: `satisfechos`, `cumple`, `resumen` y
 * `vacios` son propiedades y se quedan en el servidor. Los dos primeros
 * se derivan aquí contando `evaluados`.
 */
export interface ResultadoClasificacion {
  nombre: string;
  fuente: string;
  requiere: number;
  evaluados: CriterioEvaluado[];
  /** El infón que acuña el diagnóstico, si se cumplió. */
  trastorno: Infon | null;
}

/**
 * Un borrador de orden para medir la `prueba_especifica` que falta cuando la
 * `prueba_sensible` ya dio positiva. Lleva `solicitante: "promocion"` y NO es
 * una orden emitida hasta que un clínico la firme.
 */
export interface PropuestaPromocion {
  termino: string;
  codigo: string | null;
  sistema: string | null;
  rol: string;
  solicitante: string;
  motivo: string;
}

/**
 * El veredicto de la tupla de promoción (SnNOut / SpPIn) como control de
 * flujo. `null` en `ResultadoTic` cuando el protocolo no declara `promocion`.
 */
export interface Promocion {
  hipotesis: string;
  promueve: boolean;
  exigido: Record<string, number>;
  cumplido: Record<string, number>;
  terminos: Record<string, string[]>;
  faltan: Record<string, number>;
  sensible_negativa: string[];
  vuelve_a_abduccion: boolean;
  propuestas: PropuestaPromocion[];
  umbral_postest: number | null;
  probabilidad: number | null;
  umbral_cumplido: boolean | null;
  fuente: string;
  traza: string[];
}

export interface SenalInstruccion {
  categoria: string;
  fragmento: string;
}

export interface ProblemaEvolucion {
  /** El de la lista de problemas. `null` si no está en ella. */
  numero: number | null;
  termino: string;
  codigo: string | null;
  subjetivo: string[];
  objetivo: string[];
  sin_clasificar: string[];
  derivado: string[];
}

export interface NegativoDocumentado {
  termino: string;
  cita: string;
  procedencia: string;
}

export interface HallazgoFueraDeNota {
  termino: string;
  cita: string;
  estado: string;
}

/** Borrador sin firma. No trae análisis ni plan: los escribe el profesional. */
export interface NotaEvolucion {
  /** Cambian cómo se lee la nota; se muestran siempre con ella. */
  avisos: string[];
  problemas: ProblemaEvolucion[];
  negativos: NegativoDocumentado[];
  fuera_de_la_nota: HallazgoFueraDeNota[];
  texto: string;
}

export interface ResultadoTic {
  tic_id: string | null;
  timestamp: string;
  paciente_id: string;
  texto_original: string;
  origen: OrigenTic;
  tipo: TipoNota;
  /**
   * El episodio al que pertenece. `null` en los tics anteriores a que
   * existieran los episodios, y ahí se lee como «sin episodio declarado»:
   * no se les inventa uno, porque agruparlos afirmaría que pertenecieron al
   * mismo ingreso y nadie lo sabe.
   */
  episodio_id: string | null;
  /** El «2» de clínica-2. Sólo lo llevan las notas clínicas. */
  ordinal_clinica: number | null;
  actor: string | null;
  skill_activa: string;
  /**
   * La versión del protocolo, junto a su nombre. Es lo que convierte
   * recomputar en auditar: sin ella, volver a pasar los infones de aquel
   * día por el protocolo de hoy responde a otra pregunta.
   */
  skill_version: string | null;
  resumen: string;
  /** Con una sola señal el tic no valida nada. Vacío no es «texto confiable». */
  instrucciones_detectadas: SenalInstruccion[];
  evolucion: NotaEvolucion | null;
  infones: Infon[];
  clasificacion: ResultadoClasificacion | null;
  inferencia: InferenciaBayesiana | null;
  acoplamiento: Acoplamiento | null;
  veredicto_declarado: VeredictoDeclarado | null;
  promocion: Promocion | null;

  /**
   * La competencia abductiva, que hoy sólo MIDE. El protocolo que se usó
   * sigue siendo `skill_activa`, elegido por el prompt de triaje; esto
   * registra cuál habría elegido el grafo y si coinciden.
   */
  competencia: CandidataAbductiva[];
  ganadora_abductiva: string | null;
  /** `null` —y no `false`— si no hubo competencia con la que comparar. */
  triaje_coincide: boolean | null;
  /**
   * Por qué el grafo no propuso ninguna hipótesis. `null` significa que SÍ
   * propuso: la ausencia de causa es la presencia de candidatas.
   *
   * Las tres salían por el mismo `return` y llegaban como el mismo `null`:
   *
   *  - `nada_validado`     no se validó ni un hallazgo. La alarma del tic,
   *                        y más fuerte que Φ=0, que también sale con un
   *                        protocolo sin cocientes o con uno irrelevante.
   *  - `sin_codificar`     hay hallazgos y el grafo no tiene por dónde
   *                        empezar. Es el vocabulario.
   *  - `catalogo_no_cubre` hay conceptos y ningún protocolo los cubre. No
   *                        es un fallo: es el protocolo que falta por
   *                        escribir, y `conceptos_no_cubiertos` dice cuál.
   */
  sin_candidatas: 'nada_validado' | 'sin_codificar' | 'catalogo_no_cubre' | null;
  /** Sólo con `catalogo_no_cubre`: qué hallazgos del paciente nadie cubre. */
  conceptos_no_cubiertos: string[];
  /**
   * Tercer estado del mismo eje, y el grave. `triaje_coincide === false`
   * dice que el grafo prefirió OTRA de las que propuso; esto dice que no
   * propuso siquiera la que el triaje eligió, es decir que el prompt
   * eligió fuera de lo que el paciente sugiere. `null` cuando el grafo no
   * propuso ninguna candidata.
   *
   * Sólo mide: el protocolo que se usa no cambia.
   */
  triaje_en_candidatas: boolean | null;
  /**
   * Lo que eligió el prompt de triaje, aparte de `skill_activa`: con
   * `abduccion_decide` la competencia puede sustituir al protocolo activo, y
   * `triaje_en_candidatas` se refiere a ESTE, no al activo.
   */
  skill_triaje: string | null;
  /**
   * Se dice en voz alta cuando la de mayor coseno quedó fuera por α:
   * «encaja mejor y no puedo usarla porque su protocolo no cita». Si la
   * compuerta actúa callada, el sistema trata otra cosa sin explicar por
   * qué.
   */
  aviso_competencia: string | null;

  /** `null` si la creencia sigue siendo operable. */
  reapertura: ReaperturaDeIndagacion | null;

  /**
   * Se rellena cuando el grafo propuso candidatas y el veto las retiró
   * TODAS. No es «no encontré hipótesis»: es que todo lo que este
   * paciente sugiere es estructuralmente imposible, y eso o pide ampliar
   * el ámbito de los protocolos o dice que los antecedentes están mal.
   * Es un estado clínico propio y se muestra como tal.
   */
  todas_vetadas: string | null;

  /**
   * Por qué el triaje se detuvo (falta el índice o hay una ficha rota). Si viene relleno,
   * `agrupaciones_triage` vacía no dice que ningún criterio se cumpla, sino
   * que no se pudo mirar. `null` si el triaje corrió.
   */
  aviso_triaje: string | null;

  /**
   * Un protocolo declara mal una inclusión entre signos y con él no se calculó
   * nada. La falta de probabilidad o de veto NO dice que no los haya. `null`
   * si todos están bien declarados.
   */
  aviso_protocolo: string | null;

  /**
   * Agrupaciones diagnósticas de la lista de problemas por criterios ontológicos de consenso (medsemiotics-db).
   */
  agrupaciones_triage: AgrupacionDiagnostica[];
}

export interface ProblemaAgrupado {
  termino: string;
  codigo: string | null;
  criterio_nombre: string;
  rol: string;
  lr_positivo: number | null;
  lr_negativo: number | null;
  ref_pmid: string | null;
}

export interface AgrupacionDiagnostica {
  condicion_id: string;
  condicion_nombre: string;
  skill_nombre: string | null;
  consenso_nombre: string;
  fuente: string;
  pmid: string | null;
  tipo_criterio: string;
  problemas_agrupados: ProblemaAgrupado[];
  criterios_satisfechos: string[];
  criterios_requeridos: number;
  criterios_pendientes: string[];
  cumplido: boolean;
  estado: string;
  score: number;
  explicacion: string;
}

export interface Paciente {
  id: string;
  nombre: string;
  edad?: number | null;
  sexo?: string | null;
  telefono?: string | null;
  antecedentes?: string;
  tics?: number;
  ultima_visita?: string | null;
}

/** Antecedente de la bitácora de censo: nadie lo validó y no cuenta en la probabilidad. */
export interface AntecedenteImportado {
  id: number;
  termino: string;
  criterio: 'antecedente' | 'antecedente-sin-estado';
  polaridad: Polaridad;
  /** `verificationStatus` tal cual lo trae la hoja; null si no lo trae. */
  verificacion: string | null;
  fecha_clinica: string | null;
}

export interface EntradaHistorial {
  id: string;
  fecha: string;
  origen: OrigenTic;
  tipo: string;
  actor: string | null;
  skill: string;
  resumen: string;
  total_infones: number;
  validados: number;
  documentos: number;
  inferencia: InferenciaBayesiana | null;
}

export type ConsultaGuardada = Pick<
  ResultadoTic,
  | 'paciente_id' | 'timestamp' | 'origen' | 'skill_activa' | 'texto_original' | 'resumen'
  | 'infones' | 'inferencia' | 'acoplamiento' | 'veredicto_declarado' | 'reapertura'
  | 'competencia' | 'ganadora_abductiva' | 'triaje_coincide' | 'aviso_triaje'
  | 'aviso_protocolo' | 'aviso_competencia'
> & {
  tic_id: string;
  detalle: Pick<
    ResultadoTic,
    'evolucion' | 'instrucciones_detectadas' | 'todas_vetadas' | 'clasificacion' |
    'agrupaciones_triage'
  > | null;
};

export interface ExpedientePaciente {
  paciente_id: string;
  consulta: ConsultaGuardada | null;
  problemas: Problema[];
  historia: EntradaHistorial[];
  grafo: Grafo;
}

export interface ResumenOrigen {
  origen: OrigenTic;
  tics: number;
  ultimo: string;
}

export interface Documento {
  id: string;
  tic_id: string | null;
  tipo: string;
  archivo: string | null;
  datos: { items?: { farmaco?: string; concentracion?: string }[] } | null;
  creado: string;
}

export interface Problema {
  numero: number;
  /** 1 si nadie lo escribió: sale de un criterio declarado. */
  derivado: number;
  termino: string;
  codigo: string | null;
  sistema: string | null;
  cie10: string | null;
  linaje: string | null;
  apariciones: number;
  primera: string;
  ultima: string;
  confianza: number;
  /** Consta ausente en el último registro o después. No lo da por resuelto. */
  consta_ausente: string | null;
}

export interface NodoGrafo {
  id: number;
  codigo: string;
  sistema: string;
  termino: string;
  tipo: 'hallazgo' | 'agrupacion';
  peso: number;
}

export interface Grafo {
  nodos: NodoGrafo[];
  aristas: { origen: number; destino: number }[];
}

export interface Skill {
  nombre: string;
  descripcion: string;
  hints_snomed: number;
  vocabulario: string[];
  tiene_modelo_bayesiano: boolean;
}

/**
 * Un borrador de orden salido del plan. No existe en la base: mientras
 * sea esto, no obliga a nadie a nada ni puede generar ningún cargo.
 */
export interface OrdenPropuesta {
  termino: string;
  texto_origen: string;
  detalle: Record<string, string>;
  codigo: string | null;
  sistema: string | null;
  concepto_id: number | null;
  /** El sistema encontró el término en el vocabulario y podrá tarifarlo. */
  reconocida: boolean;
  /** Campos que el plan no especificaba. Se muestran, no se rellenan. */
  faltantes: string[];
  /** El modelo devolvió una categoría en vez del fármaco. Hay que corregirlo. */
  generico: boolean;
}

/** Una orden ya firmada. A partir de aquí la cadena puede facturar. */
export interface Orden {
  id: string | null;
  paciente_id: string;
  timestamp: string;
  termino: string;
  codigo: string | null;
  sistema: string | null;
  texto_origen: string;
  prescriptor: string | null;
  detalle: Record<string, string>;
  estado: 'pendiente' | 'cumplida' | 'anulada';
}

export type EstadoModelo = 'conectado' | 'falta_modelo' | 'sin_conexion' | 'sin_comprobar';

export interface EstadoSistema {
  operativo: boolean;
  base_datos: {
    conectada: boolean;
    ruta: string;
    error: string | null;
    estadisticas: Record<string, number>;
  };
  vocabulario: { disponible: boolean; sistemas: Record<string, number> };
  skills: string[];
  llm: {
    backend: 'ollama' | 'openai';
    /** Lo decide el backend: aquí no se deduce de los demás campos. */
    estado: EstadoModelo;
    host: string;
    disponible: boolean;
    modelos: string[];
    faltantes: string[];
    configurados: { clinico: string; router: string };
  };
}

export interface ItemReceta {
  farmaco: string;
  concentracion: string;
  indicaciones: string;
}

/** Una receta redactada que todavía no existe en el registro. */
export interface PropuestaReceta {
  propuesta_id: string;
  paciente_id: string;
  paciente_nombre: string;
  texto_original: string;
  items: ItemReceta[];
  indicaciones_generales: string;
}

export interface RecetaEmitida {
  url: string;
  items: ItemReceta[];
  tic_id: string;
  confirmado_por: string;
  aviso: string;
}

/** Una cita redactada que todavía no está en la agenda. */
export interface PropuestaCita {
  propuesta_id: string;
  paciente_id: string;
  paciente_nombre: string;
  texto_original: string;
  fecha_texto: string;
  fecha: string;
  motivo: string;
}

/** Un alta redactada: el paciente todavía no existe. */
export interface PropuestaPaciente {
  propuesta_id: string;
  texto_original: string;
  nombre: string;
}

/** Un tic procesado que todavía no está en la historia. */
export interface PropuestaTic {
  propuesta_id: string;
  paciente_id: string;
  paciente_nombre: string;
  huella_historia: string;
  tic: ResultadoTic;
}

export type RespuestaChat =
  | { tipo: 'texto'; datos: { respuesta: string; respuesta_id: string } }
  | { tipo: 'tic_propuesto'; datos: PropuestaTic }
  | { tipo: 'receta_propuesta'; datos: PropuestaReceta }
  | { tipo: 'cita_propuesta'; datos: PropuestaCita }
  | { tipo: 'paciente_propuesto'; datos: PropuestaPaciente }
  | {
      tipo: 'whatsapp';
      datos: { url: string; telefono: string; mensaje: string; aviso: string };
    }
  | { tipo: 'paciente'; datos: Paciente | null; encontrado?: boolean }
  | { tipo: 'error'; mensaje: string };

// Umbrales de presentación. Coinciden con el veredicto del backend.
export const UMBRAL_PROBABLE = 50;
export const UMBRAL_CONFIRMADA = 90;
