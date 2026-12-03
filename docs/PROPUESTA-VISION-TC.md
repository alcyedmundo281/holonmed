# Propuesta: módulo de visión para TC en pancreatitis aguda

**Estado**: propuesta. Define la interfaz; no hay código ni modelo de visión
todavía. Quedan ocho decisiones abiertas al final.

---

El módulo de visión lee la TC con contraste sin conocer la clínica y devuelve
**mediciones**, no diagnósticos. HolonMed convierte esas mediciones en infones
con los cortes que declara cada protocolo, igual que hace hoy con el
laboratorio, y los suma a Bayes y a Φ. Es la fusión tardía: la clínica no
condiciona la lectura de la imagen.

## Propósito y alcance

Sustituye el signo único y grueso que hoy tiene `acute_pancreatitis.md`
—«Hallazgos de imagen compatibles con pancreatitis» (HM:0901, LR 9.0, sin
fuente medida)— por hallazgos granulares, medidos y con procedencia.

**Dentro del alcance (fase 1):**

- TC abdominal con contraste intravenoso en un adulto con sospecha o
  diagnóstico de pancreatitis aguda.
- Dos preguntas clínicas distintas, cada una en su protocolo: ¿hay
  inflamación pancreática compatible? (diagnóstico, HM:6040) y ¿hay necrosis
  o complicaciones locales? (gravedad, protocolo nuevo).
- Hallazgos incidentales fuera del páncreas, que van a la lista de problemas
  y no a Bayes.

**Fuera del alcance:**

- Ecografía, RM y TC sin contraste. El contrato los admite después sin
  cambiarlo.
- Redactar el informe radiológico. El módulo no sustituye al radiólogo;
  produce infones que alguien nombrado ratifica.
- Decidir conducta (drenaje, cirugía, antibiótico).

## Principios de diseño

1. **Ciego al contexto.** El módulo recibe el estudio y nada más: ni nota
   SOAP, ni scores, ni la hipótesis activa. Es la condición para que sus LR
   sean independientes de la clínica y no haya doble conteo.
2. **Mide, no diagnostica.** Devuelve números y estados de región (necrosis
   0–100 %, número de colecciones, densidad de la grasa peripancreática). La
   palabra «pancreatitis» nunca sale del módulo. Es la instrucción 5 del
   protocolo actual llevada a la imagen: no saltar del síntoma al diagnóstico.
3. **El protocolo interpreta.** Los cortes que convierten un número en un
   término viven en el YAML del protocolo, como el bloque `laboratorio:`. Un
   número que ningún corte respalda no genera infón.
4. **Una dimensión por pregunta, no por píxel.** Los hallazgos
   correlacionados (edema, borramiento de la grasa, líquido peripancreático)
   entran como **un solo signo graduado** con tramos, no como tres signos que
   multiplicarían sus LR. Es la condición 3 de `acoplamiento.py` aplicada a la
   imagen.
5. **No consta no es ausente.** Si el módulo no pudo evaluar una región (fase
   inadecuada, artefacto, páncreas fuera del campo), se abstiene y no genera
   infón. Solo una región evaluada con calidad suficiente puede producir
   `Polaridad.AUSENTE`.
6. **Φ nunca modifica la posterior.** La imagen entra a Bayes y a Φ por los
   mismos infones. Φ lee la dirección del vector y Bayes su magnitud; ninguno
   corrige al otro.
7. **Ningún LR sin procedencia.** Los cocientes de los signos de imagen se
   miden en una cohorte propia o se citan con PMID. Hasta entonces el signo se
   declara con `estado_lr: no_medido` y no se aplica.

## Arquitectura y flujo de datos

