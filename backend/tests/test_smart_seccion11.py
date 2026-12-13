"""Sección 11 de PROPUESTA-SMART-4d.md: lo que ninguna otra prueba mira entera.

- Ningún valor de token, código ni verifier aparece en el almacén, en la base
  de trabajo, en las respuestas, en los errores ni en los registros.
- La ruta de /api/chat no llega al flujo SMART ni a la escritura.
- Una propuesta creada en una sesión queda con revisor = el fhirUser de esa
  sesión (D4d-10).
"""

import ast
import logging
from pathlib import Path

import pytest
from smart_falso import BASE, CODIGO, PACIENTE, PRACTITIONER, TOKEN
from test_fhir import SKILL, _infon, _tic
from test_rutas_smart import CABECERA_CSRF, Entorno, _guardar

from holonmed.api.app import OcultarCodigoSmart
from holonmed.core.skills import Skill
from holonmed.fhir.almacen import HOLONMED
from holonmed.fhir.desde_tic import propuesta_desde_tic
from holonmed.fhir.recursos import construir

CLIENTE_DE_PRUEBAS = "httpx2"
RAIZ = Path(__file__).resolve().parents[1] / "holonmed"
SECRETOS = (TOKEN, CODIGO)


def test_ningun_token_queda_en_ningun_sitio(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    e = Entorno(tmp_path)
    respuestas = []
    with e.cliente:
        pid = _guardar(e)
        # Un intento fallido (firma de otra llave) y uno logrado.
        e.expediente.claims_extra = {"nonce": "otro"}
        respuestas.append(e.retorno())
        e.expediente.claims_extra = {}
        r = e.iniciar()
        respuestas.append(r)
        q = e.expediente.autorizar(r.headers["location"])
        r = e.cliente.get("/api/smart/retorno", params=q)
        respuestas.append(r)
        sesion = r.json()
        respuestas.append(e.cliente.get("/api/smart/sesion"))
        respuestas.append(e.cliente.get(f"/api/fhir/propuestas/{pid}"))
        # Una escritura rechazada por el expediente y la sesión que se cae.
        e.expediente.transaccion_status = 403
        respuestas.append(
            e.cliente.post(
                f"/api/fhir/propuestas/{pid}/aprobar",
                json={},
                headers={CABECERA_CSRF: sesion["csrf"]},
            )
        )
        eventos = e.almacen.auditoria(HOLONMED)
    for secreto in SECRETOS:
        assert secreto.encode() not in (tmp_path / "fhir.db").read_bytes()
        assert secreto.encode() not in (tmp_path / "h.db").read_bytes()
        assert secreto not in str(eventos)
        # Los registros de HolonMed y de uvicorn; no el del cliente de pruebas,
        # que hace de navegador y no existe en producción.
        propios = [r.getMessage() for r in caplog.records if r.name != CLIENTE_DE_PRUEBAS]
        assert secreto not in "\n".join(propios)
        for r in respuestas:
            assert secreto not in r.text
            assert secreto not in " ".join(r.headers.get_list("set-cookie"))
    # El verifier tampoco: va del backend al servidor y a ningún otro sitio.
    canje = next(p for p in e.expediente.peticiones if p.url.path.endswith("/token"))
    verifier = dict(x.split("=", 1) for x in canje.content.decode().split("&"))[
        "code_verifier"
    ]
    assert verifier not in caplog.text and verifier not in str(eventos)
    assert {r.name for r in caplog.records if CODIGO in r.getMessage()} <= {
        CLIENTE_DE_PRUEBAS
    }
    e.ctx.database.cerrar()


def test_el_registro_de_httpx_oculta_code_aunque_la_url_sea_un_objeto():
    import httpx

    registro = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        'HTTP Request: %s %s "%s %d %s"',
        (
            "GET",
            httpx.URL(f"http://localhost:8000/api/smart/retorno?code={CODIGO}&state=x"),
            "HTTP/1.1",
            200,
            "OK",
        ),
        None,
    )
    OcultarCodigoSmart().filter(registro)
    assert CODIGO not in registro.getMessage()


