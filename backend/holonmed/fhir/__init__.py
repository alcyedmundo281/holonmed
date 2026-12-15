"""Adaptador FHIR R4 de HolonMed (docs/PROPUESTA-FHIR.md, fase 4a).

Tres piezas, separadas a propósito:

* `recursos` traduce una `Propuesta` a recursos FHIR. Es puro: sin red, sin
  disco y sin reloj; el instante llega como dato.
* `almacen` guarda esos recursos en el almacén FHIR propio de HolonMed, que no
  es el expediente. Es append-only y registra con `AuditEvent` cada escritura
  y cada lectura, también las denegadas.
* `expediente` es la única ruta hacia el expediente, y sólo se recorre con una
  `Aprobacion` nombrada. Sin URL configurada no escribe nada.
* `importar` lee un Bundle `collection` de censo y lo escribe en la base
  local, sin el pipeline. No es la ruta al expediente.

Cualquier dato ausente, código que no resuelve o recurso que no valida
detiene el adaptador con `FalloCerrado`, que dice por qué.
"""

from .modelos import (
    AccionPropuesta,
    Aprobacion,
    Codigo,
    Evidencia,
    FalloCerrado,
    Phi,
    Propuesta,
)

__all__ = [
    "AccionPropuesta",
    "Aprobacion",
    "Codigo",
    "Evidencia",
    "FalloCerrado",
    "Phi",
    "Propuesta",
]
