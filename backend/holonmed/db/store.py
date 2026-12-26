"""Persistencia y grafo clínico sobre SQLite.

Sustituye a la implementación anterior sobre ArangoDB. El motivo inmediato
fue de licencia — ArangoDB pasó a BUSL-1.1 en la 3.12 y su Community
Edition prohíbe el uso comercial — pero el resultado técnico es mejor para
este caso: cero instalación, un único archivo que el profesional puede
cifrar y respaldar, y consultas de grafo con cierre transitivo.

La conexión es por hilo (`threading.local`) porque FastAPI ejecuta las
rutas síncronas en un pool de hilos y un objeto `sqlite3.Connection` no se
puede compartir entre ellos.
"""

import json
import logging
import sqlite3
import threading
import unicodedata
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core.actualizacion import Acto, Actualizacion, medir
from ..core.episodio import EstadoEpisodio, admite
from ..core.holon import Documento, componer, conciliar
from ..core.nota_soap import asignar_procedencia, construir_nota, procedencia_de
from ..core.sintesis import formatear_fondo, sintetizar
from ..models import (
    AntecedenteImportado,
    EstadoInfon,
    HolonPaciente,
    Infon,
    OrigenTic,
    Polaridad,
    TipoNota,
)

logger = logging.getLogger(__name__)

ESQUEMA = Path(__file__).with_name("schema.sql")


def normalizar(texto: str) -> str:
    """Minúsculas sin acentos, para comparaciones de igualdad.

    "Hipocalcemia", "hipocalcemia" e "HIPOCALCEMÍA" deben ser la misma
    clave. La búsqueda difusa se encarga del resto de variaciones.
    """
    descompuesto = unicodedata.normalize("NFD", texto.strip().lower())
    return "".join(c for c in descompuesto if unicodedata.category(c) != "Mn")


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat()


# Las columnas del tic que guardan un objeto entero en JSON. Se listan una
# vez porque se usan en los dos sentidos —al escribir y al leer— y tenerlas
# en dos sitios es cómo una acaba guardándose y no leyéndose.
COLUMNAS_JSON_DEL_TIC = (
    "inferencia",
    "acoplamiento",
    "veredicto",
    "competencia",
    "reapertura",
    "promocion",
    "conceptos_no_cubiertos",
)


def _json(valor: Any) -> str | None:
    """Serializa un modelo pydantic, o una lista de ellos, o nada.

    Devuelve None y no `"null"` cuando no hay nada que guardar: la columna
    vacía dice «no se calculó», y la cadena `"null"` diría que se calculó y
    dio nulo. Son cosas distintas y sólo una es cierta.
    """
    if valor is None:
        return None
    if isinstance(valor, list):
        return json.dumps([v.model_dump(mode="json") for v in valor], ensure_ascii=False)
    return json.dumps(valor.model_dump(mode="json"), ensure_ascii=False)


def _desde_json(registro: dict[str, Any]) -> dict[str, Any]:
    """Decodifica in situ las columnas JSON de un tic leído."""
    for columna in COLUMNAS_JSON_DEL_TIC:
        if columna in registro:
            crudo = registro[columna]
            registro[columna] = json.loads(crudo) if crudo else None
    return registro


class Database:
    """Conexión a SQLite y creación idempotente del esquema."""

    def __init__(self, ruta: Path | str):
        self.ruta = Path(ruta)
        self._local = threading.local()
        self._escritura = threading.Lock()
        self.error: str | None = None
        self._inicializar()

    def _inicializar(self) -> None:
        try:
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            with self.conexion() as cx:
                # La migración va ANTES del esquema: éste crea índices sobre
                # columnas nuevas, y sobre una tabla antigua que aún no las
                # tiene el script entero falla.
                self._migrar(cx)
                cx.executescript(ESQUEMA.read_text(encoding="utf-8"))
            logger.info("Base de datos lista: %s", self.ruta)
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)
            logger.error("No se pudo inicializar la base de datos: %s", exc)

    # Columnas añadidas después de la primera versión del esquema. Como
    # `CREATE TABLE IF NOT EXISTS` no toca una tabla que ya existe, hay que
    # añadirlas explícitamente o una base creada antes se queda coja.
    MIGRACIONES: tuple[tuple[str, str, str], ...] = (
        ("tic", "origen", "TEXT NOT NULL DEFAULT 'consulta'"),
        ("tic", "tipo", "TEXT NOT NULL DEFAULT 'evolucion'"),
        ("tic", "episodio_id", "INTEGER"),
        ("tic", "ordinal_clinica", "INTEGER"),
        ("tic", "actor", "TEXT"),
        ("tic", "skill_version", "TEXT"),
        ("tic", "acoplamiento", "TEXT"),
        ("tic", "veredicto", "TEXT"),
        ("tic", "competencia", "TEXT"),
        ("tic", "ganadora_abductiva", "TEXT"),
        ("tic", "triaje_coincide", "INTEGER"),
        ("tic", "triaje_en_candidatas", "INTEGER"),
        ("tic", "skill_triaje", "TEXT"),
        ("tic", "sin_candidatas", "TEXT"),
        ("tic", "conceptos_no_cubiertos", "TEXT"),
        ("tic", "aviso_competencia", "TEXT"),
        ("tic", "aviso_triaje", "TEXT"),
        ("tic", "aviso_protocolo", "TEXT"),
        ("tic", "reapertura", "TEXT"),
        ("tic", "promocion", "TEXT"),
        ("infon", "polaridad", "TEXT NOT NULL DEFAULT 'presente'"),
        ("infon", "procedencia", "TEXT NOT NULL DEFAULT 'sin_declarar'"),
        ("infon", "acto", "TEXT"),
        ("infon", "actualizado_por", "TEXT"),
        ("infon", "actualizado_en", "TEXT"),
        ("infon", "correccion", "TEXT"),
        ("infon", "abre_problema", "INTEGER NOT NULL DEFAULT 0"),
        ("infon", "responde_a", "TEXT"),
        ("infon", "derivado_de", "TEXT"),
        ("infon", "criterio", "TEXT"),
        ("orden", "referencias", "TEXT"),
        ("orden", "solicitante", "TEXT NOT NULL DEFAULT 'medico'"),
        ("orden", "motivo", "TEXT NOT NULL DEFAULT ''"),
        ("ejecucion", "referencias", "TEXT"),
        ("ejecucion", "campos_faltantes", "TEXT"),
        ("infon", "valor", "REAL"),
        ("infon", "unidad", "TEXT"),
        ("infon", "poblacion", "TEXT"),
        ("paciente", "alta_confirmada_por", "TEXT"),
        ("cita", "confirmada_por", "TEXT"),
        ("paciente", "pseudonimo", "TEXT"),
        ("episodio", "clave", "TEXT"),
        ("infon", "fecha_clinica", "TEXT"),
        ("infon", "valor_texto", "TEXT"),
        ("infon", "verificacion", "TEXT"),
        (
            "auditoria_importacion",
            "operacion",
            "TEXT NOT NULL DEFAULT 'importar-fhir'",
        ),
        ("orden", "origen", "TEXT"),
        (
            "paciente",
            "resumen_vivo",
            "TEXT NOT NULL DEFAULT 'Paciente nuevo sin antecedentes registrados.'",
        ),
    )

    def _migrar(self, cx: sqlite3.Connection) -> None:
        """Añade columnas nuevas a bases creadas con un esquema anterior.

        Se prefiere esto a versionar el esquema con números: son pocas
        columnas, la comprobación es barata y no hay forma de que una base
        quede a medio migrar.
        """
        for tabla, columna, definicion in self.MIGRACIONES:
            existentes = {fila[1] for fila in cx.execute(f"PRAGMA table_info({tabla})")}
            if not existentes:  # la tabla aún no existe
                continue
            if columna not in existentes:
                cx.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}")
                logger.info("Migración: %s.%s añadida", tabla, columna)

    def conexion(self) -> sqlite3.Connection:
        cx = getattr(self._local, "cx", None)
        if cx is None:
            cx = sqlite3.connect(self.ruta, timeout=15.0)
            cx.row_factory = sqlite3.Row
            cx.execute("PRAGMA foreign_keys = ON")
            cx.execute("PRAGMA journal_mode = WAL")
            self._local.cx = cx
        return cx

    @property
    def disponible(self) -> bool:
        return self.error is None

    def cerrar(self) -> None:
        cx = getattr(self._local, "cx", None)
        if cx is not None:
            cx.close()
            self._local.cx = None

    def estadisticas(self) -> dict[str, int]:
        cx = self.conexion()

        def contar(tabla: str) -> int:
            try:
                return cx.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]
            except sqlite3.Error:
                return 0

        return {
            "conceptos": contar("concepto"),
            "terminos": contar("termino"),
            "aristas": contar("es_un"),
            "ancestros_materializados": contar("ancestro"),
            "pacientes": contar("paciente"),
            "tics": contar("tic"),
            "infones": contar("infon"),
        }


