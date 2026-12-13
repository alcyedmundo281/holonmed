"""Las rutas SMART y del almacén, de punta a punta, contra un expediente de mentira.

Servidor de autorización y servidor FHIR falsos (`httpx.MockTransport`), JWKS
generado en la prueba, datos sintéticos. Cada caso de la sección 9 de
PROPUESTA-SMART-4d.md se detiene, no envía ninguna transacción y deja su
AuditEvent con el motivo.
"""

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from smart_falso import (
    BASE,
    CLIENTE,
    CODIGO,
    PACIENTE,
    PRACTITIONER,
    RETORNO,
    TOKEN,
    Expediente,
)

from holonmed.api.app import crear_app
from holonmed.api.deps import AppContext, get_context
from holonmed.api.routes.smart import CABECERA_CSRF, COOKIE_INICIO, COOKIE_SESION
from holonmed.config import Settings
from holonmed.fhir.almacen import HOLONMED
from holonmed.fhir.modelos import (
    AccionPropuesta,
    Codigo,
    Evidencia,
    Propuesta,
    Revisor,
)
from holonmed.fhir.recursos import construir, ref

T0 = "2026-12-12T10:00:00+00:00"
FHIR_USER = f"{BASE}/Practitioner/{PRACTITIONER}"


def _ajustes(tmp_path, **cambios) -> Settings:
    datos = dict(
        db_path=tmp_path / "h.db",
        fhir_almacen_path=tmp_path / "fhir.db",
        autocargar_semilla=False,
        autocargar_tarifario=False,
        fhir_expediente_url=BASE,
        smart_client_id=CLIENTE,
        smart_redirect_uri=RETORNO,
    )
    datos.update(cambios)
    return Settings(_env_file=None, **datos)


class Entorno:
    def __init__(self, tmp_path, **ajustes):
        self.expediente = Expediente()
        self.ctx = AppContext(_ajustes(tmp_path, **ajustes))
        self.ctx.fhir_transporte = self.expediente.transporte
        app = crear_app(self.ctx.settings)
        app.dependency_overrides[get_context] = lambda: self.ctx
        self.cliente = TestClient(app, base_url="http://localhost:8000")

    @property
    def almacen(self):
        return self.ctx.almacen_fhir

    def iniciar(self):
        r = self.cliente.get("/api/smart/inicio", follow_redirects=False)
        assert r.status_code == 302, r.text
        return r

    def autenticar(self) -> dict:
        r = self.iniciar()
        q = self.expediente.autorizar(r.headers["location"])
        r = self.cliente.get("/api/smart/retorno", params=q)
        assert r.status_code == 200, r.text
        return r.json()

    def retorno(self, **cambios):
        r = self.iniciar()
        q = self.expediente.autorizar(r.headers["location"])
        q.update(cambios)
        return self.cliente.get(
            "/api/smart/retorno", params={k: v for k, v in q.items() if v is not None}
        )

    def auditoria(self):
        return self.almacen.auditoria(HOLONMED)

    def ultimo_fallo(self) -> str:
        fallos = [e for e in self.auditoria() if e["outcome"] == "4"]
        assert fallos, "no quedó ningún AuditEvent de fallo"
        return fallos[-1]["outcomeDesc"]


@pytest.fixture
def entorno(tmp_path):
    e = Entorno(tmp_path)
    with e.cliente:
        yield e
    e.ctx.database.cerrar()


def _revisor(paciente=PACIENTE, fhir_user=FHIR_USER) -> Revisor:
    pr = fhir_user.rsplit("/", 2)
    return Revisor(
        fhir_user=fhir_user,
        practitioner=f"{pr[-2]}/{pr[-1]}",
        nombre="Dra. Sintética Uno",
        paciente=f"Patient/{paciente}",
    )


def _guardar(entorno, revisor=None, paciente=PACIENTE) -> str:
    revisor = revisor or _revisor(paciente)
    p = Propuesta(
        paciente=f"Patient/{paciente}",
        tipo="hipotesis",
        concepto=Codigo(sistema="holonmed", codigo="HM:6015", texto="Sintética"),
        estado_propuesto="provisional",
        regla="abduccion",
        probabilidad_posterior=0.42,
        probabilidad_previa=0.05,
        protocolo="sintetico",
        protocolo_version="0.1.0",
        evidencia=[
            Evidencia(
                concepto=Codigo(sistema="holonmed", codigo="HM:0501", texto="Signo"),
                polaridad="presente",
                lr=4.0,
                efectivo=T0,
                origen="texto_libre",
            )
        ],
        acciones=[
            AccionPropuesta(
                tipo="ServiceRequest",
                concepto=Codigo(sistema="holonmed", codigo="HM:9001", texto="Prueba"),
                protocolo="sintetico",
                protocolo_version="0.1.0",
            )
        ],
        revisor=revisor.fhir_user,
        instante=T0,
        version_vocabulario="0.1.0",
    )
    return entorno.almacen.guardar(
        construir(p), paciente=p.paciente, regla=p.regla, revisor=revisor
    )


