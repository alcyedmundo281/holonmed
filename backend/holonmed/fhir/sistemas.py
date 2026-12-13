"""URL canónicas y sistemas de codificación (decisión D2 de la propuesta).

Cada URL de recurso de este módulo tiene su CodeSystem o StructureDefinition en
`fhir/` del repositorio, y deben coincidir: un recurso que cite una URL sin
definición no valida contra los perfiles. Hasta que `fhir/` se publique y el
sitio redirija las URL, no resuelven fuera del repositorio.
"""

from .modelos import FalloCerrado

CANONICA = "https://powersemiotics.com/fhir/holonmed"

# Un solo CodeSystem para los códigos propios: Φ, su categoría, el método, las
# reglas de la sección 3 y las etiquetas. Los nombres separados dicen para qué
# se usa cada código.
CS_HOLONMED = f"{CANONICA}/CodeSystem/holonmed"
CS_ACOPLAMIENTO = CS_HOLONMED
CODIGO_ACOPLAMIENTO = "coupling-coefficient"
CS_CATEGORIA = CS_HOLONMED
CATEGORIA_ANALITICA = "analytic-derived"
CS_REGLA = CS_HOLONMED
CS_METODO = CS_HOLONMED
CS_ETIQUETA = CS_HOLONMED
# Los códigos HM: del vocabulario controlado.
CS_VOCABULARIO = f"{CANONICA}/CodeSystem/holonmed-vocabulary"

# Una extensión compleja por elemento de `basis` que tenga LR (decisión D4).
EXT_LR = f"{CANONICA}/StructureDefinition/holonmed-applied-likelihood-ratio"
EXT_ESTADO_PROPUESTO = (
    f"{CANONICA}/StructureDefinition/holonmed-proposed-verification-status"
)
EXT_REGLA = f"{CANONICA}/StructureDefinition/holonmed-transition-rule"
EXT_PROTOCOLO = f"{CANONICA}/StructureDefinition/holonmed-source-protocol"

# Perfiles de las salidas.
PERFIL_RIESGO = f"{CANONICA}/StructureDefinition/holonmed-risk-assessment"
PERFIL_PHI = f"{CANONICA}/StructureDefinition/holonmed-coupling-coefficient"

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
# DICOM 110114 «User Authentication»: el tipo de AuditEvent de un inicio de sesión.
TIPO_DICOM = "http://dicom.nema.org/resources/ontology/DCM"
AUTENTICACION_USUARIO = "110114"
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
    if nombre in _SISTEMAS.values() or nombre == CS_HOLONMED:
        return nombre
    raise FalloCerrado(
        f"El sistema de codificación '{nombre}' no tiene URI FHIR declarada; "
        "no se aproxima con otro."
    )
