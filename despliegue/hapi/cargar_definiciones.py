"""Carga en el HAPI de trabajo las definiciones de fhir/ que el índice necesita.

Sube con PUT (idempotente) los SearchParameter de fhir/SearchParameter/ y el
NamingSystem del pseudónimo. Con
`mark_resources_for_reindexing_upon_search_parameter_change` activo, HAPI
reindexa solo lo que ya tenía.

Uso:  python cargar_definiciones.py [http://127.0.0.1:8080/fhir]

Fallo cerrado: si una definición no sube, se detiene y dice cuál.
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2] / "fhir"
CARPETAS = ("SearchParameter", "NamingSystem")


def subir(base: str, recurso: dict) -> int:
    url = f"{base}/{recurso['resourceType']}/{recurso['id']}"
    req = urllib.request.Request(
        url,
        data=json.dumps(recurso).encode("utf-8"),
        method="PUT",
        headers={"Content-Type": "application/fhir+json"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status


def main() -> int:
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080/fhir").rstrip("/")
    archivos = [p for c in CARPETAS for p in sorted((RAIZ / c).glob("*.json"))]
    if not archivos:
        print(f"No hay definiciones en {RAIZ}", file=sys.stderr)
        return 1
    for p in archivos:
        recurso = json.loads(p.read_text(encoding="utf-8"))
        try:
            estado = subir(base, recurso)
        except urllib.error.HTTPError as e:
            print(f"{p.name}: HTTP {e.code}\n{e.read().decode('utf-8', 'replace')}", file=sys.stderr)
            return 1
        print(f"{recurso['resourceType']}/{recurso['id']}: {estado}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
