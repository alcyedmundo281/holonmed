# Propuesta: mapeo de HolonMed a FHIR (fase 4a)

**Estado**: el adaptador de salida está implementado en `backend/holonmed/fhir/` (sección 9). La importación de un Bundle `collection` de censo a la base local está implementada (`backend/holonmed/fhir/importar.py`, sección 10): escribe directo en SQLite, sin el pipeline. Sigue faltando la lectura `Bundle → estado del holón` del adaptador de razonamiento (sección 8) y publicar las URL de D2. Las cuatro decisiones de diseño están resueltas en la sección 6. Caso de referencia: el propio HolonMed, con el protocolo de Parkinson (criterios MDS 2015) de la fase 2 como ejemplo trabajado.

---

## 1. Decisión de arquitectura

El modelo de datos clínicos de HolonMed es **FHIR-nativo**. No hay capa intermedia (ni openEHR ni esquema propio): el estado del holón se construye leyendo recursos FHIR, y las salidas del sistema se escriben como recursos FHIR.

**Almacén propio.** Las salidas de HolonMed se guardan en un almacén FHIR propio de HolonMed, separado del expediente clínico: el `RiskAssessment`, la `Observation` de Φ, el `Provenance` de la propuesta, las acciones propuestas (`ServiceRequest` y `Communication` en `draft`), los datos de la preconsulta (`QuestionnaireResponse` y Observations) y los `AuditEvent`. Como no tocan el expediente, no requieren aprobación. Nada pasa al expediente sin aprobación humana nombrada (regla 4 de [AGENTS.md](../AGENTS.md)). El almacén solo lo leen HolonMed y el profesional que revisa la propuesta; mostrar su contenido a cualquier otra persona cuenta como publicar y requiere aprobación humana nombrada (regla 4). El almacén registra también las lecturas, con `AuditEvent`.

- Versión objetivo: **FHIR R4 (4.0.1)**, porque es la base de US Core. Migrar a R5 queda fuera de alcance.
- Perfiles base: los recursos base de **R4**. Los perfiles de [`fhir/`](../fhir/) restringen R4 directamente; la compatibilidad con US Core (derivar de sus perfiles en lugar de los base) queda para más adelante.
- Terminologías: SNOMED CT (hallazgos, condiciones), LOINC (laboratorio, mediciones), ICD-10-CM solo como codificación secundaria de condiciones.
- Principio rector: **un recurso por tipo de cosa**. Hechos clínicos van en `Observation`/`Condition`; inferencias van en `RiskAssessment`; el acoplamiento Φ va en su propio `Observation`; la procedencia va en `Provenance`. Nada de lo inferido se mezcla con un hecho.

## 2. Tabla de mapeo

