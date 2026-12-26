"""¿Se puede decir que el modelo local está conectado?

Función pura: recibe lo que se observó en el servidor de modelos y devuelve
uno de cuatro estados. La regla que importa es que `conectado` exige haber
leído la lista de modelos y haber encontrado en ella todos los configurados.
Cualquier otra cosa —no responder, responder algo ilegible— cae en un estado
distinto, nunca en el verde.

`conectado` significa que el servidor responde y ofrece los modelos. No
certifica que estén cargados en memoria ni que vayan a generar bien: LM
Studio, por ejemplo, puede listar modelos que cargará al primer uso.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

EstadoModelo = Literal["conectado", "falta_modelo", "sin_conexion", "sin_comprobar"]


@dataclass(frozen=True)
class DiagnosticoModelo:
    estado: EstadoModelo
    #: Modelos configurados que el servidor no ofrece. Vacío cuando no se
    #: pudo leer la lista: no saber qué hay no es saber que falta.
    faltantes: list[str]


def diagnosticar_modelo(
    *,
    responde: bool,
    modelos: list[str] | None,
    requeridos: Iterable[str],
) -> DiagnosticoModelo:
    """`modelos` es `None` si no se pudo leer la lista.

    El identificador de un modelo es opaco: se compara tal cual.
    """
    if not responde:
        return DiagnosticoModelo("sin_conexion", [])
    if modelos is None:
        return DiagnosticoModelo("sin_comprobar", [])

    faltantes = sorted(set(requeridos) - set(modelos))
    return DiagnosticoModelo("falta_modelo" if faltantes else "conectado", faltantes)
