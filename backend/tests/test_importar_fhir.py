"""Bundle de censo sintético: importa, no duplica, y rechaza un nombre."""

import json
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

from holonmed.api.app import crear_app
from holonmed.api.deps import AppContext, get_context
from holonmed.cli import main
from holonmed.config import Settings
from holonmed.db.store import Database
from holonmed.fhir.almacen import AlmacenFHIR
from holonmed.fhir.importar import (
    SISTEMA_BITACORA,
    SISTEMA_ENCUENTRO,
    SISTEMA_PSEUDONIMO,
    ImportacionRechazada,
    importar,
)
from holonmed.fhir.sistemas import LOINC, UCUM

_NS = uuid.UUID("11111111-2222-3333-4444-555555555555")
_CAT = "http://terminology.hl7.org/CodeSystem/condition-category"
_CLIN = "http://terminology.hl7.org/CodeSystem/condition-clinical"
_ACT = "http://terminology.hl7.org/CodeSystem/v3-ActCode"
_FISICO = "http://terminology.hl7.org/CodeSystem/location-physical-type"
_PROHIBIDO = "NombreProhibido"
_CEDULA = "0102030405"


def _uid(nombre: str) -> str:
    return str(uuid.uuid5(_NS, nombre))


def _entrada(recurso: dict) -> dict:
    return {"fullUrl": f"urn:uuid:{recurso['id']}", "resource": recurso}


def _ref(nombre: str) -> dict:
    return {"reference": f"urn:uuid:{_uid(nombre)}"}


def _concepto(sistema: str, codigo: str, texto: str) -> dict:
    return {
        "coding": [{"system": sistema, "code": codigo, "display": texto}],
        "text": texto,
    }


def _sellar(recurso: dict, actualizado: str | None) -> dict:
    if actualizado:
        recurso["meta"] = {"lastUpdated": actualizado}
    return recurso


