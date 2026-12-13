"""La sesión de revisión (D4d-6): en memoria, de un solo uso el state, sin token a la vista."""

import pickle

import pytest
from smart_falso import BASE, CLIENTE, PACIENTE, PRACTITIONER, RETORNO, TOKEN

from holonmed.fhir import smart
from holonmed.fhir.modelos import FalloCerrado, Revisor
from holonmed.fhir.sesion import TTL_AUTORIZACION, RegistroSesiones
from holonmed.fhir.smart import FalloSmart, TokenComprobado


class Reloj:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def _conf():
    from smart_falso import configuracion

    return smart.leer_configuracion(configuracion())


def _token(expira: float) -> TokenComprobado:
    return TokenComprobado(
        access_token=TOKEN,
        expira=expira,
        scopes=frozenset({"openid"}),
        paciente=f"Patient/{PACIENTE}",
        fhir_user=f"{BASE}/Practitioner/{PRACTITIONER}",
        practitioner=f"Practitioner/{PRACTITIONER}",
        iss="https://expediente.invalid/auth",
        emitido=expira - 3600,
    )


def _peticion():
    return smart.peticion_autorizacion(
        _conf(), client_id=CLIENTE, redirect_uri=RETORNO, aud=BASE
    )


def test_el_state_se_usa_una_sola_vez():
    reg = RegistroSesiones(Reloj())
    p = _peticion()
    nav = reg.nueva_autorizacion(p, _conf())
    assert reg.consumir_autorizacion(p.state, nav).nonce == p.nonce
    with pytest.raises(FalloSmart, match="ya se usó"):
        reg.consumir_autorizacion(p.state, nav)


def test_un_state_desconocido_no_vale():
    reg = RegistroSesiones(Reloj())
    reg.nueva_autorizacion(_peticion(), _conf())
    with pytest.raises(FalloSmart, match="state"):
        reg.consumir_autorizacion("inventado", "x")
    with pytest.raises(FalloSmart, match="state"):
        reg.consumir_autorizacion(None, "x")


def test_un_state_caducado_no_vale():
    reloj = Reloj()
    reg = RegistroSesiones(reloj)
    p = _peticion()
    nav = reg.nueva_autorizacion(p, _conf())
    reloj.t += TTL_AUTORIZACION + 1
    with pytest.raises(FalloSmart):
        reg.consumir_autorizacion(p.state, nav)


def test_el_state_de_otro_navegador_no_vale():
    reg = RegistroSesiones(Reloj())
    p = _peticion()
    reg.nueva_autorizacion(p, _conf())
    with pytest.raises(FalloSmart, match="otro navegador"):
        reg.consumir_autorizacion(p.state, "otro")


def test_la_sesion_caduca_con_el_token_y_se_olvida():
    reloj = Reloj()
    reg = RegistroSesiones(reloj)
    s = reg.abrir(_token(reloj.t + 60), nombre="Dra. Sintética Uno", client_id=CLIENTE)
    assert reg.obtener(s.id) is s
    assert s.token(reloj.t) == TOKEN
    reloj.t += 61
    assert reg.obtener(s.id) is None
    with pytest.raises(FalloCerrado, match="cerró|caducó"):
        s.token(reloj.t)


def test_cerrar_y_descartar_quitan_el_token():
    reloj = Reloj()
    reg = RegistroSesiones(reloj)
    s = reg.abrir(_token(reloj.t + 600), nombre="X", client_id=CLIENTE)
    assert reg.cerrar(s.id) is s
    assert reg.obtener(s.id) is None
    with pytest.raises(FalloCerrado):
        s.token(reloj.t)
    s2 = reg.abrir(_token(reloj.t + 600), nombre="X", client_id=CLIENTE)
    s2.descartar()
    assert reg.obtener(s2.id) is None


def test_la_sesion_no_muestra_ni_serializa_el_token():
    reg = RegistroSesiones(Reloj())
    s = reg.abrir(_token(2_000_000.0), nombre="X", client_id=CLIENTE)
    assert TOKEN not in repr(s)
    assert TOKEN not in s.id and TOKEN not in s.csrf
    assert TOKEN not in repr(s.revisor) and TOKEN not in s.revisor.model_dump_json()
    with pytest.raises(TypeError):
        pickle.dumps(s)
    assert not hasattr(s, "__dict__")


def test_un_registro_nuevo_no_tiene_sesiones():
    """Reiniciar HolonMed es crear otro registro: nada sobrevive."""
    reg = RegistroSesiones(Reloj())
    s = reg.abrir(_token(2_000_000.0), nombre="X", client_id=CLIENTE)
    assert RegistroSesiones(Reloj()).obtener(s.id) is None


@pytest.mark.parametrize(
    "cambios",
    [
        {"fhir_user": f"Practitioner/{PRACTITIONER}"},
        {"fhir_user": f"{BASE}/Patient/{PRACTITIONER}"},
        {"practitioner": "Practitioner/otro"},
        {"paciente": PACIENTE},
    ],
)
def test_un_revisor_incoherente_no_se_construye(cambios):
    datos = dict(
        fhir_user=f"{BASE}/Practitioner/{PRACTITIONER}",
        practitioner=f"Practitioner/{PRACTITIONER}",
        nombre="X",
        paciente=f"Patient/{PACIENTE}",
    )
    datos.update(cambios)
    with pytest.raises(ValueError):
        Revisor(**datos)
