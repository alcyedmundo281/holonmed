# Propuesta: autenticación de quien aprueba con SMART on FHIR (fase 4d)

**Estado**: propuesta con sus once decisiones resueltas (D4d-1 a D4d-11, sección 10). La 4d está implementada en el backend (PR #84); queda pendiente el botón del frontend «Aprobar con mi cuenta del expediente». Cierra el pendiente conocido de la sección 3 de [PROPUESTA-FHIR.md](PROPUESTA-FHIR.md): hoy el nombre de quien aprueba se declara, no se autentica.

---

## 1. Qué se resuelve y qué no

Hoy `backend/holonmed/fhir/expediente.py` escribe en el expediente con una `Aprobacion` cuyo `aprobado_por` es un nombre escrito a mano. El expediente no sabe quién aprobó: ve una petición sin identidad y un `Provenance` con un `display`.

Con la 4d:

- La identidad de quien aprueba **la da el servidor de autorización del expediente**, mediante SMART on FHIR (D4d-1). HolonMed no guarda contraseñas ni es fuente de identidad.
- La escritura en el expediente se hace **con el token de esa persona** (D4d-2). El expediente la registra como autora en su propia auditoría, y `Provenance.agent.who` apunta a su `Practitioner`, el que viene en `fhirUser`.
- **HolonMed nunca escribe solo en el expediente.** No tiene credencial de sistema, ni `client_credentials`, ni scopes `system/`. Sin el token de una persona autenticada, la ruta al expediente no existe.

Fuera de alcance:

- La firma digital del `Provenance` (`Provenance.signature`). Exige una llave por persona y queda para más adelante.
- Las confirmaciones de `/api/chat` (receta, cita, alta de paciente, tic) y las rutas directas que AGENTS.md lista en «Lo que todavía no es cierto». La 4d cubre la ruta del almacén al expediente; las demás siguen con nombre declarado hasta que se decida otra cosa.
- La lectura `Bundle → estado del holón` (4b).

## 2. Piezas y dónde viven

| Pieza | Dónde | Qué hace |
|---|---|---|
| Configuración | `config.py` | `HOLONMED_FHIR_EXPEDIENTE_URL` (ya existe) y `HOLONMED_SMART_CLIENT_ID`, `HOLONMED_SMART_REDIRECT_URI`, ambos sin valor por defecto. Si falta cualquiera, no hay ruta al expediente (fallo cerrado) y el sistema arranca igual |
| Validación SMART | `backend/holonmed/fhir/smart.py` (nuevo) | Funciones puras: construir la petición de autorización, comprobar la respuesta del token, verificar el `id_token`, decidir si la identidad sirve. Sin red: la red la pone quien llama |
| Flujo de autorización | `backend/holonmed/api/routes/` (nuevo, p. ej. `smart.py`) | Las dos rutas del flujo (inicio y retorno). Es el servicio en el borde, que aporta identidad (AGENTS.md, «Arquitectura obligatoria») |
| Escritura | `backend/holonmed/fhir/expediente.py` | Recibe una identidad autenticada en lugar de un nombre, y envía la transacción con el token de esa persona |
| Auditoría | `backend/holonmed/fhir/almacen.py` | Registra cada autorización y cada escritura, logradas o denegadas, sin guardar ningún token |

La cadena que redacta (el LLM, `/api/chat`) no llega a ninguna de estas piezas: no puede iniciar el flujo, no ve el token y no puede llamar a la escritura (regla 4).

## 3. Flujo de lanzamiento

**D4d-3. Lanzamiento independiente (standalone) primero.** Quien revisa abre HolonMed, pulsa «Aprobar con mi cuenta del expediente» y se autentica en el servidor de autorización del expediente, con `launch/patient` para fijar el paciente. Funciona con el entorno de pruebas y con un expediente que no tenga a HolonMed registrado dentro de su interfaz. El lanzamiento desde el expediente (EHR launch, con `iss` y `launch`) se añade después, con los mismos controles; mientras tanto, HolonMed no acepta lanzamientos desde el expediente.

Los pasos son:

1. **Descubrimiento.** HolonMed lee `HOLONMED_FHIR_EXPEDIENTE_URL/.well-known/smart-configuration`. Si no responde, si falta `authorization_endpoint` o `token_endpoint`, o si `code_challenge_methods_supported` no incluye `S256`, se detiene. Cuando se añada el lanzamiento desde el expediente, el `iss` que llega debe ser exactamente `HOLONMED_FHIR_EXPEDIENTE_URL`; si es otro, se detiene sin seguirlo (un `iss` ajeno es la forma de llevar a HolonMed a un servidor falso).
2. **Petición de autorización.** `response_type=code`, `client_id`, `redirect_uri`, `scope` (sección 4), `state` aleatorio de al menos 128 bits, `nonce` aleatorio, `aud` = `HOLONMED_FHIR_EXPEDIENTE_URL`, y PKCE con `code_challenge_method=S256`. El `state`, el `nonce` y el `code_verifier` se guardan en memoria del backend, ligados a la sesión de quien revisa, y caducan a los pocos minutos.
3. **Retorno.** El backend comprueba que el `state` es el que emitió y que no se ha usado antes; si no, se detiene. Si el servidor devolvió un error, se detiene y lo muestra.
4. **Canje del código.** El backend cambia el código por el token en el `token_endpoint`, con el `code_verifier` y su `client_id`, sin secreto de cliente (D4d-5). El token nunca pasa por el navegador.
5. **Comprobación de la respuesta** (sección 5). Si algo falla, se detiene y no queda identidad.
6. **Identidad lista.** El backend guarda en memoria la identidad autenticada (sección 7) y el token, para esta sesión de revisión.
7. **Aprobación y escritura** (sección 6).

## 4. Scopes (SMART v2)

**D4d-4. Scopes de paciente**, limitados al paciente en contexto, más la lectura de la ficha de quien aprueba:

```
openid fhirUser launch/patient
patient/Condition.cru
patient/Observation.c
patient/ServiceRequest.c
patient/Communication.c
patient/Provenance.c
user/Practitioner.r
```

Con `patient/`, el propio expediente impide escribir sobre otro paciente, además del control de HolonMed (sección 6). Los scopes de usuario para datos clínicos (`user/Condition.cru`, etc.) no se piden: valdrían para cualquier paciente que esa persona pueda ver.

Ninguno de estos scopes se pide nunca: `system/*`, `*.d` (borrar), `offline_access`, `online_access`. HolonMed no borra nada en el expediente y no pide tokens de refresco.

Por qué cada scope:

- `openid fhirUser`: el `id_token` con la identidad de quien aprueba.
- `launch/patient`: el paciente en contexto, que debe ser el de la propuesta.
- `Condition.cru`: crear la `Condition` (reglas 1 y 2 de la sección 3 de PROPUESTA-FHIR.md), leerla y actualizarla con `ifMatch` (reglas 3 y 4).
- `Observation.c`: la evidencia sacada de texto libre viaja con la `Condition` para que su `evidence` resuelva en el expediente (así lo hace hoy `expediente.py`).
- `ServiceRequest.c`, `Communication.c`: las acciones que la aprobación nombra una por una.
- `Provenance.c`: el `Provenance` del expediente.
- `Practitioner.r`: leer la ficha de quien aprueba para comprobar que existe y está activa.

El servidor puede conceder menos de lo pedido. HolonMed compara el `scope` de la respuesta con lo que necesita **para esta aprobación concreta** (por ejemplo, `Condition.u` solo si la regla cambia una `Condition` existente; `ServiceRequest.c` solo si la aprobación nombra una). Si falta alguno, se detiene **antes** de enviar nada, y dice cuál falta.

## 5. Qué debe traer la respuesta del token

HolonMed acepta la respuesta del token solo si se cumple todo lo siguiente; si falla una sola condición, se detiene y explica cuál:

| Comprobación | Condición |
|---|---|
| Tipo | `token_type` = `Bearer` y hay `access_token` |
| Caducidad | `expires_in` presente; HolonMed calcula el instante de caducidad y no usa el token después. Sin `expires_in`, se detiene |
| Scopes | `scope` presente y suficiente para la aprobación (sección 4) |
| Paciente | `patient` presente |
| `id_token` | Presente, firmado, con firma válida contra las llaves (JWKS) que publica el servidor en su `jwks_uri`. Algoritmo asimétrico (RS256 o ES256); `none` o HS* se rechazan |
| Emisor | `iss` del `id_token` = el emisor que declara la configuración del servidor |
| Destinatario | `aud` del `id_token` contiene `HOLONMED_SMART_CLIENT_ID` |
| Vigencia | `exp` en el futuro e `iat` razonable (con un margen de reloj de pocos minutos, configurable) |
| `nonce` | Igual al que HolonMed emitió en el paso 2 |
| `fhirUser` | Presente. Su tipo de recurso es `Practitioner`. Si es absoluto, empieza por `HOLONMED_FHIR_EXPEDIENTE_URL`; HolonMed lo guarda como referencia relativa (`Practitioner/<id>`). Si apunta a otro servidor, se detiene |
| Ficha | `GET Practitioner/<id>` con el token devuelve 200, el recurso es un `Practitioner` con ese id, y `active` no es `false` |

Un `fhirUser` de tipo `Patient`, `RelatedPerson`, `Person` o `PractitionerRole` no sirve para aprobar: se detiene con «quien aprueba debe ser un profesional (Practitioner)». (D4d-8: `PractitionerRole` se rechaza por ahora.)

## 6. Cómo llega la identidad al expediente

La aprobación deja de llevar un nombre escrito. La `Aprobacion` dice qué propuesta, qué acciones y, para las reglas 3 y 4, qué `Condition`; **quién** aprueba lo dice la identidad autenticada, que el backend adjunta y que la petición del navegador no puede fijar ni cambiar.

Antes de enviar la transacción, `expediente.py` comprueba:

1. Que hay identidad autenticada para esta sesión y que el token no ha caducado.
2. Que el paciente del token es el de la propuesta (`propuesta["paciente"]` = `Patient/<patient del token>`). Si no, se detiene: no se aprueba sobre un paciente distinto del que el expediente puso en contexto.
3. Que quien aprueba es quien revisa la propuesta en el almacén (D4d-7, sección 8).
4. Que los scopes concedidos cubren lo que esta aprobación va a escribir (sección 4).

La transacción se envía con `Authorization: Bearer <token de quien aprueba>`. Cambios en lo que se escribe:

```
Condition (nueva, reglas 1 y 2)
  recorder:  Practitioner/<id>   (antes: display con el nombre declarado)
  asserter:  Practitioner/<id>   (D4d-9)

Provenance (del expediente)
  target:    la Condition y las acciones aprobadas
  recorded:  instante de la aprobación
  agent[0]:
    type:    verifier
    who:     Practitioner/<id>   (display = el nombre que da la ficha del expediente)
  entity:    la propuesta de HolonMed, por identificador (como hoy)
```

El nombre que se muestra sale de la ficha `Practitioner` del expediente, no de lo que escriba nadie en HolonMed. El expediente, por su parte, registra en su propia auditoría que la escritura la hizo esa persona con el cliente de HolonMed.

Si el servidor responde 401 o 403 a la transacción, HolonMed se detiene, no reintenta con otra credencial (no la tiene) y descarta el token.

## 7. Qué guarda HolonMed del token y qué no

**Nunca guarda**, ni en disco, ni en la base de trabajo, ni en el almacén, ni en `AuditEvent`, ni en registros, ni en mensajes de error: el `access_token`, el `id_token`, el código de autorización, el `code_verifier`, ni ningún token de refresco (no los pide). Los errores nunca imprimen el valor de un token (regla 2 de AGENTS.md). El token nunca llega al navegador ni a la cadena que redacta.

**D4d-6. El token vive en memoria del proceso del backend, durante una sesión de revisión.** Una autenticación sirve para aprobar varias propuestas seguidas. El token se descarta al caducar, al cerrar la sesión, al reiniciar HolonMed o tras un 401 o 403. No se renueva nunca: cuando caduca, quien revisa vuelve a autenticarse.

**Sí guarda**, en el `AuditEvent` del almacén:

- `fhirUser` (`Practitioner/<id>`) y el nombre de la ficha.
- El emisor (`iss`) y el `client_id`.
- Los scopes concedidos y el paciente en contexto.
- El instante de la autenticación y su caducidad.
- El resultado: autenticación lograda o denegada, y el motivo si se denegó (sin valores de token).

Estos datos describen la autenticación de quien aprueba; el paciente aparece solo por su identificador, como en el resto del almacén. Viven en el almacén, que no se publica (regla 1 y sección 1 de PROPUESTA-FHIR.md).

## 8. Quién revisa la propuesta en el almacén

Hoy el almacén autoriza la lectura de una propuesta comparando un nombre declarado (`revisor`) con el nombre de quien lee. Con identidad autenticada, ese nombre declarado queda como el punto débil.

**D4d-7. Quien revisa es la identidad del expediente.** `revisor` pasa a ser el `fhirUser` (`Practitioner/<id>`). Leer la propuesta exige la misma autenticación SMART que aprobarla: una sola autenticación sirve para ver y para aprobar, y quien ve la propuesta es quien la aprueba. La propuesta se asigna a un `Practitioner` concreto al crearse. Un nombre escrito ya no da acceso a ninguna propuesta.

**D4d-10. El `revisor` es quien está autenticado al crear la propuesta.** Hoy quien genera la propuesta escribe un nombre. Con la 4d, el `revisor` es el `fhirUser` de la sesión SMART desde la que se genera la propuesta, porque HolonMed corre en el equipo de cada profesional. Sin sesión autenticada no se asigna revisor, y la propuesta no se crea (fallo cerrado). Asignarla a otra persona queda para más adelante.

**D4d-11. El almacén muestra solo las propuestas del paciente en contexto.** El token vale para un paciente (D4d-4), y la lectura del almacén queda atada a ese mismo paciente: quien revisa ve las propuestas que tiene asignadas para el paciente que eligió al autenticarse. Para otro paciente, abre otra sesión. Una lectura de una propuesta de otro paciente se deniega y queda auditada.

## 9. Fallo cerrado

Ante cualquiera de estos casos HolonMed se detiene, explica por qué, deja un `AuditEvent` con el motivo y **no escribe nada** en el expediente:

- Falta `HOLONMED_FHIR_EXPEDIENTE_URL`, `HOLONMED_SMART_CLIENT_ID` o `HOLONMED_SMART_REDIRECT_URI`.
- La configuración SMART del servidor no se puede leer o no admite PKCE con `S256`.
- Llega un lanzamiento desde el expediente (no admitido hasta que se añada); cuando se añada, un `iss` que no sea el expediente configurado.
- El `state` no coincide, ya se usó o caducó; el servidor devolvió un error en la autorización.
- No hay token, el token caducó o el servidor lo rechaza (401 o 403).
- La respuesta del token no cumple alguna condición de la sección 5: sin `id_token`, firma inválida, `iss`, `aud`, `exp` o `nonce` que no cuadran, sin `fhirUser`, `fhirUser` que no es `Practitioner`, `fhirUser` de otro servidor, ficha inexistente o inactiva.
- El paciente del token no es el de la propuesta.
- Quien aprueba no es quien revisa la propuesta.
- Se intenta crear una propuesta sin sesión autenticada (D4d-10).
- Se intenta leer una propuesta de un paciente distinto del de la sesión (D4d-11).
- Los scopes concedidos no cubren lo que la aprobación va a escribir.

Nunca se completa una identidad con un nombre escrito, nunca se usa otro token, y nunca se reintenta la escritura con menos controles.

## 10. Decisiones

**Resueltas:**

- **D4d-1. La identidad sale del servidor de autorización del expediente**, con SMART on FHIR (`fhirUser` → `Practitioner`). Para probar sin un expediente real se usa el entorno público de pruebas de SMART.
- **D4d-2. La escritura en el expediente se hace con el token de quien aprueba**, con permisos de esa persona. El expediente la registra como autora; `Provenance.agent.who` = su `Practitioner`. HolonMed nunca escribe solo. La firma digital (`Provenance.signature`) queda diferida.
- **D4d-3. Lanzamiento independiente primero** (sección 3). El lanzamiento desde el expediente se añade después, con los mismos controles.
- **D4d-4. Scopes de paciente** (sección 4): `patient/` para lo clínico, más `user/Practitioner.r` para la ficha de quien aprueba.
- **D4d-5. Cliente público con PKCE.** HolonMed corre en el equipo de cada profesional y no puede guardar un secreto de cliente con garantías, así que no tiene ninguno: no se autentica en el `token_endpoint` y envía su `client_id`; PKCE con `S256` protege el canje del código. El cliente confidencial con autenticación asimétrica (`private_key_jwt`) queda para si HolonMed llega a desplegarse como servidor.
- **D4d-6. Token en memoria del backend, durante la sesión de revisión** (sección 7). Sin renovación; se descarta al caducar, al cerrar la sesión, al reiniciar o tras un 401 o 403.
- **D4d-7. Quien revisa en el almacén es la identidad del expediente** (sección 8): `revisor` = `Practitioner/<id>`; leer y aprobar exigen la misma autenticación.
- **D4d-8. `PractitionerRole` como `fhirUser` se rechaza por ahora** (sección 5). Solo entra un `Practitioner`. Si un expediente real identifica a sus usuarios por rol, se añade entonces: aceptarlo solo si su `practitioner` resuelve a un `Practitioner` activo, que va en `agent.who`, con el rol anotado aparte.

- **D4d-9. `Condition.recorder` y `Condition.asserter`** son los dos el `Practitioner` de quien aprueba (sección 6). Quien lee la `Condition` ve que la afirmación es de esa persona, no de HolonMed, sin abrir el `Provenance`.

- **D4d-10. El `revisor` es quien está autenticado al crear la propuesta** (sección 8). Sin sesión autenticada, la propuesta no se crea.
- **D4d-11. El almacén muestra solo las propuestas del paciente en contexto** (sección 8). Para otro paciente, otra sesión.

Siguen diferidas, fuera de la 4d: la firma digital del `Provenance` (D4d-2), el lanzamiento desde el expediente (D4d-3), el cliente confidencial (D4d-5) y `PractitionerRole` (D4d-8).

## 11. Plan de pruebas

**Pruebas sin red (entran en los gates de CI).** Un servidor de autorización falso con `httpx.MockTransport` y un par de llaves generado en la prueba, que publica su JWKS. Casos:

- Flujo completo con un `Practitioner` activo: la transacción lleva el `Bearer` y el `Provenance` lleva `agent.who` = `Practitioner/<id>`.
- Cada fila de la sección 5 y cada caso de la sección 9, uno por prueba: cada uno debe detenerse, no enviar ninguna transacción y dejar su `AuditEvent` con el motivo.
- Ningún valor de token aparece en `AuditEvent`, en el almacén, en la base de trabajo ni en los mensajes de error y registros capturados.
- La ruta de `/api/chat` no puede llegar al flujo SMART ni a la escritura.
- Sin `HOLONMED_SMART_CLIENT_ID`, el sistema arranca y la ruta al expediente responde con fallo cerrado.
- Una propuesta creada en una sesión queda con `revisor` = el `fhirUser` de esa sesión; sin sesión, no se crea (D4d-10).
- Otra persona autenticada no puede leer ni aprobar esa propuesta, y quien revisa no puede leer una propuesta de otro paciente desde su sesión (D4d-11). Ambas lecturas denegadas quedan auditadas.

**Pruebas contra el entorno de pruebas de SMART** (manuales, marcadas aparte y fuera de CI, porque dependen de red). El lanzador público de SMART Health IT ofrece un servidor FHIR R4 con datos sintéticos, PKCE y un inicio de sesión simulado de profesional. Pasos:

1. Configurar `HOLONMED_FHIR_EXPEDIENTE_URL` con la URL base FHIR que muestra el lanzador, `HOLONMED_SMART_CLIENT_ID` con un identificador de prueba y `HOLONMED_SMART_REDIRECT_URI` con la ruta de retorno local de HolonMed.
2. Crear una propuesta sintética en el almacén para un paciente sintético del entorno.
3. Lanzar, autenticarse como un profesional sintético, elegir ese paciente y aprobar.
4. Leer en el servidor la `Condition` y el `Provenance` creados: `agent.who` y `recorder` deben ser el `Practitioner` del inicio de sesión.
5. Casos negativos: entrar como paciente (`fhirUser` = `Patient`), elegir otro paciente, quitar un scope necesario, dejar caducar el token, y cambiar el `state` a mano. Si el lanzador ofrece simular errores, usarlos también. Cada caso debe detenerse sin escribir.

El entorno de pruebas es público: lo que se escribe allí lo puede leer cualquiera. Solo se usan casos sintéticos (regla 1 de AGENTS.md).

## 12. Revisión contra AGENTS.md y PROPUESTA-FHIR.md

Lo que esta propuesta cambia o choca con lo escrito hoy, para resolver al implementarla:

1. **AGENTS.md, «Lo que todavía no es cierto».** Dice que la confirmación exige un nombre «declarado, no autenticado». Tras la 4d deja de ser cierto para la ruta del almacén al expediente, y sigue siéndolo para `/api/chat` y las rutas directas. Ese párrafo se actualiza cuando la 4d esté implementada, no antes, para que el contrato no mienta.
2. **PROPUESTA-FHIR.md, sección 3.** «Un `Provenance` nuevo con su nombre como `agent`» pasa a ser «con su `Practitioner` (`fhirUser`) como `agent`». El párrafo «Pendiente conocido» se sustituye por un enlace a esta propuesta.
3. **PROPUESTA-FHIR.md, secciones 8 y 9.** Las notas «Quien aprueba debe ser quien revisa, y su nombre es declarado» y «Fuera de alcance de la 4b: la autenticación de quien aprueba» se actualizan.
4. **`modelos.py`.** `Aprobacion.aprobado_por` (nombre escrito) desaparece o deja de venir del navegador; la identidad la pone el backend. Con D4d-7, `revisor` pasa de nombre a `Practitioner/<id>`, y el validador `_nombre` deja de aplicarse ahí.
5. **`almacen.py`.** La autorización de lectura compara nombres. Con D4d-7, compara `fhirUser` autenticados. `registrar_en_expediente` recibe la identidad autenticada en lugar de un nombre.
6. **`expediente.py`.** `recorder` y `agent.who` pasan de `display` a referencia, y se añade `asserter` (D4d-9); el cliente HTTP añade el `Bearer`; el docstring que dice «declarada, no autenticada» se actualiza.
7. **Regla 2 (credenciales).** Sin conflicto, con una condición: el `client_id` y la `redirect_uri` llegan por variable de entorno; con D4d-5 no hay secreto de cliente que guardar. Si algún día se pasa a cliente confidencial, la llave privada vivirá fuera del repositorio y el job `secretos` de CI deberá detectarla si se cuela.
8. **Regla 3 (fallo cerrado).** Sin conflicto: la sección 9 la aplica.
9. **Regla 4 (aprobación humana nombrada; la cadena que redacta sin ruta a la ejecución).** Sin conflicto: la refuerza. Requisito para la implementación: el flujo SMART y la escritura viven en rutas que `/api/chat` no alcanza.
10. **«Servicio en el borde».** Sin conflicto: el flujo vive en `api/`; las comprobaciones puras en `fhir/smart.py`, sin red, con pruebas. El núcleo (`core/`) no cambia.
11. **«Auditoría append-only, incluye lecturas».** Sin conflicto: cada autenticación, lograda o denegada, deja su `AuditEvent` en el almacén.
12. **CI: «el sistema arranca sin nada instalado».** Sin conflicto si la configuración SMART es opcional al arrancar y obligatoria solo para escribir.
13. **Dependencia nueva.** Verificar la firma del `id_token` exige una biblioteca de JWT con criptografía asimétrica. Es un cambio revisable en `backend/pyproject.toml`.
14. **`almacen.py` y `modelos.py`, creación de la propuesta.** Hoy `revisor` lo escribe quien genera la propuesta; con D4d-7 debe ser un `Practitioner/<id>`, y sale de la sesión autenticada (D4d-10). La lectura se filtra por el paciente en contexto (D4d-11): `_autorizar` compara también el paciente de la propuesta con el de la sesión.

15. **`desde_tic.py` y el flujo del tic.** Consecuencia de D4d-10: un tic que corre sin sesión SMART no deja propuesta en el almacén; su resultado sigue en la base de trabajo, como hoy. Mientras no haya configuración SMART, el almacén no recibe propuestas nuevas. No choca con AGENTS.md (es fallo cerrado), pero cambia lo que hoy hace el adaptador y conviene que se vea al revisar.

No se encontró ningún conflicto con la regla 1: esta propuesta no contiene datos identificables, y las pruebas usan datos sintéticos.
