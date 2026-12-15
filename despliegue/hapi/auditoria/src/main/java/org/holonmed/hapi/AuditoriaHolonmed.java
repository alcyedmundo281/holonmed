package org.holonmed.hapi;

import ca.uhn.fhir.interceptor.api.Hook;
import ca.uhn.fhir.interceptor.api.Interceptor;
import ca.uhn.fhir.interceptor.api.Pointcut;
import ca.uhn.fhir.jpa.api.dao.DaoRegistry;
import ca.uhn.fhir.rest.api.RestOperationTypeEnum;
import ca.uhn.fhir.rest.api.server.RequestDetails;
import ca.uhn.fhir.rest.api.server.SystemRequestDetails;
import ca.uhn.fhir.rest.server.exceptions.BaseServerResponseException;
import ca.uhn.fhir.rest.server.exceptions.ForbiddenOperationException;
import ca.uhn.fhir.rest.server.exceptions.InternalErrorException;
import ca.uhn.fhir.rest.server.servlet.ServletRequestDetails;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.TreeSet;
import org.hl7.fhir.instance.model.api.IBaseResource;
import org.hl7.fhir.r4.model.AuditEvent;
import org.hl7.fhir.r4.model.Bundle;
import org.hl7.fhir.r4.model.Coding;
import org.hl7.fhir.r4.model.Reference;
import org.hl7.fhir.r4.model.Resource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;

/**
 * Auditoría append-only del servidor FHIR de trabajo.
 *
 * <p>Cada petición REST, lectura o escritura, lograda o fallida, deja un {@code AuditEvent} en el
 * mismo servidor. Es el requisito de AGENTS.md («quién hizo y quién vio qué, incluye lecturas»)
 * llevado al expediente de trabajo seudonimizado.
 *
 * <p>Tres reglas, las tres en código y no por convención:
 *
 * <ol>
 *   <li>Los {@code AuditEvent} sólo los crea este interceptor. Por REST no se crean ni se
 *       modifican, y ningún recurso se borra.
 *   <li>Fallo cerrado en las lecturas: si el registro de una lectura no se puede guardar, la
 *       respuesta no sale. En una escritura los datos ya están confirmados cuando se audita; si el
 *       registro falla, quien escribe recibe un error y lo tiene que ver.
 *   <li>Se registran los <em>nombres</em> de los parámetros de búsqueda, no sus valores: un
 *       pseudónimo o un código buscado no queda escrito, igual que en el registro de Robotina.
 * </ol>
 *
 * <p>Quién: mientras no haya inicio de sesión (Keycloak u otro), el agente es «sin identidad
 * autenticada» y la dirección de red. No se lee ninguna cabecera que el cliente pueda inventar.
 */
@Component
@Interceptor
public class AuditoriaHolonmed {

  static final String SIN_IDENTIDAD = "(sin identidad autenticada)";
  static final String OBSERVADOR = "HAPI FHIR de trabajo (HolonMed)";
  static final String SISTEMA_TIPO = "http://terminology.hl7.org/CodeSystem/audit-event-type";
  static final String SISTEMA_INTERACCION = "http://hl7.org/fhir/restful-interaction";
  static final String SISTEMA_ETIQUETA = "https://powersemiotics.com/fhir/holonmed/CodeSystem/holonmed";
  static final String ETIQUETA = "audit";

  @Autowired private DaoRegistry daoRegistry;

  // --- Lo que se registra -------------------------------------------------

  @Hook(Pointcut.SERVER_OUTGOING_RESPONSE)
  public void respuesta(RequestDetails peticion, IBaseResource respuesta) {
    if (!seAudita(peticion)) {
      return;
    }
    guardar(evento(peticion, entidades(respuesta), true, null));
  }

  @Hook(Pointcut.SERVER_HANDLE_EXCEPTION)
  public boolean excepcion(RequestDetails peticion, BaseServerResponseException error) {
    if (seAudita(peticion)) {
      // Un fallo también se registra: una lectura denegada es justo lo que hay que poder ver.
      guardar(evento(peticion, List.of(), false, error.getStatusCode() + " " + error.getMessage()));
    }
    return true;
  }

  // --- Lo que no se permite -----------------------------------------------

  @Hook(Pointcut.STORAGE_PRESTORAGE_RESOURCE_CREATED)
  public void antesDeCrear(IBaseResource recurso, RequestDetails peticion) {
    if (esAuditoria(recurso) && !(peticion instanceof SystemRequestDetails)) {
      throw new ForbiddenOperationException("AuditEvent sólo lo escribe el servidor");
    }
  }

  @Hook(Pointcut.STORAGE_PRESTORAGE_RESOURCE_UPDATED)
  public void antesDeActualizar(IBaseResource anterior, IBaseResource nuevo) {
    if (esAuditoria(anterior) || esAuditoria(nuevo)) {
      throw new ForbiddenOperationException("La auditoría es append-only");
    }
  }