class GraphRepo:
    """Consultas sobre el grafo ontológico.

    Dos estrategias conviven a propósito:

    * `ancestros()` usa un CTE recursivo. Siempre correcto, no necesita
      mantenimiento, y sobre `es_un` indexado es rápido para un concepto
      suelto (la profundidad típica en SNOMED es de una docena de saltos).

    * `materializar_ancestros()` precalcula el cierre para los conceptos
      que aparecen en datos clínicos. Materializar SNOMED entero serían
      decenas de millones de filas; materializar sólo lo usado son unos
      miles, y convierte las consultas de cohorte en un join indexado.
    """

    def __init__(self, db: Database):
        self._db = db

    def ancestros(self, concepto_id: int, max_profundidad: int = 20) -> list[sqlite3.Row]:
        """Todos los ancestros de un concepto, del más cercano al más lejano."""
        aql = """
            WITH RECURSIVE sube(id, profundidad) AS (
                SELECT padre_id, 1 FROM es_un WHERE hijo_id = ?
                UNION
                SELECT e.padre_id, s.profundidad + 1
                FROM es_un e JOIN sube s ON e.hijo_id = s.id
                WHERE s.profundidad < ?
            )
            SELECT c.id, c.codigo, c.sistema, c.termino, MIN(s.profundidad) AS profundidad
            FROM sube s JOIN concepto c ON c.id = s.id
            GROUP BY c.id
            ORDER BY profundidad
        """
        return self._db.conexion().execute(aql, (concepto_id, max_profundidad)).fetchall()

    def padre_inmediato(self, concepto_id: int) -> str | None:
        fila = (
            self._db.conexion()
            .execute(
                """SELECT c.termino FROM es_un e
                   JOIN concepto c ON c.id = e.padre_id
                   WHERE e.hijo_id = ? LIMIT 1""",
                (concepto_id,),
            )
            .fetchone()
        )
        return fila["termino"] if fila else None

    def materializar_ancestros(self, concepto_id: int) -> int:
        """Precalcula el cierre de un concepto. Idempotente."""
        cx = self._db.conexion()
        ya = cx.execute(
            "SELECT 1 FROM ancestro WHERE descendiente_id = ? LIMIT 1", (concepto_id,)
        ).fetchone()
        if ya:
            return 0

        filas = self.ancestros(concepto_id)
        if not filas:
            return 0

        with self._db._escritura:
            cx.executemany(
                "INSERT OR IGNORE INTO ancestro VALUES (?, ?, ?)",
                [(concepto_id, f["id"], f["profundidad"]) for f in filas],
            )
            cx.commit()
        return len(filas)

    def descendientes_de(self, codigo: str, sistema: str) -> list[int]:
        """IDs de conceptos que caen bajo una rama, usando el cierre.

        Es la consulta que hace útil el grafo: permite preguntar por
        "cualquier hallazgo pancreático" sin enumerar cada concepto.
        """
        aql = """
            SELECT DISTINCT a.descendiente_id AS id
            FROM ancestro a
            JOIN concepto c ON c.id = a.ancestro_id
            WHERE c.codigo = ? AND c.sistema = ?
            UNION
            SELECT id FROM concepto WHERE codigo = ? AND sistema = ?
        """
        filas = self._db.conexion().execute(aql, (codigo, sistema, codigo, sistema))
        return [f["id"] for f in filas]

    def cohorte(self, codigo: str, sistema: str) -> list[sqlite3.Row]:
        """Pacientes con algún hallazgo validado y presente bajo una rama."""
        aql = """
            SELECT p.id, p.nombre, COUNT(DISTINCT i.id) AS hallazgos,
                   MAX(i.timestamp) AS ultimo
            FROM infon i
            JOIN paciente p ON p.id = i.paciente_id
            WHERE i.estado = 'VALIDADO' AND i.polaridad = 'presente'
              AND i.concepto_id IN (
                  SELECT a.descendiente_id FROM ancestro a
                  JOIN concepto c ON c.id = a.ancestro_id
                  WHERE c.codigo = ? AND c.sistema = ?
                  UNION SELECT id FROM concepto WHERE codigo = ? AND sistema = ?
              )
            GROUP BY p.id
            ORDER BY hallazgos DESC
        """
        return (
            self._db.conexion()
            .execute(aql, (codigo, sistema, codigo, sistema))
            .fetchall()
        )

    def vecindad(self, paciente_id: str, limite: int = 60) -> dict[str, list[dict]]:
        """Subgrafo de los conceptos de un paciente y sus ancestros comunes.

        Es lo que alimenta la vista de grafo del frontend: no el grafo
        entero de SNOMED, sino la parte que este paciente ocupa, con los
        nodos de agrupación que explican por qué sus hallazgos se parecen.
        """
        cx = self._db.conexion()
        hojas = cx.execute(
            """SELECT DISTINCT c.id, c.codigo, c.sistema, c.termino,
                      COUNT(i.id) AS apariciones
               FROM infon i JOIN concepto c ON c.id = i.concepto_id
               WHERE i.paciente_id = ? AND i.estado = 'VALIDADO'
                 AND i.polaridad = 'presente'
               GROUP BY c.id ORDER BY apariciones DESC LIMIT ?""",
            (paciente_id, limite),
        ).fetchall()

        if not hojas:
            return {"nodos": [], "aristas": []}

        ids_hoja = {f["id"] for f in hojas}
        nodos: dict[int, dict] = {
            f["id"]: {
                "id": f["id"],
                "codigo": f["codigo"],
                "sistema": f["sistema"],
                "termino": f["termino"],
                "tipo": "hallazgo",
                "peso": f["apariciones"],
            }
            for f in hojas
        }
        aristas: list[dict] = []

        # Se suben tres niveles: suficiente para que aparezcan las
        # agrupaciones con sentido clínico sin llegar a la raíz, que
        # conectaría todo con todo y no explicaría nada.
        for hoja in ids_hoja:
            previo = hoja
            for ancestro in self.ancestros(hoja, max_profundidad=3):
                aid = ancestro["id"]
                if aid not in nodos:
                    nodos[aid] = {
                        "id": aid,
                        "codigo": ancestro["codigo"],
                        "sistema": ancestro["sistema"],
                        "termino": ancestro["termino"],
                        "tipo": "agrupacion",
                        "peso": 0,
                    }
                arista = {"origen": previo, "destino": aid}
                if arista not in aristas:
                    aristas.append(arista)
                previo = aid

        return {"nodos": list(nodos.values()), "aristas": aristas}


