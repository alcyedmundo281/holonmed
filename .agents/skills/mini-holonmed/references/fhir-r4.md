# Contrato experimental FHIR R4

Una `Observation` por infón, identificada con la categoría experimental `infon`; no se crea una
`Condition` activa a partir de una negación o de una sospecha. Los cuatro parámetros separan dimensiones:

- [Concepto](fhir/hm-concepto.json): token de sistema y código en `Observation.code`.
- [Polaridad](fhir/hm-polaridad.json): presente o ausente; sin asignar si el texto no lo establece.
- [Certeza](fhir/hm-certeza.json): certeza lingüística de lo expresado; no confianza del modelo ni ratificación humana.
- [Fuente](fhir/hm-fuente.json): clase de fuente. `Observation.derivedFrom` conserva aparte el documento de origen.
- [Bundle sintético](fhir/ejemplo-sintetico.json): cuatro observaciones de ejemplo para revisión. Es una colección, no una transacción.

Los URI bajo `example.org` son de borrador y las extensiones requieren definiciones antes de su registro.
Los ejemplos usan el vocabulario interno de HolonMed. No contienen SNOMED CT, datos reales ni material de un expediente.
La skill no implementa un servidor ni instala SearchParameters. Para la fase de integración se debe
evaluar el comportamiento en un HAPI de prueba vacío, registrar las definiciones aprobadas y probar el
reindexado, la vigencia de los códigos y la conservación de polaridad, incertidumbre y procedencia.

Para la capa terminológica, separar la propuesta del modelo de la comprobación del código contra una edición
y versión autorizadas de SNOMED CT. Si la validación falla o no está disponible, el concepto no se presenta
como confirmado. Referencias: [FHIR R4 SearchParameter](https://hl7.org/fhir/R4/searchparameter.html)
y [Ontoserver](https://ontoserver.csiro.au/site/).