def _aprobar(entorno, pid, sesion=None, **cuerpo):
    headers = {CABECERA_CSRF: sesion["csrf"]} if sesion else {}
    return entorno.cliente.post(
        f"/api/fhir/propuestas/{pid}/aprobar", json=cuerpo, headers=headers
    )


# --- Flujo completo ---------------------------------------------------------


def test_flujo_completo_con_un_practitioner_activo(entorno):
    pid = _guardar(entorno)
    sesion = entorno.autenticar()
    assert sesion["fhirUser"] == FHIR_USER
    assert sesion["paciente"] == f"Patient/{PACIENTE}"
    assert sesion["nombre"] == "Dra. Sintética Uno"
    assert TOKEN not in str(sesion)

    lista = entorno.cliente.get("/api/fhir/propuestas").json()
    assert [p["propuesta_id"] for p in lista] == [pid]
    propuesta = entorno.cliente.get(f"/api/fhir/propuestas/{pid}").json()
    sr = next(r for r in propuesta["recursos"] if r["resourceType"] == "ServiceRequest")

    r = _aprobar(entorno, pid, sesion, acciones=[ref(sr)])
    assert r.status_code == 200, r.text
    [transaccion] = entorno.expediente.transacciones()
    assert transaccion.headers["Authorization"] == f"Bearer {TOKEN}"
    import json

    entradas = [e["resource"] for e in json.loads(transaccion.content)["entry"]]
    prov = next(e for e in entradas if e["resourceType"] == "Provenance")
    cond = next(e for e in entradas if e["resourceType"] == "Condition")
    who = {"reference": f"Practitioner/{PRACTITIONER}", "display": "Dra. Sintética Uno"}
    assert prov["agent"][0]["who"] == who
    assert cond["recorder"] == cond["asserter"] == who

    eventos = entorno.auditoria()
    login = [e for e in eventos if e["type"]["code"] == "110114" and e["outcome"] == "0"]
    detalle = {d["type"]: d["valueString"] for d in login[0]["entity"][0]["detail"]}
    assert detalle["fhirUser"] == FHIR_USER
    assert detalle["client_id"] == CLIENTE
    assert detalle["paciente"] == f"Patient/{PACIENTE}"
    assert "user/Practitioner.r" in detalle["scope"]
    ficha = [
        e
        for e in eventos
        if e["action"] == "R"
        and e.get("entity", [{}])[0].get("what", {}).get("reference") == FHIR_USER
    ]
    assert ficha and ficha[0]["outcome"] == "0"


def test_la_peticion_al_token_es_de_cliente_publico_con_pkce(entorno):
    r = entorno.iniciar()
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"]
    entorno.cliente.get(
        "/api/smart/retorno", params=entorno.expediente.autorizar(r.headers["location"])
    )
    [canje] = [p for p in entorno.expediente.peticiones if p.url.path.endswith("/token")]
    form = parse_qs(canje.content.decode())
    assert form["code"] == [CODIGO] and form["client_id"] == [CLIENTE]
    assert "client_secret" not in form and "authorization" not in canje.headers
    assert len(form["code_verifier"][0]) >= 43


def test_las_cookies_son_httponly_strict_y_no_llevan_el_token(entorno):
    r = entorno.iniciar()
    inicio = r.headers["set-cookie"]
    assert "HttpOnly" in inicio and "samesite=lax" in inicio.lower()
    q = entorno.expediente.autorizar(r.headers["location"])
    r = entorno.cliente.get("/api/smart/retorno", params=q)
    cookies = r.headers.get_list("set-cookie")
    sesion = next(c for c in cookies if c.startswith(COOKIE_SESION))
    assert "HttpOnly" in sesion and "samesite=strict" in sesion.lower()
    assert "Max-Age=" in sesion
    assert "Secure" not in sesion  # localhost
    assert TOKEN not in " ".join(cookies) and CODIGO not in " ".join(cookies)
    assert any(c.startswith(COOKIE_INICIO) and "Max-Age=0" in c for c in cookies)