  /**
   * En el servidor de trabajo no se borra nada, tampoco la auditoría. Un paciente que sale del
   * censo no desaparece: la hoja cierra su Encounter, y así queda cuándo salió.
   */
  @Hook(Pointcut.STORAGE_PRESTORAGE_RESOURCE_DELETED)
  public void antesDeBorrar(IBaseResource recurso) {
    throw new ForbiddenOperationException(
        esAuditoria(recurso)
            ? "La auditoría es append-only"
            : "En el servidor de trabajo no se borra: un paciente que sale del censo cierra su Encounter");
  }

  // --- Construcción ---------------------------------------------------------

  static boolean seAudita(RequestDetails peticion) {
    if (peticion == null || peticion instanceof SystemRequestDetails) {
      return false;
    }
    // El CapabilityStatement es público y no toca datos.
    return peticion.getRestOperationType() != RestOperationTypeEnum.METADATA;
  }

  static boolean esAuditoria(IBaseResource recurso) {
    return recurso != null && "AuditEvent".equals(recurso.fhirType());
  }

  static String accion(RestOperationTypeEnum op) {
    if (op == null) {
      return "E";
    }
    return switch (op) {
      case READ, VREAD, SEARCH_TYPE, SEARCH_SYSTEM, HISTORY_INSTANCE, HISTORY_TYPE,
          HISTORY_SYSTEM, GET_PAGE -> "R";
      case CREATE -> "C";
      case UPDATE, PATCH -> "U";
      case DELETE -> "D";
      default -> "E";
    };
  }

  static List<String> entidades(IBaseResource respuesta) {
    List<String> refs = new ArrayList<>();
    if (respuesta instanceof Bundle bundle) {
      for (Bundle.BundleEntryComponent e : bundle.getEntry()) {
        if (e.hasResource() && e.getResource().hasIdElement()) {
          refs.add(sinVersion(e.getResource()));
        } else if (e.hasResponse() && e.getResponse().hasLocation()) {
          refs.add(sinHistoria(e.getResponse().getLocation()));
        }
      }
    } else if (respuesta instanceof Resource r && r.hasIdElement()) {
      refs.add(sinVersion(r));
    }
    return refs;
  }

  static String sinVersion(Resource r) {
    return r.fhirType() + "/" + r.getIdElement().getIdPart();
  }

  static String sinHistoria(String location) {
    int i = location.indexOf("/_history");
    return i < 0 ? location : location.substring(0, i);
  }

  AuditEvent evento(RequestDetails peticion, List<String> refs, boolean exito, String motivo) {
    RestOperationTypeEnum op = peticion.getRestOperationType();
    AuditEvent ev = new AuditEvent();
    ev.getMeta().addTag(SISTEMA_ETIQUETA, ETIQUETA, null);
    ev.setType(new Coding(SISTEMA_TIPO, "rest", "RESTful Operation"));
    ev.addSubtype(new Coding(SISTEMA_INTERACCION, op == null ? "operation" : op.getCode(), null));
    ev.setAction(AuditEvent.AuditEventAction.fromCode(accion(op)));
    ev.setRecorded(new Date());
    ev.setOutcome(exito ? AuditEvent.AuditEventOutcome._0 : AuditEvent.AuditEventOutcome._4);
    if (motivo != null) {
      ev.setOutcomeDesc(motivo);
    }

    AuditEvent.AuditEventAgentComponent agente = ev.addAgent();
    agente.setRequestor(true);
    agente.setWho(new Reference().setDisplay(SIN_IDENTIDAD));
    agente.setName(SIN_IDENTIDAD);
    if (peticion instanceof ServletRequestDetails s && s.getServletRequest() != null) {
      agente.getNetwork()
          .setAddress(s.getServletRequest().getRemoteAddr())
          .setType(AuditEvent.AuditEventAgentNetworkType._2);
    }
    ev.getSource().setObserver(new Reference().setDisplay(OBSERVADOR));

    // Sobre qué tipo y con qué parámetros (sólo nombres).
    AuditEvent.AuditEventEntityComponent consulta = ev.addEntity();
    String tipo = peticion.getResourceName();
    consulta.setName(tipo == null ? "(sistema)" : tipo);
    TreeSet<String> nombres = new TreeSet<>(peticion.getParameters().keySet());
    if (!nombres.isEmpty()) {
      consulta.addDetail().setType("parametros").setValue(
          new org.hl7.fhir.r4.model.StringType(String.join(",", nombres)));
    }
    for (String ref : refs) {
      ev.addEntity().setWhat(new Reference(ref));
    }
    return ev;
  }

  void guardar(AuditEvent ev) {
    try {
      daoRegistry.getResourceDao(AuditEvent.class).create(ev, new SystemRequestDetails());
    } catch (RuntimeException e) {
      // Fallo cerrado: sin registro no sale la respuesta.
      throw new InternalErrorException("No se pudo registrar la auditoría; la respuesta no se entrega", e);
    }
  }
}