| Concepto de HolonMed | Recurso (R4) | Elementos clave |
|---|---|---|
| Lista de problemas (Weed) | `Condition` | `clinicalStatus`, `verificationStatus`, `code`, `evidence` |
| Hallazgo-problema | `Condition` | `code` = concepto SNOMED de hallazgo. Su propuesta vive en el almacén de HolonMed como un `RiskAssessment` (`prediction.outcome` = código del hallazgo, su posterior bajo el umbral, `basis` → las Observations); la `Condition` la escribe una persona con aprobación nombrada (sección 3) |
| Hipótesis diagnóstica | `Condition` | HolonMed la propone en su `RiskAssessment` y su `Provenance`; la escribe una persona con aprobación nombrada (sección 3). Mientras es propuesta, su evidencia va en `RiskAssessment.basis`; al escribirse la `Condition`, pasa a `evidence.detail` → Observations |
| Signo / prueba (token) | `Observation` | `code`, `value[x]`, `effectiveDateTime`, `interpretation` |
| Hallazgo de visión | `Observation` + `ImagingStudy` / `DiagnosticReport` | `derivedFrom` → estudio; `device` → modelo de visión y su versión |
| Subjetivo SOAP | `Composition` (o `ClinicalImpression`) | Texto fuente del log del holón |
| Preconsulta del paciente | `Questionnaire` / `QuestionnaireResponse` | Las respuestas entran como `QuestionnaireResponse` y Observations en el almacén de HolonMed; cualquier `Condition` que se derive de ellas solo se propone y la escribe una persona aprobada |
| Acción del holón | `ServiceRequest`, `Communication` | Son propuestas que viven en el almacén de HolonMed (`intent` = proposal, `status` = draft); una persona aprobada decide si pasan al expediente. Mientras son propuesta no usan `reasonReference`: `ServiceRequest` lleva `reasonCode` = código de la hipótesis y `supportingInfo` → el `RiskAssessment` de la propuesta; `Communication` lleva `reasonCode` = código de la hipótesis y `about` → ese `RiskAssessment`. Cuando una persona aprobada escribe la `Condition` y la acción en el expediente, `reasonReference` → esa `Condition` (regla de Weed). Sin `MedicationRequest`: HolonMed no emite indicaciones terapéuticas. Sin `Procedure`: un procedimiento lo realiza y lo registra una persona |
| Posterior bayesiano | `RiskAssessment` | `prediction.outcome` = código de la hipótesis propuesta (no referencia a una `Condition`), `prediction.probabilityDecimal`, `basis`, `method` |
| Φ | `Observation` (código propio) | `focus` → `RiskAssessment` de la hipótesis, `derivedFrom` → evidencia, `valueQuantity` ∈ [−1, +1] |
| Trazabilidad | `Provenance` (dos) | De la propuesta, en el almacén: `target`, `agent` = HolonMed + versión, `entity` (snapshot), `activity`. Del expediente: `agent.who` = el `Practitioner` de quien aprueba, autenticado con SMART on FHIR (`fhirUser`), `entity` = la propuesta de HolonMed |

LR y umbrales viven en el **vocabulario** de ethosemiotics (conocimiento), no en cada Observation (instancia). Para auditoría, el `RiskAssessment` lleva una extensión que lista el LR aplicado a cada elemento de `basis`.

## 3. Reglas de transición de `Condition.verificationStatus`

Estas reglas codifican los principios clínicos ya fijados en HolonMed y respetan el contrato de [AGENTS.md](../AGENTS.md): HolonMed presenta información y procedencia, y la decisión clínica es humana.

1. Un hallazgo que no cruza el umbral post-test **permanece como problema** (`Condition` de hallazgo) y no genera hipótesis diagnóstica. Esa `Condition` de hallazgo también se propone: la propuesta vive en el almacén de HolonMed como un `RiskAssessment` con `prediction.outcome` = código del hallazgo, su posterior bajo el umbral y `basis` → las Observations, de modo que se propone y se audita igual que una hipótesis. La `Condition` la escribe una persona con aprobación nombrada.
2. Una hipótesis nace por abducción desde Φ. HolonMed no escribe ninguna `Condition` en el expediente: **propone** la hipótesis, como `differential` (si compite con otras) o `provisional` (si es la única), y registra la propuesta en su `RiskAssessment` y su `Provenance`. La `Condition` la escribe un profesional con **aprobación humana nombrada** (regla 4 del contrato).
3. Cuando el posterior acumulado, con **evidencia independiente**, cruza el umbral, HolonMed registra en su `RiskAssessment` y su `Provenance` la **propuesta** de pasar a `confirmed`. El cambio lo escribe un profesional con aprobación humana nombrada.
4. Por exclusión absoluta (nivel 1 del protocolo), o cuando el posterior cae bajo el umbral inferior, HolonMed registra de la misma forma la **propuesta** de pasar a `refuted`. El cambio lo escribe un profesional con aprobación humana nombrada.
5. La evidencia no independiente no se suma. Una bandera roja débil no se admite: no entra como `Observation` de apoyo (parsimonia).
6. **Fallo cerrado:** ante un dato ausente, un código que no resuelve o un perfil que no valida, el adaptador se detiene y explica por qué. No completa ni aproxima.

Hay dos `Provenance`. El de cada propuesta queda en el almacén de HolonMed, con la regla aplicada. Cuando una persona aprobada escribe la `Condition` en el expediente, se crea allí un `Provenance` nuevo con su `Practitioner` (`fhirUser`) como `agent` y una referencia a la propuesta de HolonMed como `entity`.