def test_fuera_de_localhost_la_cookie_es_secure(tmp_path):
    e = Entorno(tmp_path, smart_redirect_uri="https://holonmed.invalid/api/smart/retorno")
    with e.cliente:
        r = e.iniciar()
        assert "Secure" in r.headers["set-cookie"]


def test_cerrar_la_sesion_descarta_el_token(entorno):
    sesion = entorno.autenticar()
    assert entorno.cliente.post("/api/smart/cerrar").status_code == 403  # sin CSRF
    r = entorno.cliente.post("/api/smart/cerrar", headers={CABECERA_CSRF: sesion["csrf"]})
    assert r.status_code == 200
    assert entorno.cliente.get("/api/smart/sesion").status_code == 401


# --- Sección 9: configuración y lanzamiento --------------------------------


@pytest.mark.parametrize(
    "falta", ["fhir_expediente_url", "smart_client_id", "smart_redirect_uri"]
)
def test_sin_configuracion_arranca_y_la_ruta_falla_cerrada(tmp_path, falta):
    e = Entorno(tmp_path, **{falta: None})
    with e.cliente:
        for metodo, ruta in [
            ("get", "/api/smart/inicio"),
            ("get", "/api/fhir/propuestas"),
            ("post", "/api/fhir/propuestas/x/aprobar"),
        ]:
            extra = {"json": {}} if metodo == "post" else {}
            r = getattr(e.cliente, metodo)(ruta, follow_redirects=False, **extra)
            assert r.status_code == 503
            assert f"HOLONMED_{falta.upper()}" in r.json()["detail"]
        assert e.expediente.peticiones == []
        assert "fallo cerrado" in e.ultimo_fallo()