def bundle(
    *,
    encuentros: tuple[str, ...] = ("E1", "E2"),
    glucosa: float = 110,
    actualizado: str | None = None,
) -> dict:
    """PA001, dos ingresos posibles, un analito sin LOINC y un laboratorio sin fecha."""
    recursos = [
        {
            "resourceType": "Patient",
            "id": _uid("paciente"),
            "identifier": [{"system": SISTEMA_PSEUDONIMO, "value": "PA001"}],
            "gender": "male",
        },
        {
            "resourceType": "Observation",
            "id": _uid("edad"),
            "status": "final",
            "code": _concepto(LOINC, "30525-0", "Edad"),
            "subject": _ref("paciente"),
            "valueQuantity": {"value": 70, "unit": "a", "system": UCUM, "code": "a"},
        },
        {
            "resourceType": "Condition",
            "id": _uid("antecedente"),
            "clinicalStatus": _concepto(_CLIN, "active", "Active"),
            "category": [_concepto(_CAT, "problem-list-item", "Problem")],
            "code": _concepto(
                SISTEMA_BITACORA, "antecedente-sintetico", "Antecedente sintetico"
            ),
            "subject": _ref("paciente"),
        },
        {
            "resourceType": "Observation",
            "id": _uid("sodio"),
            "status": "unknown",
            "code": _concepto(LOINC, "2951-2", "Sodio"),
            "subject": _ref("paciente"),
            "valueQuantity": {
                "value": 140,
                "unit": "mmol/L",
                "system": UCUM,
                "code": "mmol/L",
            },
            "note": [{"text": "sin fecha en la hoja"}],
        },
        {
            "resourceType": "Flag",
            "id": _uid("alerta"),
            "status": "active",
            "code": _concepto(SISTEMA_BITACORA, "aislamiento", "Aislamiento sintetico"),
            "subject": _ref("paciente"),
        },
    ]
    if "E1" in encuentros:
        recursos.extend(
            [
                {
                    "resourceType": "Location",
                    "id": _uid("area-e1"),
                    "name": "Area norte",
                    "physicalType": _concepto(_FISICO, "wa", "Ward"),
                },
                {
                    "resourceType": "Location",
                    "id": _uid("cama-e1"),
                    "name": "Cama 12",
                    "partOf": _ref("area-e1"),
                },
                {
                    "resourceType": "Encounter",
                    "id": _uid("e1"),
                    "status": "finished",
                    "class": {"system": _ACT, "code": "IMP"},
                    "identifier": [{"system": SISTEMA_ENCUENTRO, "value": "PA001-E1"}],
                    "subject": _ref("paciente"),
                    "period": {
                        "start": "2026-04-01T08:00:00+00:00",
                        "end": "2026-04-10T12:00:00+00:00",
                    },
                    "location": [{"location": _ref("cama-e1")}],
                },
                {
                    "resourceType": "Condition",
                    "id": _uid("diagnostico"),
                    "clinicalStatus": _concepto(_CLIN, "active", "Active"),
                    "category": [_concepto(_CAT, "encounter-diagnosis", "Diagnosis")],
                    "code": _concepto(
                        SISTEMA_BITACORA,
                        "hallazgo-sintetico",
                        "Hallazgo sintetico respiratorio",
                    ),
                    "subject": _ref("paciente"),
                    "encounter": _ref("e1"),
                },
                {
                    "resourceType": "Observation",
                    "id": _uid("glucosa"),
                    "status": "final",
                    "code": _concepto(LOINC, "2345-7", "Glucosa"),
                    "subject": _ref("paciente"),
                    "encounter": _ref("e1"),
                    "effectiveDateTime": "2026-04-02T09:00:00+00:00",
                    "valueQuantity": {
                        "value": glucosa,
                        "unit": "mg/dL",
                        "system": UCUM,
                        "code": "mg/dL",
                    },
                },
                {
                    "resourceType": "MedicationRequest",
                    "id": _uid("medicacion"),
                    "status": "active",
                    "intent": "order",
                    "medicationCodeableConcept": _concepto(
                        SISTEMA_BITACORA, "paracetamol", "Paracetamol sintetico"
                    ),
                    "subject": _ref("paciente"),
                    "encounter": _ref("e1"),
                    "dosageInstruction": [{"text": "1 g cada 8 h"}],
                },
                {
                    "resourceType": "Provenance",
                    "id": _uid("procedencia"),
                    "target": [_ref("diagnostico")],
                    "recorded": "2026-04-02T10:00:00+00:00",
                    "agent": [{"who": {"display": "Bitacora de censo"}}],
                    "activity": _concepto(SISTEMA_BITACORA, "censo", "Censo"),
                },
            ]
        )
    if "E2" in encuentros:
        recursos.extend(
            [
                {
                    "resourceType": "Location",
                    "id": _uid("area-e2"),
                    "name": "Area sur",
                    "physicalType": _concepto(_FISICO, "wa", "Ward"),
                },
                {
                    "resourceType": "Location",
                    "id": _uid("cama-e2"),
                    "name": "Cama 4",
                    "partOf": _ref("area-e2"),
                },
                {
                    "resourceType": "Encounter",
                    "id": _uid("e2"),
                    "status": "in-progress",
                    "class": {"system": _ACT, "code": "EMER"},
                    "identifier": [{"system": SISTEMA_ENCUENTRO, "value": "PA001-E2"}],
                    "subject": _ref("paciente"),
                    "period": {"start": "2026-05-02T09:00:00+00:00"},
                    "location": [{"location": _ref("cama-e2")}],
                },
                {
                    "resourceType": "Observation",
                    "id": _uid("analito"),
                    "status": "final",
                    "code": _concepto(
                        SISTEMA_BITACORA, "analito-no-catalogado", "Analito no catalogado"
                    ),
                    "subject": _ref("paciente"),
                    "encounter": _ref("e2"),
                    "effectiveDateTime": "2026-05-02T11:00:00+00:00",
                    "valueString": "positivo",
                },
                {
                    "resourceType": "ServiceRequest",
                    "id": _uid("servicio"),
                    "status": "active",
                    "intent": "order",
                    "code": _concepto(
                        SISTEMA_BITACORA, "hemograma", "Hemograma sintetico"
                    ),
                    "subject": _ref("paciente"),
                    "encounter": _ref("e2"),
                },
            ]
        )
    return {
        "resourceType": "Bundle",
        "type": "collection",
        "entry": [_entrada(_sellar(recurso, actualizado)) for recurso in recursos],
    }