**Autenticación de quien aprueba:** con SMART on FHIR, según [PROPUESTA-SMART-4d.md](PROPUESTA-SMART-4d.md).

## 4. Φ en FHIR

Decisión D1: Φ es un `Observation` independiente.

```
Observation
  status:            final
  category:          (CodeSystem HolonMed) "analytic-derived"
  code:              holonmed-cs#coupling-coefficient
  subject:           Patient
  focus:             RiskAssessment (prediction.outcome = la hipótesis evaluada)
  effectiveDateTime: instante del tic
  valueQuantity:     valor ∈ [-1, +1], unidad UCUM "1"
  derivedFrom:       [Observation, QuestionnaireResponse, Composition...]  (el contexto usado)
  device:            HolonMed + versión de ethosemiotics
```

Razones: (a) **Φ no modifica la probabilidad posterior**; si fuera una extensión del `RiskAssessment` quedaría atado a ese recurso, contra el diseño; (b) la **serie temporal** de la fase 3 (dΦ/dt) sale gratis, ya que cada tic es una Observation con su `effectiveDateTime`; (c) las consultas FHIR estándar (`Observation?code=...&focus=...&_sort=date`) ya recuperan la serie.

**Texto libre.** El texto de `Composition` y `QuestionnaireResponse` puede convertirse en Observations del almacén y alimentar el cálculo de Φ, pero es dato no confiable y nunca origina acciones.

## 5. Ejemplo trabajado: Parkinson (MDS 2015)

- **Núcleo previo (parkinsonismo):** Observations de bradicinesia y de temblor de reposo o rigidez. HolonMed propone la hipótesis "parkinsonismo" en su `RiskAssessment` y su `Provenance`; una vez que un profesional con aprobación nombrada escribe la `Condition`, se habilita la evaluación posterior.
- **Criterios de exclusión absolutos (nivel 1):** cada uno es una Observation. Si alguno está presente, HolonMed propone pasar la hipótesis Parkinson a `refuted`, con `Provenance` que cita el criterio; el cambio lo escribe un profesional con aprobación nombrada.
- **Banderas rojas (nivel 2):** Observations; las contrarrestables se registran junto con la Observation que las contrarresta (`hasMember`), de modo que el balance de enteros sea reconstruible.
- **Criterios de apoyo (nivel 3):** Observations de apoyo (p. ej. respuesta a levodopa). Mientras la hipótesis es una propuesta, entran en `RiskAssessment.basis`; solo cuando una persona aprobada escribe la `Condition` en el expediente, pasan a su `evidence.detail`.
- **Salidas:** `RiskAssessment` (posterior) y `Observation` de Φ para "enfermedad de Parkinson", en el almacén de HolonMed. El `RiskAssessment` lleva la hipótesis como código en `prediction.outcome`, y la `Observation` de Φ apunta a ese `RiskAssessment` con `focus`.

## 6. Decisiones de diseño

- **D1. Φ como `Observation` propia**, no como extensión del `RiskAssessment`. Mantiene a Φ como eje independiente del posterior (sección 4).
- **D2. URL canónicas bajo `https://powersemiotics.com/fhir/holonmed`** para los CodeSystem, los perfiles y las extensiones. Los recursos están en [`fhir/`](../fhir/), y el adaptador (`backend/holonmed/fhir/sistemas.py`) usa exactamente estas URL:
  - `https://powersemiotics.com/fhir/holonmed/CodeSystem/holonmed`: códigos propios (Φ y su categoría, el método `bayes-lr`, las reglas de la sección 3 y las etiquetas de `meta.tag`)
  - `https://powersemiotics.com/fhir/holonmed/CodeSystem/holonmed-vocabulary`: el sistema de los códigos `HM:` del vocabulario (solo lo declara; los conceptos viven en el vocabulario versionado)
  - `https://powersemiotics.com/fhir/holonmed/StructureDefinition/holonmed-coupling-coefficient` (Φ, D1)
  - `https://powersemiotics.com/fhir/holonmed/StructureDefinition/holonmed-risk-assessment` (la propuesta)
  - `https://powersemiotics.com/fhir/holonmed/StructureDefinition/holonmed-applied-likelihood-ratio` (LR aplicado, D4)
  - `https://powersemiotics.com/fhir/holonmed/StructureDefinition/holonmed-proposed-verification-status` (estado propuesto, sección 3)
  - `https://powersemiotics.com/fhir/holonmed/StructureDefinition/holonmed-transition-rule` (regla aplicada, sección 3)
  - `https://powersemiotics.com/fhir/holonmed/StructureDefinition/holonmed-source-protocol` (protocolo de una acción propuesta)

  `https://powersemiotics.com/fhir/holonmed/almacen` es solo el sistema de los identificadores con que el expediente cita una propuesta del almacén; no es un recurso y no necesita resolver.

  El flujo `fhir-pages.yml` publica `fhir/` en GitHub Pages cuando se lanza a mano, y el sitio redirige cada URL canónica a su JSON. Hasta que ambas cosas estén hechas, las URL no resuelven y no deben usarse fuera.
