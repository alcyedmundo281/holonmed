"""URL canónicas y sistemas de codificación (decisión D2 de la propuesta).

Las URL bajo `CANONICA` todavía no resuelven: hay que publicarlas, o
redirigirlas al repositorio, antes de que un consumidor externo las necesite.
"""

from .modelos import FalloCerrado

CANONICA = "https://powersemiotics.com/fhir/holonmed"

CS_ACOPLAMIENTO = f"{CANONICA}/CodeSystem/coupling-coefficient"
CODIGO_ACOPLAMIENTO = "coupling-coefficient"
CS_CATEGORIA = f"{CANONICA}/CodeSystem/observation-category"
CATEGORIA_ANALITICA = "analytic-derived"
CS_VOCABULARIO = f"{CANONICA}/CodeSystem/vocabulario"
CS_REGLA = f"{CANONICA}/CodeSystem/regla-transicion"
CS_METODO = f"{CANONICA}/CodeSystem/metodo"
CS_ETIQUETA = f"{CANONICA}/CodeSystem/etiqueta"

# Una extensión compleja por elemento de `basis` (decisión D4).
EXT_LR = f"{CANONICA}/StructureDefinition/likelihood-ratio"
EXT_ESTADO_PROPUESTO = f"{CANONICA}/StructureDefinition/proposed-verification-status"
EXT_REGLA = f"{CANONICA}/StructureDefinition/transition-rule"
EXT_PROTOCOLO = f"{CANONICA}/StructureDefinition/source-protocol"

# Identificador con el que el expediente cita una propuesta del almacén, que
# no puede resolver por referencia.
ID_ALMACEN = f"{CANONICA}/almacen"

# Etiquetas de `meta.tag`.
ETIQUETA_PROPUESTA = "propuesta-holonmed"
ETIQUETA_TEXTO_LIBRE = "texto-libre-no-confiable"
ETIQUETA_AUDITORIA = "auditoria-almacen"

SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"
UCUM = "http://unitsofmeasure.org"

_SISTEMAS = {
    "holonmed": CS_VOCABULARIO,
    "snomed": SNOMED,
    "loinc": LOINC,
    "hpo": "http://purl.obolibrary.org/obo/hp.owl",
    "icd10": "http://hl7.org/fhir/sid/icd-10",
    "icd10cm": "http://hl7.org/fhir/sid/icd-10-cm",
}

VERIFICACION = "http://terminology.hl7.org/CodeSystem/condition-ver-status"
CLINICO = "http://terminology.hl7.org/CodeSystem/condition-clinical"
CATEGORIA_CONDICION = "http://terminology.hl7.org/CodeSystem/condition-category"
TIPO_AUDITORIA = "http://terminology.hl7.org/CodeSystem/audit-event-type"
INTERACCION = "http://hl7.org/fhir/restful-interaction"
PARTICIPACION = "http://terminology.hl7.org/CodeSystem/provenance-participant-type"
ROL_AUDITORIA = "http://terminology.hl7.org/CodeSystem/extra-security-role-type"


def uri_de_sistema(nombre: str) -> str:
    """La URI FHIR de un sistema de HolonMed. Desconocido: se detiene.

    Se admite también una URI ya resuelta de las que conoce, para que un dato
    que viene de otro recurso FHIR no tenga que traducirse de vuelta.
    """
    clave = nombre.strip().lower()
    if clave in _SISTEMAS:
        return _SISTEMAS[clave]
    if nombre in _SISTEMAS.values() or nombre in (CS_ACOPLAMIENTO, CS_REGLA):
        return nombre
    raise FalloCerrado(
        f"El sistema de codificación '{nombre}' no tiene URI FHIR declarada; "
        "no se aproxima con otro."
    )
