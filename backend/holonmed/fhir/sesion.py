"""La sesión de revisión: quién está autenticado y su token, sólo en memoria.

D4d-6: el token vive en la memoria de este proceso mientras dura la sesión de
revisión. No se escribe en disco, ni en la base de trabajo, ni en el almacén,
ni en la auditoría, ni en registros o errores, y nunca llega al navegador: el
navegador sólo lleva un id aleatorio en una cookie, que no es el token. La
sesión se descarta al caducar el token, al cerrarla, tras un 401 o 403 del
expediente, y al reiniciar HolonMed (no hay nada que sobreviva).

Por eso HolonMed corre en un solo proceso: con varios, una petición caería en
otro proceso sin sesión y se denegaría.
"""

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .modelos import FalloCerrado, Revisor
from .smart import (
    ConfiguracionSmart,
    FalloSmart,
    PeticionAutorizacion,
    TokenComprobado,
    iguales,
)

# Lo que dura una autorización a medio hacer (state, nonce, code_verifier).
TTL_AUTORIZACION = 300.0


def _id() -> str:
    return secrets.token_urlsafe(32)


class SesionRevision:
    """Una persona autenticada, para un paciente, hasta que caduque su token."""

    __slots__ = (
        "id",
        "csrf",
        "revisor",
        "iss",
        "client_id",
        "scopes",
        "autenticada",
        "expira",
        "_token",
    )

    def __init__(
        self,
        *,
        revisor: Revisor,
        iss: str,
        client_id: str,
        scopes: frozenset[str],
        autenticada: float,
        expira: float,
        token: str,
    ):
        self.id = _id()
        self.csrf = _id()
        self.revisor = revisor
        self.iss = iss
        self.client_id = client_id
        self.scopes = scopes
        self.autenticada = autenticada
        self.expira = expira
        self._token: str | None = token

    def vigente(self, ahora: float) -> bool:
        return self._token is not None and ahora < self.expira

    def token(self, ahora: float) -> str:
        """El token, sólo para la cabecera Authorization hacia el expediente."""
        if self._token is None:
            raise FalloCerrado("La sesión de revisión se cerró: vuelva a autenticarse")
        if ahora >= self.expira:
            self._token = None
            raise FalloCerrado("El token de la sesión caducó: vuelva a autenticarse")
        return self._token

    def descartar(self) -> None:
        self._token = None

    def __repr__(self) -> str:
        return (
            f"SesionRevision({self.revisor.fhir_user}, {self.revisor.paciente}, "
            f"expira={self.expira:.0f})"
        )

    def __reduce__(self) -> Any:
        raise TypeError("Una sesión de revisión no se serializa: lleva un token")


@dataclass(frozen=True)
class AutorizacionPendiente:
    navegador: str = field(repr=False)
    state: str = field(repr=False)
    nonce: str = field(repr=False)
    code_verifier: str = field(repr=False)
    configuracion: ConfiguracionSmart
    creada: float


class RegistroSesiones:
    """Las autorizaciones en curso y las sesiones abiertas de este proceso."""

    def __init__(self, reloj: Callable[[], float] = time.time):
        self._reloj = reloj
        self._candado = threading.Lock()
        self._pendientes: dict[str, AutorizacionPendiente] = {}
        self._sesiones: dict[str, SesionRevision] = {}

    def ahora(self) -> float:
        return self._reloj()

    # --- Autorización en curso -----------------------------------------------

    def nueva_autorizacion(
        self, peticion: PeticionAutorizacion, configuracion: ConfiguracionSmart
    ) -> str:
        """Guarda state, nonce y verifier; devuelve el id del navegador."""
        navegador = _id()
        ahora = self.ahora()
        with self._candado:
            self._purgar(ahora)
            self._pendientes[peticion.state] = AutorizacionPendiente(
                navegador=navegador,
                state=peticion.state,
                nonce=peticion.nonce,
                code_verifier=peticion.code_verifier,
                configuracion=configuracion,
                creada=ahora,
            )
        return navegador

    def consumir_autorizacion(
        self, state: str | None, navegador: str | None
    ) -> AutorizacionPendiente:
        """El state se usa una sola vez: se retira aunque no cuadre."""
        ahora = self.ahora()
        with self._candado:
            pendiente = self._pendientes.pop(state, None) if state else None
            self._purgar(ahora)
        if pendiente is None:
            raise FalloSmart("El state no es uno que HolonMed emitió, o ya se usó")
        if ahora - pendiente.creada > TTL_AUTORIZACION:
            raise FalloSmart("La autorización caducó: vuelva a empezar")
        if not navegador or not iguales(navegador, pendiente.navegador):
            raise FalloSmart("El retorno llegó a otro navegador que el que empezó")
        return pendiente

    # --- Sesiones --------------------------------------------------------------

    def abrir(
        self, token: TokenComprobado, *, nombre: str, client_id: str
    ) -> SesionRevision:
        sesion = SesionRevision(
            revisor=Revisor(
                fhir_user=token.fhir_user,
                practitioner=token.practitioner,
                nombre=nombre,
                paciente=token.paciente,
            ),
            iss=token.iss,
            client_id=client_id,
            scopes=token.scopes,
            autenticada=token.emitido,
            expira=token.expira,
            token=token.access_token,
        )
        with self._candado:
            self._sesiones[sesion.id] = sesion
        return sesion

    def obtener(self, id_: str | None) -> SesionRevision | None:
        """La sesión vigente de ese id, o nada. Las caducadas se olvidan."""
        if not id_:
            return None
        ahora = self.ahora()
        with self._candado:
            self._purgar(ahora)
            return self._sesiones.get(id_)

    def cerrar(self, id_: str | None) -> SesionRevision | None:
        if not id_:
            return None
        with self._candado:
            sesion = self._sesiones.pop(id_, None)
        if sesion is not None:
            sesion.descartar()
        return sesion

    def _purgar(self, ahora: float) -> None:
        for sid in [s for s, v in self._sesiones.items() if not v.vigente(ahora)]:
            self._sesiones.pop(sid).descartar()
        for st in [
            s for s, p in self._pendientes.items() if ahora - p.creada > TTL_AUTORIZACION
        ]:
            del self._pendientes[st]