- **D3. El tic de la fase 3 es por evento clínico nuevo.** dΦ/dt se calcula sobre el tiempo real transcurrido entre eventos, no sobre intervalos fijos.
- **D4. El LR aplicado va como extensión en el `RiskAssessment`**, uno por elemento de `basis` que tenga LR. Un protocolo categórico (MDS, Atlanta…) no aplica LR: sus elementos de `basis` van sin extensión. La polaridad no se repite en la extensión: está en la `Observation` de `basis`. El `Provenance` conserva las versiones de HolonMed y del vocabulario.

## 7. Restricciones del repositorio público

- Los ejemplos y datos de prueba son **sintéticos** (Synthea o escritos a mano). Sin nombres de instituciones ni datos identificables (regla 1 de AGENTS.md).
- De SNOMED CT solo se publican **identificadores de concepto**, nunca archivos de distribución (RF2) ni descripciones copiadas en bloque. Revisar los términos de la licencia antes de publicar el vocabulario.

## 8. Próximos pasos (4b)

Adaptador en ethosemiotics: `Bundle → estado del holón` y `resultado → RiskAssessment + Observation(Φ) + Provenance + acciones propuestas en draft (ServiceRequest y Communication) + AuditEvent`, con modelos validados (`fhir.resources`) y pruebas de ida y vuelta sobre el caso de Parkinson.

Fuera de alcance de la 4b: la autenticación de quien aprueba, que resuelve la 4d con SMART on FHIR ([PROPUESTA-SMART-4d.md](PROPUESTA-SMART-4d.md)).

Esto no es el importador de censo de la sección 10. Ese escribe el Bundle `collection` en la base local, sin validador ontológico y sin pasar por el pipeline. El adaptador de esta sección —el que construye el estado del holón y propone un `RiskAssessment`— sigue pendiente.

## 9. Implementación (`backend/holonmed/fhir/`)

- `modelos.py`: la `Propuesta` que acepta el adaptador, con la tabla regla → estado de la sección 3; la `Aprobacion`, que dice qué se aprueba pero no quién; y el `Revisor`, la identidad autenticada sin token. `revisor` es el `fhirUser` absoluto de un `Practitioner`. Ningún campo se completa por defecto.
- `recursos.py`: `Propuesta → RiskAssessment + Observation de Φ + Provenance + acciones en borrador`. Es puro (sin red, sin disco, sin reloj), con id deterministas, y valida cada recurso con `fhir.resources`. La evidencia sacada de texto libre se guarda como `Observation` `preliminary` con la etiqueta `texto-libre-no-confiable`; el texto de una acción que suene a orden al sistema la detiene.
- `almacen.py`: el almacén propio, un SQLite aparte (`HOLONMED_FHIR_ALMACEN_PATH`). Append-only por disparadores. Cada escritura y cada lectura, también las denegadas, deja un `AuditEvent`. Lo leen HolonMed y quien revisa la propuesta, autenticado por el expediente y sólo para el paciente de su sesión; la auditoría, sólo HolonMed. Sin sesión autenticada no se crea ninguna propuesta.
- `expediente.py`: la única ruta al expediente. Exige una `Aprobacion` y la sesión SMART de quien revisa, y escribe con el token de esa persona en una transacción la `Condition` (nueva o, para las reglas 3 y 4, la existente con `ifMatch`), las acciones que la aprobación nombra una por una con `reasonReference` → esa `Condition`, y un `Provenance` con su `Practitioner` como `agent.who` (también `Condition.recorder` y `asserter`) y la propuesta como `entity` (por identificador, porque el expediente no resuelve el almacén). Sin `HOLONMED_FHIR_EXPEDIENTE_URL` no escribe nada.
- `smart.py` y `sesion.py`: las comprobaciones de SMART on FHIR, sin red, y la sesión de revisión en memoria (fase 4d).
- `desde_tic.py`: `ResultadoTic → Propuesta`. Traduce lo que el núcleo ya decidió (veto, promoción, competencia) y no calcula umbrales propios. Un tic con instrucciones detectadas no propone nada.
- `importar.py`: Bundle `collection` de censo → base local. Ver la sección 10. No alimenta el pipeline ni el expediente.

