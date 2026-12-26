"""Los antecedentes de la bitácora: ni cuentan en Bayes ni borran la ficha.

El importador reemplazaba `paciente.antecedentes` en cada importación. Con
«Alcoholismo» en la hoja, la previa de pancreatitis pasaba del 5 % al 12,8 %
sin que nadie lo hubiera validado, y lo escrito a mano se perdía.
"""

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from holonmed.api.app import crear_app
from holonmed.api.deps import AppContext, get_context
from holonmed.cli import main
from holonmed.config import Settings
from holonmed.core.bayes import AntigenPresentingCell
from holonmed.core.skills import SkillManager
from holonmed.db.store import Database, GraphRepo, PacienteRepo, TicRepo
from holonmed.fhir.almacen import AlmacenFHIR
from holonmed.fhir.importar import SISTEMA_PSEUDONIMO, Informe, importar

_CLIN = "http://terminology.hl7.org/CodeSystem/condition-clinical"
_VERI = "http://terminology.hl7.org/CodeSystem/condition-ver-status"
_CAT = "http://terminology.hl7.org/CodeSystem/condition-category"
_SKILLS = Path(__file__).resolve().parents[1] / "skills"
_APRUEBA = "Revisor sintetico"
_MANUAL = "Texto manual sintetico"


def _id(numero: int) -> str:
    return f"00000000-0000-4000-8000-{numero:012d}"


def _codigo(sistema: str, codigo: str) -> dict:
    return {"coding": [{"system": sistema, "code": codigo}]}


def _condicion(
    termino: str,
    *,
    clinico: str | None = "active",
    verificacion: str | None = None,
) -> dict:
    recurso: dict = {
        "resourceType": "Condition",
        "category": [_codigo(_CAT, "problem-list-item")],
        "code": {"text": termino},
    }
    if clinico:
        recurso["clinicalStatus"] = _codigo(_CLIN, clinico)
    if verificacion:
        recurso["verificationStatus"] = _codigo(_VERI, verificacion)
    return recurso