def _abrir(tmp_path):
    db = Database(tmp_path / "h.db")
    almacen = AlmacenFHIR(tmp_path / "a.db")
    return db, almacen


def _importar(tmp_path, datos, **kwargs):
    db, almacen = _abrir(tmp_path)
    informe = importar(
        datos, db=db, almacen=almacen, aprobado_por="Revisor sintetico", **kwargs
    )
    return db, almacen, informe


def _filas(db: Database, sql: str) -> list[sqlite3.Row]:
    return list(db.conexion().execute(sql))


def test_importacion_fresca(tmp_path):
    db, almacen, informe = _importar(tmp_path, bundle())
    assert informe.como_dict()["creados"] == 13
    assert informe.pacientes == 1 and informe.episodios == 2 and informe.infones == 5

    paciente = _filas(db, "SELECT * FROM paciente")[0]
    assert paciente["id"] == paciente["nombre"] == paciente["pseudonimo"] == "PA001"
    assert paciente["edad"] == 70 and paciente["sexo"] == "male"
    assert paciente["antecedentes"] == "Antecedente sintetico"
    assert _PROHIBIDO not in paciente["nombre"]

    claves = {fila["clave"]: fila for fila in _filas(db, "SELECT * FROM episodio")}
    assert set(claves) == {"PA001-E1", "PA001-E2"}
    assert claves["PA001-E1"]["cerrado"] is not None
    assert claves["PA001-E2"]["cerrado"] is None
    assert claves["PA001-E1"]["alcance_base"] == "episodica"
    cama = _filas(
        db,
        """SELECT cama, area, clase FROM censo_ubicacion u
            JOIN episodio e ON e.id = u.episodio_id WHERE e.clave = 'PA001-E1'""",
    )[0]
    assert (cama["cama"], cama["area"], cama["clase"]) == ("Cama 12", "Area norte", "IMP")

    sodio = _filas(db, "SELECT * FROM infon WHERE codigo = '2951-2'")[0]
    assert sodio["fecha_clinica"] is None and sodio["valor"] == 140
    assert "sin fecha en la hoja" in sodio["texto_origen"]
    assert "unknown" in sodio["razon_auditoria"]
    analito = _filas(db, "SELECT * FROM infon WHERE codigo = 'analito-no-catalogado'")[0]
    assert analito["sistema"] == SISTEMA_BITACORA
    assert analito["estado"] == "ALERTA" and analito["valor_texto"] == "positivo"
    assert analito["valor"] is None
    assert all(
        fila["estado"] != "VALIDADO" for fila in _filas(db, "SELECT estado FROM infon")
    )
    assert {fila["origen"] for fila in _filas(db, "SELECT origen FROM tic")} == {
        "bitacora"
    }
    orden = _filas(db, "SELECT * FROM orden")[0]
    assert orden["origen"] == "bitacora" and orden["solicitante"] == "bitacora"
    assert orden["prescriptor"] is None
    assert len(_filas(db, "SELECT id FROM alerta_paciente")) == 1
    assert len(_filas(db, "SELECT id FROM procedencia_fhir")) == 1

    eventos = sqlite3.connect(almacen.ruta).execute(
        "SELECT json FROM recurso WHERE tipo = 'AuditEvent'"
    )
    texto = " ".join(fila[0] for fila in eventos)
    assert "PA001" not in texto and "Hallazgo sintetico" not in texto and texto


