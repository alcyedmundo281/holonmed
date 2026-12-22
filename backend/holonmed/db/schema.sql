-- Esquema de HolonMed sobre SQLite.
--
-- SQLite es de dominio público y va embebido: no hay servidor que instalar,
-- ni licencia que revisar, ni puerto que exponer. Para un sistema clínico
-- que corre en la máquina del profesional, eso no es una limitación sino
-- justo lo que se quiere.
--
-- El grafo se modela con tres piezas:
--   * `es_un`    — aristas directas de la jerarquía (padre/hijo)
--   * `ancestro` — cierre transitivo materializado, sólo de lo que se usa
--   * `mapeo`    — equivalencias entre sistemas de codificación
--
-- Ver docs/GRAFO.md para el porqué de esa separación.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- =====================================================================
-- TERMINOLOGÍA
-- =====================================================================

-- Un concepto es una idea clínica, independiente de cómo se escriba.
CREATE TABLE IF NOT EXISTS concepto (
    id          INTEGER PRIMARY KEY,
    sistema     TEXT NOT NULL,   -- 'holonmed' | 'snomed' | 'hpo' | 'icd10'
    codigo      TEXT NOT NULL,
    termino     TEXT NOT NULL,   -- término preferente para mostrar
    semantica   TEXT,            -- 'hallazgo' | 'trastorno' | 'procedimiento' | …
    UNIQUE (sistema, codigo)
);