**Notas de la implementación.**

- `Communication` en R4 no tiene `status = draft` ni `intent`. Se usa `status = preparation`, su estado de borrador. Si hace falta `draft` literal, el recurso sería `CommunicationRequest`; queda como decisión abierta.
- Las URL de `sistemas.py` son las de `fhir/` (D2), y el `RiskAssessment` y la `Observation` de Φ declaran sus perfiles en `meta.profile`. Las salidas del caso de prueba validan contra esos perfiles con el validador de HL7 para R4 (4.0.1).
- `fhir.resources` 8 trae R4B, no R4 (4.0.1). En los recursos que se usan aquí la estructura coincide; los valores de los códigos no los comprueba esa librería, y por eso los estados se fijan en el código.
- La regla 4 por posterior bajo el umbral inferior no se deriva de un tic: el núcleo no declara ese umbral. Se puede proponer construyendo la `Propuesta` a mano.
- Quien aprueba debe ser quien revisa, y los dos son el `Practitioner` autenticado por el expediente (4d).

## 10. Importación de censo (`importar.py`)

Un Bundle `type = collection` que viene de un exportador de censo se escribe en la base de trabajo. No es una propuesta del almacén ni una escritura en el expediente externo: no hay LLM, no hay cristalización y no hay validación ontológica. Por eso los infones quedan en `ALERTA` (o `RUIDO` si el recurso viene anulado) y no entran en la lista de problemas como hallazgos confirmados. Marcarlos `VALIDADO` diría que el validador los vio, y no los vio.

**Fallo cerrado.** Si algún `Patient` trae `name`, otra demografía identificable (`birthDate`, `address`, `telecom`, …) o un identificador que no sea exactamente el sistema `https://powersemiotics.com/fhir/holonmed/NamingSystem/pseudonimo-paciente` con valor `PA###` (`^PA\d{3,}$`), no se importa nada. Lo mismo si el Bundle no es `collection`, si una `fullUrl` `urn:uuid` no coincide con `resource.id`, si una referencia interna no resuelve, o si un `meta.lastUpdated` es anterior al ya guardado.

**Dónde cae cada recurso.**

