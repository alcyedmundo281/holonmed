#!/usr/bin/env python3
"""Comprueba el Bundle sintético de carga.

Sin argumentos genera 51 pacientes con la semilla 1 y exige el archivo ya
revisado: la misma huella, 3572 entradas, toda referencia resuelta dentro del
Bundle y colocada antes de quien la usa, PUT en cada request y ningún urn:uuid.
No necesita un servidor.

Con ``--cargar URL`` hace eso y, además, envía el Bundle a un HAPI vacío cuya
configuración deja ``enforce_referential_integrity_on_write`` en true. Antes
comprueba que una referencia a un Patient inexistente se rechaza y no deja
recursos. Falla si el HAPI rechaza cualquier entrada del Bundle.

Uso:
  python comprobar_bundle.py
  python comprobar_bundle.py --cargar http://127.0.0.1:8080/fhir
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
import uuid
from collections import Counter
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

import generar_bundle_sintetico as gen  # noqa: E402

CANON = "https://powersemiotics.com/fhir/holonmed"
SHA256 = "5b88477b0ccba2b7459cca9f6c4321d60a2f846e29df4bea9088664aed5ba585"
TOTAL = 3572
REFERENCIAS = 9774
CONTEOS = {
    "Condition": 630,
    "Encounter": 60,
    "Flag": 1,
    "Location": 58,
    "MedicationRequest": 646,
    "Observation": 1707,
    "Patient": 60,
    "Provenance": 51,
    "ServiceRequest": 359,
}
UCUM_CODIGOS = {"%", "a", "mo"}


def referencias(nodo: object):
    if isinstance(nodo, dict):
        ref = nodo.get("reference")
        if isinstance(ref, str):
            yield ref
        for clave, valor in nodo.items():
            if clave != "reference":
                yield from referencias(valor)
    elif isinstance(nodo, list):
        for valor in nodo:
            yield from referencias(valor)


def codigos(recurso: dict, campo: str) -> list[str]:
    salida: list[str] = []
    for bloque in recurso.get(campo, []):
        for coding in bloque.get("coding", []):
            code = coding.get("code")
            if isinstance(code, str):
                salida.append(code)
    return salida


def etiquetado(meta: object) -> bool:
    if not isinstance(meta, dict):
        return False
    sistema = f"{CANON}/CodeSystem/bitacora"
    return any(
        tag.get("system") == sistema and tag.get("code") == "sintetico"
        for tag in meta.get("tag", [])
        if isinstance(tag, dict)
    )


REFERENCIA_AUSENTE = "Patient/no-existe-sintetico"
CONFIGURACION = AQUI.parent / "holonmed.yaml"


def configuracion_estricta() -> bool:
    texto = CONFIGURACION.read_text(encoding="utf-8")
    return (
        re.search(
            r"(?m)^[ \t]*enforce_referential_integrity_on_write:[ \t]*true[ \t]*(?:#.*)?$",
            texto,
        )
        is not None
    )


def diagnostico(cuerpo: dict) -> str:
    if cuerpo.get("resourceType") == "OperationOutcome":
        partes: list[str] = []
        for issue in cuerpo.get("issue", [])[:3]:
            if isinstance(issue, dict):
                detalle = issue.get("details")
                texto = issue.get("diagnostics")
                if not texto and isinstance(detalle, dict):
                    texto = detalle.get("text")
                partes.append(str(texto or issue.get("code") or ""))
        return "; ".join(parte for parte in partes if parte)[:500]
    texto = cuerpo.get("texto")
    return str(texto)[:500] if texto else ""


def rechazos_de_transaccion(cuerpo: dict, esperadas: int) -> list[str]:
    """Entradas que el HAPI no aceptó. Vacío solo si todas salieron 2xx."""
    if cuerpo.get("resourceType") == "OperationOutcome":
        return [diagnostico(cuerpo) or "OperationOutcome sin diagnóstico"]
    if cuerpo.get("type") != "transaction-response":
        return [f"respuesta {cuerpo.get('resourceType')} type={cuerpo.get('type')}"]
    entradas = cuerpo.get("entry")
    if not isinstance(entradas, list):
        return ["la respuesta no trae entry"]
    fallos: list[str] = []
    if len(entradas) != esperadas:
        fallos.append(f"{len(entradas)} respuestas, se esperaban {esperadas}")
    vistos = 0
    for i, entrada in enumerate(entradas):
        respuesta = entrada.get("response", {}) if isinstance(entrada, dict) else {}
        estado = str(respuesta.get("status", ""))
        codigo = estado.split(" ", 1)[0]
        if codigo.isdigit() and codigo.startswith("2"):
            continue
        extra = ""
        outcome = respuesta.get("outcome")
        if isinstance(outcome, dict):
            extra = diagnostico(outcome)
        fallo = f"entrada {i}: {estado or 'sin estado'}"
        if extra:
            fallo = f"{fallo} ({extra})"
        fallos.append(fallo)
        vistos += 1
        if vistos >= 8:
            fallos.append("…")
            break
    return fallos


def comprobar_detector() -> list[str]:
    buena = {
        "resourceType": "Bundle",
        "type": "transaction-response",
        "entry": [{"response": {"status": "201 Created"}}] * 2,
    }
    fallos: list[str] = []
    if rechazos_de_transaccion(buena, 2):
        fallos.append("el detector marca como rechazo una transacción aceptada")
    mala = {
        "resourceType": "Bundle",
        "type": "transaction-response",
        "entry": [
            {"response": {"status": "201 Created"}},
            {
                "response": {
                    "status": "400 Bad Request",
                    "outcome": {
                        "resourceType": "OperationOutcome",
                        "issue": [{"diagnostics": "rechazada"}],
                    },
                }
            },
        ],
    }
    encontrados = rechazos_de_transaccion(mala, 2)
    if not any("entrada 1" in fallo and "400" in fallo for fallo in encontrados):
        fallos.append(f"el detector no vio el rechazo: {encontrados}")
    outcome = {
        "resourceType": "OperationOutcome",
        "issue": [{"diagnostics": "bundle rechazado"}],
    }
    if not rechazos_de_transaccion(outcome, 1):
        fallos.append("el detector ignora un OperationOutcome")
    return fallos


def pedir(
    base: str, metodo: str, ruta: str, cuerpo: dict | None = None, timeout: int = 60
) -> tuple[int, dict]:
    url = ruta if ruta.startswith("http") else f"{base}/{ruta.lstrip('/')}"
    datos = None if cuerpo is None else json.dumps(cuerpo).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=datos,
        method=metodo,
        headers={
            "Accept": "application/fhir+json",
            "Content-Type": "application/fhir+json",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            texto = resp.read().decode("utf-8")
            return resp.status, json.loads(texto) if texto else {}
    except urllib.error.HTTPError as exc:
        texto = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(texto) if texto else {}
        except json.JSONDecodeError:
            return exc.code, {"texto": texto[:500]}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return 0, {"texto": str(exc)}


def total(base: str, tipo: str) -> int:
    estado, cuerpo = pedir(base, "GET", f"{tipo}?_summary=count")
    if estado != 200 or not isinstance(cuerpo.get("total"), int):
        detalle = diagnostico(cuerpo) or cuerpo.get("texto", "")
        raise RuntimeError(f"{tipo}: HTTP {estado} {detalle}")
    return int(cuerpo["total"])


def conteos(base: str) -> dict[str, int]:
    return {tipo: total(base, tipo) for tipo in CONTEOS}


def sonda_integridad() -> dict:
    rid = "00000000-0000-4000-8000-000000000099"
    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {
                "fullUrl": f"{CANON}/Encounter/{rid}",
                "resource": {
                    "resourceType": "Encounter",
                    "id": rid,
                    "status": "finished",
                    "class": {
                        "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                        "code": "IMP",
                    },
                    "subject": {"reference": REFERENCIA_AUSENTE},
                },
                "request": {"method": "PUT", "url": f"Encounter/{rid}"},
            }
        ],
    }


def cargar(base: str) -> int:
    """Carga el Bundle en un HAPI vacío. Falla si rechaza alguna entrada."""
    if not configuracion_estricta():
        print(f"FALLA  {CONFIGURACION} no deja enforce_referential_integrity_on_write en true")
        return 1
    estado, meta = pedir(base, "GET", "metadata", timeout=30)
    if estado != 200 or meta.get("resourceType") != "CapabilityStatement":
        print(f"FALLA  no hay un HAPI en {base} (HTTP {estado} {diagnostico(meta)})")
        return 1
    try:
        antes = conteos(base)
    except RuntimeError as exc:
        print(f"FALLA  {exc}")
        return 1
    if any(valor != 0 for valor in antes.values()):
        presentes = " ".join(f"{tipo}={valor}" for tipo, valor in antes.items() if valor)
        print(f"FALLA  el HAPI no está vacío ({presentes})")
        return 1

    estado, cuerpo = pedir(base, "POST", base, sonda_integridad(), timeout=120)
    if 200 <= estado < 300:
        print(
            "FALLA  la integridad referencial no está activa: "
            "aceptó una referencia a un Patient que no existe"
        )
        return 1
    if REFERENCIA_AUSENTE not in json.dumps(cuerpo):
        print(
            "FALLA  la sonda no fue rechazada por la referencia ausente "
            f"(HTTP {estado} {diagnostico(cuerpo)})"
        )
        return 1
    try:
        if any(valor != 0 for valor in conteos(base).values()):
            print("FALLA  la sonda rechazada dejó recursos en el HAPI")
            return 1
    except RuntimeError as exc:
        print(f"FALLA  {exc}")
        return 1

    bundle = gen.generar(51, 1)
    estado, cuerpo = pedir(base, "POST", base, bundle, timeout=600)
    if not 200 <= estado < 300:
        print(f"FALLA  HAPI rechazó el Bundle (HTTP {estado} {diagnostico(cuerpo)})")
        return 1
    mal = rechazos_de_transaccion(cuerpo, TOTAL)
    if mal:
        print("FALLA  HAPI rechazó entradas del Bundle")
        for fallo in mal:
            print(f"FALLA  {fallo}")
        return 1
    try:
        finales = conteos(base)
    except RuntimeError as exc:
        print(f"FALLA  {exc}")
        return 1
    if finales != CONTEOS:
        print(f"FALLA  conteos tras la carga {finales}")
        return 1
    print(f"ok  carga en {base}: {TOTAL} entradas aceptadas, integridad referencial activa")
    return 0


def cantidades(recurso: dict) -> list[dict]:
    halladas: list[dict] = []
    propia = recurso.get("valueQuantity")
    if isinstance(propia, dict):
        halladas.append(propia)
    for componente in recurso.get("component", []):
        if isinstance(componente, dict) and isinstance(componente.get("valueQuantity"), dict):
            halladas.append(componente["valueQuantity"])
    return halladas


def comprobar_estructura() -> int:
    fallos: list[str] = comprobar_detector()

    def exigir(condicion: bool, detalle: str) -> None:
        if not condicion:
            fallos.append(detalle)

    bundle = gen.generar(51, 1)
    texto = json.dumps(bundle, ensure_ascii=False, indent=1)
    digest = hashlib.sha256(texto.encode("utf-8")).hexdigest()
    exigir(digest == SHA256, f"sha256 {digest} distinto del archivo revisado")
    exigir("urn:uuid" not in texto, "el Bundle contiene urn:uuid")
    exigir(
        re.search(r"(?<![0-9A-Fa-f])[0-9]{10}(?![0-9A-Fa-f])", texto) is None,
        "aparece un número de 10 dígitos",
    )

    entradas = bundle["entry"]
    exigir(bundle.get("type") == "transaction", f"type {bundle.get('type')}")
    exigir(len(entradas) == TOTAL, f"{len(entradas)} entradas")
    exigir(etiquetado(bundle.get("meta")), "el Bundle no lleva la etiqueta sintetico")
    try:
        exigir(uuid.UUID(bundle["id"]).version == 5, "el id del Bundle no es uuid5")
    except (KeyError, ValueError) as exc:
        fallos.append(f"id del Bundle: {exc}")

    conteos = Counter(e["resource"]["resourceType"] for e in entradas)
    exigir(dict(conteos) == CONTEOS, f"conteos {dict(conteos)}")

    indice: dict[str, int] = {}
    for i, entrada in enumerate(entradas):
        recurso = entrada["resource"]
        indice[f"{recurso['resourceType']}/{recurso['id']}"] = i

    sin_resolver: list[str] = []
    tarde: list[str] = []
    n_refs = 0
    pacientes: list[str] = []
    camas: list[str] = []
    nombre_cama: dict[str, str] = {}
    categorias_cond: Counter[str] = Counter()
    categorias_obs: Counter[str] = Counter()
    encuentros: Counter[str] = Counter()
    for i, entrada in enumerate(entradas):
        recurso = entrada["resource"]
        tipo = recurso["resourceType"]
        relativo = f"{tipo}/{recurso['id']}"
        exigir(entrada["request"]["method"] == "PUT", f"{relativo} no es PUT")
        exigir(entrada["request"]["url"] == relativo, f"request.url de {relativo}")
        exigir(entrada["fullUrl"] == f"{CANON}/{relativo}", f"fullUrl de {relativo}")
        exigir(etiquetado(recurso.get("meta")), f"{relativo} sin etiqueta sintetico")
        try:
            exigir(uuid.UUID(recurso["id"]).version == 5, f"{relativo} no es uuid5")
        except (KeyError, ValueError) as exc:
            fallos.append(f"id de {relativo}: {exc}")

        for ref in referencias(recurso):
            n_refs += 1
            if ref.startswith("urn:") or ref not in indice:
                sin_resolver.append(ref)
            elif indice[ref] >= i:
                tarde.append(ref)

        if tipo == "Patient":
            pacientes.append(recurso["identifier"][0]["value"])
        elif tipo == "Location":
            camas.append(recurso["name"])
            nombre_cama[recurso["id"]] = recurso["name"]
        elif tipo == "Condition":
            categorias_cond.update(codigos(recurso, "category"))
        elif tipo == "Observation":
            categorias_obs.update(codigos(recurso, "category"))
            for cantidad in cantidades(recurso):
                if "system" in cantidad or "code" in cantidad:
                    exigir(
                        cantidad.get("system") == gen.UCUM
                        and cantidad.get("code") in UCUM_CODIGOS,
                        f"UCUM inesperado en {relativo}: {cantidad}",
                    )
        elif tipo == "Encounter":
            estado = recurso["status"]
            encuentros[estado] += 1
            tiene_fin = "end" in recurso.get("period", {})
            exigir(tiene_fin == (estado == "finished"), f"{relativo} period.end")
            for lugar in recurso.get("location", []):
                punto = lugar.get("location") if isinstance(lugar, dict) else None
                if not isinstance(punto, dict):
                    exigir(False, f"{relativo} sin location")
                    continue
                lid = str(punto.get("reference", "")).rsplit("/", 1)[-1]
                exigir(
                    punto.get("display") == nombre_cama.get(lid) and bool(punto.get("display")),
                    f"{relativo} display de cama {punto.get('display')!r}",
                )

    exigir(n_refs == REFERENCIAS, f"{n_refs} referencias")
    exigir(not sin_resolver, f"{len(sin_resolver)} sin resolver, p. ej. {sin_resolver[:3]}")
    exigir(not tarde, f"{len(tarde)} referenciadas después, p. ej. {tarde[:3]}")
    exigir(pacientes == [f"PA{n}" for n in range(901, 961)], f"pacientes {pacientes[:2]}…")
    esperadas = {f"SINT-{n:02d}" for n in range(1, 52)} | {
        f"SINT-C{n:02d}" for n in range(3, 10)
    }
    exigir(set(camas) == esperadas and len(camas) == len(esperadas), "camas")
    exigir(dict(encuentros) == {"in-progress": 51, "finished": 9}, f"encuentros {dict(encuentros)}")
    exigir(
        dict(categorias_cond) == {"encounter-diagnosis": 201, "problem-list-item": 429},
        f"condiciones {dict(categorias_cond)}",
    )
    exigir(
        dict(categorias_obs) == {"laboratory": 1659, "survey": 48},
        f"observaciones {dict(categorias_obs)}",
    )

    fechas = set(re.findall(r"\d{4}-\d{2}-\d{2}", texto))
    exigir(
        bool(fechas) and all("2026-01-03" <= fecha <= "2026-01-10" for fecha in fechas),
        f"fechas {sorted(fechas)}",
    )
    horas = re.findall(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}", texto)
    exigir(bool(horas) and all(hora.endswith("-05:00") for hora in horas), "hay horas sin -05:00")

    fallos.extend(comprobar_reparto_corto())

    if fallos:
        print(f"{len(fallos)} fallos")
        for fallo in fallos:
            print(f"FALLA  {fallo}")
        return 1
    print(f"ok  {TOTAL} entradas, {REFERENCIAS} referencias, sha256 {digest}")
    return 0


def laboratorios_escalados(pacientes: int) -> int:
    return sum(gen.escalar(gen.BASE[clave], pacientes) for clave in ("lab_q", "lab_s", "lab_unknown", "lab_absent"))


def comprobar_reparto_corto() -> list[str]:
    """Con pocos pacientes todos los pesos pueden ser cero; el total igual se reparte."""
    fallos: list[str] = []
    ocho = gen.generar(8, 1)
    sr = sum(1 for e in ocho["entry"] if e["resource"]["resourceType"] == "ServiceRequest")
    esperado_sr = gen.escalar(gen.BASE["sr"], 8)
    if sr != esperado_sr:
        fallos.append(f"8 pacientes: {sr} ServiceRequest, se esperaban {esperado_sr}")
    uno = gen.generar(1, 1)
    lab = sum(
        1
        for e in uno["entry"]
        if e["resource"]["resourceType"] == "Observation"
        and any(c == "laboratory" for c in codigos(e["resource"], "category"))
    )
    esperado_lab = laboratorios_escalados(1)
    if lab != esperado_lab:
        fallos.append(f"1 paciente: {lab} laboratorios, se esperaban {esperado_lab}")
    return fallos


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Comprueba el Bundle sintético de carga")
    ap.add_argument(
        "--cargar",
        metavar="URL",
        help="HAPI vacío (…/fhir) con integridad referencial estricta",
    )
    args = ap.parse_args(argv)
    codigo = comprobar_estructura()
    if codigo != 0 or not args.cargar:
        return codigo
    return cargar(args.cargar.rstrip("/"))


if __name__ == "__main__":
    sys.exit(main())
