# HAPI FHIR de trabajo (Predator)

Servidor FHIR R4 local que recibe el Bundle de la hoja de residentes y lo indexa. Es una **copia de
trabajo seudonimizada**, no la historia clínica legal. Los datos van en un solo sentido:

1. La hoja de residentes es la única fuente. Pip la convierte en un Bundle `transaction`, con
   `PUT Tipo/id`, horas con `-05:00` y Patient que solo llevan el pseudónimo `PA###`.
2. Robotina guarda ese Bundle como buzón (`bitacora-guardia`, PR 28). Predator lo descarga y lo
   carga aquí, sin abrir ningún puerto.
3. HolonMed lee de este servidor y escribe solo en **recursos propios** (`Provenance` y la
   `Condition` que aprueba una persona con nombre). Nunca escribe dentro de un recurso que llega de
   la hoja, porque la siguiente carga lo reemplazaría completo.
4. Nada vuelve solo a la hoja.

## Qué hace cada pieza

| Pieza | Qué resuelve |
|---|---|
| `docker-compose.yml` | HAPI v9.0.0-1 y Postgres 17, fijados por digest. Solo escucha en `127.0.0.1:8080`. |
| `holonmed.yaml` | Ids de la hoja (`client_id_strategy: ANY`), UCUM, reindexado automático, expunge apagado y servicios que no se usan apagados. |
| `auditoria/` | Interceptor Java: un `AuditEvent` por cada petición, incluidas lecturas y fallos. La auditoría es append-only y ningún recurso se borra. |
| `../../fhir/SearchParameter/` | `pseudonimo` (token sobre `Patient.identifier`) y `cama` (string sobre `Encounter.location.location.display`). |
| `../../fhir/NamingSystem/` | El sistema del pseudónimo. |
| `cargar_definiciones.py` | Sube esas definiciones al servidor con `PUT`. |
| `probar_sintetico.py` | Prueba de extremo a extremo con datos inventados. Necesita el servidor. |
| `fixtures/` | Generador del Bundle de carga (3572 entradas inventadas). La forma se comprueba sin HAPI; `--cargar` lo escribe en un HAPI vacío con integridad referencial estricta y falla si alguna entrada es rechazada. El JSON no se versiona. |

## Normalización por tipo de dato

HAPI la hace al escribir, con los SearchParameter. La prueba sintética comprueba cada caso.

- **token**: sistema y código por separado. `pseudonimo=PA012` encuentra el pseudónimo con o sin
  sistema. Encadenado: `Observation?patient.pseudonimo=PA012`.
- **string**: sin mayúsculas ni tildes y por prefijo. `cama=habitacion 7` encuentra
  «Habitación 7 cama B». `:exact` compara el texto tal cual.
- **date**: un intervalo según la precisión del valor. La zona viaja en el valor: una toma de las
  22:30 del 15 en Quito es del día 15 para `date=2026-12-15`, y del 16 para una búsqueda en UTC.
  Por eso el Bundle tiene que llevar `-05:00` en todas las horas.
- **quantity**: con `system = http://unitsofmeasure.org` y `code` UCUM, HAPI guarda también el
  valor canónico, y `value-quantity=gt1|http://unitsofmeasure.org|g/L` encuentra 120 mg/dL. **Sin
  unidad UCUM no hay conversión.** Hoy casi ningún valor de la hoja trae unidad. La tabla de unidad
  por código LOINC está pendiente de la lista del laboratorio. LOINC fija la dimensión, no la
  unidad exacta.
- **reference**: tipo e id, más las búsquedas encadenadas.

## Auditoría

`AuditoriaHolonmed` cumple en este servidor el requisito de AGENTS.md: «quién hizo y quién vio
qué, incluye lecturas».

- Cada petición REST deja un `AuditEvent` con su interacción, el resultado, la dirección de red y
  los recursos devueltos o escritos. Las únicas excepciones son `/metadata` y las tareas internas
  de HAPI.
- Se guardan los **nombres** de los parámetros de búsqueda, no sus valores. Un pseudónimo buscado
  no queda escrito.
- Fallo cerrado: si el registro de una lectura no se guarda, la respuesta no sale.
- Por REST, un `AuditEvent` no se crea, no se modifica y no se borra (403). Ningún otro recurso se
  borra tampoco: el paciente que sale del censo tiene su Encounter cerrado (`finished`).
- **Límite declarado:** mientras no haya inicio de sesión, el agente es «(sin identidad
  autenticada)». No se lee ninguna cabecera que el cliente pueda inventar. SMART con Keycloak
  queda para después y, hasta entonces, el servidor solo debe escuchar en local.

## Uso (en una máquina de prueba)

```bash
cd despliegue/hapi
python fixtures/comprobar_bundle.py   # sin servidor: forma del Bundle de carga
cp .env.example .env          # y poner una clave propia
(cd auditoria && mvn -q package)
docker compose up -d          # esperar a que /fhir/metadata responda
python fixtures/comprobar_bundle.py --cargar http://127.0.0.1:8080/fhir
python cargar_definiciones.py
python probar_sintetico.py    # solo contra un servidor de prueba: deja recursos sintéticos
```

`--cargar` va contra un HAPI todavía vacío: `probar_sintetico.py` deja recursos y, a partir de
ahí, la carga se niega. Exige `enforce_referential_integrity_on_write: true` y falla si el
servidor rechaza alguna entrada. El Bundle se describe en `fixtures/README_sintetico.md`.
También se puede enviar a mano con `POST` a `http://127.0.0.1:8080/fhir`. Si se recrea la base,
borrar `predator_hapi_state.json`.

Resultado en el contenedor de desarrollo (base limpia, 15 dic 2026): 24 de 24 comprobaciones pasan.
Un Bundle de 3519 entradas (2 MB) carga en unos 10 s, y la recarga en unos 4 s sin crear versiones
nuevas.

Instalarlo en Predator y cargar el Bundle real son decisiones de Alcy. Este directorio no lo hace.