def test_reimportar_no_duplica(tmp_path):
    datos = bundle()
    db, _, primero = _importar(tmp_path, datos)
    pacientes = len(_filas(db, "SELECT id FROM paciente"))
    infones = len(_filas(db, "SELECT id FROM infon"))
    _, _, segundo = _importar(tmp_path, datos)
    assert segundo.creados == 0 and segundo.actualizados == 0
    assert segundo.sin_cambio == primero.creados
    assert len(_filas(db, "SELECT id FROM paciente")) == pacientes
    assert len(_filas(db, "SELECT id FROM infon")) == infones
    assert len(_filas(db, "SELECT id FROM episodio")) == 2


def test_un_bundle_posterior_actualiza_y_uno_anterior_no(tmp_path):
    db, _, _ = _importar(
        tmp_path, bundle(glucosa=110, actualizado="2026-06-01T00:00:00+00:00")
    )
    _, _, nuevo = _importar(
        tmp_path, bundle(glucosa=140, actualizado="2026-06-02T00:00:00+00:00")
    )
    assert nuevo.creados == 0 and nuevo.actualizados > 0
    assert (
        _filas(db, "SELECT valor FROM infon WHERE codigo = '2345-7'")[0]["valor"] == 140
    )
    assert len(_filas(db, "SELECT id FROM infon WHERE codigo = '2345-7'")) == 1

    with pytest.raises(ImportacionRechazada, match="anterior"):
        _importar(tmp_path, bundle(glucosa=90, actualizado="2026-05-01T00:00:00+00:00"))
    assert (
        _filas(db, "SELECT valor FROM infon WHERE codigo = '2345-7'")[0]["valor"] == 140
    )


def test_rechaza_patient_name_y_una_cedula(tmp_path):
    db, almacen = _abrir(tmp_path)
    nombrado = _minimo(
        {"resourceType": "Patient", "id": _uid("p"), "name": [{"family": _PROHIBIDO}]}
    )
    with pytest.raises(ImportacionRechazada, match="name") as exc:
        importar(nombrado, db=db, almacen=almacen, aprobado_por="Revisor sintetico")
    assert _PROHIBIDO not in str(exc.value)
    assert _filas(db, "SELECT id FROM paciente") == []

    cedula = _minimo(
        {
            "resourceType": "Patient",
            "id": _uid("p2"),
            "identifier": [{"system": "http://example.org/cedula", "value": _CEDULA}],
        }
    )
    with pytest.raises(ImportacionRechazada, match="seudónimo") as exc_id:
        importar(cedula, db=db, almacen=almacen, aprobado_por="Revisor sintetico")
    assert _CEDULA not in str(exc_id.value)
    assert _filas(db, "SELECT id FROM paciente") == []
    crudo = " ".join(
        fila[0]
        for fila in sqlite3.connect(almacen.ruta).execute(
            "SELECT json FROM recurso WHERE tipo = 'AuditEvent'"
        )
    )
    assert _PROHIBIDO not in crudo and _CEDULA not in crudo


def test_el_reingreso_e2_no_duplica_e1(tmp_path):
    db, _, _ = _importar(tmp_path, bundle(encuentros=("E1",)))
    _importar(tmp_path, bundle(encuentros=("E1", "E2")))
    claves = sorted(fila["clave"] for fila in _filas(db, "SELECT clave FROM episodio"))
    assert claves == ["PA001-E1", "PA001-E2"]
    assert len(_filas(db, "SELECT id FROM paciente")) == 1
    assert len(_filas(db, "SELECT id FROM infon WHERE codigo = '2345-7'")) == 1
    assert (
        len(_filas(db, "SELECT id FROM infon WHERE codigo = 'analito-no-catalogado'"))
        == 1
    )


