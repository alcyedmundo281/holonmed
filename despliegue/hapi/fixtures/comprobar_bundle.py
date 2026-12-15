#!/usr/bin/env python3
"""Comprueba el Bundle sintético de carga sin levantar HAPI.

Genera 51 pacientes con la semilla 1 y exige el archivo ya revisado: la misma
huella, 3572 entradas, toda referencia resuelta dentro del Bundle y colocada
antes de quien la usa, PUT en cada request y ningún urn:uuid.

Uso:  python comprobar_bundle.py
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import uuid
from collections import Counter
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

import generar_bundle_sintetico as gen  # noqa: E402

CANON = "https://powersemiotics.com/fhir/holonmed"
SHA256 = "1fde8e6727ffef3713d0acec12d21dfdb003bbad2e5aa660ea749068e0c96967"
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


def cantidades(recurso: dict) -> list[dict]:
    halladas: list[dict] = []
    propia = recurso.get("valueQuantity")
    if isinstance(propia, dict):
        halladas.append(propia)
    for componente in recurso.get("component", []):
        if isinstance(componente, dict) and isinstance(componente.get("valueQuantity"), dict):
            halladas.append(componente["valueQuantity"])
    return halladas


def main() -> int:
    fallos: list[str] = []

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

    if fallos:
        print(f"{len(fallos)} fallos")
        for fallo in fallos:
            print(f"FALLA  {fallo}")
        return 1
    print(f"ok  {TOTAL} entradas, {REFERENCIAS} referencias, sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
