"""SMART on FHIR, la parte pura (docs/PROPUESTA-SMART-4d.md, secciones 3 a 5).

Una prueba por fila de la tabla de la sección 5. Llaves generadas aquí; nada
sale a la red.
"""

import base64
import hashlib
import time
from urllib.parse import parse_qs, urlparse

import pytest
from smart_falso import (
    BASE,
    CLIENTE,
    EMISOR,
    PACIENTE,
    PRACTITIONER,
    RETORNO,
    TOKEN,
    Llaves,
    claims,
    configuracion,
    ficha,
    respuesta_token,
)

from holonmed.fhir import smart
from holonmed.fhir.smart import FalloSmart

NONCE = "nonce-sintetico"
AHORA = time.time()


@pytest.fixture(scope="module")
def llaves() -> Llaves:
    return Llaves()


def _conf() -> smart.ConfiguracionSmart:
    return smart.leer_configuracion(configuracion())


def _comprobar(llaves, respuesta, *, ahora=AHORA, base=BASE):
    return smart.comprobar_respuesta_token(
        respuesta,
        configuracion=_conf(),
        jwks=llaves.jwks(),
        base=base,
        client_id=CLIENTE,
        nonce=NONCE,
        ahora=ahora,
        margen=120,
    )


# --- Descubrimiento ---------------------------------------------------------


@pytest.mark.parametrize(
    "campo", ["issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"]
)
def test_el_descubrimiento_exige_cada_campo(campo):
    doc = configuracion()
    del doc[campo]
    with pytest.raises(FalloSmart, match=campo):
        smart.leer_configuracion(doc)


@pytest.mark.parametrize("metodos", [None, [], ["plain"]])
def test_el_descubrimiento_exige_pkce_s256(metodos):
    doc = configuracion()
    doc["code_challenge_methods_supported"] = metodos
    with pytest.raises(FalloSmart, match="S256"):
        smart.leer_configuracion(doc)


# --- Petición de autorización ----------------------------------------------