def test_dry_run_no_escribe_y_la_cli_solo_cuenta(tmp_path, capsys):
    db, almacen = _abrir(tmp_path)
    informe = importar(bundle(), db=db, almacen=almacen, dry_run=True)
    assert informe.creados == 13 and informe.dry_run == 1
    assert _filas(db, "SELECT id FROM paciente") == []

    ruta = tmp_path / "censo.json"
    ruta.write_text(json.dumps(bundle()), encoding="utf-8")
    codigo = main(
        [
            "importar-fhir",
            str(ruta),
            "--db",
            str(tmp_path / "cli.db"),
            "--almacen",
            str(tmp_path / "cli-fhir.db"),
            "--aprobado-por",
            "Revisor sintetico",
        ]
    )
    salida = capsys.readouterr().out
    assert codigo == 0 and "creados=13" in salida and "PA001" not in salida


def test_la_ruta_solo_acepta_localhost(tmp_path):
    ajustes = Settings(
        db_path=tmp_path / "h.db",
        fhir_almacen_path=tmp_path / "a.db",
        autocargar_semilla=False,
        autocargar_tarifario=False,
    )
    contexto = AppContext(ajustes)
    app = crear_app(ajustes)
    app.dependency_overrides[get_context] = lambda: contexto
    cuerpo = bundle(encuentros=("E1",))
    with TestClient(app, client=("10.0.0.8", 9)) as remoto:
        assert remoto.post("/api/fhir/importar", json=cuerpo).status_code == 403
    with TestClient(app, client=("127.0.0.1", 9)) as local:
        proxy = local.post(
            "/api/fhir/importar",
            json=cuerpo,
            headers={
                "X-Forwarded-For": "10.0.0.8",
                "X-HolonMed-Aprobado-Por": "Revisor sintetico",
            },
        )
        assert proxy.status_code == 403
        falta = local.post("/api/fhir/importar", json=cuerpo)
        assert falta.status_code == 422
        ok = local.post(
            "/api/fhir/importar",
            json=cuerpo,
            headers={"X-HolonMed-Aprobado-Por": "Revisor sintetico"},
        )
        assert ok.status_code == 200 and ok.json()["creados"] > 0
        assert "PA001" not in ok.text
    contexto.database.cerrar()


def test_una_base_anterior_recibe_las_columnas_del_censo(tmp_path):
    ruta = tmp_path / "vieja.db"
    cx = sqlite3.connect(ruta)
    cx.executescript(
        """
        CREATE TABLE paciente (id TEXT PRIMARY KEY, nombre TEXT NOT NULL,
            edad INTEGER, sexo TEXT, telefono TEXT,
            antecedentes TEXT NOT NULL DEFAULT '', creado TEXT NOT NULL);
        CREATE TABLE episodio (id INTEGER PRIMARY KEY, paciente_id TEXT NOT NULL,
            abierto TEXT NOT NULL, motivo TEXT NOT NULL DEFAULT '',
            alcance_base TEXT NOT NULL DEFAULT 'comprehensiva');
        CREATE TABLE tic (id INTEGER PRIMARY KEY, paciente_id TEXT NOT NULL,
            timestamp TEXT NOT NULL, skill TEXT NOT NULL,
            texto_original TEXT NOT NULL, resumen TEXT NOT NULL DEFAULT '',
            inferencia TEXT);
        CREATE TABLE infon (id INTEGER PRIMARY KEY, tic_id INTEGER NOT NULL,
            paciente_id TEXT NOT NULL, concepto_id INTEGER, timestamp TEXT NOT NULL,
            texto_origen TEXT NOT NULL, termino_propuesto TEXT NOT NULL,
            termino TEXT NOT NULL, estado TEXT NOT NULL,
            confianza REAL NOT NULL DEFAULT 0, score_ontologico REAL NOT NULL DEFAULT 0,
            score_logico REAL NOT NULL DEFAULT 0, razon_auditoria TEXT NOT NULL DEFAULT '',
            origen_skill TEXT NOT NULL DEFAULT '');
        CREATE TABLE orden (id INTEGER PRIMARY KEY, paciente_id TEXT NOT NULL,
            timestamp TEXT NOT NULL, termino TEXT NOT NULL,
            solicitante TEXT NOT NULL DEFAULT 'medico',
            estado TEXT NOT NULL DEFAULT 'pendiente');
        """
    )
    cx.commit()
    cx.close()
    db = Database(ruta)
    assert "pseudonimo" in _columnas(db, "paciente")
    assert "clave" in _columnas(db, "episodio")
    assert {"fecha_clinica", "valor_texto"} <= _columnas(db, "infon")
    assert "origen" in _columnas(db, "orden")
    tablas = {fila[0] for fila in db.conexion().execute("SELECT name FROM sqlite_master")}
    assert {
        "censo_ubicacion",
        "fhir_mapeo",
        "alerta_paciente",
        "procedencia_fhir",
        "auditoria_importacion",
    } <= tablas