```mermaid
flowchart TD
    PACS["PACS del centro<br/>TC con contraste, fase portal"]
    VIS["Módulo de visión (ciego)<br/>sin nota, scores ni laboratorio<br/>segmenta y mide; no diagnostica"]
    LEC["LecturaImagen<br/>mediciones, calidad, intervalo"]
    CORTES["Cortes del protocolo<br/>bloque imagen:, como laboratorio:<br/>un número sin corte no genera infón"]
    CLIN["Infones clínicos<br/>nota SOAP, laboratorio<br/>BISAP, Marshall"]
    EVI["Evidencia de imagen<br/>responde a la orden<br/>pesa tras ratificación"]
    PROB["Lista de problemas<br/>incidentales y<br/>complicaciones vasculares"]
    HOLON["Holón del paciente<br/>un infón por dimensión"]
    BAYES["Bayes<br/>lee la magnitud del vector<br/>→ probabilidad posterior"]
    PHI["Φ (acoplamiento)<br/>lee la dirección del vector<br/>fricción → reabre la indagación"]

    PACS --> VIS --> LEC --> CORTES
    CORTES --> EVI
    CORTES -- "lo que nadie pidió" --> PROB
    CLIN --> HOLON
    EVI --> HOLON
    HOLON --> BAYES
    HOLON --> PHI
```

El módulo de visión es el único paso que toca píxeles, y no ve nada clínico.
La clínica y la imagen se juntan recién en el holón, como infones del mismo
tipo, y de ahí Bayes y Φ leen el mismo vector. Φ nunca modifica la posterior.

## Contrato de entrada

El módulo recibe una `PeticionLectura` y nada más. Lo que no está en esta
tabla no llega al modelo de visión.

| Campo | Tipo | Obligatorio | Para qué |
| --- | --- | --- | --- |
| `estudio_uid` | DICOM StudyInstanceUID | sí | Trazabilidad hasta el PACS |
| `series` | lista de SeriesInstanceUID | sí | El módulo elige la fase portal; no se le pasan otras modalidades |
| `orden_id` | texto | sí | Encamina cada infón a la orden que lo pidió (evidencia) o a la lista de problemas |
| `pregunta` | enumerado: `inflamacion`, `necrosis_complicaciones`, `cribado_incidental` | sí | Qué mediciones correr; no es contexto clínico |
| `horas_desde_inicio` | número o nulo | no | Solo para la validez temporal (ver Control de calidad); el modelo de visión no lo ve |

**Lo que nunca entra:** texto de la nota, scores (BISAP, Marshall, Ranson),
valores de laboratorio, la hipótesis activa, el nombre del paciente ni la
indicación escrita del PACS. Si el encabezado DICOM trae la indicación clínica
(`StudyDescription`, `RequestedProcedureDescription`), el módulo la borra
antes de procesar.

`horas_desde_inicio` es la única excepción aparente. La usa la capa de calidad
de HolonMed, no el modelo: una TC antes de las 72 h subestima la necrosis, y
esa regla decide si un «necrosis 0 %» puede entrar como ausencia o se queda en
abstención.

## Cómo llega el DICOM

El núcleo de HolonMed nunca abre un archivo DICOM. Lo abre el servicio
`holonmed-vision`, que corre en la red del centro, y a HolonMed solo le llega
la `LecturaImagen`. Así el backend no arrastra dependencias de imagen ni toca
píxeles de pacientes.