def _bundle(*condiciones: dict, paciente: int = 1) -> dict:
    base = paciente * 1000
    sujeto = {"reference": f"urn:uuid:{_id(base)}"}
    recursos = [
        {
            "resourceType": "Patient",
            "id": _id(base),
            "identifier": [{"system": SISTEMA_PSEUDONIMO, "value": f"PA{paciente:03d}"}],
        }
    ]
    for n, condicion in enumerate(condiciones, start=1):
        recursos.append({**condicion, "id": _id(base + n), "subject": sujeto})
    return {
        "resourceType": "Bundle",
        "type": "collection",
        "entry": [{"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in recursos],
    }


@pytest.fixture
def db(tmp_path):
    base = Database(tmp_path / "h.db")
    yield base
    base.cerrar()


def _importar(db: Database, datos: dict) -> Informe:
    almacen = AlmacenFHIR(db.ruta.with_name("a.db"))
    return importar(datos, db=db, almacen=almacen, aprobado_por=_APRUEBA)


def _infon(db: Database) -> sqlite3.Row:
    filas = db.conexion().execute("SELECT * FROM infon").fetchall()
    assert len(filas) == 1
    return filas[0]


def _ficha(db: Database, paciente: str = "PA001") -> str:
    holon = PacienteRepo(db).obtener(paciente)
    assert holon is not None
    return holon.antecedentes


def _poner_ficha(db: Database, texto: str, paciente: str = "PA001") -> None:
    assert PacienteRepo(db).actualizar(paciente, "antecedentes", texto)


def _previa(db: Database) -> float:
    """La probabilidad de `acute_pancreatitis` sin evidencia: es la previa."""
    holon = PacienteRepo(db).obtener("PA001")
    assert holon is not None
    holon.linea_tiempo = TicRepo(db, GraphRepo(db)).linea_tiempo("PA001")
    skill = SkillManager(Settings(skills_dir=_SKILLS)).cargar("acute_pancreatitis")
    assert skill is not None
    inferencia = AntigenPresentingCell().calcular(
        holon.metadatos_para_bayes(), skill.para_bayes(), []
    )
    assert inferencia is not None
    return inferencia.probabilidad_porcentaje


# --- Bayes y la ficha ---------------------------------------------------


@pytest.mark.parametrize(
    ("clinico", "verificacion"),
    [
        (None, None),
        ("active", None),
        ("active", "confirmed"),
        ("active", "unconfirmed"),
        ("active", "refuted"),
    ],
)
def test_un_antecedente_importado_no_mueve_la_previa(db, clinico, verificacion):
    _importar(
        db,
        _bundle(_condicion("Alcoholismo", clinico=clinico, verificacion=verificacion)),
    )
    assert _infon(db)["termino"] == "Alcoholismo"
    assert _previa(db) == 5.0


def test_lo_escrito_en_la_ficha_si_mueve_la_previa(db):
    """El control: sin él, la prueba anterior pasaría con un factor mal escrito."""
    _importar(db, _bundle(_condicion("Alcoholismo")))
    _poner_ficha(db, "Alcoholismo")
    assert _previa(db) == pytest.approx(12.8, abs=0.1)


def test_la_ficha_manual_sobrevive_a_reimportar(db):
    _importar(db, _bundle(_condicion("Alcoholismo")))
    _poner_ficha(db, _MANUAL)
    _importar(db, _bundle(_condicion("Alcoholismo")))
    assert _ficha(db) == _MANUAL
    _importar(db, _bundle(_condicion("Alcoholismo", clinico="resolved")))
    assert _ficha(db) == _MANUAL


# --- verificationStatus -------------------------------------------------


@pytest.mark.parametrize("clinico", ["active", None])
def test_refuted_queda_ausente_y_en_alerta(db, clinico):
    _importar(
        db, _bundle(_condicion("Alcoholismo", clinico=clinico, verificacion="refuted"))
    )
    fila = _infon(db)
    assert fila["polaridad"] == "ausente"
    assert fila["estado"] == "ALERTA"
    assert fila["verificacion"] == "refuted"
    assert "refuted" in fila["razon_auditoria"]


def test_entered_in_error_sigue_siendo_ruido(db):
    _importar(
        db,
        _bundle(_condicion("Alcoholismo", clinico=None, verificacion="entered-in-error")),
    )
    fila = _infon(db)
    assert fila["estado"] == "RUIDO"
    assert fila["verificacion"] == "entered-in-error"


def test_sin_verificacion_no_se_supone_ninguna(db):
    _importar(db, _bundle(_condicion("Alcoholismo")))
    assert _infon(db)["verificacion"] is None


def test_reimportar_rellena_la_verificacion_de_una_fila_antigua(db):
    """La huella coincide, pero la fila es de antes de que existiera la columna."""
    datos = _bundle(_condicion("Alcoholismo", verificacion="refuted"))
    _importar(db, datos)
    cx = db.conexion()
    cx.execute("UPDATE infon SET verificacion = NULL, polaridad = 'presente'")
    cx.commit()

    assert _importar(db, datos).actualizados == 1
    fila = _infon(db)
    assert (fila["verificacion"], fila["polaridad"]) == ("refuted", "ausente")
    assert _importar(db, datos).actualizados == 0


# --- Endpoint -----------------------------------------------------------


def test_el_endpoint_ensena_lo_importado_sin_lo_anulado(tmp_path):
    ajustes = Settings(
        db_path=tmp_path / "h.db",
        fhir_almacen_path=tmp_path / "a.db",
        autocargar_semilla=False,
        autocargar_tarifario=False,
    )
    contexto = AppContext(ajustes)
    app = crear_app(ajustes)
    app.dependency_overrides[get_context] = lambda: contexto
    diagnostico = _condicion("Diagnostico sintetico")
    _importar(
        contexto.database,
        _bundle(
            _condicion("Activo sintetico", verificacion="provisional"),
            _condicion("Resuelto sintetico", clinico="resolved"),
            _condicion("Mencionado sintetico", clinico=None),
            _condicion("Descartado sintetico", verificacion="refuted"),
            _condicion(
                "Anulado sintetico", clinico=None, verificacion="entered-in-error"
            ),
            diagnostico,
        ),
    )
    cx = contexto.database.conexion()
    # Ni un diagnóstico del encuentro ni un infón de otra procedencia.
    cx.execute(
        "UPDATE infon SET criterio = 'diagnostico-activo' WHERE termino = ?",
        ("Diagnostico sintetico",),
    )
    cx.execute(
        """INSERT INTO infon (tic_id, paciente_id, timestamp, texto_origen,
                              termino_propuesto, termino, criterio, estado, origen_skill)
           SELECT tic_id, paciente_id, timestamp, '', '', 'Ajeno sintetico',
                  'antecedente', 'ALERTA', 'otra' FROM infon LIMIT 1"""
    )
    cx.commit()

    with TestClient(app) as cliente:
        respuesta = cliente.get("/api/pacientes/PA001/antecedentes-importados")
        assert respuesta.status_code == 200
        assert [
            (a["termino"], a["criterio"], a["polaridad"], a["verificacion"])
            for a in respuesta.json()
        ] == [
            ("Activo sintetico", "antecedente", "presente", "provisional"),
            ("Resuelto sintetico", "antecedente", "ausente", None),
            ("Mencionado sintetico", "antecedente-sin-estado", "presente", None),
            ("Descartado sintetico", "antecedente", "ausente", "refuted"),
        ]
        nadie = cliente.get("/api/pacientes/PA999/antecedentes-importados")
        assert nadie.status_code == 404
    contexto.database.cerrar()


# --- limpiar-fichas-importadas ------------------------------------------


@pytest.fixture
def base_vieja(db):
    """Como las dejaba el importador anterior: PA001 intacta, PA002 editada.

    PA003 la rellenó alguien sin importar nada: no es asunto de la limpieza.
    """
    condiciones = (
        _condicion("Alcoholismo"),
        _condicion("Resuelto sintetico", clinico="resolved"),
        _condicion("Litiasis sintetica"),
    )
    for paciente in (1, 2):
        _importar(db, _bundle(*condiciones, paciente=paciente))
    _poner_ficha(db, "Alcoholismo; Litiasis sintetica")
    _poner_ficha(db, f"Alcoholismo; Litiasis sintetica; {_MANUAL}", "PA002")
    assert PacienteRepo(db).crear(
        {"id": "manual", "nombre": "Sintetico", "antecedentes": _MANUAL}
    )
    return db


def _fichas(db: Database) -> dict[str, str]:
    return {
        fila["id"]: fila["antecedentes"]
        for fila in db.conexion().execute("SELECT id, antecedentes FROM paciente")
    }


def _limpiezas(db: Database) -> list[sqlite3.Row]:
    return (
        db.conexion()
        .execute(
            """SELECT * FROM auditoria_importacion
                WHERE operacion = 'limpiar-fichas-importadas'"""
        )
        .fetchall()
    )


def test_la_limpieza_vacia_la_identica_y_nombra_la_editada(base_vieja, capsys):
    antes = _fichas(base_vieja)
    codigo = main(
        [
            "limpiar-fichas-importadas",
            "--db",
            str(base_vieja.ruta),
            "--aprobado-por",
            _APRUEBA,
        ]
    )
    salida = capsys.readouterr().out
    assert codigo == 0
    assert _fichas(base_vieja) == {**antes, "PA001": ""}
    assert "vaciadas=1 sin_tocar=1" in salida and "PA002" in salida
    assert "PA001" not in salida
    assert "Alcoholismo" not in salida and _MANUAL not in salida

    (auditada,) = _limpiezas(base_vieja)
    assert auditada["aprobado_por"] == _APRUEBA
    assert json.loads(auditada["conteos"]) == {
        "fichas_sin_tocar": 1,
        "fichas_vaciadas": 1,
    }


def test_la_limpieza_se_entrega_al_almacen_con_su_nombre(base_vieja):
    ruta = str(base_vieja.ruta)
    main(["limpiar-fichas-importadas", "--db", ruta, "--aprobado-por", _APRUEBA])
    _importar(base_vieja, _bundle(_condicion("Alcoholismo"), paciente=4))
    assert _limpiezas(base_vieja)[0]["entregada"] is not None
    almacen = sqlite3.connect(base_vieja.ruta.with_name("a.db"))
    eventos = " ".join(
        fila[0]
        for fila in almacen.execute("SELECT json FROM recurso WHERE tipo = 'AuditEvent'")
    )
    almacen.close()
    assert "limpiar-fichas-importadas" in eventos
    assert "PA002" not in eventos


def test_la_limpieza_en_seco_no_escribe(base_vieja, capsys):
    antes = _fichas(base_vieja)
    assert (
        main(["limpiar-fichas-importadas", "--db", str(base_vieja.ruta), "--dry-run"])
        == 0
    )
    assert "dry_run=1 vaciadas=1 sin_tocar=1" in capsys.readouterr().out
    assert _fichas(base_vieja) == antes
    assert _limpiezas(base_vieja) == []


@pytest.mark.parametrize("extra", [[], ["--aprobado-por", "  "]])
def test_la_limpieza_sin_aprobacion_no_escribe(base_vieja, capsys, extra):
    antes = _fichas(base_vieja)
    ruta = str(base_vieja.ruta)
    assert main(["limpiar-fichas-importadas", "--db", ruta, *extra]) == 1
    assert "nombre de quien aprueba" in capsys.readouterr().err
    assert _fichas(base_vieja) == antes


def test_la_limpieza_no_crea_una_base_que_no_existe(tmp_path, capsys):
    ruta = tmp_path / "no-esta.db"
    assert main(["limpiar-fichas-importadas", "--db", str(ruta), "--dry-run"]) == 1
    assert "No existe la base" in capsys.readouterr().err
    assert not ruta.exists()