class PacienteRepo:
    def __init__(self, db: Database):
        self._db = db

    def obtener(self, paciente_id: str) -> HolonPaciente | None:
        fila = (
            self._db.conexion()
            .execute("SELECT * FROM paciente WHERE id = ?", (paciente_id,))
            .fetchone()
        )
        if not fila:
            return None
        return HolonPaciente(
            paciente_id=fila["id"],
            nombre=fila["nombre"],
            edad=fila["edad"],
            sexo=fila["sexo"],
            telefono=fila["telefono"],
            antecedentes=fila["antecedentes"],
            resumen_vivo=(
                fila["resumen_vivo"]
                if "resumen_vivo" in fila.keys() and fila["resumen_vivo"]
                else "Paciente nuevo sin antecedentes registrados."
            ),
        )

    def obtener_o_efimero(self, paciente_id: str) -> HolonPaciente:
        """Nunca falla: permite usar el validador sin dar de alta a nadie."""
        return self.obtener(paciente_id) or HolonPaciente(paciente_id=paciente_id)

    def crear(self, datos: dict[str, Any]) -> dict[str, Any] | None:
        pid = datos.get("id") or _nuevo_id(datos.get("nombre", "paciente"))
        registro = {
            "id": pid,
            "nombre": datos.get("nombre", "Paciente"),
            "edad": datos.get("edad"),
            "sexo": datos.get("sexo"),
            "telefono": datos.get("telefono"),
            "antecedentes": datos.get("antecedentes", "") or "",
            "creado": _ahora(),
            "alta_confirmada_por": datos.get("alta_confirmada_por"),
        }
        try:
            with self._db._escritura:
                cx = self._db.conexion()
                cx.execute(
                    """INSERT INTO paciente (id, nombre, edad, sexo, telefono,
                                             antecedentes, creado, alta_confirmada_por)
                       VALUES (:id, :nombre, :edad, :sexo, :telefono,
                               :antecedentes, :creado, :alta_confirmada_por)""",
                    registro,
                )
                cx.commit()
        except sqlite3.IntegrityError:
            self._db.conexion().rollback()
            logger.warning("El paciente '%s' ya existe", pid)
            return None
        except sqlite3.Error as exc:
            # Sin deshacer, un `commit` posterior escribiría el alta fallida.
            self._db.conexion().rollback()
            logger.error("Error creando el paciente: %s", exc)
            return None
        return registro

    def listar(self, limite: int = 200) -> list[dict[str, Any]]:
        filas = self._db.conexion().execute(
            """SELECT p.*,
                      (SELECT COUNT(*) FROM tic t WHERE t.paciente_id = p.id) AS tics,
                      (SELECT MAX(t.timestamp) FROM tic t WHERE t.paciente_id = p.id) AS ultima_visita
               FROM paciente p ORDER BY p.nombre LIMIT ?""",
            (limite,),
        )
        return [dict(f) for f in filas]

    def listar_ids(self) -> list[str]:
        filas = self._db.conexion().execute("SELECT id FROM paciente ORDER BY id")
        return [fila["id"] for fila in filas]

    def buscar(self, consulta: str) -> dict[str, Any] | None:
        fila = (
            self._db.conexion()
            .execute(
                "SELECT * FROM paciente WHERE lower(nombre) LIKE ? LIMIT 1",
                (f"%{consulta.strip().lower()}%",),
            )
            .fetchone()
        )
        return dict(fila) if fila else None

    def antecedentes_importados(self, paciente_id: str) -> list[AntecedenteImportado]:
        """Los antecedentes que trajo la bitácora, sin validar. Sólo lectura.

        Van aparte de `paciente.antecedentes` a propósito: nadie los confirmó
        y no cuentan en la probabilidad. Los anulados (RUIDO) no se devuelven.
        """
        filas = self._db.conexion().execute(
            """SELECT id, termino, criterio, polaridad, verificacion, fecha_clinica
               FROM infon
               WHERE paciente_id = ? AND origen_skill = 'bitacora'
                 AND criterio IN ('antecedente', 'antecedente-sin-estado')
                 AND estado != 'RUIDO'
               ORDER BY id""",
            (paciente_id,),
        )
        return [AntecedenteImportado(**dict(fila)) for fila in filas]

    CAMPOS_EDITABLES = frozenset({"nombre", "edad", "sexo", "telefono", "antecedentes"})

    def actualizar(self, paciente_id: str, campo: str, valor: Any) -> bool:
        # Lista blanca: `campo` puede venir de la salida de un LLM.
        if campo not in self.CAMPOS_EDITABLES:
            logger.warning("Campo no editable: %s", campo)
            return False
        try:
            with self._db._escritura:
                cx = self._db.conexion()
                cx.execute(
                    f"UPDATE paciente SET {campo} = ? WHERE id = ?",  # noqa: S608
                    (valor, paciente_id),
                )
                cx.commit()
            return True
        except sqlite3.Error as exc:
            logger.error("Error actualizando paciente: %s", exc)
            return False


