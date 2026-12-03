"""Dos mediciones del mismo signo: manda la más reciente.

`elegir_por_signo` elegía por confianza cuando dos infones del mismo signo
tenían la misma polaridad. Con signos graduados eso podía quedarse con una
medición vieja y aplicar el cociente de un tramo que el paciente ya no tiene:
un potasio de 5.6 ayer tapaba uno de 6.4 hoy, y una TC con Balthazar B tapaba
la siguiente con E. Todo el texto es sintético.
"""

import math

import pytest

from holonmed.core.acoplamiento import MedidorDeAcoplamiento
from holonmed.core.bayes import AntigenPresentingCell, elegir_por_signo
from holonmed.core.skills import Skill
from holonmed.models import EstadoInfon, Infon, Polaridad

AYER = "2026-01-01T08:00:00+00:00"
HOY = "2026-01-02T08:00:00+00:00"

PROTOCOLO = """---
titulo: Hiperkalemia sintética
condicion:
  nombre: Hiperkalemia
  codigos: { holonmed: "HM:9001" }
modelo_bayesiano:
  probabilidad_base: 0.20
  factores_riesgo: {}
signos:
  - nombre: Potasio sérico
    codigos: { holonmed: "HM:0760" }
    rol: prueba_especifica
    graduacion:
      parametro: Potasio sérico
      unidad: mEq/L
      lectura: disjunto
    tramos:
      - umbral: "potasio 5.5 a 6.0 mEq/L"
        desde: 5.5
        hasta: 6.0
        lr: 3.1
        fuente: "Serie sintética A 2024"
      - umbral: "potasio ≥ 6.0 mEq/L"
        desde: 6.0
        lr: 9.4
        fuente: "Serie sintética A 2024"
---

# PROTOCOLO
"""


def _infon(
    termino: str = "Potasio sérico",
    valor: float | None = None,
    timestamp: str = HOY,
    confianza: float = 80.0,
    presente: bool = True,
) -> Infon:
    return Infon(
        timestamp=timestamp,
        texto_origen=f"{termino}: {valor if valor is not None else ''}",
        termino_propuesto=termino,
        termino=termino,
        polaridad=Polaridad.PRESENTE if presente else Polaridad.AUSENTE,
        valor=valor,
        unidad="mEq/L" if valor is not None else None,
        estado=EstadoInfon.VALIDADO,
        confianza=confianza,
        score_ontologico=100.0,
        score_logico=90.0,
        razon_auditoria="[hint_exacto] ok",
    )


# --- La elección -----------------------------------------------------------


def test_dos_mediciones_con_la_misma_polaridad_manda_la_mas_reciente():
    vieja = _infon(valor=5.6, timestamp=AYER, confianza=99.0)
    nueva = _infon(valor=6.4, timestamp=HOY, confianza=60.0)
    for orden in ([vieja, nueva], [nueva, vieja]):
        elegidos = elegir_por_signo(("k", i) for i in orden)
        assert elegidos["k"] is nueva


def test_dos_mediciones_con_la_misma_hora_vuelven_a_la_confianza():
    floja = _infon(valor=5.6, confianza=60.0)
    firme = _infon(valor=6.4, confianza=95.0)
    assert elegir_por_signo([("k", floja), ("k", firme)])["k"] is firme
    assert elegir_por_signo([("k", firme), ("k", floja)])["k"] is firme


def test_sin_valor_se_conserva_la_eleccion_por_confianza():
    """Un hallazgo cualitativo repetido no es una serie: sigue mandando la
    mejor confianza, como hasta ahora."""
    vieja = _infon(termino="Dolor epigástrico", timestamp=AYER, confianza=95.0)
    nueva = _infon(termino="Dolor epigástrico", timestamp=HOY, confianza=60.0)
    assert elegir_por_signo([("k", vieja), ("k", nueva)])["k"] is vieja


def test_una_medicion_y_un_hallazgo_sin_valor_no_cambian_de_regla():
    """Hace falta que las DOS traigan valor: comparar una medición con una
    mención sin cifra no es comparar dos puntos de la misma serie."""
    medida = _infon(valor=6.4, timestamp=AYER, confianza=95.0)
    mencion = _infon(timestamp=HOY, confianza=60.0)
    assert elegir_por_signo([("k", medida), ("k", mencion)])["k"] is medida


def test_mediciones_contradictorias_siguen_mandando_la_mas_reciente():
    vieja = _infon(valor=6.4, timestamp=AYER, confianza=99.0)
    nueva = _infon(valor=4.0, timestamp=HOY, presente=False, confianza=60.0)
    assert elegir_por_signo([("k", vieja), ("k", nueva)])["k"] is nueva


# --- De punta a punta ------------------------------------------------------


def test_bayes_aplica_el_tramo_de_la_medicion_mas_reciente_y_lo_dice():
    skill = Skill("hiperkalemia", PROTOCOLO)
    assert skill.problemas() == []
    infones = [
        _infon(valor=5.6, timestamp=AYER, confianza=99.0),
        _infon(valor=6.4, timestamp=HOY, confianza=60.0),
    ]
    inferencia = AntigenPresentingCell().calcular({}, skill.para_bayes(), infones)

    assert inferencia is not None
    assert len(inferencia.evidencia_utilizada) == 1
    assert "LR 9.4" in inferencia.evidencia_utilizada[0]
    assert any(
        "manda la más reciente (6.4)" in linea for linea in inferencia.traza_logica
    )


def test_phi_lee_la_misma_medicion_que_bayes():
    """Si Bayes y Φ eligieran distinto, la identidad Σeᵢ = Δln(odds) se
    rompería: los dos tienen que ver el potasio de hoy."""
    skill = Skill("hiperkalemia", PROTOCOLO)
    infones = [
        _infon(valor=5.6, timestamp=AYER, confianza=99.0),
        _infon(valor=6.4, timestamp=HOY, confianza=60.0),
    ]
    inferencia = AntigenPresentingCell().calcular({}, skill.para_bayes(), infones)
    assert inferencia is not None
    acoplamiento = MedidorDeAcoplamiento().medir(skill, infones, inferencia)
    assert acoplamiento is not None
    assert acoplamiento.peso_evidencia_declarado == pytest.approx(math.log(9.4), abs=1e-4)
