# HolonMed

[![DOI](https://zenodo.org/badge/1330400632.svg)](https://doi.org/10.5281/zenodo.21896525)
[![CI](https://github.com/alcyedmundo281/holonmed/actions/workflows/ci.yml/badge.svg)](https://github.com/alcyedmundo281/holonmed/actions/workflows/ci.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)

Sistema de apoyo a la decisión clínica que convierte narrativa médica libre
en hallazgos estructurados, normalizados contra un vocabulario controlado y
**auditados antes de entrar en la historia del paciente**.

Todo el procesamiento ocurre en local: [LM Studio](https://lmstudio.ai) para el
razonamiento, SQLite embebido para los datos. Ninguna narrativa clínica sale
de la máquina.

> **No es un dispositivo médico.** Ninguna salida de este sistema sustituye
> el juicio de un profesional sanitario. Lee [DISCLAIMER.md](DISCLAIMER.md)
> antes de usarlo con datos reales.

---

## Así se ve

Capturas de la interfaz con **pacientes sintéticos** y una base temporal,
usando `medgemma-1.5-4b-it` en local. Son un ejemplo de la pantalla, no una
medida del rendimiento del modelo, y los porcentajes no son diagnósticos.

### Consulta: evidencia y borrador de evolución

Cada hallazgo se marca sobre el texto original. La nota queda sin firma, y la
valoración (A) y el plan (P) los escribe el profesional.

![Vista de consulta: narrativa sintética con la evidencia resaltada y el inicio de una nota de evolución en borrador sin firma](docs/capturas/consulta-nota-soap.jpg)

### Razonamiento a la vista

La probabilidad se muestra con la previa, cada factor y cada likelihood ratio,
junto al acoplamiento Φ y lo que falta por comprobar.

![Paneles de inferencia abductiva y acoplamiento semiótico con la traza del cálculo y los datos que faltan](docs/capturas/inferencia-acoplamiento.jpg)

### Lista de problemas

Se distingue lo derivado por un criterio de lo que está escrito en la nota.

![Lista numerada de problemas con su código, número de veces y fechas de registro](docs/capturas/lista-problemas.jpg)

### Grafo de conceptos

Los hallazgos validados y los conceptos que los agrupan.

![Grafo que une dos hallazgos validados con los conceptos del vocabulario que los agrupan](docs/capturas/grafo-conceptos.jpg)

---

## El problema

Un modelo de lenguaje aplicado a texto clínico produce output plausible.
Plausible no es lo mismo que correcto, y en medicina la diferencia importa:

- Lee «Calcio 6.8», reconoce el concepto *Hipocalcemia* y lo afirma — sin
  haber comparado nunca 6.8 contra el punto de corte.
- Confunde **hiperlipasemia** (una enzima pancreática) con **hiperlipemia**
  (grasas en sangre). Dos caracteres de diferencia, dos cuadros distintos.
- Sustituye un síntoma por un diagnóstico: «dolor epigástrico» entra en la
  historia como «pancreatitis».

Un buscador difuso no detecta nada de esto, porque las cadenas se parecen.
Un LLM sin restricciones tampoco, porque su trabajo es sonar coherente.

## El enfoque

Cada hallazgo pasa por cuatro capas antes de considerarse cierto, y en cada
una puede ser rechazado:

| Capa | Pregunta | Mecanismo |
|------|----------|-----------|
| **0 — Skill-hints** | ¿Lo codificó ya un humano? | Diccionario término→código del protocolo activo |
| **1 — Recuperación** | ¿Existe el concepto? | FTS5 con BM25 acota; puntuado difuso ordena |
| **2 — Re-ranking** | ¿Es *este* concepto? | El LLM audita candidatos y **puede responder "ninguno"** |
| **3 — Auditoría lógica** | ¿Lo sostiene la evidencia? | Comparación numérica explícita contra el protocolo, sobre el término **que se va a guardar** |

La capa 2 propone un concepto, no lo certifica: si su similitud léxica no
alcanza el umbral de validación, el hallazgo queda en ALERTA aunque la
capa 3 lo apruebe ([la medición](docs/VALIDACION.md)).

El resultado no es un booleano sino un veredicto de tres estados:

- **VALIDADO** — concepto confirmado y evidencia que lo sostiene. Entra en
  la historia y cuenta como prueba.
- **ALERTA** — el concepto existe, pero la auditoría no pudo confirmarlo.
  Se muestra marcado para revisión humana. No cuenta como prueba.
- **RUIDO** — descartado. **Se muestra igualmente**, con el motivo.

Esa última decisión es deliberada: un sistema que oculta lo que rechaza no
se puede auditar. Si el validador empieza a descartar de más, quieres verlo.

### Guardas de colisión

Hay pares de conceptos que un motor de similitud confunde y un clínico
jamás. Están codificados como bloqueos duros que **ni siquiera el LLM puede
saltarse** ([`core/validator.py`](backend/holonmed/core/validator.py)):

```
amilasa   ⊗ lipasa        dos enzimas distintas
lipasemia ⊗ lipemia       enzima vs. lípidos
natremia  ⊗ potasemia     sodio vs. potasio
glucemia  ⊗ glucosuria    en sangre vs. en orina
hematuria ⊗ hematemesis   sangre en orina vs. en vómito
hipo…     ⊗ hiper…        dirección del desvío invertida
```

### Inferencia explicable

Sobre los hallazgos validados corre un motor bayesiano clásico:

```
odds_posterior = odds_previo × Π(LR de cada hallazgo validado)
```

Lo que lo hace útil no es el número final sino la traza: de dónde salió la
probabilidad previa, qué factor de riesgo la movió y qué hallazgo aportó
cada likelihood ratio. Un clínico puede recorrer el razonamiento y discrepar
de un paso concreto.

**Sólo la evidencia validada actualiza la probabilidad.** Un hallazgo en
alerta se ve en pantalla pero no mueve la aguja.

### Acoplamiento con el contexto (Φ)

La probabilidad es una suma, y una suma pierde información sobre sus
sumandos. Dos historias pueden dar el mismo posterior siendo cosas distintas:
en una todo apunta al mismo sitio, en la otra una prueba muy específica
arrastra la cifra mientras el resto del paciente habla de otra enfermedad.
Eso tiene nombre —sesgo de anclaje— y un sistema que sólo muestre la
probabilidad lo autoriza con un número.

El **Coeficiente de Acoplamiento** mide la otra dimensión: si la hipótesis,
tomada como regla de acción, armoniza con el paciente entero.

```
Φ = α · cos(h, e)      ∈ [−1, +1]
```

donde **h** es el caso de libro —lo que la hipótesis exige, con peso
`ln(LR⁺)` por signo— y **e** es el caso real —lo que el registro afirma de
hecho—. Bayes lee la magnitud de ese vector; Φ lee su dirección. Los
hallazgos que la hipótesis no explica abren dimensiones ortogonales y bajan
Φ sin ninguna penalización ad hoc.

|  Φ  | lectura |
|-----|---------|
| +1 | armonía: el registro dice lo que la hipótesis exige |
| 0 | inercia: coherente por dentro, pero no toca este caso |
| −1 | desarmonía: el contexto la contradice punto por punto |

Φ **nunca modifica la probabilidad**: se lee junto a ella. El par interesante
es *P alta con Φ baja*, y el sistema lo nombra. El factor α castiga los
argumentos elaborados y desanclados — un likelihood ratio sin fuente es un
número inventado con formato científico, y colapsa Φ a cero.

Fundamento, aritmética y viñetas verificadas en
[docs/ACOPLAMIENTO.md](docs/ACOPLAMIENTO.md).

### El grafo clínico

El vocabulario no es una lista plana sino un grafo dirigido. Eso permite la
consulta que justifica toda la estructura:

```bash
curl 'localhost:8000/api/grafo/cohorte?codigo=HM:0730'
```

Devuelve los pacientes con **cualquier** alteración enzimática — aunque en
sus notas nadie escribiera esas palabras, sólo «lipasa elevada» o
«hiperamilasemia». El grafo deduce la relación.

Para que esa consulta sea barata, el cierre transitivo se materializa
únicamente para los conceptos que aparecen en datos clínicos reales.
Materializar un vocabulario completo serían decenas de millones de filas;
materializar lo que se usa son unos miles, y convierte la consulta en un
join indexado. Ver [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md).

---

## Arranque rápido

Sin descargas de terminología, sin servidor de base de datos y sin trámites
de licencia:

```bash
git clone https://github.com/alcyedmundo281/holonmed.git && cd holonmed
```

```bash
cd backend && python -m venv .venv && .venv/bin/pip install -e ".[dev]"
```

Descarga `gemma-4-e4b-uncensored-hauhaucs-aggressive` desde LM Studio y luego:

```bash
lms server start && lms load gemma-4-e4b-uncensored-hauhaucs-aggressive --context-length 8192
```

```bash
.venv/bin/holonmed check
```

`check` dice exactamente qué falta y con qué comando se arregla. Cuando
esté todo en verde:

```bash
.venv/bin/holonmed serve --reload
```

```bash
cd frontend && npm install && npm run dev
```

La interfaz queda en http://localhost:5173 y la documentación interactiva de
la API en http://localhost:8000/docs.

### Probar sin interfaz

```bash
holonmed tic "Varón 45a, dolor epigástrico en cinturón. Amilasa 1200, lipasa 890, calcio 6.8"
```

### Requisitos

- Python 3.10+ y Node 20+
- [LM Studio](https://lmstudio.ai) con los modelos configurados descargados

Eso es todo. La base de datos es un archivo SQLite que se crea sola, y el
vocabulario clínico base viene incluido.

---

## Demostración: tutorial interactivo

Un recorrido guiado, con casos sintéticos, en una página que sirve el propio
backend. Es material educativo: no diagnostica ni prescribe (ver
[DISCLAIMER.md](DISCLAIMER.md)). **Escriba solo texto inventado.** La página
frena algunos identificadores evidentes, pero no es un anonimizador.

### Qué requiere

- Git y Python 3.10+. No hace falta Node ni compilar el frontend.
- Internet **solo para clonar, instalar y descargar el modelo**. Git también
  se usa al instalar: una dependencia se baja de GitHub.
- [LM Studio](https://lmstudio.ai) con un modelo descargado, y su comando
  `lms` (o encienda el servidor y cargue el modelo desde la aplicación). El
  modelo predeterminado de la demo no es el del arranque rápido.

**Sin un modelo no hay tutorial:** el lanzador comprueba que el servidor local
lo ofrezca y, si no, explica por qué y no arranca. Las pruebas automáticas
([Desarrollo](#desarrollo)) no necesitan modelo. Las de triaje ontológico sí
necesitan el repositorio público
[medsemiotics-db](https://github.com/alcyedmundo281/medsemiotics-db): clónelo
junto a la carpeta de HolonMed o indique su ruta en
`HOLONMED_MEDSEMIOTICS_DIR`. El tutorial se probó sin él.

### Arrancarla

Los comandos son de PowerShell y parten de la raíz del repositorio clonado.

```powershell
cd backend
```

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\python -m pip install -e .
```

Vea qué modelos tiene, encienda el servidor y cargue uno. Sustituya
`ID_DEL_MODELO` por su identificador:

```powershell
lms ls
```

```powershell
lms server start --port 1234
```

```powershell
lms load ID_DEL_MODELO
```

```powershell
.venv\Scripts\python scripts\demo.py --modelo ID_DEL_MODELO --abrir
```

El tutorial queda en http://localhost:8765/tutorial. Se cierra con `Ctrl+C`.
En macOS o Linux, use `.venv/bin/python` y `scripts/demo.py` (no se ha probado
ahí).

Sin `--modelo`, el lanzador pide `gemma-4-e4b-uncensored-hauhaucs-aggressive`,
el modelo con el que se ensayó el guion. Con otro modelo, los hallazgos y las
probabilidades pueden no coincidir con lo que el guion comenta; ensáyelo antes
de mostrarlo. Cada envío puede tardar más de un minuto, según el equipo.

En Windows, si usa ese modelo predeterminado y ya creó `backend\.venv`, basta
con un doble clic en `demo-holonmed.bat`: enciende el servidor, carga el modelo
y abre el navegador. Para otro modelo, siga los comandos de arriba, porque el
`.bat` intenta cargar el predeterminado aunque se le pase `--modelo`.

Cada arranque usa una base de datos temporal, que el lanzador borra al cerrarse
con normalidad, y escucha solo en `127.0.0.1`. La ruta `/tutorial` no existe
fuera de la demo.

### Presentar la app React

Instala las dependencias del frontend con `npm ci` desde `frontend/`. En
Windows, ejecuta desde la raíz `\.\demo-holonmed.bat --react`. La app abre
en `http://127.0.0.1:5173` y usa la API de la demo en el puerto 8765, con
Gemma 4 en LM Studio (1234). Los casos sintéticos se guardan en una base
SQLite separada del repositorio y de la base de trabajo. En Windows queda en
`%LOCALAPPDATA%\HolonMed\demo-react\demo.db`. Usa `--react --temporal` para
un ensayo desechable. Si ya cargaste el modelo,
también puedes arrancarla desde `backend/` con
`.venv\Scripts\python scripts\demo.py --react --abrir`.

En **Consulta**, crea un paciente sintético, selecciona `acute_pancreatitis`
y cristaliza este ejemplo. La selección explícita permite ensayar ese
protocolo aunque el triaje automático elija `general_triage`.

```text
Paciente sintético de 45 años.
S: Dolor epigástrico intenso irradiado en cinturón hacia la espalda desde hace 8 horas, con náuseas y vómitos. Antecedente de colelitiasis.
O: Lipasa 900 U/L, amilasa 620 U/L. Afebril. Sin ictericia.
```

Abre **Ver hipótesis y LR** en el resultado. Cada alta abre una Consulta
vacía para el nuevo paciente. Selecciona el caso anterior para recuperar su
última consulta, sus problemas, su historia y su grafo, incluso tras reiniciar
la demo persistente.

La API sirve `/api/pacientes/indice.yaml` con los identificadores y la ruta
relativa del expediente de cada paciente. Cada `/api/pacientes/expediente.json?id=…`
se genera desde SQLite y contiene `paciente_id`, `consulta`, `problemas`,
`historia` y `grafo`. `consulta` es `null` para una ficha sin consultas guardadas.
Las consultas nuevas conservan además el borrador de evolución y los avisos
del procesamiento. Los registros anteriores muestran los datos guardados en
su momento.

---

## Mini HolonMed para agentes

La skill [`mini-holonmed`](.agents/skills/mini-holonmed/SKILL.md) demuestra el índice determinista con casos ficticios.
En un agente compatible con skills de repositorio, invócala como `$mini-holonmed`.
No conecta al backend clínico ni requiere un modelo o servidor.

## Vocabulario clínico

El repositorio incluye un **vocabulario semilla** de unos 110 conceptos
frecuentes en español, con sus sinónimos y su jerarquía. Es contenido propio
del proyecto, bajo la misma licencia que el código, y **no contiene códigos
de ninguna terminología con licencia**.

Sirve para que el validador funcione recién clonado: reconoce y normaliza lo
habitual, y rechaza lo que no reconoce. Sin vocabulario no habría validación
posible, y un validador que lo acepta todo es peor que no tener validador.

Reconoce sinónimos sin necesidad de LLM:

| Escribes | Normaliza a |
|----------|-------------|
| «lipasa elevada» | Hiperlipasemia |
| «calcio bajo» | Hipocalcemia |
| «falta de aire» | Disnea |
| «orina oscura» | Coluria |

### Importar una terminología completa

Para codificar de verdad — facturación, interoperabilidad, HCE — hace falta
una terminología estándar. El repositorio distribuye **el código que las
lee**, nunca los datos:

```bash
python scripts/importar_terminologia.py --rf2 /ruta/al/Snapshot/Terminology
```

**SNOMED CT** requiere licencia de afiliado, gratuita en los países
miembros. Comprueba el tuyo en
[snomed.org/member-countries](https://www.snomed.org/member-countries) y
solicítala a través del centro nacional. Obtenerla y cumplirla es
responsabilidad de quien la importa.

---

## Arquitectura

```
narrativa clínica
      │
      ▼
┌─────────────┐   ¿qué protocolo aplica?
│   TRIAJE    │   modelo rápido, conjunto cerrado de opciones
└─────────────┘
      │
      ▼
┌─────────────┐   hallazgos atómicos en bruto
│ EXTRACCIÓN  │   guiada por el vocabulario del protocolo
└─────────────┘
      │
      ▼
┌─────────────┐   hints → FTS5 → re-ranking → auditoría
│ VALIDACIÓN  │   VALIDADO / ALERTA / RUIDO
└─────────────┘
      │
      ▼
┌─────────────┐   sólo con la evidencia validada
│   BAYES     │   probabilidad + traza completa
└─────────────┘
      │
      ▼
   ResultadoTic  ──►  grafo del paciente
```

```
backend/holonmed/
├── core/
│   ├── terminology.py  índice FTS5 + carga de vocabularios
│   ├── validator.py    validación ontológica y guardas de colisión
│   ├── verifier.py     auditoría lógica contra criterios de laboratorio
│   ├── bayes.py        inferencia abductiva explicable
│   ├── acoplamiento.py coeficiente Φ: armonía de la hipótesis y el contexto
│   ├── skills.py       protocolos clínicos y extracción de hints
│   └── pipeline.py     orquestación del ciclo completo
├── db/
│   ├── schema.sql      esquema SQLite, incluido el grafo
│   └── store.py        repositorios y consultas de grafo
├── facturacion/
│   ├── propuesta.py    órdenes propuestas desde el plan (el médico firma)
│   ├── conciliacion.py orden ⊗ ejecución → cargo, y los descuadres
│   ├── registro.py     extracción según el protocolo de cada rol
│   └── exportacion.py  la cuenta en XML/JSON/CSV, con su trazabilidad
├── llm/client.py       cliente LM Studio async con parseo defensivo
├── api/                FastAPI
└── services/           recetas PDF, agenda, laboratorio
```

### Vocabulario del dominio

El proyecto usa nombres deliberados, y merece la pena entenderlos:

- **Infón** — el átomo de verdad. Un hallazgo clínico único, normalizado y
  auditado, con su procedencia textual.
- **Holón** — la historia clínica como organismo que crece absorbiendo
  infones, no como formulario que se rellena.
- **Tic** — un ciclo completo de procesamiento. Cada consulta es un tic que
  hace crecer el holón.

---

### El triaje necesita el índice

El triaje por criterios de consenso lee
[`medsemiotics-db`](https://github.com/alcyedmundo281/medsemiotics-db). El
sistema arranca sin él, pero **el triaje se detiene**: sus dos endpoints
responden 503 y cada tic sale sin agrupaciones, con el motivo en
`aviso_triaje`, y leído con `general_triage` salvo que se fuerce un protocolo.
Una lista vacía se leería como «ningún criterio se cumple».

Lo mismo si el índice está pero **una sola ficha** de `conceptos/` o
`condiciones/` no se puede leer o está mal formada: se detiene todo el triaje, no
sólo esa condición, hasta que se corrija. El motivo nombra las fichas (cinco como
máximo) de la carpeta donde se detuvo la carga.

## Protocolos clínicos (*skills*)

Un protocolo es un Markdown con frontmatter YAML. La prosa instruye al
modelo; el frontmatter lo consume el código directamente:

```yaml
---
condicion:
  nombre: Pancreatitis aguda
  codigos: { snomed: "197456007" }

modelo_bayesiano:
  probabilidad_base: 0.05
  factores_riesgo: { alcoholismo: 2.8, litiasis: 3.2 }

signos:
  - nombre: Hiperlipasemia (>3x)
    lr: 24.0
    lr_negativo: 0.15      # lo ausente también informa
    fuente: "Ann Intern Med 2010;152:342"

criterios_laboratorio:
  reglas:
    - parametro: Calcio sérico
      corte_inferior: 8.5
      termino_si_bajo: Hipocalcemia
---
```

De ahí salen los skill-hints, los cortes de laboratorio, los likelihood
ratios y los criterios de clasificación. Añadir un protocolo es añadir un
archivo: no se toca el código.

Hay un segundo tipo, `operativo`: los protocolos de rol —enfermería,
farmacia— declaran qué campos exige el registro de cada actor. No
interpretan una narrativa; estructuran lo que ese actor asienta y, sobre
todo, **señalan lo que falta** mientras todavía se puede corregir.

Guía completa en [docs/SKILLS.md](docs/SKILLS.md).

---

## Órdenes y facturación

La cadena no se puede saltar ningún eslabón:

```
plan de la nota ──► ORDEN ──► ejecución del actor ──► cargo
                      ↑                 ↑
                  autoriza       confirma que se hizo
```

Una orden no describe: **autoriza**. `cargo` referencia siempre una
`orden`, así que sin autorización no hay cargo — no porque se lo pidamos
a un modelo, sino porque no existe la fila.

El sistema lee el plan y **propone** órdenes; el médico firma con un
botón. Son dos endpoints a propósito, y entre ellos está la firma:

```
POST /api/facturacion/ordenes/proponer    devuelve borradores, no escribe
POST /api/facturacion/ordenes/autorizar   crea las órdenes reales
```

El borrador se edita antes de firmar. Lo que el plan no especifica sale
como hueco vacío, nunca relleno a ojo; y si el modelo devuelve una
categoría («Medicamento») donde debía ir el fármaco, la propuesta se marca
y no se corrige sola.

De la conciliación entre órdenes y ejecuciones sólo un resultado es de
facturación; los otros dos importan más:

| Situación | Qué significa |
|-----------|---------------|
| Orden sin ejecución | El paciente no recibió lo prescrito |
| Ejecución sin orden | Administración no autorizada |
| Orden + ejecución | Facturable |

Los tarifarios se cargan como un vocabulario más, con su `sistema` y su
fecha de vigencia, y la cuenta se exporta en XML, JSON o CSV con la orden
y la ejecución dentro de cada línea.

---

## Desarrollo

```bash
cd backend && pytest -q && ruff check .
```

Los tests no requieren LM Studio ni terminologías con licencia. Una parte sí lee
[`medsemiotics-db`](https://github.com/alcyedmundo281/medsemiotics-db), el
índice de fuentes, que vive en otro repositorio: sin él se saltan y `pytest -rs`
dice por qué, así que un verde sin índice no los ha comprobado. Para
ejecutarlos todos, clónalo junto a este repositorio, como hace CI:

```bash
git clone https://github.com/alcyedmundo281/medsemiotics-db.git ../medsemiotics-db
```

(desde la raíz de `holonmed`). `HOLONMED_MEDSEMIOTICS_DIR` sirve para apuntar a
un clon en otro sitio, pero sólo lo leen el triaje y sus pruebas; las pruebas
del conversor buscan el clon hermano. Con `HOLONMED_EXIGIR_INDICE=1`, como en
CI, saltarse por falta de índice es un fallo.

Cubren sobre
todo las propiedades de seguridad: que la evidencia no validada no cuente,
que las colisiones se bloqueen, que un LR mal configurado no produzca
certeza del 100 %, que el grafo encuentre por ancestro y que un descarte no
muestre un término que el clínico nunca escribió.

## Privacidad y seguridad

- **Procesamiento local.** LM Studio corre en tu máquina y la base es un
  archivo. No hay llamadas a terceros con datos de paciente.
- **Sin credenciales en el repositorio.** El `.gitignore` bloquea patrones
  de secretos y la CI falla si alguno se cuela.
- **Sin datos de paciente.** `*.db` está ignorado; los pacientes de
  `scripts/seed_demo.py` son inventados.
- Antes de usar esto con pacientes reales, revisa el RGPD/LOPD o la
  normativa que te aplique, y cifra el disco donde viva la base.

## Origen

Fusión de dos proyectos previos: **HolonMed Core** aportó el validador de
tres capas y el motor bayesiano; **Universal InfonMed** aportó la API, la
persistencia, la interfaz y la generación de documentos.

## Licencia

[AGPL-3.0](LICENSE). Si despliegas una versión modificada como servicio en
red, debes publicar el código fuente de esa versión.

Todas las dependencias son permisivas o de dominio público. Se evitó
deliberadamente ArangoDB, que desde su versión 3.12 usa BUSL-1.1 y cuya
Community Edition prohíbe el uso comercial; SQLite es de dominio público y
no impone ninguna condición aguas abajo.

## Autoría y contacto

Alcy Edmundo Torres Guerrero — [ORCID 0000-0002-9742-375X](https://orcid.org/0000-0002-9742-375X)

Para pull requests, propuestas de colaboración o dudas sobre el uso del
sistema: **alcy.torres@powersemiotics.com**

Las contribuciones son bienvenidas por la vía habitual: abre un issue para
discutir el cambio antes de invertir tiempo en él, sobre todo si toca los
umbrales del validador o las guardas de colisión, que son parámetros de
seguridad clínica.

## Citación

El software está archivado en Zenodo con DOI permanente:

> Torres Guerrero, A. E. (2026). *HolonMed: apoyo a la decisión clínica con
> validación ontológica y razonamiento bayesiano explicable* (v0.5.0).
> Zenodo. https://doi.org/10.5281/zenodo.21896525

```bibtex
@software{torres_guerrero_holonmed_2026,
  author    = {Torres Guerrero, Alcy Edmundo},
  title     = {HolonMed: apoyo a la decisión clínica con validación
               ontológica y razonamiento bayesiano explicable},
  year      = {2026},
  publisher = {Zenodo},
  version   = {v0.5.0},
  doi       = {10.5281/zenodo.21896525},
  url       = {https://doi.org/10.5281/zenodo.21896525}
}
```

Hay dos DOI y conviene distinguirlos:

| DOI | Qué identifica | Cuándo usarlo |
|-----|----------------|---------------|
| [`10.5281/zenodo.21896525`](https://doi.org/10.5281/zenodo.21896525) | Todas las versiones | Por defecto. Resuelve siempre a la última |
| [`10.5281/zenodo.22263458`](https://doi.org/10.5281/zenodo.22263458) | Sólo v0.5.0 | Cuando importe reproducir esta versión exacta |

GitHub también genera la cita automáticamente desde
[CITATION.cff](CITATION.cff) con el botón *Cite this repository*.