class EpisodioRepo:
    """Episodios: el contenedor con principio y fin de la secuencia de Weed.

    Las reglas de qué documento admite cada episodio viven en
    `core.episodio`, que es puro y se prueba solo. Aquí sólo se lee el
    estado y se escribe el resultado: el almacén no reimplementa la lógica.
    """

    def __init__(self, db: Database):
        self._db = db

    def abrir(
        self, paciente_id: str, motivo: str = "", alcance_base: str = "comprehensiva"
    ) -> str | None:
        try:
            with self._db._escritura:
                cx = self._db.conexion()
                cx.execute(
                    """INSERT OR IGNORE INTO paciente (id, nombre, antecedentes, creado)
                       VALUES (?, ?, '', ?)""",
                    (paciente_id, paciente_id, _ahora()),
                )
                cursor = cx.execute(
                    """INSERT INTO episodio (paciente_id, abierto, motivo, alcance_base)
                       VALUES (?,?,?,?)""",
                    (paciente_id, _ahora(), motivo, alcance_base),
                )
                cx.commit()
                return str(cursor.lastrowid)
        except sqlite3.Error as exc:
            logger.error("Error abriendo el episodio: %s", exc)
            return None

    def estado(self, episodio_id: str) -> EstadoEpisodio | None:
        """Lo que `core.episodio` necesita para decidir. `None` si no existe.

        Se distingue «no existe» de «vacío» a propósito: un episodio
        inexistente no es un episodio sin historia, y tratarlos igual dejaría
        escribir contra un identificador inventado.
        """
        try:
            fila = (
                self._db.conexion()
                .execute(
                    """SELECT e.cerrado,
                          SUM(CASE WHEN t.tipo = 'base' THEN 1 ELSE 0 END) AS historias,
                          SUM(CASE WHEN t.tipo = 'clinica' THEN 1 ELSE 0 END) AS clinicas
                     FROM episodio e
                     LEFT JOIN tic t ON t.episodio_id = e.id
                    WHERE e.id = ?
                    GROUP BY e.id""",
                    (episodio_id,),
                )
                .fetchone()
            )
        except sqlite3.Error as exc:
            logger.error("Error leyendo el episodio: %s", exc)
            return None

        if fila is None:
            return None
        return EstadoEpisodio(
            cerrado=bool(fila["cerrado"]),
            tiene_historia=bool(fila["historias"]),
            notas_clinicas=int(fila["clinicas"] or 0),
        )

    def holones(self, episodio_id: str) -> dict[str, Any]:
        """La escalera de holones de un episodio, y si conserva sus infones.

        La composición se DERIVA de la secuencia y no se almacena: la
        secuencia es inmutable —se añade, no se reescribe— y una tabla de
        enlace sería una segunda fuente de verdad que un día diverge. El
        compromiso del sistema es que el estado en el tic n sea recomputable
        desde 1..n, y esto lo cumple por construcción.

        Se devuelve la conciliación junto a la escalera y no aparte porque
        quien lee los holones es quien necesita saber si están completos. Un
        consumidor que tuviera que acordarse de preguntarlo acabaría no
        preguntándolo.
        """
        try:
            filas = (
                self._db.conexion()
                .execute(
                    """SELECT t.id, t.tipo, t.ordinal_clinica,
                          (SELECT group_concat(i.id) FROM infon i
                            WHERE i.tic_id = t.id) AS infones
                     FROM tic t
                    WHERE t.episodio_id = ?
                    ORDER BY t.timestamp, t.id""",
                    (episodio_id,),
                )
                .fetchall()
            )
        except sqlite3.Error as exc:
            logger.error("Error leyendo los holones: %s", exc)
            return {"holones": [], "conservacion": None}

        documentos = [
            Documento(
                tic_id=str(fila["id"]),
                tipo=TipoNota(fila["tipo"]),
                infones=tuple((fila["infones"] or "").split(","))
                if fila["infones"]
                else (),
                ordinal=fila["ordinal_clinica"],
            )
            for fila in filas
        ]

        escalera = componer(documentos)
        conservacion = conciliar(documentos, escalera)
        return {
            "holones": [
                {
                    "tic_id": h.tic_id,
                    "nivel": h.nivel.value,
                    "etiqueta": h.etiqueta,
                    "compone": list(h.compone),
                    "infones_propios": list(h.infones_propios),
                }
                for h in escalera
            ],
            "conservacion": {
                "coincide": conservacion.coincide,
                "razon": conservacion.razon,
                # Los huérfanos NO son una pérdida: son lo que espera al
                # próximo holon, que es el estado normal entre dos notas.
                "huerfanos": list(conservacion.huerfanos),
                "perdidos": list(conservacion.perdidos),
            },
        }

    def cerrar(self, episodio_id: str) -> bool:
        """Lo llama la epicrisis. Un episodio no se cierra por dejar de escribir."""
        try:
            with self._db._escritura:
                cx = self._db.conexion()
                cx.execute(
                    "UPDATE episodio SET cerrado = ? WHERE id = ? AND cerrado IS NULL",
                    (_ahora(), episodio_id),
                )
                cx.commit()
                return True
        except sqlite3.Error as exc:
            logger.error("Error cerrando el episodio: %s", exc)
            return False

    def listar_uno(self, episodio_id: str) -> dict[str, Any] | None:
        try:
            fila = (
                self._db.conexion()
                .execute("SELECT * FROM episodio WHERE id = ?", (episodio_id,))
                .fetchone()
            )
        except sqlite3.Error:
            return None
        return dict(fila) if fila else None

    def infones_del_episodio(self, episodio_id: str) -> list[Infon]:
        """Los infones de este episodio, para sintetizar el fondo.

        Se filtra por episodio y no por paciente: el fondo de un ingreso no
        puede arrastrar los hallazgos de otro, que es justo lo que el
        episodio existe para separar.
        """
        try:
            filas = (
                self._db.conexion()
                .execute(
                    """SELECT i.*, t.texto_original
                         FROM infon i JOIN tic t ON t.id = i.tic_id
                        WHERE t.episodio_id = ? AND i.estado = 'VALIDADO'
                          AND COALESCE(i.acto, '') != 'rechazado'
                        ORDER BY i.timestamp, i.id""",
                    (episodio_id,),
                )
                .fetchall()
            )
        except sqlite3.Error:
            return []
        return [_fila_a_infon_declarado(fila) for fila in filas]

    def paciente_de(self, episodio_id: str) -> str | None:
        episodio = self.listar_uno(episodio_id)
        return episodio["paciente_id"] if episodio else None

    def contexto_impresion(
        self, episodio_id: str, paciente_id: str
    ) -> tuple[list[str], list[str], list[str], int]:
        """Qué problemas ya quedaron cubiertos en la última `clínica-N` de este
        episodio, qué hipótesis se promovieron o entraron en duda desde entonces,
        y cuántos infones validados se acumularon después de ella.

        Si el episodio aún no tiene ninguna `clínica-N` impresa, `problemas_antes`
        es vacío y se consideran todos los tics e infones validados del episodio.
        """
        cx = self._db.conexion()
        try:
            ultima = cx.execute(
                """SELECT id FROM tic
                    WHERE episodio_id = ? AND tipo = 'clinica'
                    ORDER BY id DESC LIMIT 1""",
                (episodio_id,),
            ).fetchone()
            ultimo_id = int(ultima["id"]) if ultima is not None else 0

            problemas_antes: list[str] = []
            if ultimo_id > 0:
                filas_ant = cx.execute(
                    f"""SELECT termino
                          FROM infon
                         WHERE paciente_id = ? AND {_ES_PROBLEMA} AND tic_id <= ?
                         GROUP BY COALESCE(codigo, termino)""",
                    (paciente_id, ultimo_id),
                ).fetchall()
                problemas_antes = [f["termino"] for f in filas_ant]

            fila_cnt = cx.execute(
                """SELECT COUNT(*) AS n
                     FROM infon i JOIN tic t ON t.id = i.tic_id
                    WHERE t.episodio_id = ? AND i.estado = 'VALIDADO' AND t.id > ?""",
                (episodio_id, ultimo_id),
            ).fetchone()
            infones_sin_imprimir = int(fila_cnt["n"] or 0) if fila_cnt else 0

            filas_tics = cx.execute(
                """SELECT promocion, reapertura
                     FROM tic
                    WHERE episodio_id = ? AND id > ?
                    ORDER BY id""",
                (episodio_id, ultimo_id),
            ).fetchall()
            promovidos: list[str] = []
            dudas: list[str] = []
            for ft in filas_tics:
                if ft["promocion"]:
                    try:
                        prom = json.loads(ft["promocion"])
                        if (
                            isinstance(prom, dict)
                            and (prom.get("promueve") or prom.get("promovido"))
                            and prom.get("hipotesis")
                        ):
                            promovidos.append(str(prom["hipotesis"]))
                    except json.JSONDecodeError:
                        pass
                if ft["reapertura"]:
                    try:
                        reap = json.loads(ft["reapertura"])
                        if isinstance(reap, dict) and reap.get("hipotesis"):
                            dudas.append(str(reap["hipotesis"]))
                    except json.JSONDecodeError:
                        pass

            return problemas_antes, promovidos, dudas, infones_sin_imprimir
        except sqlite3.Error:
            return [], [], [], 0

    def terminos_del_episodio(self, episodio_id: str) -> list[str]:
        """Los terminos ya averiguados en este episodio.

        Es lo que se compara contra la base definida. Se devuelven terminos
        y no codigos porque un item de la base puede no tener concepto —«con
        quien vive» no esta en ningun vocabulario clinico— y dejar fuera lo
        que no se codifica reduciria la base a lo que el indice sabe nombrar.
        """
        try:
            filas = (
                self._db.conexion()
                .execute(
                    """SELECT DISTINCT i.termino
                         FROM infon i JOIN tic t ON t.id = i.tic_id
                        WHERE t.episodio_id = ?""",
                    (episodio_id,),
                )
                .fetchall()
            )
        except sqlite3.Error:
            return []
        return [fila["termino"] for fila in filas]

    def listar(self, paciente_id: str) -> list[dict[str, Any]]:
        try:
            filas = (
                self._db.conexion()
                .execute(
                    """SELECT * FROM episodio WHERE paciente_id = ?
                   ORDER BY abierto DESC""",
                    (paciente_id,),
                )
                .fetchall()
            )
        except sqlite3.Error:
            return []
        return [dict(f) for f in filas]