def test_varios_procesos_niegan_la_sesion(tmp_path, monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    e = Entorno(tmp_path)
    with e.cliente:
        r = e.cliente.get("/api/smart/inicio", follow_redirects=False)
        assert r.status_code == 503 and "varios procesos" in r.json()["detail"]
        assert e.expediente.peticiones == []


@pytest.mark.parametrize("params", [{"iss": BASE, "launch": "x"}, {"launch": "x"}])
def test_un_lanzamiento_desde_el_expediente_se_rechaza(entorno, params):
    r = entorno.cliente.get("/api/smart/inicio", params=params, follow_redirects=False)
    assert r.status_code == 400
    assert entorno.expediente.peticiones == []
    assert "D4d-3" in entorno.ultimo_fallo()


@pytest.mark.parametrize(
    ("config", "motivo"),
    [
        (None, "no responde"),
        ({"code_challenge_methods_supported": ["plain"]}, "S256"),
        ({"issuer": None}, "issuer"),
        ({"jwks_uri": None}, "jwks_uri"),
    ],
)
def test_sin_configuracion_smart_valida_no_hay_autorizacion(entorno, config, motivo):
    if config is None:
        entorno.expediente.config = None
    else:
        assert entorno.expediente.config is not None
        entorno.expediente.config.update(config)
        entorno.expediente.config = {
            k: v for k, v in entorno.expediente.config.items() if v is not None
        }
    r = entorno.cliente.get("/api/smart/inicio", follow_redirects=False)
    assert r.status_code == 502
    assert motivo in entorno.ultimo_fallo()


# --- Sección 9: state y error del servidor ---------------------------------


def test_un_state_cambiado_a_mano_se_rechaza(entorno):
    r = entorno.retorno(state="cambiado-a-mano")
    assert r.status_code == 400 and "state" in entorno.ultimo_fallo()
    assert not [p for p in entorno.expediente.peticiones if p.url.path.endswith("/token")]


def test_un_state_ya_usado_se_rechaza(entorno):
    r = entorno.iniciar()
    q = entorno.expediente.autorizar(r.headers["location"])
    assert entorno.cliente.get("/api/smart/retorno", params=q).status_code == 200
    entorno.cliente.cookies.set(COOKIE_INICIO, "x", path="/api/smart")
    assert entorno.cliente.get("/api/smart/retorno", params=q).status_code == 400
    assert "ya se usó" in entorno.ultimo_fallo()


def test_un_state_caducado_se_rechaza(entorno, monkeypatch):
    r = entorno.iniciar()
    q = entorno.expediente.autorizar(r.headers["location"])
    t = entorno.ctx.sesiones_smart.ahora()
    monkeypatch.setattr(entorno.ctx.sesiones_smart, "_reloj", lambda: t + 301)
    assert entorno.cliente.get("/api/smart/retorno", params=q).status_code == 400
    assert "caducó" in entorno.ultimo_fallo() or "state" in entorno.ultimo_fallo()


def test_el_retorno_en_otro_navegador_se_rechaza(entorno):
    r = entorno.iniciar()
    q = entorno.expediente.autorizar(r.headers["location"])
    entorno.cliente.cookies.clear()
    assert entorno.cliente.get("/api/smart/retorno", params=q).status_code == 400
    assert "otro navegador" in entorno.ultimo_fallo()


def test_un_error_del_servidor_de_autorizacion_detiene(entorno):
    r = entorno.retorno(code=None, error="access_denied")
    assert r.status_code == 400
    assert "access_denied" in entorno.ultimo_fallo()


# --- Sección 9: respuesta del token (sección 5) ----------------------------


@pytest.mark.parametrize(
    ("token_extra", "claims_extra", "alg", "motivo"),
    [
        ({"id_token": None}, {}, "RS256", "id_token"),
        ({}, {}, "HS256", "llave pública"),
        ({}, {"iss": "https://otro.invalid/auth"}, "RS256", "emisor"),
        ({}, {"aud": "otro-cliente"}, "RS256", "aud"),
        ({}, {"exp": 1_000_000}, "RS256", "caducó"),
        ({}, {"nonce": "otro"}, "RS256", "nonce"),
        ({}, {"fhirUser": None}, "RS256", "fhirUser"),
        ({}, {"fhirUser": f"{BASE}/Patient/{PACIENTE}"}, "RS256", "profesional"),
        ({}, {"fhirUser": f"{BASE}/PractitionerRole/r1"}, "RS256", "profesional"),
        ({}, {"fhirUser": "https://otro.invalid/fhir/Practitioner/1"}, "RS256", "otro"),
        ({"expires_in": None}, {}, "RS256", "expires_in"),
        ({"token_type": "mac"}, {}, "RS256", "Bearer"),
        ({"patient": None}, {}, "RS256", "paciente"),
        ({"scope": "openid fhirUser launch/patient"}, {}, "RS256", "Practitioner.r"),
    ],
)
def test_una_respuesta_del_token_que_no_sirve_no_abre_sesion(
    entorno, token_extra, claims_extra, alg, motivo
):
    pid = _guardar(entorno)
    entorno.expediente.token_extra = token_extra
    entorno.expediente.claims_extra = claims_extra
    entorno.expediente.alg = alg
    r = entorno.retorno()
    assert r.status_code == 403
    assert motivo in r.json()["detail"] and motivo in entorno.ultimo_fallo()
    assert COOKIE_SESION not in r.headers.get("set-cookie", "")
    assert entorno.cliente.get("/api/smart/sesion").status_code == 401
    assert _aprobar(entorno, pid).status_code == 401
    assert entorno.expediente.transacciones() == []


@pytest.mark.parametrize(
    ("ficha", "status", "motivo"),
    [
        (None, 404, "HTTP 404"),
        ("inactiva", 200, "inactiva"),
        ("otra", 200, "otro Practitioner"),
    ],
)
def test_una_ficha_inexistente_o_inactiva_no_abre_sesion(entorno, ficha, status, motivo):
    from smart_falso import ficha as hacer_ficha

    if ficha is None:
        entorno.expediente.ficha = None
    elif ficha == "inactiva":
        entorno.expediente.ficha = hacer_ficha(activa=False)
    else:
        entorno.expediente.ficha = hacer_ficha(id_="otra")
    r = entorno.retorno()
    assert r.status_code == 403 and motivo in entorno.ultimo_fallo()
    assert entorno.cliente.get("/api/smart/sesion").status_code == 401


# --- Sección 9: sesión, paciente, revisor, scopes, token ------------------


def test_sin_sesion_no_se_lee_ni_se_aprueba(entorno):
    pid = _guardar(entorno)
    assert entorno.cliente.get("/api/fhir/propuestas").status_code == 401
    assert entorno.cliente.get(f"/api/fhir/propuestas/{pid}").status_code == 401
    assert _aprobar(entorno, pid).status_code == 401
    assert "Sin sesión" in entorno.ultimo_fallo()
    assert entorno.expediente.transacciones() == []


def test_aprobar_sin_csrf_se_rechaza(entorno):
    pid = _guardar(entorno)
    entorno.autenticar()
    r = _aprobar(entorno, pid, {"csrf": "otro"})
    assert r.status_code == 403 and "CSRF" in entorno.ultimo_fallo()
    assert _aprobar(entorno, pid).status_code == 403
    assert entorno.expediente.transacciones() == []


def test_el_cuerpo_no_puede_fijar_quien_aprueba(entorno):
    pid = _guardar(entorno)
    sesion = entorno.autenticar()
    r = _aprobar(entorno, pid, sesion, aprobado_por="Otra Persona")
    assert r.status_code == 422
    assert entorno.expediente.transacciones() == []


def test_con_el_token_caducado_no_se_aprueba(entorno, monkeypatch):
    pid = _guardar(entorno)
    sesion = entorno.autenticar()
    t = entorno.ctx.sesiones_smart.ahora()
    monkeypatch.setattr(entorno.ctx.sesiones_smart, "_reloj", lambda: t + 7200)
    r = _aprobar(entorno, pid, sesion)
    assert r.status_code == 401
    assert entorno.expediente.transacciones() == []


@pytest.mark.parametrize("status", [401, 403])
def test_si_el_expediente_rechaza_el_token_se_descarta(entorno, status):
    pid = _guardar(entorno)
    sesion = entorno.autenticar()
    entorno.expediente.transaccion_status = status
    r = _aprobar(entorno, pid, sesion)
    assert r.status_code == 409 and f"HTTP {status}" in entorno.ultimo_fallo()
    assert entorno.cliente.get("/api/smart/sesion").status_code == 401
    assert len(entorno.expediente.transacciones()) == 1


def test_el_paciente_del_token_no_es_el_de_la_propuesta(entorno):
    """D4d-11: desde esta sesión ni se ve ni se aprueba otro paciente."""
    pid = _guardar(entorno, paciente="sintetico-2")
    sesion = entorno.autenticar()
    assert entorno.cliente.get("/api/fhir/propuestas").json() == []
    r = entorno.cliente.get(f"/api/fhir/propuestas/{pid}")
    assert r.status_code == 403 and "otro paciente" in entorno.ultimo_fallo()
    assert _aprobar(entorno, pid, sesion).status_code == 403
    assert entorno.expediente.transacciones() == []


def test_quien_aprueba_no_es_quien_revisa(entorno):
    pid = _guardar(entorno, revisor=_revisor(fhir_user=f"{BASE}/Practitioner/pr-2"))
    sesion = entorno.autenticar()
    r = entorno.cliente.get(f"/api/fhir/propuestas/{pid}")
    assert r.status_code == 403 and "quien revisa" in entorno.ultimo_fallo()
    assert _aprobar(entorno, pid, sesion).status_code == 403
    assert entorno.expediente.transacciones() == []


def test_sin_los_scopes_de_la_aprobacion_no_se_envia_nada(entorno):
    pid = _guardar(entorno)
    entorno.expediente.token_extra = {
        "scope": "openid fhirUser launch/patient patient/Condition.cru "
        "patient/Observation.c patient/Provenance.c user/Practitioner.r"
    }
    sesion = entorno.autenticar()
    sr = next(
        r
        for r in entorno.cliente.get(f"/api/fhir/propuestas/{pid}").json()["recursos"]
        if r["resourceType"] == "ServiceRequest"
    )
    r = _aprobar(entorno, pid, sesion, acciones=[ref(sr)])
    assert r.status_code == 409 and "ServiceRequest" in r.json()["detail"]
    assert entorno.expediente.transacciones() == []


def test_otra_persona_autenticada_no_lee_ni_aprueba(tmp_path):
    """La propuesta de pr-1 no la abre pr-2, aunque esté autenticado."""
    e = Entorno(tmp_path)
    with e.cliente:
        pid = _guardar(e)
        e.expediente.claims_extra = {"fhirUser": f"{BASE}/Practitioner/pr-2"}
        from smart_falso import ficha

        e.expediente.ficha = ficha(id_="pr-2")
        sesion = e.autenticar()
        assert sesion["fhirUser"].endswith("/Practitioner/pr-2")
        assert e.cliente.get(f"/api/fhir/propuestas/{pid}").status_code == 403
        assert _aprobar(e, pid, sesion).status_code == 403
        denegadas = [
            x for x in e.auditoria() if x["outcome"] == "4" and x["action"] == "R"
        ]
        assert len(denegadas) == 2
        assert e.expediente.transacciones() == []