def _columnas(db: Database, tabla: str) -> set[str]:
    return {fila[1] for fila in db.conexion().execute(f"PRAGMA table_info({tabla})")}


def _minimo(recurso: dict) -> dict:
    return {"resourceType": "Bundle", "type": "collection", "entry": [_entrada(recurso)]}


def test_sin_quien_aprueba_no_se_escribe(tmp_path, capsys):
    db, almacen = _abrir(tmp_path)
    with pytest.raises(ImportacionRechazada, match="aprueba"):
        importar(bundle(encuentros=("E1",)), db=db, almacen=almacen)
    assert _filas(db, "SELECT id FROM paciente") == []

    ruta = tmp_path / "censo.json"
    ruta.write_text(json.dumps(bundle(encuentros=("E1",))), encoding="utf-8")
    codigo = main(
        [
            "importar-fhir",
            str(ruta),
            "--db",
            str(tmp_path / "cli.db"),
            "--almacen",
            str(tmp_path / "cli-fhir.db"),
        ]
    )
    assert codigo == 1 and "aprueba" in capsys.readouterr().err
    cli = Database(tmp_path / "cli.db")
    assert _filas(cli, "SELECT id FROM paciente") == []


def test_si_el_almacen_no_escribe_el_dato_queda_y_la_auditoria_tambien(tmp_path):
    class _NoEntrega(AlmacenFHIR):
        def registrar_importacion(self, **_kwargs: object) -> None:
            raise sqlite3.OperationalError("no se puede auditar")

    db = Database(tmp_path / "h.db")
    roto = _NoEntrega(tmp_path / "a.db")
    informe = importar(
        bundle(encuentros=("E1",)),
        db=db,
        almacen=roto,
        aprobado_por="Revisor sintetico",
    )
    assert informe.auditoria_pendiente == 1
    assert len(_filas(db, "SELECT id FROM paciente")) == 1
    pendiente = _filas(db, "SELECT entregada FROM auditoria_importacion")
    assert len(pendiente) == 1 and pendiente[0]["entregada"] is None

    sano = AlmacenFHIR(roto.ruta)
    otra = importar(
        bundle(encuentros=("E1",)),
        db=db,
        almacen=sano,
        aprobado_por="Revisor sintetico",
    )
    assert otra.auditoria_pendiente == 0
    assert all(
        fila["entregada"] is not None
        for fila in _filas(db, "SELECT entregada FROM auditoria_importacion")
    )
    eventos = sqlite3.connect(sano.ruta).execute(
        "SELECT json FROM recurso WHERE tipo = 'AuditEvent' AND json LIKE '%importar-fhir%'"
    )
    assert len(list(eventos)) >= 1


def test_un_cambio_de_cama_actualiza_la_ubicacion(tmp_path):
    datos = bundle(encuentros=("E1",), actualizado="2026-06-01T00:00:00+00:00")
    db, _, _ = _importar(tmp_path, datos)
    for entrada in datos["entry"]:
        if entrada["resource"].get("name") == "Cama 12":
            entrada["resource"]["name"] = "Cama 18"
    _, _, informe = _importar(tmp_path, datos)
    assert informe.actualizados >= 1 and informe.creados == 0
    cama = _filas(
        db,
        """SELECT cama FROM censo_ubicacion u
            JOIN episodio e ON e.id = u.episodio_id WHERE e.clave = 'PA001-E1'""",
    )[0]
    assert cama["cama"] == "Cama 18"
    assert len(_filas(db, "SELECT id FROM episodio")) == 1


