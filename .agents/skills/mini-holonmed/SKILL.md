---
name: mini-holonmed
description: Demuestra y prueba la indexación determinista de infones sintéticos de HolonMed por concepto, polaridad, certeza y fuente. Úsala para comparar búsquedas de hallazgos presentes, negados o inciertos y revisar los SearchParameter FHIR R4 del piloto.
---

# Mini HolonMed

Usa esta skill para demostrar el índice con el caso fijo inventado que trae el paquete. No es una skill clínica del backend ni un servidor. No admite archivos, relatos de pacientes ni credenciales. No conectes la demo a Robotina, un expediente, un servidor FHIR o un modelo remoto.

## Buscar

Desde este directorio, ejecuta el script con Python 3.10 o posterior. No necesita paquetes ni red:

```bash
python scripts/buscar.py --concepto disnea --polaridad presente
python scripts/buscar.py --concepto disnea --polaridad ausente
python scripts/buscar.py --concepto disnea --certeza incierta
python scripts/buscar.py --self-test
```

También acepta `--fuente nota|evolucion` y el concepto `fiebre`. No conviertas la ausencia de resultados en ausencia clínica. Reporta las coincidencias del script con su polaridad, certeza, fuente y cita ficticia. Si la ambigüedad del concepto no se puede resolver con el conjunto fijo, dilo en lugar de inventar un código.

La unidad de búsqueda es el **infón**. Los filtros se aplican todos al mismo recurso. «Refiere fiebre. Niega disnea» no satisface «disnea presente» solo porque otra afirmación de la misma nota es positiva. «Posible disnea» queda incierta y no se convierte en presente.

## Revisar el contrato

Para revisar los cuatro SearchParameter y el Bundle de ejemplo, abre [references/fhir-r4.md](references/fhir-r4.md). Los códigos internos `HM:` no son SNOMED CT. Los JSON son borradores con URI provisionales; no los registres ni publiques como artefactos de conformidad. En la integración futura, la IA propone; la terminología verifica edición, versión y código; el índice determinista recupera el infón sin modificar el expediente.
