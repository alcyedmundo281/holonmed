"""Prueba de extremo a extremo del HAPI de trabajo, sólo con datos inventados.

Arma un Bundle transaction con la forma del que genera la hoja (PUT Tipo/id,
fullUrl absoluto, horas con -05:00, Patient con sólo el pseudónimo) y del
mismo tamaño (~3550 entradas), lo carga dos veces y comprueba:

  1. que la carga entra y cuánto tarda;
  2. que recargar no duplica;
  3. los SearchParameter propios: pseudonimo (también encadenado) y cama
     (sin mayúsculas ni tildes);
  4. UCUM: 120 mg/dL se encuentra buscando > 1 g/L, y 80 mg/dL no;
  5. fechas con -05:00;
  6. la auditoría: cada petición deja un AuditEvent, sin valores buscados, y
     los AuditEvent no se crean, cambian ni borran por REST;
  7. que no se borra ningún recurso.

Pseudónimos PA9001 en adelante: no chocan con los reales, que empiezan en PA001.

Uso:  python probar_sintetico.py [http://127.0.0.1:8080/fhir]
Debe correr contra un servidor de prueba: deja recursos sintéticos que no se
pueden borrar.
"""

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080/fhir").rstrip("/")
CANON = "https://powersemiotics.com/fhir/holonmed"
NS = f"{CANON}/NamingSystem/pseudonimo-paciente"
UCUM = "http://unitsofmeasure.org"
LOINC = "http://loinc.org"
SNOMED = "http://snomed.info/sct"

PACIENTES = 51
OBS_POR_PACIENTE = 60
COND_POR_PACIENTE = 7

fallos: list[str] = []