def test_un_antecedente_ausente_no_entra_en_la_ficha(tmp_path):
    datos = bundle(encuentros=())
    datos["entry"].append(
        _entrada(
            {
                "resourceType": "Condition",
                "id": _uid("ausente"),
                "clinicalStatus": _concepto(_CLIN, "resolved", "Resolved"),
                "category": [_concepto(_CAT, "problem-list-item", "Problem")],
                "code": _concepto(
                    SISTEMA_BITACORA, "factor-ausente", "Alcoholismo sintetico"
                ),
                "subject": _ref("paciente"),
            }
        )
    )
    db, _, _ = _importar(tmp_path, datos)
    ficha = _filas(db, "SELECT antecedentes FROM paciente")[0]["antecedentes"]
    assert ficha == "Antecedente sintetico"
    assert "Alcoholismo" not in ficha
    polaridad = _filas(db, "SELECT polaridad FROM infon WHERE codigo = 'factor-ausente'")[
        0
    ]
    assert polaridad["polaridad"] == "ausente"


def _obs(nombre: str, **campos: object) -> dict:
    return {
        "resourceType": "Observation",
        "id": _uid(nombre),
        "status": "final",
        "category": [
            _concepto(
                "http://terminology.hl7.org/CodeSystem/observation-category",
                "laboratory",
                "Laboratory",
            )
        ],
        "subject": _ref("paciente"),
        **campos,
    }


def _hoja_real() -> dict:
    """Lo que trae la hoja y el importador rechazaba: cada caso, una vez."""
    datos = bundle(encuentros=())
    datos["entry"] = [e for e in datos["entry"] if e["resource"]["id"] != _uid("edad")]
    extra = [
        {
            "resourceType": "Condition",
            "id": _uid("sin-estado"),
            "category": [_concepto(_CAT, "problem-list-item", "Problem")],
            "code": {"text": "Antecedente sin estado sintetico"},
            "subject": _ref("paciente"),
        },
        _obs(
            "sin-unidad",
            code=_concepto(LOINC, "2160-0", "Creatinina"),
            valueQuantity={"value": 1.4},
        ),
        _obs(
            "texto-propio",
            code={
                "coding": [
                    {
                        "system": LOINC,
                        "code": "718-7",
                        "display": "Hemoglobin [Mass/volume] in Blood",
                    }
                ],
                "text": "Hb",
            },
            valueQuantity={"value": 12.0},
        ),
        _obs("sin-valor", code=_concepto(LOINC, "1975-2", "Bilirrubina")),
        _obs(
            "ausente",
            code=_concepto(LOINC, "1742-6", "ALT"),
            dataAbsentReason={
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/data-absent-reason",
                        "code": "not-performed",
                    }
                ]
            },
        ),
        _obs(
            "menor-que",
            code=_concepto(LOINC, "1988-5", "PCR"),
            valueQuantity={
                "value": 0.5,
                "comparator": "<",
                "unit": "mg/dL",
                "system": UCUM,
                "code": "mg/dL",
            },
        ),
        {
            "resourceType": "Observation",
            "id": _uid("edad-meses"),
            "status": "final",
            "code": _concepto(LOINC, "30525-0", "Edad"),
            "subject": _ref("paciente"),
            "valueQuantity": {"value": 3, "unit": "a", "system": UCUM, "code": "a"},
            "component": [
                {
                    "code": {"text": "Meses"},
                    "valueQuantity": {
                        "value": 5,
                        "unit": "mo",
                        "system": UCUM,
                        "code": "mo",
                    },
                }
            ],
        },
        {
            "resourceType": "Provenance",
            "id": _uid("prov-codigo"),
            "target": [_ref("paciente")],
            "recorded": "2026-04-02T10:00:00+00:00",
            "agent": [{"who": {"display": "Bitacora de censo"}}],
            "activity": {"coding": [{"system": SISTEMA_BITACORA, "code": "exportacion"}]},
        },
    ]
    datos["entry"].extend(_entrada(r) for r in extra)
    return datos