# Qué cuenta como problema. Vive en un solo sitio porque la lista y el «qué
# había antes» de la impresión tienen que contar igual: si difirieran, la nota
# anunciaría problemas resueltos que nunca existieron.
_ES_PROBLEMA = (
    "estado = 'VALIDADO' AND polaridad = 'presente' AND COALESCE(acto, '') != 'rechazado'"
)


class TicRepo:
    def __init__(self, db: Database, grafo: GraphRepo):
        self._db = db
        self._grafo = grafo

    def guardar(self, resultado, *, con_evolucion: bool = False) -> str | None:
        cx = self._db.conexion()

        # Las reglas del episodio gobiernan la escritura, y sólo cuando hay
        # episodio: un tic sin él es el caso anterior al ciclo 17 y sigue
        # valiendo. Rechazar aquí y no en la ruta es deliberado —el almacén
        # es el único punto por el que se puede pasar—, y el ordinal de una
        # nota clínica se asigna en el mismo sitio que autoriza escribirla:
        # si dos sitios lo calcularan, un día diferirían.
        if resultado.episodio_id:
            episodios = EpisodioRepo(self._db)
            estado = episodios.estado(resultado.episodio_id)
            if estado is None:
                logger.error(
                    "El episodio %s no existe: el tic no se escribe.",
                    resultado.episodio_id,
                )
                return None
            veredicto = admite(estado, resultado.tipo)
            if not veredicto.admitido:
                logger.warning("Tic rechazado: %s", veredicto.motivo)
                return None
            resultado.ordinal_clinica = veredicto.ordinal

        asignar_procedencia(resultado.infones, resultado.texto_original)

        evolucion = resultado.evolucion
        try:
            with self._db._escritura, cx:
                # El paciente puede ser efímero (nunca dado de alta); se crea
                # al vuelo para no perder el tic por una clave foránea.
                cx.execute(
                    """INSERT OR IGNORE INTO paciente (id, nombre, antecedentes, creado)
                       VALUES (?, ?, '', ?)""",
                    (resultado.paciente_id, resultado.paciente_id, _ahora()),
                )
                cursor = cx.execute(
                    """INSERT INTO tic (paciente_id, timestamp, origen, tipo,
                                        episodio_id, ordinal_clinica,
                                        actor,
                                        skill, skill_version, texto_original,
                                        resumen, inferencia, acoplamiento,
                                        veredicto, competencia,
                                        ganadora_abductiva, triaje_coincide,
                                        triaje_en_candidatas, skill_triaje,
                                        sin_candidatas, conceptos_no_cubiertos,
                                        aviso_competencia, aviso_triaje,
                                        aviso_protocolo, reapertura, promocion)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        resultado.paciente_id,
                        resultado.timestamp,
                        resultado.origen.value,
                        resultado.tipo.value,
                        int(resultado.episodio_id) if resultado.episodio_id else None,
                        resultado.ordinal_clinica,
                        resultado.actor,
                        resultado.skill_activa,
                        resultado.skill_version,
                        resultado.texto_original,
                        resultado.resumen,
                        _json(resultado.inferencia),
                        _json(resultado.acoplamiento),
                        _json(resultado.veredicto_declarado),
                        _json(resultado.competencia) if resultado.competencia else None,
                        resultado.ganadora_abductiva,
                        # None se guarda como NULL y no como 0: «no hubo
                        # competencia» no es «el triaje se equivocó».
                        None
                        if resultado.triaje_coincide is None
                        else int(resultado.triaje_coincide),
                        None
                        if resultado.triaje_en_candidatas is None
                        else int(resultado.triaje_en_candidatas),
                        resultado.skill_triaje,
                        # Vacío se guarda como NULL, igual que `_json`: la
                        # columna vacía dice «no aplica», no «cero conceptos».
                        resultado.sin_candidatas.value
                        if resultado.sin_candidatas
                        else None,
                        json.dumps(resultado.conceptos_no_cubiertos, ensure_ascii=False)
                        if resultado.conceptos_no_cubiertos
                        else None,
                        resultado.aviso_competencia,
                        resultado.aviso_triaje,
                        resultado.aviso_protocolo,
                        _json(resultado.reapertura),
                        _json(resultado.promocion),
                    ),
                )
                tic_id = cursor.lastrowid

                for infon in resultado.infones:
                    cx.execute(
                        """INSERT INTO infon (
                               tic_id, paciente_id, concepto_id, timestamp, texto_origen,
                               termino_propuesto, termino, polaridad, procedencia,
                               acto, actualizado_por, actualizado_en, correccion,
                               abre_problema, responde_a,
                               derivado_de,
                               criterio, valor, unidad, poblacion, codigo, sistema, cie10, linaje,
                               estado, confianza, score_ontologico, score_logico,
                               razon_auditoria, origen_skill)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            tic_id,
                            resultado.paciente_id,
                            infon.concepto_id,
                            infon.timestamp,
                            infon.texto_origen,
                            infon.termino_propuesto,
                            infon.termino,
                            infon.polaridad.value,
                            infon.procedencia,
                            infon.acto,
                            infon.actualizado_por,
                            infon.actualizado_en,
                            json.dumps(infon.correccion, ensure_ascii=False)
                            if infon.correccion
                            else None,
                            int(infon.abre_problema),
                            infon.responde_a,
                            json.dumps(infon.derivado_de, ensure_ascii=False)
                            if infon.derivado_de
                            else None,
                            infon.criterio,
                            infon.valor,
                            infon.unidad,
                            infon.poblacion,
                            infon.codigo,
                            infon.sistema,
                            infon.cie10_code,
                            infon.linaje_clinico,
                            infon.estado.value,
                            infon.confianza,
                            infon.score_ontologico,
                            infon.score_logico,
                            infon.razon_auditoria,
                            infon.origen_skill,
                        ),
                    )
                if con_evolucion:
                    evolucion = construir_nota(
                        resultado, self.lista_problemas(resultado.paciente_id)
                    )
                if resultado.origen in {OrigenTic.CONSULTA, OrigenTic.LABORATORIO}:
                    detalle = resultado.model_copy(update={"evolucion": evolucion})
                    cx.execute(
                        "INSERT INTO tic_detalle_consulta (tic_id, detalle) VALUES (?, ?)",
                        (
                            tic_id,
                            detalle.model_dump_json(
                                include={
                                    "evolucion",
                                    "instrucciones_detectadas",
                                    "todas_vetadas",
                                    "clasificacion",
                                    "agrupaciones_triage",
                                }
                            ),
                        ),
                    )
        except sqlite3.Error as exc:
            cx.rollback()
            logger.error("Error guardando el tic: %s", exc)
            return None

        resultado.evolucion = evolucion

        # El cierre transitivo se materializa fuera de la transacción: es
        # una optimización de consulta, no parte del dato clínico, y su
        # fallo no debe invalidar un tic ya guardado.
        for infon in resultado.infones_validados:
            cid = infon.concepto_id
            if cid:
                try:
                    self._grafo.materializar_ancestros(cid)
                except sqlite3.Error as exc:
                    logger.debug("No se materializó el cierre de %s: %s", cid, exc)

        self._actualizar_resumen_vivo(resultado.paciente_id, str(tic_id))
        return str(tic_id)

    def _actualizar_resumen_vivo(
        self, paciente_id: str, hasta_tic: str | None = None
    ) -> None:
        """Reescribe `paciente.resumen_vivo` a partir del `HolonDeFondo`.

        Garantiza que el background nunca quede obsoleto respecto del último
        tic: no lleva fecha ni firma, y afirma el estado del paciente *ahora*.
        """
        try:
            cx = self._db.conexion()
            filas_inf = cx.execute(
                """SELECT i.*, t.texto_original
                     FROM infon i JOIN tic t ON t.id = i.tic_id
                    WHERE i.paciente_id = ? AND i.estado = 'VALIDADO'
                      AND COALESCE(i.acto, '') != 'rechazado'
                    ORDER BY i.timestamp, i.id""",
                (paciente_id,),
            ).fetchall()
            infones = [_fila_a_infon_declarado(f) for f in filas_inf]
            problemas = [p["termino"] for p in self.lista_problemas(paciente_id)]
            fondo = sintetizar(infones, problemas, hasta_tic=hasta_tic)
            texto = formatear_fondo(fondo)
            with self._db._escritura:
                cx.execute(
                    "UPDATE paciente SET resumen_vivo = ? WHERE id = ?",
                    (texto, paciente_id),
                )
                cx.commit()
        except sqlite3.Error as exc:
            logger.debug("No se pudo actualizar resumen_vivo de %s: %s", paciente_id, exc)

    def historial(
        self,
        paciente_id: str,
        limite: int = 50,
        origen: str | None = None,
    ) -> list[dict[str, Any]]:
        """Línea de tiempo de tics, opcionalmente filtrada por origen.

        Filtrar por origen es lo que permite responder «enséñame sólo lo
        que vino del laboratorio» sin recorrer toda la historia.
        """
        sql = """SELECT t.id, t.timestamp AS fecha, t.origen, t.tipo, t.actor, t.skill,
                        t.resumen, t.inferencia,
                        COUNT(i.id) AS total_infones,
                        SUM(CASE WHEN i.estado = 'VALIDADO' THEN 1 ELSE 0 END) AS validados,
                        (SELECT COUNT(*) FROM documento d WHERE d.tic_id = t.id) AS documentos
                 FROM tic t LEFT JOIN infon i ON i.tic_id = t.id
                 WHERE t.paciente_id = ?"""
        binds: list[Any] = [paciente_id]
        if origen:
            sql += " AND t.origen = ?"
            binds.append(origen)
        sql += " GROUP BY t.id ORDER BY t.timestamp DESC LIMIT ?"
        binds.append(limite)

        filas = self._db.conexion().execute(sql, binds)
        salida = []
        for f in filas:
            registro = dict(f)
            registro["id"] = str(registro["id"])
            registro["inferencia"] = (
                json.loads(registro["inferencia"]) if registro["inferencia"] else None
            )
            salida.append(registro)
        return salida

    def tic_completo(self, tic_id: str) -> dict[str, Any] | None:
        cx = self._db.conexion()
        cabecera = cx.execute("SELECT * FROM tic WHERE id = ?", (tic_id,)).fetchone()
        if not cabecera:
            return None
        infones = cx.execute(
            "SELECT * FROM infon WHERE tic_id = ? ORDER BY id", (tic_id,)
        ).fetchall()
        registro = _desde_json(dict(cabecera))
        registro["id"] = str(registro["id"])
        registro["infones"] = [dict(i) for i in infones]
        return registro

    def ultima_consulta(self, paciente_id: str) -> dict[str, Any] | None:
        """Recupera el último procesamiento de Consulta o de su carga de PDF."""
        cx = self._db.conexion()
        fila = cx.execute(
            """SELECT t.*, d.detalle FROM tic t
               LEFT JOIN tic_detalle_consulta d ON d.tic_id = t.id
               WHERE t.paciente_id = ? AND t.origen IN (?, ?)
               ORDER BY t.id DESC LIMIT 1""",
            (paciente_id, OrigenTic.CONSULTA.value, OrigenTic.LABORATORIO.value),
        ).fetchone()
        if fila is None:
            return None
        registro = _desde_json(dict(fila))
        infones = cx.execute(
            "SELECT * FROM infon WHERE paciente_id = ? AND tic_id = ? ORDER BY id",
            (paciente_id, fila["id"]),
        )
        return {
            **registro,
            "tic_id": str(fila["id"]),
            "skill_activa": fila["skill"],
            "veredicto_declarado": registro["veredicto"],
            "competencia": registro["competencia"] or [],
            "detalle": json.loads(fila["detalle"]) if fila["detalle"] else None,
            "infones": [
                _fila_a_infon(infon).model_copy(
                    update={
                        "concepto_id": infon["concepto_id"],
                        "acto": infon["acto"],
                        "actualizado_por": infon["actualizado_por"],
                        "actualizado_en": infon["actualizado_en"],
                        "correccion": json.loads(infon["correccion"])
                        if infon["correccion"]
                        else {},
                        "abre_problema": bool(infon["abre_problema"]),
                        "responde_a": infon["responde_a"],
                    }
                )
                for infon in infones
            ],
        }

    def acuerdo_del_triaje(self, paciente_id: str | None = None) -> dict[str, Any]:
        """Cuántas veces el prompt de triaje eligió lo mismo que el grafo.

        Es la cifra que la competencia abductiva existe para producir. Sin
        persistencia era una línea de log por tic, legible sólo por quien
        estuviera mirando la consola en ese momento; agregada sobre el
        histórico es una medida de cuánto se equivoca el prompt, que es lo
        que hay que saber antes de sustituirlo por nada.

        LOS TICS SIN COMPETENCIA SE CUENTAN APARTE, NO COMO DESACUERDO.
        `triaje_coincide` es NULL cuando el grafo no propuso candidatas —sin
        infones validados, o sin protocolo que cubra sus conceptos—. Meterlos
        en el denominador diría que el prompt falló donde nadie le llevó la
        contraria, y eso es inventar una tasa de error. Se devuelven en su
        propia clave para que el consumidor no pueda confundirlos con un
        cero, igual que `Historia.sin_ubicar`.

        Con el triaje detenido `triaje_coincide` también es NULL, pero no
        porque faltara competencia: esos tics van en `triaje_detenido`.
        """
        sql = """SELECT
                     SUM(CASE WHEN triaje_coincide = 1 THEN 1 ELSE 0 END) AS coinciden,
                     SUM(CASE WHEN triaje_coincide = 0 THEN 1 ELSE 0 END) AS discrepan,
                     SUM(CASE WHEN triaje_coincide IS NULL
                                   AND aviso_triaje IS NULL THEN 1 ELSE 0 END)
                         AS sin_competencia,
                     SUM(CASE WHEN aviso_triaje IS NOT NULL THEN 1 ELSE 0 END)
                         AS triaje_detenido,
                     SUM(CASE WHEN triaje_en_candidatas = 0 THEN 1 ELSE 0 END)
                         AS fuera_del_grafo,
                     COUNT(*) AS tics
                 FROM tic"""
        binds: list[Any] = []
        if paciente_id:
            sql += " WHERE paciente_id = ?"
            binds.append(paciente_id)

        fila = self._db.conexion().execute(sql, binds).fetchone()
        coinciden = int(fila["coinciden"] or 0)
        discrepan = int(fila["discrepan"] or 0)
        comparables = coinciden + discrepan
        return {
            "tics": int(fila["tics"] or 0),
            "comparables": comparables,
            "coinciden": coinciden,
            "discrepan": discrepan,
            "sin_competencia": int(fila["sin_competencia"] or 0),
            "triaje_detenido": int(fila["triaje_detenido"] or 0),
            # Subconjunto de `discrepan`, no una cuarta categoría: el tic
            # que el grafo no propuso siquiera discrepa además de eso. Se
            # cuenta aparte porque un prompt que elige entre lo que el
            # paciente sugiere se arregla afinándolo, y uno que elige fuera
            # no.
            "fuera_del_grafo": int(fila["fuera_del_grafo"] or 0),
            # None y no 0.0: sin nada comparable no hay tasa que dar, y un
            # cero se leería como «el prompt nunca acierta».
            "acuerdo": (coinciden / comparables) if comparables else None,
        }

    def por_origen(self, paciente_id: str) -> list[dict[str, Any]]:
        """Cuántos tics ha aportado cada actor del entorno clínico."""
        filas = self._db.conexion().execute(
            """SELECT origen, COUNT(*) AS tics, MAX(timestamp) AS ultimo
               FROM tic WHERE paciente_id = ?
               GROUP BY origen ORDER BY tics DESC""",
            (paciente_id,),
        )
        return [dict(f) for f in filas]

    def linea_tiempo(self, paciente_id: str, limite: int = 200) -> list[Infon]:
        filas = self._db.conexion().execute(
            """SELECT * FROM infon
               WHERE paciente_id = ? AND estado = 'VALIDADO'
               ORDER BY timestamp DESC LIMIT ?""",
            (paciente_id, limite),
        )
        return [_fila_a_infon(f) for f in filas]

    def phi_por_hipotesis(self, paciente_id: str, limite: int = 50) -> dict[str, float]:
        """El Φ más reciente de cada hipótesis medida sobre este paciente.

        Es lo que convierte la duda en una trayectoria. Un Φ bajo hoy
        puede ser dos cosas muy distintas: una creencia que funcionaba y
        se rompió, o una que nunca llegó a arraigar. La primera es la duda
        peirceana propiamente dicha —algo nuevo desbarató la regla de
        acción— y sólo se puede ver comparando con el tic anterior.

        Se devuelve `phi_legible` y no `phi` a propósito: es el número que
        decide si hay duda, y el único comparable entre un protocolo con
        cocientes y uno de categorías. Se reconstruye el modelo desde el
        JSON en vez de leer la columna a mano para que la regla de cuál
        de las dos lecturas manda viva en un solo sitio.

        Se recorren los tics de más nuevo a más viejo y se conserva el
        primero de cada hipótesis, que es el más reciente. El límite
        acota el barrido: una hipótesis que no aparece en los últimos
        cincuenta tics no tiene trayectoria útil que ofrecer, y decir
        «no hay Φ previo» es más honesto que desenterrar uno de hace un
        año y llamarlo tendencia.
        """
        from ..models import Acoplamiento

        filas = self._db.conexion().execute(
            """SELECT acoplamiento FROM tic
               WHERE paciente_id = ? AND acoplamiento IS NOT NULL
               ORDER BY timestamp DESC, id DESC LIMIT ?""",
            (paciente_id, limite),
        )

        previo: dict[str, float] = {}
        for fila in filas:
            try:
                acoplamiento = Acoplamiento.model_validate_json(fila["acoplamiento"])
            except Exception:  # noqa: BLE001 — un tic viejo con otra forma no rompe el tic de hoy
                logger.debug("Acoplamiento ilegible al leer la trayectoria")
                continue
            # El primero que se ve de cada hipótesis es el más reciente.
            previo.setdefault(acoplamiento.hipotesis, acoplamiento.phi_legible)
        return previo

    def infones_por_tic(self, paciente_id: str) -> dict[str, list[Infon]]:
        """Los infones agrupados por su tic, para cerrar los dos libros.

        Se agrupa aquí y no en el núcleo porque el agrupamiento es una
        consulta; lo que hace el núcleo con los grupos —distinguir pendiente
        de pasado por alto— es la regla, y ésa vive en `core.partida_doble`.
        """
        try:
            filas = (
                self._db.conexion()
                .execute(
                    "SELECT * FROM infon WHERE paciente_id = ? ORDER BY tic_id",
                    (paciente_id,),
                )
                .fetchall()
            )
        except sqlite3.Error:
            return {}

        salida: dict[str, list[Infon]] = {}
        for fila in filas:
            salida.setdefault(str(fila["tic_id"]), []).append(_fila_a_infon(fila))
        return salida

    def tasa_de_correccion(self, paciente_id: str | None = None) -> dict[str, Any]:
        """Cuánto no aceptó el humano tal cual, y en qué campos falla el sistema.

        Es la cifra que el eje de actualización existe para producir. Sin
        ella, «el sistema propone y la persona firma» es una política sin
        medida, y nunca se sabría si lo que propone vale algo.

        LOS INFONES SIN ACTUAR SE CUENTAN APARTE, NO COMO ACIERTO.
        Uno que nadie miró no dice nada sobre el sistema; meterlo en el
        denominador inventaría una tasa. Es la misma decisión que
        `acuerdo_del_triaje()` toma con los tics sin competencia, y por la
        misma razón.
        """
        sql = """SELECT acto, correccion FROM infon"""
        binds: list[Any] = []
        if paciente_id:
            sql += " WHERE paciente_id = ?"
            binds.append(paciente_id)

        try:
            filas = self._db.conexion().execute(sql, binds).fetchall()
        except sqlite3.Error as exc:
            logger.error("Error midiendo la tasa de corrección: %s", exc)
            return {"actuados": 0, "tasa": None, "por_campo": {}}

        actualizaciones: list[Actualizacion | None] = []
        for fila in filas:
            acto = fila["acto"]
            if not acto:
                actualizaciones.append(None)
                continue
            crudos = json.loads(fila["correccion"]) if fila["correccion"] else {}
            cambios = {k: (str(v[0]), str(v[1])) for k, v in crudos.items()}
            actualizaciones.append(
                # `por` y `cuando` no se leen aquí: la medida sólo necesita el
                # acto y los campos. Se rellenan para no relajar la validación
                # del dataclass, que es la que impide una corrección vacía.
                Actualizacion(acto=Acto(acto), por="—", cuando="", cambios=cambios)
            )

        medida = medir(actualizaciones)
        return {
            "aceptados": medida.aceptados,
            "corregidos": medida.corregidos,
            "rechazados": medida.rechazados,
            "sin_actuar": medida.sin_actuar,
            "actuados": medida.actuados,
            # `None` y no 0: cero diría que el sistema no se equivocó, y lo
            # que pasa es que nadie ha mirado todavía.
            "tasa": medida.tasa,
            "por_campo": medida.por_campo,
        }

    def lista_problemas(self, paciente_id: str) -> list[dict[str, Any]]:
        """Lista de problemas: hallazgos validados y presentes, numerados.

        Es la vista que un clínico mira primero. Se deduplica por concepto y
        se numera por orden de primer registro, así que el número no cambia
        cuando el problema reaparece. `primera` es cuándo entró al sistema,
        no cuándo empezó el cuadro. `derivado` es 1 si nadie lo escribió:
        sale de un criterio declarado.

        LO NEGADO NO ES UN PROBLEMA. Un concepto entra sólo si alguna vez
        constó presente, y las ausencias no cuentan como apariciones ni
        mueven sus fechas. «Sin ictericia» está validado —es evidencia, y
        resta en la inferencia— pero no abre «Ictericia». Lo que una persona
        rechazó tampoco entra.

        UNA AUSENCIA POSTERIOR NO RESUELVE NADA. Si el concepto constó
        presente y después ausente, sigue en la lista: que una nota no lo
        encuentre no es que alguien lo haya dado por resuelto (la fiebre
        cede con el antipirético, un signo es intermitente). Esa ausencia
        viaja en `consta_ausente` —la fecha de la última registrada en el
        mismo tic que la última presencia o en uno posterior— para que la
        vea quien sí puede decidir. Si vuelve a constar presente en un tic
        posterior queda en `None`; el infón de la ausencia no se toca.
        """
        filas = self._db.conexion().execute(
            f"""WITH problema AS (
                   SELECT COALESCE(codigo, termino) AS clave,
                          paciente_id, termino, codigo, sistema, cie10, linaje,
                          COUNT(*) AS apariciones,
                          MIN(timestamp) AS primera,
                          MAX(timestamp) AS ultima,
                          MAX(confianza) AS confianza,
                          MIN(criterio IS NOT NULL) AS derivado,
                          MIN(id) AS primer_id,
                          MAX(tic_id) AS ultimo_tic
                     FROM infon
                    WHERE paciente_id = ? AND {_ES_PROBLEMA}
                    GROUP BY COALESCE(codigo, termino)
               )
               SELECT p.termino, p.codigo, p.sistema, p.cie10, p.linaje,
                      p.apariciones, p.primera, p.ultima, p.confianza,
                      p.derivado,
                      (SELECT MAX(a.timestamp) FROM infon a
                        WHERE a.paciente_id = p.paciente_id
                          AND a.estado = 'VALIDADO' AND a.polaridad = 'ausente'
                          AND COALESCE(a.acto, '') != 'rechazado'
                          AND COALESCE(a.codigo, a.termino) = p.clave
                          AND a.tic_id >= p.ultimo_tic) AS consta_ausente
                 FROM problema p
                ORDER BY p.primera, p.primer_id""",
            (paciente_id,),
        )
        return [{"numero": n, **dict(f)} for n, f in enumerate(filas, start=1)]