-- Las formas de escribir un concepto: preferente, sinónimos, abreviaturas.
-- Separar `termino` de `concepto` es lo que permite que "fiebre",
-- "hipertermia" y "febrícula" apunten al mismo sitio.
CREATE TABLE IF NOT EXISTS termino (
    id          INTEGER PRIMARY KEY,
    concepto_id INTEGER NOT NULL REFERENCES concepto(id) ON DELETE CASCADE,
    texto       TEXT NOT NULL,
    normalizado TEXT NOT NULL,   -- minúsculas y sin acentos, para igualdad exacta
    preferente  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_termino_concepto ON termino(concepto_id);
CREATE INDEX IF NOT EXISTS idx_termino_normalizado ON termino(normalizado);

-- Búsqueda de texto completo con ranking BM25, nativa de SQLite.
-- Sustituye a ArangoSearch sin añadir ninguna dependencia.
CREATE VIRTUAL TABLE IF NOT EXISTS termino_fts USING fts5(
    texto,
    content = 'termino',
    content_rowid = 'id',
    tokenize = "unicode61 remove_diacritics 2"
);

CREATE TRIGGER IF NOT EXISTS termino_ai AFTER INSERT ON termino BEGIN
    INSERT INTO termino_fts(rowid, texto) VALUES (new.id, new.texto);
END;

CREATE TRIGGER IF NOT EXISTS termino_ad AFTER DELETE ON termino BEGIN
    INSERT INTO termino_fts(termino_fts, rowid, texto) VALUES ('delete', old.id, old.texto);
END;

CREATE TRIGGER IF NOT EXISTS termino_au AFTER UPDATE ON termino BEGIN
    INSERT INTO termino_fts(termino_fts, rowid, texto) VALUES ('delete', old.id, old.texto);
    INSERT INTO termino_fts(rowid, texto) VALUES (new.id, new.texto);
END;

-- =====================================================================
-- GRAFO ONTOLÓGICO
-- =====================================================================

-- Aristas directas de la jerarquía. Es un DAG, no un árbol: un concepto
-- puede tener varios padres (una neumonía es infección Y enfermedad
-- pulmonar), y el modelo tiene que admitirlo.
CREATE TABLE IF NOT EXISTS es_un (
    hijo_id   INTEGER NOT NULL REFERENCES concepto(id) ON DELETE CASCADE,
    padre_id  INTEGER NOT NULL REFERENCES concepto(id) ON DELETE CASCADE,
    PRIMARY KEY (hijo_id, padre_id)
);

CREATE INDEX IF NOT EXISTS idx_es_un_padre ON es_un(padre_id);

-- Cierre transitivo materializado.
--
-- El cierre completo de SNOMED serían decenas de millones de filas, así
-- que sólo se materializa para los conceptos que realmente aparecen en
-- los datos clínicos. Se construye al insertar un infón y convierte las
-- consultas de cohorte ("pacientes con algo bajo enfermedad pancreática")
-- en un join indexado en vez de un recorrido recursivo por paciente.
CREATE TABLE IF NOT EXISTS ancestro (
    descendiente_id INTEGER NOT NULL REFERENCES concepto(id) ON DELETE CASCADE,
    ancestro_id     INTEGER NOT NULL REFERENCES concepto(id) ON DELETE CASCADE,
    profundidad     INTEGER NOT NULL,
    PRIMARY KEY (descendiente_id, ancestro_id)
);

CREATE INDEX IF NOT EXISTS idx_ancestro_ancestro ON ancestro(ancestro_id);

-- Equivalencias entre sistemas: SNOMED → CIE-10, HPO → SNOMED, etc.
CREATE TABLE IF NOT EXISTS mapeo (
    concepto_id     INTEGER NOT NULL REFERENCES concepto(id) ON DELETE CASCADE,
    sistema_destino TEXT NOT NULL,
    codigo_destino  TEXT NOT NULL,
    PRIMARY KEY (concepto_id, sistema_destino, codigo_destino)
);

CREATE INDEX IF NOT EXISTS idx_mapeo_destino ON mapeo(sistema_destino, codigo_destino);

-- =====================================================================
-- CLÍNICA
-- =====================================================================

-- `alta_confirmada_por` es el nombre declarado de quien aprobó un alta pedida
-- por chat, y `cita.confirmada_por` el de una cita. NULL en las demás: nadie
-- las confirmó por esa vía, y no se inventa quién.
CREATE TABLE IF NOT EXISTS paciente (
    id           TEXT PRIMARY KEY,
    nombre       TEXT NOT NULL,
    -- Seudónimo del censo (PA###). En un paciente importado `nombre` guarda
    -- el mismo PA###: la columna es NOT NULL y el bundle no trae nombre.
    pseudonimo   TEXT,
    edad         INTEGER,
    sexo         TEXT,
    telefono     TEXT,
    antecedentes TEXT NOT NULL DEFAULT '',
    resumen_vivo TEXT NOT NULL DEFAULT 'Paciente nuevo sin antecedentes registrados.',
    creado       TEXT NOT NULL,
    alta_confirmada_por TEXT
);

CREATE INDEX IF NOT EXISTS idx_paciente_nombre ON paciente(nombre);
CREATE UNIQUE INDEX IF NOT EXISTS idx_paciente_pseudonimo
    ON paciente(pseudonimo) WHERE pseudonimo IS NOT NULL;

-- Un tic es un ciclo completo de procesamiento.
--
-- `origen` distingue qué proceso lo produjo: la consulta, el laboratorio,
-- la farmacia. Los tres alimentan la misma historia pero no valen lo
-- mismo, y sin el campo un informe de laboratorio y una nota dictada son
-- indistinguibles a posteriori.
--
-- `actor` es quién lo asertó. Hoy es informativo porque no hay
-- autenticación; existe desde ahora para que añadirla después no obligue
-- a migrar registros clínicos ya escritos.
-- Un episodio: el contenedor con principio y fin dentro del cual la
-- secuencia de Weed tiene sentido.
--
-- Sin él, `clínica-1` sería ambigua entre tres ingresos del mismo paciente
-- y la epicrisis no tendría qué cerrar. Todo colgaba de `paciente_id`, que
-- es la persona, no el episodio de atención.
--
-- `alcance_base` dice bajo qué base se atendió. Un episodio atendido con la
-- base mínima NO puede presentarse como si se hubiera hecho la
-- comprehensiva: es la razón entera de que la excepción esté declarada.
CREATE TABLE IF NOT EXISTS episodio (
    id           INTEGER PRIMARY KEY,
    paciente_id  TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    abierto      TEXT NOT NULL,
    -- NULL mientras el episodio sigue vivo. Lo escribe la epicrisis, y
    -- sólo la epicrisis: un episodio no se cierra por dejar de escribir.
    cerrado      TEXT,
    motivo       TEXT NOT NULL DEFAULT '',
    alcance_base TEXT NOT NULL DEFAULT 'comprehensiva',
    -- Clave del censo, PA###-E#. NULL en los episodios abiertos aquí.
    clave        TEXT
);

CREATE INDEX IF NOT EXISTS idx_episodio_paciente
    ON episodio(paciente_id, abierto DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_episodio_clave
    ON episodio(clave) WHERE clave IS NOT NULL;

CREATE TABLE IF NOT EXISTS tic (
    id             INTEGER PRIMARY KEY,
    paciente_id    TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    timestamp      TEXT NOT NULL,
    origen         TEXT NOT NULL DEFAULT 'consulta',
    -- Qué clase de documento es, que es un eje distinto de quién lo
    -- produjo: base | evolucion | clinica. El grueso son de evolución, y
    -- por eso es el defecto; sin la columna, una nota clínica y un
    -- resultado de laboratorio se leen igual.
    tipo           TEXT NOT NULL DEFAULT 'evolucion',
    -- NULL en los tics escritos antes de que existieran los episodios. No
    -- se les inventa uno: agruparlos afirmaría que pertenecieron al mismo
    -- ingreso, y nadie lo sabe. NULL se lee como «anterior al episodio».
    episodio_id    INTEGER REFERENCES episodio(id) ON DELETE SET NULL,
    -- El ordinal de una nota clínica dentro de su episodio: el «2» de
    -- clínica-2. Se asigna al crearla y no se recalcula, porque el número
    -- es parte de su identidad: si se derivara del orden, insertar una nota
    -- con fecha anterior renumeraría notas que ya se citaron.
    ordinal_clinica INTEGER,
    actor          TEXT,
    skill          TEXT NOT NULL,
    -- La versión del protocolo, junto a su nombre. Es la columna que
    -- convierte recomputar en AUDITAR: sin ella, volver a pasar los infones
    -- de aquel día por el protocolo de hoy responde a otra pregunta.
    skill_version  TEXT,
    texto_original TEXT NOT NULL,
    resumen        TEXT NOT NULL DEFAULT '',
    inferencia     TEXT,            -- JSON de la inferencia bayesiana
    acoplamiento   TEXT,            -- JSON de Φ, con sus componentes y su traza
    veredicto      TEXT,            -- JSON del criterio publicado, contado

    -- La competencia abductiva ENTERA, no sólo quién ganó: «se consideró
    -- diverticulitis y sacó 0.25» es la traza de auditoría, y sin las
    -- perdedoras se muestra una conclusión sin decir contra qué compitió.
    competencia        TEXT,        -- JSON de la lista de candidatas
    ganadora_abductiva TEXT,
    -- 1, 0 o NULL, y los tres son distintos: NULL dice que no hubo
    -- competencia con la que comparar. Colapsarlo a 0 contaría como
    -- desacuerdo un tic donde nadie compitió.
    triaje_coincide    INTEGER,
    -- El tercer estado del mismo eje: si el protocolo del triaje estaba
    -- ENTRE las candidatas del grafo. `triaje_coincide = 0` dice que el
    -- grafo prefirió otra de las que propuso; esto dice que no propuso
    -- ésta siquiera, que es peor y hasta ahora se contaba igual.
    triaje_en_candidatas INTEGER,
    -- Qué protocolo eligió el triaje, que no siempre es el activo.
    skill_triaje       TEXT,
    -- Por qué el grafo no propuso ninguna candidata, cuando no propuso
    -- ninguna: nada_validado | sin_codificar | catalogo_no_cubre. NULL es
    -- «sí propuso» (o «no se calculó»), que es distinto de las tres. Se
    -- guarda porque la explicación existía sólo en la respuesta del tic, y
    -- leerlo después la perdía.
    sin_candidatas     TEXT,
    -- Los conceptos validados que ningún protocolo cubre (JSON, lista), la
    -- señal de qué protocolo falta por escribir.
    conceptos_no_cubiertos TEXT,
    aviso_competencia  TEXT,
    -- Por qué el triaje se detuvo (falta el índice o hay una ficha rota). NULL si corrió.
    aviso_triaje       TEXT,
    -- Protocolos que no calcularon por declarar mal una inclusión entre signos.
    aviso_protocolo    TEXT,

    -- Lo que la duda abre cuando Φ dice que la creencia dejó de ser
    -- operable: de qué clase es el fallo, hacia dónde indagar, y qué
    -- prefiere la abducción. Se guarda porque es la salida accionable del
    -- tic, y un tic que terminó en duda sin dejar rastro se lee mañana
    -- como un tic que concluyó.
    reapertura         TEXT,

    -- La tupla sensible/específica como control de flujo: si promueve, si
    -- una prueba sensible negativa devuelve a la abducción, o qué pruebas
    -- específicas propone pedir cuando la sensible ya dio positiva.
    promocion          TEXT
);

CREATE INDEX IF NOT EXISTS idx_tic_paciente ON tic(paciente_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_tic_origen ON tic(paciente_id, origen, timestamp DESC);

-- Documentos emitidos: recetas, informes.
--
-- Van colgados de un tic para que aparezcan en la historia. Antes una
-- receta sólo generaba un PDF y no dejaba rastro: el fármaco prescrito
-- desaparecía del registro en cuanto se cerraba la ventana.
CREATE TABLE IF NOT EXISTS documento (
    id          INTEGER PRIMARY KEY,
    tic_id      INTEGER REFERENCES tic(id) ON DELETE CASCADE,
    paciente_id TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    tipo        TEXT NOT NULL,   -- receta | informe | …
    archivo     TEXT,            -- nombre del PDF en el directorio de documentos
    datos       TEXT,            -- JSON con el contenido estructurado
    creado      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documento_paciente ON documento(paciente_id, creado DESC);

-- El detalle de la consulta se inserta en la misma transacción que su tic.
CREATE TABLE IF NOT EXISTS tic_detalle_consulta (
    tic_id  INTEGER PRIMARY KEY REFERENCES tic(id) ON DELETE CASCADE,
    detalle TEXT NOT NULL
);

-- Se guardan TODOS los infones, incluidos los descartados: es lo que
-- permite auditar después si el validador está rechazando de más.
CREATE TABLE IF NOT EXISTS infon (
    id                INTEGER PRIMARY KEY,
    tic_id            INTEGER NOT NULL REFERENCES tic(id) ON DELETE CASCADE,
    paciente_id       TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    concepto_id       INTEGER REFERENCES concepto(id) ON DELETE SET NULL,
    timestamp         TEXT NOT NULL,
    texto_origen      TEXT NOT NULL,
    termino_propuesto TEXT NOT NULL,
    termino           TEXT NOT NULL,
    polaridad         TEXT NOT NULL DEFAULT 'presente',
    -- Quién lo asevera: subjetivo | objetivo | derivado. El eje es del
    -- infón y no del tic, porque una nota de consulta lleva las dos clases
    -- en el mismo párrafo. El defecto es 'objetivo' porque es lo que eran
    -- todos los infones escritos antes de que existiera la distinción: los
    -- producía el validador contra un protocolo, no el relato de nadie.
    procedencia       TEXT NOT NULL DEFAULT 'sin_declarar',
    -- Potencia y acto. `acto` NULL es el estado inicial correcto —el
    -- sistema lo propuso y nadie lo ha ratificado— y no un hueco que
    -- rellenar. `estado` de al lado es otra cosa: el veredicto del
    -- validador, que es juicio de la máquina.
    acto              TEXT,
    actualizado_por   TEXT,
    actualizado_en    TEXT,
    correccion        TEXT,            -- JSON: {campo: [antes, después]}
    -- Serendipia: llegó sin orden que lo pidiera. Entra en la historia y
    -- abre un problema, pero no cuenta como prueba de la hipótesis activa.
    abre_problema     INTEGER NOT NULL DEFAULT 0,
    responde_a        TEXT,            -- la orden a la que responde
    valor             REAL,            -- valor numérico medido (Ciclo 11)
    unidad            TEXT,            -- unidad del valor medido
    -- Fecha clínica (effective/onset). NULL si la hoja no la trae: no es el
    -- instante de la importación y no se inventa. `timestamp` sigue siendo
    -- NOT NULL.
    fecha_clinica     TEXT,
    valor_texto       TEXT,            -- valueString; no se convierte a número
    -- `Condition.verificationStatus` de lo importado, tal cual. NULL si la
    -- hoja no lo trae: no se supone confirmado.
    verificacion      TEXT,
    poblacion         TEXT,            -- estrato poblacional o analítico
    derivado_de       TEXT,            -- JSON: términos que lo satisfacen
    criterio          TEXT,            -- criterio de clasificación que lo produjo
    codigo            TEXT,
    sistema           TEXT,
    cie10             TEXT,
    linaje            TEXT,
    estado            TEXT NOT NULL,   -- VALIDADO | ALERTA | RUIDO
    confianza         REAL NOT NULL DEFAULT 0,
    score_ontologico  REAL NOT NULL DEFAULT 0,
    score_logico      REAL NOT NULL DEFAULT 0,
    razon_auditoria   TEXT NOT NULL DEFAULT '',
    origen_skill      TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_infon_paciente ON infon(paciente_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_infon_estado ON infon(paciente_id, estado);
CREATE INDEX IF NOT EXISTS idx_infon_concepto ON infon(concepto_id);
CREATE INDEX IF NOT EXISTS idx_infon_tic ON infon(tic_id);

CREATE TABLE IF NOT EXISTS cita (
    id           INTEGER PRIMARY KEY,
    paciente_id  TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    fecha        TEXT NOT NULL,
    interpretada INTEGER NOT NULL DEFAULT 0,
    motivo       TEXT NOT NULL DEFAULT '',
    estado       TEXT NOT NULL DEFAULT 'agendada',
    creada       TEXT NOT NULL,
    confirmada_por TEXT
);

CREATE INDEX IF NOT EXISTS idx_cita_paciente ON cita(paciente_id, fecha);

-- =====================================================================
-- FACTURACIÓN
-- =====================================================================
--
-- La cadena es orden -> ejecución -> cargo, y no se puede saltar ningún
-- eslabón: `cargo` referencia siempre una orden. Sin orden no hay cargo,
-- no porque se lo pidamos amablemente a un modelo sino porque no existe
-- la fila. La propiedad antifraude es estructural.

-- Lo que el profesional autorizó. La fuente de verdad.
CREATE TABLE IF NOT EXISTS orden (
    id           INTEGER PRIMARY KEY,
    paciente_id  TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    tic_id       INTEGER REFERENCES tic(id) ON DELETE SET NULL,
    timestamp    TEXT NOT NULL,
    termino      TEXT NOT NULL,
    codigo       TEXT,
    sistema      TEXT,
    concepto_id  INTEGER REFERENCES concepto(id) ON DELETE SET NULL,
    texto_origen TEXT NOT NULL DEFAULT '',   -- cita de la nota
    prescriptor  TEXT,                       -- quién FIRMA. Siempre una persona.
    -- Quién ORIGINÓ la petición: medico | acoplamiento | bayes | promocion.
    -- No sustituye a la firma, la acompaña. Sin esta columna no hay forma
    -- de medir nunca si lo que el sistema propone vale algo.
    solicitante  TEXT NOT NULL DEFAULT 'medico',
    motivo       TEXT NOT NULL DEFAULT '',   -- por qué, cuando no lo pidió una persona
    detalle      TEXT,                        -- JSON: dosis, vía, frecuencia
    estado       TEXT NOT NULL DEFAULT 'pendiente',
    referencias  TEXT,                        -- JSON: ids en sistemas del centro
    -- NULL en las órdenes locales. 'bitacora' en las importadas del censo:
    -- no son una firma de este sistema.
    origen       TEXT
);

CREATE INDEX IF NOT EXISTS idx_orden_paciente ON orden(paciente_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_orden_estado ON orden(paciente_id, estado);

-- Cama y área de un episodio importado del censo. No viven en `episodio`:
-- esa tabla es el contenedor de Weed y no tiene columnas de ubicación.
-- Una fila por episodio; reimportar actualiza la misma.
CREATE TABLE IF NOT EXISTS censo_ubicacion (
    episodio_id INTEGER PRIMARY KEY REFERENCES episodio(id) ON DELETE CASCADE,
    tic_id      INTEGER NOT NULL REFERENCES tic(id) ON DELETE CASCADE,
    clase       TEXT NOT NULL,   -- IMP | EMER
    estado      TEXT NOT NULL,   -- Encounter.status, tal cual
    cama        TEXT,
    area        TEXT
);

-- Alertas del censo (Flag). No son un veredicto del validador.
CREATE TABLE IF NOT EXISTS alerta_paciente (
    id          INTEGER PRIMARY KEY,
    paciente_id TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    codigo      TEXT,
    sistema     TEXT,
    texto       TEXT NOT NULL,
    estado      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_alerta_paciente ON alerta_paciente(paciente_id);

-- Provenance del bundle. `agente` y `objetivos` son lo que el recurso
-- declara (display o id), no un nombre reconstruido.
CREATE TABLE IF NOT EXISTS procedencia_fhir (
    id          INTEGER PRIMARY KEY,
    paciente_id TEXT REFERENCES paciente(id) ON DELETE CASCADE,
    registrado  TEXT NOT NULL,
    actividad   TEXT,
    agente      TEXT NOT NULL,
    objetivos   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_procedencia_paciente
    ON procedencia_fhir(paciente_id);

-- fhir id -> fila local. La reimportación actualiza esa fila; no inserta otra.
CREATE TABLE IF NOT EXISTS fhir_mapeo (
    fhir_id      TEXT PRIMARY KEY,
    tipo_recurso TEXT NOT NULL,
    tabla        TEXT NOT NULL,
    fila_id      TEXT NOT NULL,
    huella       TEXT NOT NULL,
    actualizado  TEXT,
    importado    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fhir_mapeo_tabla ON fhir_mapeo(tabla, fila_id);

-- La auditoría de una importación se encola en la misma transacción que los
-- datos clínicos. `entregada` queda NULL hasta que el almacén FHIR acepta el
-- AuditEvent. Si ese almacén no escribe, la fila sigue aquí: el dato no queda
-- sin registro, y la siguiente importación vuelve a intentar entregarlo.
CREATE TABLE IF NOT EXISTS auditoria_importacion (
    id           INTEGER PRIMARY KEY,
    exito        INTEGER NOT NULL,
    conteos      TEXT NOT NULL,
    motivo       TEXT,
    aprobado_por TEXT,
    creada       TEXT NOT NULL,
    entregada    TEXT,
    operacion    TEXT NOT NULL DEFAULT 'importar-fhir'
);

-- Lo que un actor hizo. `orden_id` nulo mientras no se concilie, o si
-- nunca hubo orden — que es un incidente, no un hueco.
CREATE TABLE IF NOT EXISTS ejecucion (
    id           INTEGER PRIMARY KEY,
    paciente_id  TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    orden_id     INTEGER REFERENCES orden(id) ON DELETE SET NULL,
    tic_id       INTEGER REFERENCES tic(id) ON DELETE SET NULL,
    timestamp    TEXT NOT NULL,
    termino      TEXT NOT NULL,
    codigo       TEXT,
    sistema      TEXT,
    actor        TEXT,
    origen       TEXT NOT NULL DEFAULT 'farmacia',
    texto_origen TEXT NOT NULL DEFAULT '',
    detalle      TEXT,
    referencias  TEXT,
    campos_faltantes TEXT                     -- JSON: lo que el rol exigía
);

CREATE INDEX IF NOT EXISTS idx_ejecucion_paciente ON ejecucion(paciente_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_ejecucion_orden ON ejecucion(orden_id);

-- Tarifario. Un catálogo de precios es un vocabulario más, con su
-- `sistema`: cada hospital o aseguradora carga el suyo sin tocar código.
-- El enlace concepto clínico -> código tarifario usa la tabla `mapeo` que
-- ya existía para CIE-10; no hace falta un mecanismo nuevo.
--
-- Los precios cambian, así que la clave incluye la fecha de vigencia y
-- nunca se sobrescribe una tarifa antigua: una cuenta de hace un año debe
-- poder reconstruirse con los precios de entonces.
CREATE TABLE IF NOT EXISTS tarifa (
    sistema       TEXT NOT NULL,
    codigo        TEXT NOT NULL,
    descripcion   TEXT NOT NULL,
    unidad        TEXT,
    importe       REAL NOT NULL,
    moneda        TEXT NOT NULL DEFAULT 'USD',
    vigente_desde TEXT NOT NULL,
    PRIMARY KEY (sistema, codigo, vigente_desde)
);

CREATE INDEX IF NOT EXISTS idx_tarifa_sistema ON tarifa(sistema, codigo);

-- Un cargo nace propuesto: facturar exige que una persona lo confirme.
CREATE TABLE IF NOT EXISTS cargo (
    id                INTEGER PRIMARY KEY,
    paciente_id       TEXT NOT NULL REFERENCES paciente(id) ON DELETE CASCADE,
    orden_id          INTEGER NOT NULL REFERENCES orden(id) ON DELETE CASCADE,
    ejecucion_id      INTEGER REFERENCES ejecucion(id) ON DELETE SET NULL,
    creado            TEXT NOT NULL,
    codigo_tarifario  TEXT NOT NULL,
    sistema_tarifario TEXT NOT NULL,
    descripcion       TEXT NOT NULL,
    cantidad          REAL NOT NULL DEFAULT 1,
    importe_unitario  REAL NOT NULL DEFAULT 0,
    estado            TEXT NOT NULL DEFAULT 'propuesto',
    UNIQUE (orden_id, ejecucion_id, codigo_tarifario)
);

CREATE INDEX IF NOT EXISTS idx_cargo_paciente ON cargo(paciente_id, estado);
