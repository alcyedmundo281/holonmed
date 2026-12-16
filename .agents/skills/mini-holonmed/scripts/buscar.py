"""Consulta sin red ni entrada de datos sobre el Bundle ficticio del piloto."""

import argparse
import json
from pathlib import Path

_BASE = "https://example.org/fhir/mini-holonmed"
_FHIR = Path(__file__).resolve().parent.parent / "references" / "fhir"
_CONCEPTOS = {"fiebre": "HM:0101", "disnea": "HM:0401"}


def _dimension(resource: dict, nombre: str) -> str | None:
    url = f"{_BASE}/StructureDefinition/infon-{nombre}"
    for ext in resource["extension"]:
        if ext["url"] == url:
            return ext["valueCodeableConcept"]["coding"][0]["code"]
    return None


def _cargar() -> list[dict]:
    bundle = json.loads((_FHIR / "ejemplo-sintetico.json").read_text(encoding="utf-8"))
    citas = {
        "f01a": "Refiere fiebre.",
        "f01b": "Niega disnea.",
        "f02a": "Refiere falta de aire.",
        "f03a": "Posible disnea; hallazgo por aclarar.",
    }
    etiquetas = {codigo: nombre.capitalize() for nombre, codigo in _CONCEPTOS.items()}
    filas = []
    for entrada in bundle["entry"]:
        recurso = entrada["resource"]
        rid = recurso["id"]
        codigo = recurso["code"]["coding"][0]["code"]
        filas.append(
            {
                "infon": rid,
                "concepto": etiquetas[codigo],
                "codigo": codigo,
                "polaridad": _dimension(recurso, "polaridad"),
                "certeza": _dimension(recurso, "certeza"),
                "fuente": _dimension(recurso, "fuente"),
                "origen": recurso["derivedFrom"][0]["reference"],
                "cita_ficticia": citas[rid],
            }
        )
    return filas


def buscar(
    filas: list[dict],
    *,
    concepto: str | None = None,
    polaridad: str | None = None,
    certeza: str | None = None,
    fuente: str | None = None,
) -> list[dict]:
    filtros = {
        "codigo": _CONCEPTOS[concepto] if concepto is not None else None,
        "polaridad": polaridad,
        "certeza": certeza,
        "fuente": fuente,
    }
    return [
        fila
        for fila in filas
        if all(valor is None or fila[campo] == valor for campo, valor in filtros.items())
    ]


def _probar(filas: list[dict]) -> None:
    casos = (
        ({"concepto": "disnea", "polaridad": "presente"}, ["f02a"]),
        ({"concepto": "disnea", "polaridad": "ausente"}, ["f01b"]),
        ({"concepto": "disnea", "certeza": "incierta"}, ["f03a"]),
        ({"concepto": "disnea", "polaridad": "presente", "fuente": "nota"}, []),
        ({"concepto": "disnea", "certeza": "incierta", "polaridad": "presente"}, []),
        ({"concepto": "fiebre", "polaridad": "presente", "fuente": "nota"}, ["f01a"]),
    )
    for filtros, esperado in casos:
        obtenido = [fila["infon"] for fila in buscar(filas, **filtros)]
        if obtenido != esperado:
            raise RuntimeError(f"Prueba sintética falló: {filtros!r}; resultado {obtenido!r}")
    print(f"{len(casos)} comprobaciones sintéticas aprobadas.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--concepto", choices=sorted(_CONCEPTOS))
    parser.add_argument("--polaridad", choices=("presente", "ausente"))
    parser.add_argument("--certeza", choices=("afirmada", "incierta"))
    parser.add_argument("--fuente", choices=("nota", "evolucion"))
    parser.add_argument("--self-test", action="store_true")
    opts = vars(parser.parse_args())
    filas = _cargar()
    if opts.pop("self_test"):
        _probar(filas)
        return
    resultado = buscar(filas, **opts)
    print(
        json.dumps(
            {"sintetico": True, "total": len(resultado), "infones": resultado},
            ensure_ascii=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