1. **Recepción.** Un nodo [Orthanc](https://orthanc.uclouvain.be/book/faq/licensing.html)
   en la red del centro recibe una copia del estudio. El PACS se la envía con
   una regla de autoenrutamiento (C-STORE) para TC de abdomen, o el servicio
   la pide por DICOMweb (QIDO-RS para buscar, WADO-RS para descargar). Orthanc
   es GPLv3+ y su plugin DICOMweb es AGPL. Llamarlo por REST o por protocolo
   DICOM desde otro sistema no obliga a cambiar la licencia de HolonMed.
2. **Emparejamiento con la orden.** El `AccessionNumber` (0008,0050) del
   estudio se cruza con la orden de imagen en HolonMed, que es el `orden_id`
   del contrato. Un estudio sin orden emparejada solo se lee en modo
   `cribado_incidental`, y lo que encuentre abre problema.
3. **Selección de la serie.** Con pydicom se leen los encabezados: modalidad
   CT, `ImageType` original y axial, grosor de corte y agente de contraste
   (0018,0010). Se descartan localizadores y reformateos.
4. **Fase por la imagen, no por la etiqueta.** Las descripciones de serie no
   son fiables para saber la fase
   ([Eur Radiol 2024](https://link.springer.com/article/10.1007/s00330-024-10769-6)).
   La fase portal se identifica midiendo el realce de la aorta, la porta y el
   hígado sobre la segmentación, como hace la
   [predicción de fase basada en TotalSegmentator](https://pubmed.ncbi.nlm.nih.gov/38436405/).
5. **Volumen.** Los cortes se ordenan por `ImagePositionPatient`, se comprueba
   que el espaciado sea uniforme y se aplican `RescaleSlope` y
   `RescaleIntercept` para obtener unidades Hounsfield. Las sintaxis
   comprimidas (JPEG 2000, JPEG-LS) necesitan decodificador (pylibjpeg o GDCM).
6. **Ceguera y seudonimización.** Antes de la lectura se borran los campos de
   texto clínico (`StudyDescription`, `RequestedProcedureDescription`,
   comentarios) y se seudonimiza con el perfil del estándar DICOM PS3.15,
   anexo E. La tabla que une seudónimo e identidad no sale del centro.
7. **Resultados de vuelta al PACS.** Las máscaras se escriben como DICOM SEG y
   las mediciones como DICOM SR (plantilla TID 1500), por ejemplo con la
   librería highdicom. El radiólogo las ve en su visor habitual y ratifica
   ahí. Al núcleo llega solo la `LecturaImagen`, por la API, como tic con
   `OrigenTic.IMAGEN`, que ya existe en `models.py`.

## Contrato de salida

El módulo devuelve una `LecturaImagen`: una lista de mediciones, cada una con
su región, su calidad y su incertidumbre. No devuelve términos clínicos ni
probabilidades de enfermedad. Los identificadores del ejemplo son ficticios.

```json
{
  "estudio_uid": "1.2.840.…",
  "orden_id": "ORD-0000-0001",
  "modelo": { "nombre": "holonmed-vision-pancreas", "version": "0.1.0", "pesos_sha256": "…" },
  "serie_usada": { "uid": "1.2.840.…", "fase": "portal", "grosor_mm": 1.25 },
  "mediciones": [
    {
      "parametro": "necrosis_pancreatica_pct",
      "valor": 35.0,
      "unidad": "%",
      "intervalo": [22.0, 48.0],
      "region": "pancreas",
      "calidad": "evaluable",
      "evidencia_visual": { "mascara": "seg/necrosis.nii.gz", "cortes": [41, 42, 47] }
    },
    {
      "parametro": "colecciones_peripancreaticas_n",
      "valor": null,
      "region": "retroperitoneo",
      "calidad": "no_evaluable",
      "motivo": "artefacto por clips quirúrgicos"
    }
  ],
  "incidentales": [
    { "descripcion_estructurada": "nodulo_suprarrenal", "lado": "izquierdo", "eje_mayor_mm": 18 }
  ]
}
```

Cada medición se transforma en el `Infon` que ya existe, sin campos nuevos en
el núcleo:

| Campo de la medición | Campo del `Infon` | Nota |
| --- | --- | --- |
| `parametro` + corte del protocolo | `termino`, `codigo`, `sistema` | El corte lo pone el YAML, no el módulo |
| `valor`, `unidad` | `valor`, `unidad` | Los campos del ciclo 11 |
| región evaluable con valor bajo el corte | `polaridad = AUSENTE` | Solo si `calidad = evaluable` |
| `calidad = no_evaluable` | ningún infón | Se registra en la traza como vacío que pedir |
| `orden_id` | `responde_a` | Las mediciones de la pregunta ordenada |
| `incidentales` | `abre_problema = true` | No cuentan como evidencia |
| `modelo`, `serie_usada`, `evidencia_visual` | `texto_origen` (cita estructurada) | La procedencia del tic es `OrigenTic.IMAGEN` |

`intervalo` es la incertidumbre del propio modelo. Cuando un intervalo cruza
un corte (necrosis 22–48 % frente a un corte del 30 %), el infón se emite con
`estado = ALERTA`, no `VALIDADO`, y espera ojo humano.

## Catálogo de hallazgos (fase 1)

Siete mediciones bastan para las dos preguntas clínicas. Las escalas son las
que ya usa el radiólogo, para que el modelo se pueda auditar contra un informe
humano sin traducir nada.

| Parámetro | Qué mide | Escala | Dónde entra | Referencia |
| --- | --- | --- | --- | --- |
| `grado_balthazar` | Morfología inflamatoria | Ordinal 0–4 (A normal · B aumento de tamaño · C con inflamación peripancreática · D una colección · E dos o más, o gas) | Diagnóstico HM:6040: **un** signo graduado que sustituye a HM:0901 | [Balthazar 1990](https://doi.org/10.1148/radiology.174.2.2296641) |
| `necrosis_pancreatica_pct` | Parénquima sin realce en fase portal | 0–100 % | Gravedad: componente del CTSI modificado (0 / ≤30 % / >30 %) | [Mortele 2004](https://doi.org/10.2214/ajr.183.5.1831261) |
| `colecciones_n` | Colecciones peri o intrapancreáticas | Conteo + contenido (líquido / no líquido) | Gravedad: tipo de colección de Atlanta (APFC frente a necrosis aguda) | [Banks 2013](https://doi.org/10.1136/gutjnl-2012-302779) |
| `gas_en_coleccion` | Burbujas dentro de una colección | Presente / ausente | Problema propio: sospecha de necrosis infectada | Banks 2013 |
| `complicacion_extrapancreatica` | Derrame pleural, ascitis, afectación de víscera vecina | Presente / ausente por tipo | Gravedad: componente del CTSI modificado | Mortele 2004 |
| `complicacion_vascular` | Trombosis esplenoportal, pseudoaneurisma | Presente / ausente por tipo | Problema propio en la lista, además de componente del CTSI | Mortele 2004 |
| `incidental` | Lo que se ve fuera del páncreas | Descripción estructurada + tamaño | Lista de problemas (`abre_problema`) | Regla de `laboratorio.py` |

**El CTSI modificado no lo calcula el módulo.** Lo deriva HolonMed con un
bloque `clasificacion:` a partir de los componentes, igual que hoy deriva
«Pancreatitis aguda» de los criterios de Atlanta. Sale como infón `derivado`,
con `derivado_de` apuntando a cada componente.

En el protocolo de gravedad, **solo el CTSI derivado es signo**. Los
componentes no se declaran como signos ahí, para que su LR no se multiplique
dos veces, una por sí mismos y otra dentro del índice. Las complicaciones
vasculares y el gas sí entran además en la lista de problemas, porque cambian
la conducta por sí solos.

## Mapeo hallazgo → likelihood ratio

La imagen entra al protocolo por dos bloques del YAML: un bloque `imagen:`
hermano de `laboratorio:`, que convierte el número en término, y un signo con
`graduacion` y `tramos` del ciclo 11 (ver [PROPUESTA-BANDAS.md](PROPUESTA-BANDAS.md)),
que da el LR según el tramo.

```yaml
imagen:
  - parametro: grado_balthazar
    origen: holonmed-vision-pancreas
    termino_si_valor: Inflamación pancreática en TC
    codigos: { holonmed: "HM:0902" }   # código nuevo, por asignar

signos:
  - nombre: Inflamación pancreática en TC
    codigos: { holonmed: "HM:0902" }
    rol: imagen
    graduacion:
      parametro: grado_balthazar
      unidad: grado
      lectura: disjunto
    tramos:
      - umbral: "Balthazar A"
        hasta: 1
        lr_negativo: null        # por medir
        estado_lr: no_medido
      - umbral: "Balthazar B"
        desde: 1
        hasta: 2
        estado_lr: no_medido
      - umbral: "Balthazar C a E"
        desde: 2
        estado_lr: no_medido
```

Ningún tramo trae un número todavía, a propósito. El HM:0901 actual (LR 9.0)
cita el tercer criterio de Atlanta, que es una **definición**, no un estudio
de exactitud. Según la regla del propio protocolo, un LR sin procedencia es un
número inventado.

**Cómo se obtienen los LR.** Se miden en la cohorte de validación (ver
Validación) por tramo: LR del tramo *k* = P(tramo *k* | pancreatitis) /
P(tramo *k* | sin pancreatitis). Hay una trampa: la imagen es uno de los tres
criterios de Atlanta. Si el estándar de referencia es «diagnóstico final por
Atlanta», la TC se evalúa contra sí misma (sesgo de incorporación) y los LR
salen inflados. El estándar de referencia tiene que fijarlo un panel que no
vea la TC: enzimas, curso clínico y evolución.

**Independencia condicional.** Bayes supone que, dado el estado de
enfermedad, la imagen no aporta lo mismo que la lipasa. Es razonable para el
diagnóstico, pero no para la gravedad: el CTSI y BISAP miden en parte el mismo
proceso inflamatorio. Por eso, en el protocolo de gravedad el LR del CTSI se
estima **condicionado** al estrato clínico (`poblacion` del tramo, por
ejemplo BISAP 0–1 frente a ≥2) y no de forma marginal. Así el número dice
cuánto añade la imagen a lo que la clínica ya sabía, que es justo lo que Bayes
multiplica.

## Integración con Φ y la lista de problemas

La cooperación entre clínica e imagen no ocurre dentro del modelo de visión:
ocurre en Φ (ver [ACOPLAMIENTO.md](ACOPLAMIENTO.md)). Como Φ es el coseno
entre el caso de libro *h* y el caso real *e*, medidos en ln(LR), una imagen
que contradice a la clínica aparece sola como pérdida de dirección, sin código
nuevo en `acoplamiento.py`.

**Ejemplo.** Lipasa a 5 veces el límite (ln 26.6 = +3.3) y dolor epigástrico
apuntan a pancreatitis. Una TC evaluable a las 96 h con Balthazar A aporta
ln(LR−), que es negativo. El vector *e* deja de ser paralelo a *h*: Φ cae
aunque la posterior siga alta por el peso de la lipasa. Esa fricción es la
duda que reabre la indagación: ¿hipertrigliceridemia con lipasa falsamente
alta?, ¿macrolipasemia?, ¿otra causa de dolor?

Tres reglas para que esto funcione:

- **Un infón por dimensión.** Con TC seriadas, entra a la dimensión solo la
  lectura evaluable más reciente, aunque no cambie la polaridad. Hoy
  `elegir_por_signo` no lo garantiza: con la misma polaridad elige la de
  mayor confianza, y un Balthazar B antiguo podría tapar un E reciente (ver
  decisión 8). Las anteriores quedan en la línea de tiempo del holón, no en
  el producto. Es la condición 3 de `acoplamiento.py`.
- **La línea de tiempo, no solo el tic.** Φ ya recibe la historia del holón y
  Bayes el tic de hoy. Una TC de hace dos días pesa en Φ aunque no se repita
  hoy, que es lo que el clínico hace de cabeza.
- **Lo que nadie pidió va a la lista de Weed.** Un nódulo suprarrenal o un
  hemangioma hepático entran con `abre_problema = true` por la misma regla de
  `laboratorio.py`: no son evidencia de pancreatitis y no se descartan. La
  trombosis esplenoportal, el pseudoaneurisma y el gas en una colección
  responden a la orden y además abren su propio problema, porque cambian la
  conducta por sí solos.

## Control de calidad, abstención y modos de falla

Ante la duda, el módulo se abstiene. Una abstención cuesta una lectura humana;
una ausencia falsa resta evidencia con toda la confianza del mundo, que es el
error que `Polaridad` ya prohíbe para el texto.

| Situación | Qué hace | Qué ve el clínico |
| --- | --- | --- |
| Sin contraste o sin fase portal | Abstención total | «Estudio no evaluable para necrosis: falta fase portal» |
| TC antes de 72 h y necrosis 0 % | Emite el valor, pero no como `AUSENTE` | «Necrosis no evaluable aún; repetir a partir de las 72 h si la evolución lo pide» |
| Páncreas no segmentado o fuera del campo | Abstención en esa región | Vacío señalado, como un criterio de Atlanta sin dato |
| Artefacto (clips, stent, movimiento) | `calidad = no_evaluable` en la región afectada | Motivo en la traza |
| Intervalo del modelo cruza un corte | Infón en `ALERTA` | Requiere ratificación antes de pesar |
| Paciente fuera de la población validada (menor de 18 años, pancreatectomía previa, páncreas trasplantado) | Abstención total | «Fuera del dominio de validación» |
| Versión del modelo distinta de la validada (`pesos_sha256`) | Rechazo | La integración falla en voz alta y no en silencio |

**Ratificación humana.** Todo infón de imagen nace en potencia
(`acto = None`). Un radiólogo nombrado lo acepta, lo corrige o lo rechaza, y
cada corrección alimenta la tasa de corrección del modelo. Autor no es
firmante: la regla que ya rige para lo que redacta HolonMed rige también para
lo que mide.

**Metadatos como entrada no confiable.** Los textos del encabezado DICOM y
cualquier texto incrustado en la imagen (anotaciones, capturas del informe
previo) se tratan como `entrada_no_confiable`: se borran antes de la lectura y
nunca llegan al modelo.

## Validación y calibración

La validación tiene dos capas que no se mezclan: primero, ¿mide bien el
modelo?; después, ¿cuánto informan sus mediciones? Solo la segunda produce los
LR que van al YAML.

1. **Segmentación de base.** Partir de
   [TotalSegmentator](https://doi.org/10.1148/ryai.230024), que ya segmenta el
   páncreas en TC rutinaria, y medir el Dice contra máscaras de radiólogos del
   centro en páncreas inflamados, donde los modelos entrenados en páncreas
   sanos suelen fallar.
2. **Concordancia de las mediciones.** Comparar el grado de Balthazar y el
   CTSI modificado del modelo con los de dos radiólogos ciegos entre sí. La
   referencia es la concordancia entre radiólogos: Mortele reportó kappa de
   0.71 a 0.85 para el índice modificado. El modelo es aceptable si concuerda
   con cada radiólogo tanto como ellos entre sí.
3. **LR por tramo.** En una cohorte retrospectiva del centro, con el estándar
   de referencia fijado por un panel que no ve la TC (ver el mapeo a LR). Se
   reporta cada LR con su intervalo de confianza del 95 %, y el tamaño de la
   cohorte se calcula para que ese intervalo sea útil, no al revés.
4. **Calibración del conjunto.** Comparar la posterior de HolonMed con y sin
   el signo de imagen contra el desenlace. Si la imagen añade y la posterior
   sigue calibrada, la independencia condicional se sostiene; si la
   sobreestima, hay doble conteo que corregir.
5. **Modo silencioso.** Prospectivamente, el módulo lee y registra, pero sus
   infones no se muestran ni pesan durante un periodo fijado de antemano. Se
   compara con el informe radiológico antes de encenderlo.

El estudio de simulaciones y los umbrales internos se quedan fuera del
repositorio público, igual que el estudio de ΔΦ y ε. Al repositorio llegan el
contrato, el YAML con los LR citados y los tests.

## Privacidad, seguridad y regulación

- **Procesamiento local.** El módulo corre en la red del centro, junto al
  PACS. Las imágenes no salen; lo que entra a HolonMed es la `LecturaImagen`,
  sin píxeles. Las máscaras se guardan con el estudio, no en la base del
  holón.
- **Anonimización para la cohorte.** Para entrenar y validar se exportan
  estudios anonimizados con un perfil DICOM de desidentificación (nombre,
  identificadores, fechas desplazadas, texto incrustado). Los datos de salud
  son datos sensibles en la ley de protección de datos de la jurisdicción del
  centro; la cohorte necesita aprobación del comité de ética del centro.
- **Licencias.** HolonMed es AGPL-3.0. Antes de integrar TotalSegmentator, hay
  que revisar por separado la licencia de su código y la de sus pesos, porque
  no siempre coinciden. Los pesos que se ajusten con datos del centro no se
  publican: un modelo entrenado con pacientes puede filtrar información de
  ellos.
- **Regulación.** Un módulo que mide hallazgos en imágenes para apoyar el
  diagnóstico es software como dispositivo médico. Su evaluación corresponde a
  la autoridad sanitaria de cada jurisdicción donde se use. La vía concreta en
  cada una queda por confirmar con un especialista regulatorio antes del uso
  clínico. Hasta entonces, el módulo es de investigación y funciona en modo
  silencioso.

## Decisiones abiertas

Ocho decisiones de arquitectura que esta especificación deja abiertas. Cada
una trae una recomendación y la razón.

| # | Decisión | Opciones | Recomendación |
| --- | --- | --- | --- |
| 1 | ¿Puede pesar en Bayes un infón de imagen sin ratificar? | (a) Sí, como el resto, si el validador lo marca `VALIDADO` · (b) Solo con `acto` aceptado o corregido por un radiólogo | **(b)** en fase 1. Hoy `confirma` mira el veredicto de la máquina, no el `acto`; para la imagen convendría exigir el acto hasta tener la tasa de corrección |
| 2 | Procedencia del infón de imagen | `objetivo` desde el inicio · `sin_declarar` hasta la ratificación y `objetivo` después | **La segunda.** Según la regla de procedencia, clasifica quien asevera, y un modelo no asevera; asevera el radiólogo que firma |
| 3 | Gravedad: ¿protocolo nuevo o ampliar `acute_pancreatitis.md`? | Protocolo nuevo con su propia condición · Sección dentro del actual | **Protocolo nuevo.** «Es pancreatitis» y «es necrotizante» son hipótesis distintas con previas distintas; mezclarlas confunde la posterior |
| 4 | ¿Qué corte de Balthazar satisface el criterio de imagen de Atlanta (HM:0901)? | ≥ B · ≥ C | **≥ C.** El aumento de tamaño aislado (B) es el hallazgo menos específico; el panel puede revisarlo con los datos |
| 5 | ¿Quién rellena `poblacion` (estrato BISAP) en el infón del CTSI? | HolonMed al construir el infón · Nadie, y se usa el LR marginal | **HolonMed.** El motor ya selecciona tramos por `poblacion` y se detiene si falta, así que no hace falta cambiar el núcleo. El modelo de visión sigue ciego: el estrato solo elige qué LR aplicar |
| 6 | ¿Dónde vive el módulo? | Dentro de `backend/` · Paquete o servicio aparte (`holonmed-vision`) que habla por el contrato | **Aparte**, como ethosemiotics. Arrastra PyTorch y nnU-Net, que no deben entrar en la CI del núcleo |
| 7 | Panel del estándar de referencia | Composición y reglas de desempate | Por definir: al menos dos clínicos que no vean la TC, con desempate por un tercero |
| 8 | TC seriadas con la misma polaridad: ¿qué lectura entra a la dimensión? | (a) Cambiar `elegir_por_signo` para que, en signos con `tramos`, mande siempre la lectura evaluable más reciente · (b) Preseleccionar en el servicio de imagen y enviar solo la última lectura por estudio | **(a), resuelta en este PR.** El problema no es solo de la imagen: un potasio que pasa de 5.6 a 6.4 tampoco cambia de polaridad. Arreglarlo en el núcleo lo cubre para todo signo graduado, con su test |

Con estas ocho resueltas, el siguiente paso sería el parche: el modelo
`LecturaImagen`, el bloque `imagen:` en el lector de protocolos y los tests del
contrato, sin modelo de visión todavía, alimentados con lecturas sintéticas.
