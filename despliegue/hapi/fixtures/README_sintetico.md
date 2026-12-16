# Bundle FHIR sintético para pruebas de carga de HAPI

**Todo el contenido es inventado.** No hay datos de pacientes reales: ni nombres, ni cédulas, ni
valores, ni ids, ni camas reales.

El JSON no se versiona. Pesa 4.7 MB, se reconstruye entero y este directorio no guarda
artefactos generados: `probar_sintetico.py` arma el suyo en memoria. El generador es
determinista. Con `--pacientes 51 --seed 1` el archivo es byte a byte el revisado
(4711911 bytes, `sha256 5b88477b0ccba2b7459cca9f6c4321d60a2f846e29df4bea9088664aed5ba585`).
`comprobar_bundle.py` sin argumentos lo genera en memoria y exige esa huella, los conteos y
que toda referencia resuelva. No necesita un HAPI. Con `--cargar` lo envía a un HAPI vacío
que tenga `enforce_referential_integrity_on_write: true`, y falla si el servidor rechaza
alguna entrada. CI hace las dos cosas.

## Archivos

- `generar_bundle_sintetico.py`: generador (solo biblioteca estándar de Python 3).
- `comprobar_bundle.py`: comprobación de la forma y, con `--cargar`, carga real en un HAPI vacío.

No está el comparador contra un export real. Ese script pide un Bundle de fuera de este
repositorio, y un export real no entra aquí.

## Qué es

Un Bundle FHIR R4 `transaction` con la misma estructura que el export de la bitácora
(`fhir_export.py`), en su versión autocontenida:

- Cada entrada lleva `request` `PUT <Tipo>/<id>` y `fullUrl` absoluta
  `https://powersemiotics.com/fhir/holonmed/<Tipo>/<id>`; las referencias internas son `<Tipo>/<id>`;
  los ids son uuid5 (con un espacio de nombres propio de los datos sintéticos).
- Las fechas con hora llevan `-05:00`. Todas las fechas están entre el 2026-01-03 y el 2026-01-10,
  para que no se confundan con censos reales.
- `Patient` lleva solo el identificador de seudónimo
  (`https://powersemiotics.com/fhir/holonmed/NamingSystem/pseudonimo-paciente`). Los pacientes del
  censo son **PA901 a PA951**; los de los encuentros cerrados, **PA952 a PA960**.
- Camas inventadas `SINT-01` … `SINT-51`, repartidas en HOSPITALIZACION, PERIFERICOS y
  EMERGENCIA_OBSERVACION, más `SINT-C03` … `SINT-C09` de encuentros cerrados.
- Diagnósticos, antecedentes, fármacos, pendientes y alertas salen de un vocabulario fijo genérico,
  marcado con «(sintético)». Los valores de laboratorio son aleatorios dentro de rangos plausibles.
- Laboratorios con códigos LOINC igual que el export real; UCUM solo en `%` (y `a`/`mo` en la edad).
- 51 encuentros `in-progress` y 9 `finished` con `period.end`. Los 9 cerrados traen también su
  `Patient` y su `Location`, colocados antes que ellos.
- Todos los recursos, y el Bundle, llevan `meta.tag` con
  `system = https://powersemiotics.com/fhir/holonmed/CodeSystem/bitacora`, `code = sintetico`,
  `display = Datos sintéticos`.

Sirve para probar en un HAPI local el límite de entradas de una transacción, la integridad
referencial y la normalización UCUM. El seudónimo se busca con `pseudonimo` (`PA901`…`PA960`).
El nombre de la cama (`SINT-…`) está en `Location.name` y también en
`Encounter.location.location.display`, que es lo que indexa el SearchParameter `cama`.

### Contenido

| Recurso | Cantidad |
|---|---|
| Patient | 60 (51 del censo + 9 de encuentros cerrados) |
| Location | 58 (51 del censo + 7 de encuentros cerrados) |
| Encounter | 60 (51 in-progress, 9 finished) |
| Condition | 630 (201 encounter-diagnosis, 429 problem-list-item) |
| MedicationRequest | 646 |
| Observation | 1707 (1659 laboratorio, 48 edad) |
| ServiceRequest | 359 |
| Provenance | 51 |
| Flag | 1 |
| **Total** | **3572** |

Validación con el validador HL7 (validator_cli 7.0.10, FHIR R4 4.0.1, `-tx n/a`, Java 21):
0 errores. 9774 referencias, ninguna sin resolver, y cada recurso referenciado aparece antes
que quien lo referencia. Se puede cargar en un HAPI vacío con la integridad referencial activada.

## Cómo regenerarlo y comprobarlo

Desde este directorio, sin servidor:

```bash
python3 comprobar_bundle.py
python3 generar_bundle_sintetico.py --pacientes 51 --seed 1 --out bundle_sintetico_51.json
```

Con el HAPI de `despliegue/hapi` recién creado (volumen vacío). Las definiciones no hacen
falta para esta carga:

```bash
python3 comprobar_bundle.py --cargar http://127.0.0.1:8080/fhir
```

La prueba se niega si ese servidor ya tiene recursos. Primero manda un Encounter que apunta a
`Patient/no-existe-sintetico`: con la integridad referencial activa el HAPI lo rechaza y no
deja nada. Después manda el Bundle, y falla si cualquier entrada no vuelve con estado 2xx.

La misma semilla y el mismo número de pacientes dan siempre el mismo archivo. Con otro número de
pacientes, los conteos se escalan en proporción. `bundle_sintetico*.json` está ignorado por git.

## Cómo cargarlo

Con el HAPI de `despliegue/hapi` en marcha y las definiciones ya cargadas (ver el README de ese
directorio):

```bash
curl -sS -D - -o /tmp/carga_sintetica_respuesta.json -X POST \
  -H "Content-Type: application/fhir+json" \
  --data-binary @bundle_sintetico_51.json \
  http://127.0.0.1:8080/fhir
```

Si se recrea la base, hay que borrar `predator_hapi_state.json`. Es la memoria de Predator de lo
que ya cargó; con un volumen nuevo esa memoria queda desfasada.