class DocumentoRepo:
    """Documentos emitidos, colgados del tic que los originó.

    Antes una receta sólo producía un PDF: el fármaco prescrito no dejaba
    rastro en la historia y desaparecía al cerrar la ventana. Un fármaco
    prescrito es parte del registro clínico.
    """

    def __init__(self, db: Database):
        self._db = db

    def registrar(
        self,
        paciente_id: str,
        tipo: str,
        archivo: str | None = None,
        datos: Any = None,
        tic_id: str | None = None,
    ) -> str | None:
        try:
            with self._db._escritura:
                cx = self._db.conexion()
                cursor = cx.execute(
                    """INSERT INTO documento (tic_id, paciente_id, tipo, archivo, datos, creado)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        int(tic_id) if tic_id else None,
                        paciente_id,
                        tipo,
                        archivo,
                        json.dumps(datos, ensure_ascii=False)
                        if datos is not None
                        else None,
                        _ahora(),
                    ),
                )
                cx.commit()
                return str(cursor.lastrowid)
        except sqlite3.Error as exc:
            logger.error("Error registrando el documento: %s", exc)
            return None

    def listar(self, paciente_id: str, tipo: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM documento WHERE paciente_id = ?"
        binds: list[Any] = [paciente_id]
        if tipo:
            sql += " AND tipo = ?"
            binds.append(tipo)
        sql += " ORDER BY creado DESC"
        try:
            filas = self._db.conexion().execute(sql, binds).fetchall()
        except sqlite3.Error:
            return []

        salida = []
        for f in filas:
            registro = dict(f)
            registro["id"] = str(registro["id"])
            if registro.get("datos"):
                try:
                    registro["datos"] = json.loads(registro["datos"])
                except json.JSONDecodeError:
                    registro["datos"] = None
            salida.append(registro)
        return salida


class CitaRepo:
    def __init__(self, db: Database):
        self._db = db

    def crear(self, datos: dict[str, Any]) -> str | None:
        try:
            with self._db._escritura:
                cx = self._db.conexion()
                cx.execute(
                    "INSERT OR IGNORE INTO paciente (id, nombre, creado) VALUES (?, ?, ?)",
                    (datos["paciente_id"], datos["paciente_id"], _ahora()),
                )
                cursor = cx.execute(
                    """INSERT INTO cita (paciente_id, fecha, interpretada, motivo,
                                         estado, creada, confirmada_por)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        datos["paciente_id"],
                        datos["fecha"],
                        int(datos.get("fecha_interpretada", False)),
                        datos.get("motivo", ""),
                        datos.get("estado", "agendada"),
                        _ahora(),
                        datos.get("confirmada_por"),
                    ),
                )
                cx.commit()
                return str(cursor.lastrowid)
        except sqlite3.Error as exc:
            self._db.conexion().rollback()
            logger.error("Error creando la cita: %s", exc)
            return None

    def listar(self, paciente_id: str | None = None) -> list[dict[str, Any]]:
        cx = self._db.conexion()
        if paciente_id:
            filas = cx.execute(
                """SELECT c.*, p.nombre AS paciente FROM cita c
                   JOIN paciente p ON p.id = c.paciente_id
                   WHERE c.paciente_id = ? ORDER BY c.fecha""",
                (paciente_id,),
            )
        else:
            filas = cx.execute(
                """SELECT c.*, p.nombre AS paciente FROM cita c
                   JOIN paciente p ON p.id = c.paciente_id ORDER BY c.fecha"""
            )
        return [dict(f) for f in filas]