| Recurso | Dónde | Nota |
|---|---|---|
| `Patient` | `paciente` | `id` y `nombre` son el `PA###`. `pseudonimo` guarda el mismo valor: `nombre` es NOT NULL y no hay nombre real que poner. La edad no sale del Patient |
| `Observation` LOINC `30525-0` | `paciente.edad` | Entero de años en UCUM `a`. No se redondea ni se convierte |
| `Encounter` | `episodio.clave` = `PA###-E#` | `alcance_base = episodica`: un censo no es la base comprehensiva. `IMP` o `EMER` |
| cama y área | `censo_ubicacion` | `episodio` no tiene columnas de ubicación. Una fila por episodio, referenciando el `Location` del bundle (`partOf` = área) |
| `Condition` | `infon` | `encounter-diagnosis` o `problem-list-item`. `verificacion` guarda el `verificationStatus` tal cual, o NULL si no viene. `refuted` se guarda con polaridad ausente; `entered-in-error`, en `RUIDO`. `paciente.antecedentes` no se toca (ver abajo). `origen` del tic = `bitacora` |
| `Observation` de laboratorio | `infon` | `valor` / `unidad` o `valor_texto`. `fecha_clinica` es `effectiveDateTime`, o NULL si no viene (la nota «sin fecha en la hoja» se conserva; no se inventa fecha). Un analito sin LOINC, con el CodeSystem `…/CodeSystem/bitacora`, se guarda igual, en `ALERTA` |
| `MedicationRequest`, `ServiceRequest` | `orden` | `solicitante` y `origen` = `bitacora`. `prescriptor` queda vacío: el bundle no es una firma |
| `Flag` | `alerta_paciente` | Texto y estado del flag, sin convertirlos en un veredicto |
| `Provenance` | `procedencia_fhir` | Agente y objetivos tal como vienen, sin reconstruir un nombre |

**Los antecedentes de la bitácora no entran en la ficha.** `paciente.antecedentes` es lo que escribió una persona, y Bayes lo cuenta como factor afirmado. Hasta esta corrección el importador lo reemplazaba en cada importación: borraba el texto manual y metía en la probabilidad previa antecedentes en `ALERTA`, incluso los `refuted` (con «Alcoholismo» importado, la previa de pancreatitis pasaba del 5 % al 12,8 %). Ahora quedan sólo en `infon` y se leen aparte:

- `GET /api/pacientes/{id}/antecedentes-importados`, de sólo lectura, devuelve los de criterio `antecedente` y `antecedente-sin-estado` que no son `RUIDO`. Si el paciente no existe, 404.
- La interfaz los enseña junto a la ficha en el bloque «De la bitácora, sin validar», con sus marcas: descartado, resuelto o inactivo, no confirmado, provisional, diferencial, sin estado. No cuentan en la probabilidad. Para que uno cuente, alguien lo escribe en la ficha.

**Bases importadas antes de la corrección.** Las fichas conservan la copia que armó el importador viejo. `holonmed limpiar-fichas-importadas [--db ruta] [--dry-run] --aprobado-por <nombre>` se corre una vez, **antes de reimportar**: vacía la ficha sólo si es idéntica a esa lista; las demás las nombra por su seudónimo `PA###`, sin imprimir su texto, para revisarlas a mano. Es una sola transacción, `--dry-run` puede omitir el nombre, y la limpieza se audita en `auditoria_importacion` con `operacion = limpiar-fichas-importadas`. Reimportar después rellena `verificacion` en las filas antiguas aunque el recurso no haya cambiado; esas filas se cuentan como actualizadas.

La idempotencia es `fhir_mapeo` (`fhir_id` → tabla y fila). La huella de un Encounter incluye las `Location` de las que cuelga, así que un cambio de cama o de área actualiza `censo_ubicacion` aunque el Encounter no cambie. Reimportar el mismo bundle no duplica. Si el contenido cambió, se actualiza esa fila; un `lastUpdated` más viejo rechaza el bundle entero.

Cada escritura real encola su auditoría en `auditoria_importacion`, en la misma transacción que los datos, y desde ahí se entrega un `AuditEvent` al almacén FHIR (`AlmacenFHIR.registrar_importacion`), con conteos y sin el contenido clínico. Si el almacén no acepta el evento, la fila queda pendiente y la importación no se deshace: la siguiente importación vuelve a entregarla. El comando `holonmed importar-fhir <bundle.json> [--db ruta] [--almacen ruta] [--dry-run] --aprobado-por <nombre>` imprime sólo esos conteos. El nombre es obligatorio para escribir; `--dry-run` puede omitirlo. `POST /api/fhir/importar` acepta el Bundle sólo si el par es localhost, no hay cabeceras de proxy, y `X-HolonMed-Aprobado-Por` trae ese nombre (declarado, no autenticado). Sin almacén donde auditar, no se escribe. Ninguna de las dos puertas escribe en el expediente externo.