def test_la_hoja_real_entra_sin_inventar_nada(tmp_path):
    db, _, informe = _importar(tmp_path, _hoja_real())
    assert informe.pacientes == 1 and informe.edades == 1

    def uno(sql: str) -> sqlite3.Row:
        filas = _filas(db, sql)
        assert len(filas) == 1
        return filas[0]

    # Antecedente sin clinicalStatus: guardado, pero fuera de la ficha.
    sin_estado = uno(
        "SELECT * FROM infon WHERE termino = 'Antecedente sin estado sintetico'"
    )
    assert sin_estado["criterio"] == "antecedente-sin-estado"
    assert "activo o resuelto" in sin_estado["razon_auditoria"]
    ficha = uno("SELECT antecedentes, edad FROM paciente")
    assert ficha["antecedentes"] == "Antecedente sintetico"
    assert ficha["edad"] == 3

    sin_unidad = uno("SELECT * FROM infon WHERE codigo = '2160-0'")
    assert sin_unidad["valor"] == 1.4 and sin_unidad["unidad"] is None
    assert "unidad" in sin_unidad["razon_auditoria"]

    propio = uno("SELECT * FROM infon WHERE codigo = '718-7'")
    assert propio["termino"] == "Hb" and propio["sistema"] == LOINC

    for codigo, motivo in (("1975-2", "no trae resultado"), ("1742-6", "not-performed")):
        fila = uno(f"SELECT * FROM infon WHERE codigo = '{codigo}'")
        assert fila["criterio"] == "laboratorio-sin-resultado"
        assert fila["valor"] is None and fila["valor_texto"] is None
        assert motivo in fila["razon_auditoria"]

    menor = uno("SELECT * FROM infon WHERE codigo = '1988-5'")
    assert menor["valor"] is None and menor["valor_texto"] == "<0.5 mg/dL"

    actividades = {
        f["actividad"] for f in _filas(db, "SELECT actividad FROM procedencia_fhir")
    }
    assert f"{SISTEMA_BITACORA}|exportacion" in actividades
    assert all(f["estado"] != "VALIDADO" for f in _filas(db, "SELECT estado FROM infon"))


@pytest.mark.parametrize(
    ("anios", "meses", "motivo"),
    [
        (0, 5, "menos de un año"),
        (3, 12, "entero de 0 a 11"),
        (3, 4.5, "entero de 0 a 11"),
    ],
)
def test_una_edad_con_meses_dudosa_se_rechaza(tmp_path, anios, meses, motivo):
    datos = _hoja_real()
    for entrada in datos["entry"]:
        if entrada["resource"]["id"] == _uid("edad-meses"):
            entrada["resource"]["valueQuantity"]["value"] = anios
            entrada["resource"]["component"][0]["valueQuantity"]["value"] = meses
    db, almacen = _abrir(tmp_path)
    with pytest.raises(ImportacionRechazada, match=motivo):
        importar(datos, db=db, almacen=almacen, aprobado_por="Revisor sintetico")
    assert _filas(db, "SELECT id FROM paciente") == []


def test_valor_y_ausencia_a_la_vez_se_rechaza(tmp_path):
    datos = _hoja_real()
    for entrada in datos["entry"]:
        if entrada["resource"]["id"] == _uid("ausente"):
            entrada["resource"]["valueQuantity"] = {"value": 30}
    db, almacen = _abrir(tmp_path)
    with pytest.raises(ImportacionRechazada, match="no se elige"):
        importar(datos, db=db, almacen=almacen, aprobado_por="Revisor sintetico")


def test_la_cli_importa_sin_ciclo_de_imports():
    """En un intérprete limpio, entrar por fhir.importar (como el CLI) no rompe."""
    import subprocess
    import sys

    salida = subprocess.run(
        [sys.executable, "-c", "import holonmed.fhir.importar"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert salida.returncode == 0, salida.stderr