def _fila_a_infon(fila: sqlite3.Row) -> Infon:
    derivado = fila["derivado_de"] if "derivado_de" in fila.keys() else None
    return Infon(
        timestamp=fila["timestamp"],
        texto_origen=fila["texto_origen"],
        termino_propuesto=fila["termino_propuesto"],
        termino=fila["termino"],
        polaridad=Polaridad(fila["polaridad"] or "presente")
        if "polaridad" in fila.keys()
        else Polaridad.PRESENTE,
        procedencia=(
            fila["procedencia"] if "procedencia" in fila.keys() else "sin_declarar"
        )
        or "sin_declarar",
        derivado_de=json.loads(derivado) if derivado else [],
        criterio=fila["criterio"] if "criterio" in fila.keys() else None,
        valor=fila["valor"] if "valor" in fila.keys() else None,
        unidad=fila["unidad"] if "unidad" in fila.keys() else None,
        fecha_clinica=fila["fecha_clinica"] if "fecha_clinica" in fila.keys() else None,
        valor_texto=fila["valor_texto"] if "valor_texto" in fila.keys() else None,
        poblacion=fila["poblacion"] if "poblacion" in fila.keys() else None,
        codigo=fila["codigo"],
        sistema=fila["sistema"],
        cie10_code=fila["cie10"],
        linaje_clinico=fila["linaje"],
        estado=EstadoInfon(fila["estado"]),
        confianza=fila["confianza"],
        score_ontologico=fila["score_ontologico"],
        score_logico=fila["score_logico"],
        razon_auditoria=fila["razon_auditoria"],
        origen_skill=fila["origen_skill"],
    )


def _fila_a_infon_declarado(fila: sqlite3.Row) -> Infon:
    """Un infón con la procedencia que declara la narrativa de su tic.

    Se relee en vez de creer la columna: lo escrito antes de que existiera
    la declaración quedó como «objetivo» por defecto, sin que nadie lo
    aseverara. La consulta tiene que traer `texto_original`.
    """
    infon = _fila_a_infon(fila)
    infon.procedencia = procedencia_de(infon, fila["texto_original"] or "")
    return infon


def _nuevo_id(nombre: str) -> str:
    import re
    import secrets

    base = re.sub(r"[^a-z0-9]+", "-", normalizar(nombre)).strip("-")[:24] or "paciente"
    return f"{base}-{secrets.token_hex(3)}"


def filas_a_dicts(filas: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(f) for f in filas]