def pedir(metodo: str, ruta: str, cuerpo: dict | None = None) -> tuple[int, dict]:
    url = ruta if ruta.startswith("http") else f"{BASE}/{ruta}"
    datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
    req = urllib.request.Request(
        url, data=datos, method=metodo,
        # Sin caché de búsquedas: los conteos de antes y después tienen que ser frescos.
        headers={"Content-Type": "application/fhir+json", "Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            texto = r.read().decode("utf-8")
            return r.status, json.loads(texto) if texto else {}
    except urllib.error.HTTPError as e:
        texto = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(texto)
        except json.JSONDecodeError:
            return e.code, {"texto": texto}


def total(ruta: str) -> int:
    sep = "&" if "?" in ruta else "?"
    estado, b = pedir("GET", f"{ruta}{sep}_summary=count")
    if estado != 200:
        raise RuntimeError(f"{ruta}: HTTP {estado} {b}")
    return int(b.get("total", -1))


def comprobar(nombre: str, condicion: bool, detalle: object = "") -> None:
    print(("ok   " if condicion else "FALLA") + f"  {nombre}" + (f"  ({detalle})" if detalle else ""))
    if not condicion:
        fallos.append(nombre)


def entrada(recurso: dict) -> dict:
    ref = f"{recurso['resourceType']}/{recurso['id']}"
    return {"fullUrl": f"{CANON}/{ref}", "resource": recurso, "request": {"method": "PUT", "url": ref}}


def bundle() -> dict:
    entradas = []
    for i in range(PACIENTES):
        pa = f"PA{9001 + i}"
        pid = f"p{9001 + i}"
        entradas.append(entrada({
            "resourceType": "Patient", "id": pid,
            "identifier": [{"system": NS, "value": pa}],
        }))
        eid = f"e{9001 + i}"
        entradas.append(entrada({
            "resourceType": "Encounter", "id": eid, "status": "in-progress",
            "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "IMP"},
            "subject": {"reference": f"Patient/{pid}"},
            "period": {"start": "2026-12-10T08:00:00-05:00"},
            "location": [{"location": {"display": f"Habitación {i + 1} cama B"}}],
        }))
        for k in range(COND_POR_PACIENTE):
            entradas.append(entrada({
                "resourceType": "Condition", "id": f"c{9001 + i}-{k}",
                "subject": {"reference": f"Patient/{pid}"},
                "code": {"coding": [{"system": SNOMED, "code": str(38341003 + k)}]},
            }))
        for k in range(OBS_POR_PACIENTE):
            obs = {
                "resourceType": "Observation", "id": f"o{9001 + i}-{k}", "status": "final",
                "category": [{"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                    "code": "laboratory"}]}],
                "code": {"coding": [{"system": LOINC, "code": "2345-7"}]},
                "subject": {"reference": f"Patient/{pid}"},
                "encounter": {"reference": f"Encounter/{eid}"},
                # 22:30 en Quito es 03:30 UTC del día siguiente.
                "effectiveDateTime": "2026-12-15T22:30:00-05:00",
            }
            if k == 0:
                obs["valueQuantity"] = {"value": 120, "unit": "mg/dL", "system": UCUM, "code": "mg/dL"}
            elif k == 1:
                obs["valueQuantity"] = {"value": 80, "unit": "mg/dL", "system": UCUM, "code": "mg/dL"}
            else:
                # Como la mayoría de la hoja: valor sin unidad.
                obs["valueQuantity"] = {"value": 100 + k}
            entradas.append(entrada(obs))
    return {"resourceType": "Bundle", "type": "transaction", "entry": entradas}


def main() -> int:
    b = bundle()
    n = len(b["entry"])
    tam = len(json.dumps(b)) / 1e6

    auditoria_antes = total("AuditEvent")

    t0 = time.monotonic()
    estado, resp = pedir("POST", BASE, b)
    t1 = time.monotonic() - t0
    comprobar(f"carga de {n} entradas ({tam:.1f} MB)", estado == 200, f"HTTP {estado}, {t1:.1f} s")

    pacientes = total("Patient?pseudonimo=" + urllib.parse.quote(f"{NS}|PA9001,{NS}|PA9002", safe=",:/"))
    obs_1 = total("Observation?patient=Patient/p9001")
    t0 = time.monotonic()
    estado, _ = pedir("POST", BASE, b)
    t2 = time.monotonic() - t0
    comprobar("recarga del mismo Bundle", estado == 200, f"HTTP {estado}, {t2:.1f} s")
    comprobar("recargar no duplica", total("Observation?patient=Patient/p9001") == obs_1 == OBS_POR_PACIENTE)
    _, v = pedir("GET", "Patient/p9001")
    comprobar("recargar lo mismo no crea versión nueva", v.get("meta", {}).get("versionId") == "1",
              v.get("meta", {}).get("versionId"))

    comprobar("pseudonimo con sistema", pacientes == 2, pacientes)
    comprobar("pseudonimo sin sistema", total("Patient?pseudonimo=PA9003") == 1)
    comprobar("pseudonimo encadenado", total("Observation?patient.pseudonimo=PA9001") == OBS_POR_PACIENTE)
    comprobar("cama sin tildes ni mayúsculas",
              total("Encounter?cama=" + urllib.parse.quote("habitacion 7 cama")) == 1)
    comprobar("cama :exact distingue", total("Encounter?cama:exact=" + urllib.parse.quote("habitacion 7 cama B")) == 0)

    q = urllib.parse.quote(f"gt1|{UCUM}|g/L")
    comprobar("UCUM: >1 g/L encuentra 120 mg/dL y no 80 mg/dL",
              total(f"Observation?value-quantity={q}&patient=Patient/p9001") == 1)
    q = urllib.parse.quote(f"lt100|{UCUM}|mg/dL")
    comprobar("UCUM en la misma unidad", total(f"Observation?value-quantity={q}&patient=Patient/p9001") == 1)

    comprobar("fecha con zona: el 16 en UTC encuentra la toma de las 22:30 del 15 en Quito",
              total("Observation?patient=Patient/p9001&date=" + urllib.parse.quote("ge2026-12-16T00:00:00Z")) == OBS_POR_PACIENTE)
    comprobar("fecha con zona: antes de las 22:00 de Quito no está",
              total("Observation?patient=Patient/p9001&date=" + urllib.parse.quote("lt2026-12-15T22:00:00-05:00")) == 0)
    # HAPI indexa el día tal como viene escrito, con su zona: una toma de las
    # 22:30 del 15 en Quito es del día 15, aunque en UTC ya sea el 16.
    comprobar("fecha por día: cuenta el día de Quito",
              total("Observation?patient=Patient/p9001&date=2026-12-15") == OBS_POR_PACIENTE)

    # --- Auditoría
    estado, au = pedir("GET", "AuditEvent?_sort=-_lastUpdated&_count=200")
    eventos = [e["resource"] for e in au.get("entry", [])]
    texto = json.dumps(eventos)
    comprobar("cada petición deja un AuditEvent", total("AuditEvent") > auditoria_antes + 15,
              f"{total('AuditEvent') - auditoria_antes} nuevos")
    comprobar("la auditoría no guarda valores buscados", "PA9001" not in texto and "habitacion" not in texto)
    comprobar("la auditoría guarda los nombres de parámetros", "pseudonimo" in texto and "value-quantity" in texto)
    carga = [e for e in eventos if e.get("subtype", [{}])[0].get("code") == "transaction"]
    comprobar("la carga registra cada recurso tocado", bool(carga) and len(carga[0].get("entity", [])) == n + 1,
              len(carga[0].get("entity", [])) if carga else "sin evento")
    lectura = [e for e in eventos if e.get("subtype", [{}])[0].get("code") == "read"]
    comprobar("una lectura queda registrada con su recurso",
              any(x.get("what", {}).get("reference") == "Patient/p9001" for e in lectura for x in e.get("entity", [])))

    un_id = eventos[0]["id"]
    estado, _ = pedir("DELETE", f"AuditEvent/{un_id}")
    comprobar("AuditEvent no se borra", estado == 403, estado)
    ev = dict(eventos[0]); ev["outcomeDesc"] = "alterado"
    estado, _ = pedir("PUT", f"AuditEvent/{un_id}", ev)
    comprobar("AuditEvent no se modifica", estado == 403, estado)
    nuevo = {k: v for k, v in eventos[0].items() if k not in ("id", "meta")}
    estado, _ = pedir("POST", "AuditEvent", nuevo)
    comprobar("AuditEvent no se crea por REST", estado == 403, estado)
    estado, _ = pedir("DELETE", "Patient/p9001")
    comprobar("ningún recurso se borra", estado == 403 and total("Patient?pseudonimo=PA9001") == 1, estado)
    fallidos = total("AuditEvent?outcome=4")
    comprobar("los intentos denegados también quedan auditados", fallidos >= 4, fallidos)

    print(f"\n{len(fallos)} fallos" if fallos else "\nTodo en orden")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