def test_la_peticion_lleva_pkce_state_nonce_aud_y_solo_los_scopes_de_la_4d():
    p = smart.peticion_autorizacion(
        _conf(), client_id=CLIENTE, redirect_uri=RETORNO, aud=BASE
    )
    q = {k: v[0] for k, v in parse_qs(urlparse(p.url).query).items()}
    assert q["response_type"] == "code"
    assert q["client_id"] == CLIENTE and q["redirect_uri"] == RETORNO
    assert q["aud"] == BASE
    assert q["state"] == p.state and q["nonce"] == p.nonce
    assert len(base64.urlsafe_b64decode(p.state + "==")) >= 16  # ≥128 bits
    assert q["code_challenge_method"] == "S256"
    esperado = (
        base64.urlsafe_b64encode(hashlib.sha256(p.code_verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert q["code_challenge"] == esperado
    assert p.code_verifier not in p.url
    pedidos = q["scope"].split()
    assert pedidos == list(smart.SCOPES_PEDIDOS)
    for prohibido in ("system/", ".d", "offline_access", "online_access"):
        assert not any(prohibido in s for s in pedidos)
    assert "code_verifier" not in repr(p) and p.code_verifier not in repr(p)


def test_el_canje_no_lleva_secreto_de_cliente():
    cuerpo = smart.peticion_token(
        code="c", redirect_uri=RETORNO, client_id=CLIENTE, code_verifier="v"
    )
    assert "client_secret" not in cuerpo
    assert cuerpo["grant_type"] == "authorization_code"
    assert cuerpo["code_verifier"] == "v"


# --- Scopes -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("concedidos", "necesario", "cubre"),
    [
        ("patient/Condition.cru", "patient/Condition.c", True),
        ("patient/Condition.cru", "patient/Condition.u", True),
        ("patient/Condition.c", "patient/Condition.u", False),
        ("patient/*.cruds", "patient/Provenance.c", True),
        ("user/Condition.cru", "patient/Condition.c", False),
        ("patient/Condition.rs?category=x", "patient/Condition.r", False),
        ("openid fhirUser", "fhirUser", True),
    ],
)
def test_un_scope_cubre_a_otro_solo_en_su_contexto(concedidos, necesario, cubre):
    assert smart.cubre(smart.scopes(concedidos), necesario) is cubre


# --- Sección 5, fila por fila ----------------------------------------------


def test_una_respuesta_completa_da_la_identidad(llaves):
    t = _comprobar(llaves, respuesta_token(llaves, NONCE))
    assert t.paciente == f"Patient/{PACIENTE}"
    assert t.fhir_user == f"{BASE}/Practitioner/{PRACTITIONER}"
    assert t.practitioner == f"Practitioner/{PRACTITIONER}"
    assert t.iss == EMISOR
    assert t.expira == pytest.approx(AHORA + 3600)
    assert TOKEN not in repr(t)


def test_tambien_vale_es256(llaves):
    _comprobar(llaves, respuesta_token(llaves, NONCE, alg="ES256"))


def test_un_fhiruser_relativo_se_guarda_absoluto(llaves):
    r = respuesta_token(
        llaves, NONCE, claims_extra={"fhirUser": f"Practitioner/{PRACTITIONER}"}
    )
    assert _comprobar(llaves, r).fhir_user == f"{BASE}/Practitioner/{PRACTITIONER}"


@pytest.mark.parametrize(
    ("cambios", "motivo"),
    [
        ({"token_type": "mac"}, "Bearer"),
        ({"access_token": None}, "access_token"),
        ({"expires_in": None}, "expires_in"),
        ({"expires_in": 0}, "expires_in"),
        ({"scope": None}, "scopes"),
        ({"scope": "openid fhirUser launch/patient"}, "user/Practitioner.r"),
        ({"patient": None}, "paciente"),
        ({"id_token": None}, "id_token"),
        ({"id_token": "no-es-un-jwt"}, "no es un JWT"),
    ],
)
def test_cada_fila_de_la_respuesta_del_token(llaves, cambios, motivo):
    with pytest.raises(FalloSmart, match=motivo):
        _comprobar(llaves, respuesta_token(llaves, NONCE, **cambios))


@pytest.mark.parametrize(
    ("claims_extra", "motivo"),
    [
        ({"iss": "https://otro.invalid/auth"}, "emisor"),
        ({"aud": "otro-cliente"}, "aud"),
        ({"aud": [CLIENTE, "otro"], "azp": "otro"}, "azp"),
        ({"exp": int(AHORA) - 600}, "caducó"),
        ({"iat": int(AHORA) + 3600}, "iat"),
        ({"iat": int(AHORA) - 7200}, "iat"),
        ({"nonce": "otro-nonce"}, "nonce"),
        ({"nonce": None}, "nonce"),
        ({"fhirUser": None}, "fhirUser"),
        ({"fhirUser": f"{BASE}/Patient/{PACIENTE}"}, "profesional"),
        ({"fhirUser": f"{BASE}/RelatedPerson/r1"}, "profesional"),
        ({"fhirUser": f"{BASE}/Person/p1"}, "profesional"),
        ({"fhirUser": f"{BASE}/PractitionerRole/pr1"}, "profesional"),
        ({"fhirUser": "https://otro.invalid/fhir/Practitioner/1"}, "otro servidor"),
        ({"fhirUser": f"{BASE}-otro/Practitioner/1"}, "otro servidor"),
        ({"fhirUser": f"{BASE}/Practitioner/1/_history/2"}, "Practitioner"),
    ],
)
def test_cada_condicion_del_id_token(llaves, claims_extra, motivo):
    r = respuesta_token(llaves, NONCE, claims_extra=claims_extra)
    with pytest.raises(FalloSmart, match=motivo):
        _comprobar(llaves, r)


def test_una_firma_de_otra_llave_no_vale(llaves):
    ajena = Llaves()
    r = respuesta_token(llaves, NONCE, id_token=ajena.firmar(claims(NONCE)))
    with pytest.raises(FalloSmart, match="firma"):
        _comprobar(llaves, r)


@pytest.mark.parametrize("alg", ["HS256", "none"])
def test_none_y_hs_se_rechazan(llaves, alg):
    if alg == "none":
        token = (
            base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode()
            + "."
            + base64.urlsafe_b64encode(__import__("json").dumps(claims(NONCE)).encode())
            .rstrip(b"=")
            .decode()
            + "."
        )
    else:
        token = llaves.firmar(claims(NONCE), alg="HS256")
    with pytest.raises(FalloSmart, match="llave pública"):
        _comprobar(llaves, respuesta_token(llaves, NONCE, id_token=token))


def test_un_kid_desconocido_no_vale(llaves):
    token = llaves.firmar(claims(NONCE), kid="otra")
    with pytest.raises(FalloSmart, match="JWKS"):
        _comprobar(llaves, respuesta_token(llaves, NONCE, id_token=token))


def test_ningun_mensaje_lleva_el_token(llaves):
    for cambios in ({"token_type": "mac"}, {"patient": None}, {"id_token": "x.y.z"}):
        with pytest.raises(FalloSmart) as exc:
            _comprobar(llaves, respuesta_token(llaves, NONCE, **cambios))
        assert TOKEN not in str(exc.value)


# --- Ficha ------------------------------------------------------------------


def test_la_ficha_activa_da_el_nombre():
    assert (
        smart.comprobar_ficha(ficha(), f"Practitioner/{PRACTITIONER}")
        == "Dra. Sintética Uno"
    )
    # Sin `active` no se supone inactiva: la sección 5 pide que no sea false.
    smart.comprobar_ficha(ficha(activa=None), f"Practitioner/{PRACTITIONER}")


@pytest.mark.parametrize(
    ("recurso", "motivo"),
    [
        (ficha(activa=False), "inactiva"),
        (ficha(id_="otro"), "otro Practitioner"),
        ({"resourceType": "Patient", "id": PRACTITIONER}, "no es un Practitioner"),
        (None, "no es un Practitioner"),
    ],
)
def test_una_ficha_que_no_sirve(recurso, motivo):
    with pytest.raises(FalloSmart, match=motivo):
        smart.comprobar_ficha(recurso, f"Practitioner/{PRACTITIONER}")
