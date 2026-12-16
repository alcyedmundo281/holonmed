#!/usr/bin/env python3
"""Genera un Bundle FHIR R4 *sintético* (transaction, PUT) con la misma estructura y
tamaño que el export de la bitácora (fhir_export.py), para pruebas de carga de HAPI.

Uso:
  python3 generar_bundle_sintetico.py --pacientes 51 --seed 1 --out bundle_sintetico_51.json

- Solo biblioteca estándar. Determinista: la misma semilla da el mismo archivo byte a byte.
- No lee la bitácora, ni pseudonimos.json, ni el Bundle real, ni ningún estado.
- Todo el contenido es inventado: seudónimos PA901.., camas SINT-nn, diagnósticos,
  fármacos, pendientes y valores de laboratorio de un vocabulario fijo genérico.
- Fechas entre 2026-01-03 y 2026-01-10, con -05:00 cuando llevan hora.
- Cada recurso (y el Bundle) lleva meta.tag sintetico.
- Solo imprime conteos.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import uuid
from collections import Counter

CANONICA = "https://powersemiotics.com/fhir/holonmed"
NS_PSEUDONIMO = f"{CANONICA}/NamingSystem/pseudonimo-paciente"
NS_ENCUENTRO = f"{CANONICA}/NamingSystem/encuentro-bitacora"
NS_EXPORT = f"{CANONICA}/NamingSystem/exportacion-bitacora"
CS_BITACORA = f"{CANONICA}/CodeSystem/bitacora"
LOINC = "http://loinc.org"
UCUM = "http://unitsofmeasure.org"
V3_ACTCODE = "http://terminology.hl7.org/CodeSystem/v3-ActCode"
OBS_CAT = "http://terminology.hl7.org/CodeSystem/observation-category"
COND_CLIN = "http://terminology.hl7.org/CodeSystem/condition-clinical"
COND_CAT = "http://terminology.hl7.org/CodeSystem/condition-category"
LOC_PHYS = "http://terminology.hl7.org/CodeSystem/location-physical-type"
PROV_TYPE = "http://terminology.hl7.org/CodeSystem/provenance-participant-type"
DAR = "http://terminology.hl7.org/CodeSystem/data-absent-reason"

# Espacio de nombres propio de los datos sintéticos (distinto del export real).
NS_UUID = uuid.uuid5(uuid.NAMESPACE_URL, f"{CANONICA}/sintetico")
TAG = [{"system": CS_BITACORA, "code": "sintetico", "display": "Datos sintéticos"}]
PA_INICIO = 901
FECHA_CENSO = "2026-01-10"
GENERADO = "2026-01-10T15:00:00-05:00"
DIAS_LAB = ["2026-01-04", "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09", "2026-01-10"]
DIAS_INICIO = ["2026-01-03", "2026-01-04", "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]

# Conteos objetivo con 51 pacientes (los del Bundle real del 2026-12-15).
BASE = {
    "dx": 201, "app": 429, "med": 646, "sr": 359, "edad": 48,
    "lab_q": 1480, "lab_pct": 120, "lab_s": 126, "lab_unknown": 43, "lab_absent": 10,
    "lab_sin_fecha": 5, "flag": 1, "cerrados": 9,
}


def uid(*partes: str) -> str:
    return str(uuid.uuid5(NS_UUID, "|".join(partes)))


def escalar(n: int, pacientes: int) -> int:
    return int(round(n * pacientes / 51))


def repartir(total: int, pesos: list[float]) -> list[int]:
    """Reparte 'total' entre len(pesos) pacientes proporcional a los pesos (mayores restos)."""
    if not pesos or total <= 0:
        return [0] * len(pesos)
    s = sum(pesos)
    if s == 0:
        # Con pocos pacientes todos los pesos pueden quedar en cero. Un reparto
        # proporcional no tiene denominador: se reparte el total entero, no un
        # recurso por paciente como máximo.
        cuota, extra = divmod(total, len(pesos))
        return [cuota + (1 if i < extra else 0) for i in range(len(pesos))]
    crudo = [total * p / s for p in pesos]
    base = [int(x) for x in crudo]
    resto = total - sum(base)
    orden = sorted(range(len(pesos)), key=lambda i: (-(crudo[i] - base[i]), i))
    for i in orden[:resto]:
        base[i] += 1
    return base


# ------------------------------------------------------------------ vocabulario fijo
DX = [
    "Neumonía adquirida en la comunidad (sintético)",
    "Insuficiencia cardíaca congestiva descompensada (sintético)",
    "Cetoacidosis diabética (sintético)",
    "Infección de vías urinarias complicada (sintético)",
    "Enfermedad renal crónica estadio 4 (sintético)",
    "Accidente cerebrovascular isquémico (sintético)",
    "Pancreatitis aguda leve (sintético)",
    "Celulitis de miembro inferior (sintético)",
    "Exacerbación de EPOC (sintético)",
    "Hemorragia digestiva alta (sintético)",
    "Sepsis de foco urinario (sintético)",
    "Crisis asmática moderada (sintético)",
]
APP = [
    "Hipertensión arterial (sintético)",
    "Diabetes mellitus tipo 2 (sintético)",
    "Hipotiroidismo (sintético)",
    "Dislipidemia (sintético)",
    "Obesidad (sintético)",
    "Asma bronquial (sintético)",
    "Fibrilación auricular (sintético)",
    "Gastritis crónica (sintético)",
    "Antecedente quirúrgico: apendicectomía (sintético)",
    "Tabaquismo previo (sintético)",
]
MEDS = [
    "Enoxaparina 40 mg SC QD (sintético)",
    "Ceftriaxona 1 g IV QD (sintético)",
    "Omeprazol 40 mg IV QD (sintético)",
    "Paracetamol 1 g VO TID (sintético)",
    "Furosemida 20 mg IV BID (sintético)",
    "Losartán 50 mg VO QD (sintético)",
    "Metformina 850 mg VO BID (sintético)",
    "Insulina cristalina según esquema (sintético)",
    "Claritromicina 500 mg VO BID (sintético)",
    "Salbutamol nebulización TID (sintético)",
    "Atorvastatina 40 mg VO QD (sintético)",
    "Metoclopramida 10 mg IV TID (sintético)",
    "Lactato de Ringer 1000 ml IV QD (sintético)",
    "Levotiroxina 75 mcg VO QD (sintético)",
    "Tramadol 50 mg IV PRN (sintético)",
]
PEND_LAB = [
    "Hemograma de control (sintético)",
    "Química sanguínea de control (sintético)",
    "Urocultivo (sintético)",
    "Hemocultivos x2 (sintético)",
    "Electrolitos de control (sintético)",
    "Perfil hepático (sintético)",
    "Tiempos de coagulación (sintético)",
    "Gasometría arterial (sintético)",
]
PEND_IMG = [
    "Radiografía de tórax (sintético)",
    "Tomografía de abdomen (sintético)",
    "Ecografía abdominal (sintético)",
    "Ecocardiograma (sintético)",
]
PEND_IC = [
    "Interconsulta a cardiología (sintético)",
    "Interconsulta a nefrología (sintético)",
    "Interconsulta a neumología (sintético)",
]
ALERTA = "Alerta crítica sintética: valor de laboratorio fuera de rango"

# (etiqueta, loinc|None, display LOINC|None, mínimo, máximo, decimales, porcentaje)
LABS = [
    ("Creatinina", "2160-0", "Creatinine [Mass/volume] in Serum or Plasma", 0.5, 3.5, 2, False),
    ("Potasio", "2823-3", "Potassium [Moles/volume] in Serum or Plasma", 2.8, 5.8, 1, False),
    ("Sodio", "2951-2", "Sodium [Moles/volume] in Serum or Plasma", 128, 148, 0, False),
    ("Cloro", "2075-0", "Chloride [Moles/volume] in Serum or Plasma", 95, 112, 0, False),
    ("BUN", "3094-0", "Urea nitrogen [Mass/volume] in Serum or Plasma", 8, 60, 0, False),
    ("Glucosa", "2345-7", "Glucose [Mass/volume] in Serum or Plasma", 60, 320, 0, False),
    ("Hemoglobina", "718-7", "Hemoglobin [Mass/volume] in Blood", 7.0, 16.5, 1, False),
    ("Hematocrito", "4544-3", "Hematocrit [Volume Fraction] of Blood by Automated count", 22, 50, 1, True),
    ("Leucocitos (WBC)", "6690-2", "Leukocytes [#/volume] in Blood by Automated count", 3.0, 22.0, 1, False),
    ("Plaquetas", "777-3", "Platelets [#/volume] in Blood by Automated count", 80, 480, 0, False),
    ("Volumen Corp. Medio (MCV)", "787-2", "MCV [Entitic volume] by Automated count", 75, 100, 1, False),
    ("Neutrófilos %", "770-8", "Neutrophils/Leukocytes in Blood by Automated count", 40, 92, 1, True),
    ("Linfocitos %", "736-9", "Lymphocytes/Leukocytes in Blood by Automated count", 5, 45, 1, True),
    ("Monocitos %", "5905-5", "Monocytes/Leukocytes in Blood by Automated count", 2, 12, 1, True),
    ("PCR cuantitativo", "1988-5", "C reactive protein [Mass/volume] in Serum or Plasma", 0.2, 28.0, 1, False),
    ("Procalcitonina", "33959-8", "Procalcitonin [Mass/volume] in Serum or Plasma", 0.02, 8.0, 2, False),
    ("INR", "6301-6", "INR in Platelet poor plasma by Coagulation assay", 0.9, 3.2, 2, False),
    ("Tiempo de protrombina (TP)", "5902-2", "Prothrombin time (PT)", 10, 30, 1, False),
    ("AST (SGOT)", "1920-8", "Aspartate aminotransferase [Enzymatic activity/volume] in Serum or Plasma", 12, 180, 0, False),
    ("ALT (SGPT)", "1742-6", "Alanine aminotransferase [Enzymatic activity/volume] in Serum or Plasma", 10, 200, 0, False),
    ("Bilirrubina total", "1975-2", "Bilirubin.total [Mass/volume] in Serum or Plasma", 0.3, 4.5, 1, False),
    ("Albúmina", "1751-7", "Albumin [Mass/volume] in Serum or Plasma", 2.2, 4.8, 1, False),
    ("Fosfatasa alcalina", "6768-6", "Alkaline phosphatase [Enzymatic activity/volume] in Serum or Plasma", 40, 320, 0, False),
    ("LDH", "2532-0", "Lactate dehydrogenase [Enzymatic activity/volume] in Serum or Plasma", 120, 600, 0, False),
    ("Magnesio", "19123-9", "Magnesium [Mass/volume] in Serum or Plasma", 1.4, 2.6, 1, False),
    ("Calcio total", "17861-6", "Calcium [Mass/volume] in Serum or Plasma", 7.8, 10.4, 1, False),
    ("pH arterial", "2744-1", "pH of Arterial blood", 7.20, 7.52, 2, False),
    ("HCO3", "1960-4", "Bicarbonate [Moles/volume] in Arterial blood", 14, 30, 1, False),
]
LABS_SIN_LOINC = [("VPM", 7.0, 12.0, 1), ("RDW", 11.0, 17.0, 1), ("Segmentados", 40, 90, 0),
                  ("Cayados", 0, 8, 0), ("Proteína C reactiva cualitativa", 0, 0, 0)]
LABS_TEXTO = [("Elemental y microscópico de orina", ["Leucocitos escasos, sin bacterias (sint.)",
                                                     "Leucocitos abundantes, bacterias ++ (sint.)",
                                                     "Hematíes 2-4 x campo (sint.)"]),
              ("Urocultivo", ["Sin desarrollo (sint.)", "Desarrollo de flora mixta (sint.)"]),
              ("Hemocultivo", ["Sin desarrollo a las 48 h (sint.)"]),
              ("Prueba rápida sintética", ["No reactivo (sint.)", "Reactivo (sint.)"])]
LAB_NO_PARTIDO = "Control sintético sin resultado estructurado"


def areas(n: int) -> list[str]:
    """Áreas por paciente, en proporciones parecidas al censo: ~20 hosp, ~14 perif, ~17 emerg de 51."""
    h = int(round(n * 20 / 51)); p = int(round(n * 14 / 51))
    e = n - h - p
    return ["HOSPITALIZACION"] * h + ["PERIFERICOS"] * p + ["EMERGENCIA_OBSERVACION"] * e


def generar(pacientes: int, seed: int) -> dict:
    rng = random.Random(seed)
    n = pacientes
    T = {k: escalar(v, n) for k, v in BASE.items()}
    n_cerr = min(T["cerrados"], 49)
    ents: list[dict] = []

    def meta() -> dict:
        return {"source": f"{CS_BITACORA}/censo", "tag": [dict(TAG[0])]}

    def add(r: dict) -> None:
        r["meta"] = meta()
        ents.append({"fullUrl": f"{CANONICA}/{r['resourceType']}/{r['id']}", "resource": r,
                     "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}})

    def ref(tipo: str, id_: str, display: str | None = None) -> dict:
        # display en Location: el SearchParameter cama lee Encounter.location.location.display.
        salida = {"reference": f"{tipo}/{id_}", "type": tipo}
        if display:
            salida["display"] = display
        return salida

    ars = areas(n)
    # pesos por paciente (heterogéneos, como el censo real)
    def pesos(lo: float, hi: float, ceros: int) -> list[float]:
        w = [rng.uniform(lo, hi) ** 2 for _ in range(n)]
        for i in rng.sample(range(n), min(ceros, n)):
            w[i] = 0.0
        return w

    n_dx = repartir(T["dx"], pesos(0.3, 2.0, 2))
    n_app = repartir(T["app"], pesos(0.3, 2.0, 1))
    n_med = repartir(T["med"], pesos(0.3, 2.0, 1))
    w_sr = pesos(0.2, 1.6, 8)
    if n >= 5:
        w_sr[max(range(n), key=lambda i: w_sr[i])] *= 12  # un paciente con muchos pendientes, como en el real
    n_sr = repartir(T["sr"], w_sr)
    con_edad = sorted(rng.sample(range(n), min(T["edad"], n)))
    n_obs_edad = {i: 1 for i in con_edad}
    w_lab = pesos(0.2, 2.2, 3)
    if n >= 5:
        top = sorted(range(n), key=lambda i: -w_lab[i])[:2]
        for i in top:
            w_lab[i] *= 6
    n_lab_total = T["lab_q"] + T["lab_s"] + T["lab_unknown"] + T["lab_absent"]
    n_lab = repartir(n_lab_total, w_lab)
    # tipos de laboratorio, asignados globalmente y barajados
    tipos_lab = (["q"] * (T["lab_q"] - T["lab_pct"]) + ["pct"] * T["lab_pct"] + ["s"] * T["lab_s"]
                 + ["unknown"] * T["lab_unknown"] + ["absent"] * T["lab_absent"])
    rng.shuffle(tipos_lab)
    sin_fecha = set(rng.sample(range(len(tipos_lab)), min(T["lab_sin_fecha"], len(tipos_lab))))
    lab_global = 0
    flag_pac = rng.randrange(n)

    for i in range(n):
        pa = f"PA{PA_INICIO + i}"
        pid = uid("sintetico", "Patient", pa)
        eid = uid("sintetico", "Encounter", pa, "E1")
        area = ars[i]
        propios: list[str] = []

        def addp(r: dict) -> None:
            add(r)
            propios.append(f"{r['resourceType']}/{r['id']}")

        addp({"resourceType": "Patient", "id": pid,
              "identifier": [{"use": "usual", "system": NS_PSEUDONIMO, "value": pa}]})

        if i in n_obs_edad:
            if rng.random() < 0.08:
                meses = rng.randint(1, 11)
                obs = {"resourceType": "Observation", "id": uid("sintetico", "edad", pa), "status": "final",
                       "category": [{"coding": [{"system": OBS_CAT, "code": "survey"}]}],
                       "code": {"coding": [{"system": LOINC, "code": "30525-0", "display": "Age"}], "text": "Edad"},
                       "subject": ref("Patient", pid),
                       "valueQuantity": {"value": meses, "unit": "mo", "system": UCUM, "code": "mo"}}
            else:
                obs = {"resourceType": "Observation", "id": uid("sintetico", "edad", pa), "status": "final",
                       "category": [{"coding": [{"system": OBS_CAT, "code": "survey"}]}],
                       "code": {"coding": [{"system": LOINC, "code": "30525-0", "display": "Age"}], "text": "Edad"},
                       "subject": ref("Patient", pid),
                       "valueQuantity": {"value": rng.randint(18, 92), "unit": "a", "system": UCUM, "code": "a"}}
                if rng.random() < 0.375:
                    obs["component"] = [{"code": {"text": "meses adicionales"},
                                         "valueQuantity": {"value": rng.randint(1, 11), "unit": "mo",
                                                           "system": UCUM, "code": "mo"}}]
            addp(obs)

        cama = f"SINT-{i + 1:02d}"
        lid = uid("sintetico", "Location", cama)
        add({"resourceType": "Location", "id": lid, "status": "active", "name": cama,
             "description": area,
             "physicalType": {"coding": [{"system": LOC_PHYS, "code": "bd", "display": "Bed"}]}})
        clase = ("EMER", "emergency") if area == "EMERGENCIA_OBSERVACION" else ("IMP", "inpatient encounter")
        inicio = f"{rng.choice(DIAS_INICIO)}T00:00:00-05:00"
        addp({"resourceType": "Encounter", "id": eid, "status": "in-progress",
              "class": {"system": V3_ACTCODE, "code": clase[0], "display": clase[1]},
              "identifier": [{"system": NS_ENCUENTRO, "value": f"{pa}-E1"}],
              "subject": ref("Patient", pid),
              "period": {"start": inicio},
              "location": [{"location": ref("Location", lid, cama),
                            "physicalType": {"coding": [{"system": LOC_PHYS, "code": "bd"}]}}],
              "serviceType": {"coding": [{"system": CS_BITACORA, "code": area}]}})

        for k in range(n_dx[i]):
            dx = DX[(i * 5 + k) % len(DX)] if k < len(DX) else f"{DX[(i + k) % len(DX)]}, control {k}"
            addp({"resourceType": "Condition", "id": uid("sintetico", "dx", eid, str(k), dx),
                  "clinicalStatus": {"coding": [{"system": COND_CLIN, "code": "active"}]},
                  "category": [{"coding": [{"system": COND_CAT, "code": "encounter-diagnosis"}]}],
                  "code": {"text": dx}, "subject": ref("Patient", pid), "encounter": ref("Encounter", eid)})
        for k in range(n_app[i]):
            an = APP[(i * 3 + k) % len(APP)] if k < len(APP) else f"{APP[(i + k) % len(APP)]}, nota {k}"
            addp({"resourceType": "Condition", "id": uid("sintetico", "app", pid, str(k), an),
                  "category": [{"coding": [{"system": COND_CAT, "code": "problem-list-item"}]}],
                  "code": {"text": an}, "subject": ref("Patient", pid)})

        for k in range(n_med[i]):
            texto = MEDS[(i * 7 + k) % len(MEDS)]
            if k >= len(MEDS):
                texto = f"{texto} (día {k})"
            addp({"resourceType": "MedicationRequest", "id": uid("sintetico", "med", eid, str(k), texto),
                  "status": "active", "intent": "order",
                  "medicationCodeableConcept": {"text": texto},
                  "subject": ref("Patient", pid), "encounter": ref("Encounter", eid),
                  "dosageInstruction": [{"text": texto}]})

        for j in range(n_lab[i]):
            tipo = tipos_lab[lab_global]
            sinf = lab_global in sin_fecha
            lab_global += 1
            dia = rng.choice(DIAS_LAB)
            if rng.random() < 0.62:
                eff = f"{dia}T{rng.randint(5, 20):02d}:{rng.choice(['00', '15', '30', '45'])}:00-05:00"
            else:
                eff = dia
            obs = {"resourceType": "Observation", "id": uid("sintetico", "lab", eid, str(j), tipo),
                   "status": "final",
                   "category": [{"coding": [{"system": OBS_CAT, "code": "laboratory"}]}],
                   "subject": ref("Patient", pid), "encounter": ref("Encounter", eid)}
            if tipo == "unknown":
                obs["status"] = "unknown"
                obs["code"] = {"text": LAB_NO_PARTIDO}
            elif tipo == "s":
                etq, vals = LABS_TEXTO[(i + j) % len(LABS_TEXTO)]
                obs["code"] = {"text": etq}
                obs["valueString"] = vals[(i + j) % len(vals)]
            elif tipo == "absent":
                etq = LABS[(i + j) % len(LABS)][0]
                obs["code"] = {"text": etq}
                obs["dataAbsentReason"] = {"coding": [{"system": DAR, "code": "unknown"}]}
            else:
                if tipo == "pct":
                    cand = [x for x in LABS if x[6]]
                    etq, lo, disp, vmin, vmax, dec, _ = cand[(i + j) % len(cand)]
                else:
                    etq, lo, disp, vmin, vmax, dec, _ = LABS[(i * 11 + j) % len(LABS)]
                v = rng.uniform(vmin, vmax)
                val = round(v, dec) if dec else int(round(v))
                con_loinc = rng.random() < 0.85 or tipo == "pct"
                if not con_loinc:
                    e2, a2, b2, d2 = LABS_SIN_LOINC[(i + j) % 4]
                    etq, val = e2, (round(rng.uniform(a2, b2), d2) if d2 else int(round(rng.uniform(a2, b2))))
                if con_loinc:
                    obs["code"] = {"coding": [{"system": LOINC, "code": lo, "display": disp}], "text": etq}
                else:
                    obs["code"] = {"text": etq}
                q: dict = {"value": val}
                if tipo == "pct":
                    q.update({"unit": "%", "system": UCUM, "code": "%"})
                obs["valueQuantity"] = q
            if sinf:
                obs["note"] = [{"text": "sin fecha en la hoja"}]
            else:
                obs["effectiveDateTime"] = eff
            addp(obs)

        tipos_sr = ["PendienteTipo.LABORATORIO"] * 321 + ["PendienteTipo.IMAGEN_PROCEDIMIENTO"] * 33 + ["PendienteTipo.INTERCONSULTA"] * 5
        for k in range(n_sr[i]):
            t = tipos_sr[(i * 13 + k * 7) % len(tipos_sr)] if n_sr[i] < 50 else tipos_sr[k % len(tipos_sr)]
            if t.endswith("LABORATORIO"):
                d = PEND_LAB[k % len(PEND_LAB)]
            elif t.endswith("IMAGEN_PROCEDIMIENTO"):
                d = PEND_IMG[k % len(PEND_IMG)]
            else:
                d = PEND_IC[k % len(PEND_IC)]
            if k >= 8:
                d = f"{d} #{k + 1}"
            addp({"resourceType": "ServiceRequest", "id": uid("sintetico", "pend", eid, str(k)),
                  "status": "active", "intent": "order",
                  "category": [{"coding": [{"system": CS_BITACORA, "code": t}]}],
                  "priority": "routine", "code": {"text": d},
                  "subject": ref("Patient", pid), "encounter": ref("Encounter", eid)})

        if i == flag_pac and T["flag"]:
            addp({"resourceType": "Flag", "id": uid("sintetico", "alerta", eid, "0"),
                  "status": "active",
                  "category": [{"coding": [{"system": CS_BITACORA, "code": "alerta-critica"}]}],
                  "code": {"text": ALERTA}, "subject": ref("Patient", pid), "encounter": ref("Encounter", eid)})

        add({"resourceType": "Provenance", "id": uid("sintetico", "prov", eid, FECHA_CENSO),
             "target": [{"reference": t} for t in propios],
             "recorded": GENERADO,
             "activity": {"coding": [{"system": CS_BITACORA, "code": "exportacion-fhir"}]},
             "agent": [{"type": {"coding": [{"system": PROV_TYPE, "code": "assembler"}]},
                        "who": {"display": "Pip (exportación sintética de prueba)"}}],
             "entity": [{"role": "source", "what": {"display": "Bitácora sintética, periodo 09/01/2026 AL 10/01/2026"}}]})

    # Encuentros cerrados: pacientes que salieron del censo. Para que el Bundle se pueda cargar en un
    # HAPI vacío con integridad referencial, se incluyen también su Patient (PA952.., solo PA) y la
    # Location que referencian, antes de los Encounter cerrados.
    presentes = {f"{e['resource']['resourceType']}/{e['resource']['id']}" for e in ents}
    cerrados: list[dict] = []
    for k in range(n_cerr):
        pa = f"PA{PA_INICIO + n + k}"
        pid = uid("sintetico", "Patient", pa)
        eid = uid("sintetico", "Encounter", pa, "E1")
        area = ["HOSPITALIZACION", "PERIFERICOS", "EMERGENCIA_OBSERVACION"][k % 3]
        clase = ("EMER", "emergency") if area == "EMERGENCIA_OBSERVACION" else ("IMP", "inpatient encounter")
        cama = f"SINT-{k + 1:02d}" if k < 2 else f"SINT-C{k + 1:02d}"
        lid = uid("sintetico", "Location", cama)
        if f"Patient/{pid}" not in presentes:
            presentes.add(f"Patient/{pid}")
            add({"resourceType": "Patient", "id": pid,
                 "identifier": [{"use": "usual", "system": NS_PSEUDONIMO, "value": pa}]})
        if f"Location/{lid}" not in presentes:
            presentes.add(f"Location/{lid}")
            add({"resourceType": "Location", "id": lid, "status": "active", "name": cama,
                 "description": area,
                 "physicalType": {"coding": [{"system": LOC_PHYS, "code": "bd", "display": "Bed"}]}})
        cerrados.append({"resourceType": "Encounter", "id": eid, "status": "finished",
             "class": {"system": V3_ACTCODE, "code": clase[0], "display": clase[1]},
             "identifier": [{"system": NS_ENCUENTRO, "value": f"{pa}-E1"}],
             "subject": {"reference": f"Patient/{pid}", "type": "Patient"},
             "period": {"start": f"{DIAS_INICIO[k % len(DIAS_INICIO)]}T00:00:00-05:00", "end": GENERADO},
             "location": [{"location": ref("Location", lid, cama)}],
             "serviceType": {"coding": [{"system": CS_BITACORA, "code": area}]}})
    for enc in cerrados:
        add(enc)

    return {
        "resourceType": "Bundle",
        "id": uid("sintetico", "bundle", FECHA_CENSO, GENERADO, str(seed), str(n)),
        "meta": {"source": f"{CS_BITACORA}/censo", "tag": [dict(TAG[0])]},
        "identifier": {"system": NS_EXPORT, "value": f"sintetico-{FECHA_CENSO}"},
        "type": "transaction",
        "timestamp": GENERADO,
        "entry": ents,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Bundle FHIR R4 sintético para pruebas de carga de HAPI")
    ap.add_argument("--pacientes", type=int, default=51)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not 1 <= a.pacientes <= 99:
        print("ERROR: --pacientes debe estar entre 1 y 99", file=sys.stderr)
        return 2
    b = generar(a.pacientes, a.seed)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(json.dumps(b, ensure_ascii=False, indent=1))
    c = Counter(e["resource"]["resourceType"] for e in b["entry"])
    est = Counter(e["resource"]["status"] for e in b["entry"] if e["resource"]["resourceType"] == "Encounter")
    print("recursos: " + " ".join(f"{k}={v}" for k, v in sorted(c.items())) + f" total={len(b['entry'])}")
    print("encuentros: " + " ".join(f"{k}={v}" for k, v in sorted(est.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
