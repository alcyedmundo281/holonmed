# Pruebas manuales de la fase 4d contra el entorno público de SMART

**Fuera de CI.** Dependen de la red y de un servicio de terceros. Las pruebas sin red de la sección 11 de [PROPUESTA-SMART-4d.md](PROPUESTA-SMART-4d.md) sí entran en los gates: `tests/test_smart.py`, `tests/test_sesion_smart.py`, `tests/test_rutas_smart.py`, `tests/test_smart_seccion11.py` y la parte de escritura de `tests/test_fhir.py`.

**Solo datos sintéticos.** El entorno de pruebas es público: lo que se escribe allí lo puede leer cualquiera. Se usan los pacientes y profesionales sintéticos que ofrece el propio lanzador, nunca un caso real (regla 1 de AGENTS.md).

## Preparación

1. Abrir el lanzador público de SMART Health IT (`https://launch.smarthealthit.org`) y elegir:
   - tipo de lanzamiento: lanzamiento independiente de profesional (*Provider Standalone Launch*), versión FHIR R4;
   - un paciente sintético y un profesional sintético;
   - autenticación simulada y PKCE activos.
2. Copiar la URL base FHIR que muestra el lanzador.
3. En `backend/.env` (ignorado por git; nada de esto se versiona):

   ```
   HOLONMED_FHIR_EXPEDIENTE_URL=<URL base FHIR del lanzador>
   HOLONMED_SMART_CLIENT_ID=holonmed-prueba
   HOLONMED_SMART_REDIRECT_URI=http://localhost:8000/api/smart/retorno
   HOLONMED_FHIR_ALMACEN_PATH=<una ruta desechable, p. ej. /tmp/almacen-prueba.db>
   ```

4. Arrancar con `python -m holonmed.cli serve`, que corre en un solo proceso. Con varios procesos las rutas SMART se niegan.

## Flujo logrado

1. Abrir `http://localhost:8000/api/smart/inicio` en el navegador, autenticarse como el profesional sintético y elegir el paciente sintético.
2. El retorno devuelve la sesión: `fhirUser`, nombre de la ficha, paciente y caducidad. No debe aparecer ningún token.
3. Crear una propuesta sintética en el almacén para ese paciente, desde una consola de Python con el `Revisor` de la sesión (`propuesta_desde_tic` y `AlmacenFHIR.guardar`). Hoy ninguna ruta crea propuestas: la ruta que lo haga queda para cuando exista el enlace entre el id local del paciente y el del expediente.
4. `GET /api/fhir/propuestas` y `GET /api/fhir/propuestas/{id}`.
5. `POST /api/fhir/propuestas/{id}/aprobar` con la cabecera `X-HolonMed-CSRF` que dio `/api/smart/sesion`, y el cuerpo `{"acciones": [...]}`.
6. Leer en el servidor la `Condition` y el `Provenance` creados. `Condition.recorder`, `Condition.asserter` y `Provenance.agent.who` deben ser el `Practitioner` del inicio de sesión.

## Casos negativos

Cada uno debe detenerse sin escribir y dejar su `AuditEvent` en el almacén:

- Entrar como paciente (`fhirUser` = `Patient`).
- Elegir otro paciente que el de la propuesta.
- Quitar un scope necesario en el lanzador (por ejemplo `patient/ServiceRequest.c`) y aprobar una propuesta que nombre un `ServiceRequest`.
- Dejar caducar el token y aprobar.
- Cambiar el `state` a mano en la URL de retorno.
- Si el lanzador ofrece simular errores de autorización, usarlos también.

Al terminar, borrar el almacén desechable. Lo escrito en el servidor público es sintético y se pierde cuando el entorno se reinicia.