def test_el_registro_de_accesos_oculta_code_y_state():
    registro = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        (
            "127.0.0.1:5000",
            "GET",
            f"/api/smart/retorno?code={CODIGO}&state=abc",
            "1.1",
            200,
        ),
        None,
    )
    OcultarCodigoSmart().filter(registro)
    texto = registro.getMessage()
    assert CODIGO not in texto and "state=abc" not in texto
    assert "code=[oculto]" in texto


def _importa_o_usa(ruta: Path) -> set[str]:
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    nombres: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.ImportFrom) and nodo.module:
            nombres.add(nodo.module)
            nombres.update(a.name for a in nodo.names)
        elif isinstance(nodo, ast.Import):
            nombres.update(a.name for a in nodo.names)
        elif isinstance(nodo, ast.Attribute):
            nombres.add(nodo.attr)
    return nombres


def test_la_ruta_del_chat_no_llega_al_flujo_smart_ni_a_la_escritura():
    """Regla 4: la cadena que redacta no tiene ruta hacia la ejecución."""
    prohibidos = {
        "fhir",
        "smart",
        "almacen",
        "expediente",
        "sesion",
        "sesiones_smart",
        "almacen_fhir",
        "fhir_transporte",
        "EscritorExpediente",
        "exigir_sesion",
        "escribir",
    }
    for modulo in ("chat.py", "confirmaciones.py"):
        usados = _importa_o_usa(RAIZ / "api" / "routes" / modulo)
        assert not (usados & prohibidos), (modulo, usados & prohibidos)
    # Ni el cliente del modelo ni el núcleo conocen el flujo.
    for ruta in [*(RAIZ / "llm").glob("*.py"), *(RAIZ / "core").glob("*.py")]:
        usados = _importa_o_usa(ruta)
        assert not {m for m in usados if "fhir" in m or "smart" in m}, ruta


def test_las_rutas_no_importan_el_lector_holonmed():
    for ruta in (RAIZ / "api").rglob("*.py"):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.ImportFrom) and "almacen" in (nodo.module or ""):
                assert "HOLONMED" not in {a.name for a in nodo.names}, ruta
                assert "_Sistema" not in {a.name for a in nodo.names}, ruta


def test_una_propuesta_creada_en_una_sesion_lleva_su_fhiruser(tmp_path):
    """D4d-10: el revisor es quien está autenticado al crear la propuesta."""
    e = Entorno(tmp_path)
    with e.cliente:
        e.autenticar()
        [sesion] = list(e.ctx.sesiones_smart._sesiones.values())
        skill = Skill("sintetico", SKILL)
        p = propuesta_desde_tic(
            _tic(skill, [_infon()], paciente_id=PACIENTE),
            skill,
            revisor=sesion.revisor,
            instante="2026-12-12T11:00:00+00:00",
            version_vocabulario="0.1.0",
        )
        assert p.revisor == f"{BASE}/Practitioner/{PRACTITIONER}"
        pid = e.almacen.guardar(
            construir(p), paciente=p.paciente, regla=p.regla, revisor=sesion.revisor
        )
        assert e.almacen.propuesta(pid, HOLONMED)["revisor"] == p.revisor
        assert [
            x["propuesta_id"] for x in e.cliente.get("/api/fhir/propuestas").json()
        ] == [pid]
    e.ctx.database.cerrar()


@pytest.mark.parametrize("ruta", ["/api/smart/inicio", "/api/fhir/propuestas"])
def test_sin_configuracion_smart_el_sistema_arranca(tmp_path, ruta):
    e = Entorno(tmp_path, smart_client_id=None)
    with e.cliente:
        assert e.cliente.get("/health").status_code == 200
        assert e.cliente.get(ruta, follow_redirects=False).status_code == 503
    e.ctx.database.cerrar()
