"""SMART on FHIR para quien aprueba (docs/PROPUESTA-SMART-4d.md). Puro.

Aquí no hay red, disco ni reloj: quien llama trae la configuración del
servidor, la respuesta del token, el JWKS, la ficha del `Practitioner` y el
instante. Estas funciones sólo deciden si lo que llegó sirve, y si no sirve se
detienen con `FalloSmart`, que dice por qué.

Ningún mensaje de error lleva el valor de un token, del código de
autorización ni del `code_verifier` (regla 2 de AGENTS.md): los motivos son
frases fijas, nunca el texto de una excepción ajena.
"""

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import jwt

from .modelos import FalloCerrado

# Sección 4: exactamente esto se pide, ni más ni menos.
SCOPES_PEDIDOS: tuple[str, ...] = (
    "openid",
    "fhirUser",
    "launch/patient",
    "patient/Condition.cru",
    "patient/Observation.c",
    "patient/ServiceRequest.c",
    "patient/Communication.c",
    "patient/Provenance.c",
    "user/Practitioner.r",
)

# Algoritmos de llave pública. `none` y HS* no entran nunca: con un cliente
# público, un HS256 se firmaría con un secreto que no existe o que conoce
# cualquiera.
ALGORITMOS = frozenset({"RS256", "ES256"})
_TIPO_DE_LLAVE = {"RS256": "RSA", "ES256": "EC"}

# Un id_token recién emitido: más viejo que esto (más el margen) no es
# «razonable» para un canje que acaba de ocurrir.
EDAD_MAXIMA_IAT = 600

_ID = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")
_PERMISOS = re.compile(r"^[cruds]+$")
_NO_PROFESIONAL = frozenset({"Patient", "RelatedPerson", "Person", "PractitionerRole"})


class FalloSmart(FalloCerrado):
    """La autenticación de quien aprueba no sirve; se dice por qué."""


def base_normalizada(url: str) -> str:
    """La URL base del expediente sin barra final, para comparar."""
    return url.strip().rstrip("/")


def _b64url(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode("ascii")


# --- Descubrimiento (sección 3, paso 1) ------------------------------------


@dataclass(frozen=True)
class ConfiguracionSmart:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


def leer_configuracion(documento: Any) -> ConfiguracionSmart:
    """`.well-known/smart-configuration`, o un alto que dice qué falta."""
    if not isinstance(documento, Mapping):
        raise FalloSmart("La configuración SMART del expediente no es un objeto JSON")
    campos = {}
    for campo in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
        valor = documento.get(campo)
        if not isinstance(valor, str) or not valor.strip():
            raise FalloSmart(f"La configuración SMART del expediente no declara {campo}")
        campos[campo] = valor.strip()
    metodos = documento.get("code_challenge_methods_supported")
    if not isinstance(metodos, list) or "S256" not in metodos:
        raise FalloSmart("El servidor de autorización no admite PKCE con S256")
    return ConfiguracionSmart(**campos)


# --- Petición de autorización (sección 3, paso 2) --------------------------


@dataclass(frozen=True)
class PeticionAutorizacion:
    url: str
    state: str
    nonce: str
    code_verifier: str = field(repr=False)


def peticion_autorizacion(
    configuracion: ConfiguracionSmart,
    *,
    client_id: str,
    redirect_uri: str,
    aud: str,
    aleatorio: Callable[[int], str] = secrets.token_urlsafe,
) -> PeticionAutorizacion:
    """La URL a la que va el navegador, con state, nonce y PKCE S256."""
    state = aleatorio(32)  # 256 bits; la sección 3 pide al menos 128
    nonce = aleatorio(32)
    verifier = aleatorio(64)  # 86 caracteres, dentro de 43..128 (RFC 7636)
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    parametros = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(SCOPES_PEDIDOS),
        "state": state,
        "nonce": nonce,
        "aud": aud,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    separador = "&" if "?" in configuracion.authorization_endpoint else "?"
    url = f"{configuracion.authorization_endpoint}{separador}{urlencode(parametros)}"
    return PeticionAutorizacion(url=url, state=state, nonce=nonce, code_verifier=verifier)


def peticion_token(
    *, code: str, redirect_uri: str, client_id: str, code_verifier: str
) -> dict[str, str]:
    """El cuerpo del canje. Cliente público (D4d-5): sin secreto ni Basic."""
    return {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": code_verifier,
    }


def iguales(a: str, b: str) -> bool:
    """Comparación de tiempo constante para state y nonce."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# --- Scopes (sección 4) ----------------------------------------------------


def scopes(texto: str) -> frozenset[str]:
    return frozenset(texto.split())


def _partir(scope: str) -> tuple[str, str, str] | None:
    """'patient/Condition.cru' → ('patient', 'Condition', 'cru')."""
    contexto, barra, resto = scope.partition("/")
    if not barra or "?" in resto:
        # Un scope restringido por parámetros no cubre una escritura general.
        return None
    recurso, punto, permisos = resto.rpartition(".")
    if not punto or not recurso or not _PERMISOS.match(permisos):
        return None
    return contexto, recurso, permisos


def cubre(concedidos: Iterable[str], necesario: str) -> bool:
    """¿Algún scope concedido cubre el necesario? Sólo SMART v2."""
    if necesario in concedidos:
        return True
    pedido = _partir(necesario)
    if pedido is None:
        return False
    contexto, recurso, permisos = pedido
    for scope in concedidos:
        partes = _partir(scope)
        if partes is None:
            continue
        c, r, p = partes
        if c == contexto and r in (recurso, "*") and set(permisos) <= set(p):
            return True
    return False


def faltantes(concedidos: Iterable[str], necesarios: Iterable[str]) -> list[str]:
    concedidos = frozenset(concedidos)
    return sorted(n for n in necesarios if not cubre(concedidos, n))


# Lo que la sesión necesita siempre, apruebe lo que apruebe.
SCOPES_DE_SESION = ("openid", "fhirUser", "user/Practitioner.r")


# --- Respuesta del token (sección 5) ---------------------------------------


@dataclass(frozen=True)
class TokenComprobado:
    """La respuesta del token ya comprobada, salvo la ficha del Practitioner."""

    access_token: str = field(repr=False)
    expira: float
    scopes: frozenset[str]
    paciente: str  # 'Patient/<id>', tal como lo puso el servidor
    fhir_user: str  # absoluto: '<base>/Practitioner/<id>'
    practitioner: str  # relativo al expediente: 'Practitioner/<id>'
    iss: str
    emitido: float


def _llave(jwks: Any, cabecera: Mapping[str, Any], algoritmo: str) -> Any:
    if not isinstance(jwks, Mapping) or not isinstance(jwks.get("keys"), list):
        raise FalloSmart("El JWKS del servidor no trae llaves")
    kid = cabecera.get("kid")
    tipo = _TIPO_DE_LLAVE[algoritmo]
    candidatas = [
        k
        for k in jwks["keys"]
        if isinstance(k, Mapping)
        and k.get("kty") == tipo
        and k.get("use", "sig") == "sig"
        and k.get("alg", algoritmo) == algoritmo
        and (kid is None or k.get("kid") == kid)
    ]
    if len(candidatas) != 1:
        raise FalloSmart("Ninguna llave del JWKS corresponde a la firma del id_token")
    try:
        return jwt.PyJWK(dict(candidatas[0]), algorithm=algoritmo).key
    except jwt.PyJWTError as exc:
        raise FalloSmart("La llave del JWKS no es válida") from exc


def verificar_id_token(
    id_token: Any,
    *,
    jwks: Any,
    issuer: str,
    client_id: str,
    nonce: str,
    ahora: float,
    margen: int,
) -> dict[str, Any]:
    """Firma, emisor, destinatario, vigencia y nonce. Devuelve los claims."""
    if not isinstance(id_token, str) or not id_token:
        raise FalloSmart("La respuesta del token no trae id_token")
    try:
        cabecera = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise FalloSmart("El id_token no es un JWT") from exc
    algoritmo = cabecera.get("alg")
    if algoritmo not in ALGORITMOS:
        raise FalloSmart(
            "El id_token no está firmado con un algoritmo de llave pública "
            "(se aceptan RS256 y ES256)"
        )
    llave = _llave(jwks, cabecera, algoritmo)
    try:
        claims: dict[str, Any] = jwt.decode(
            id_token,
            key=llave,
            algorithms=[algoritmo],
            audience=client_id,
            issuer=issuer,
            # exp e iat se comprueban abajo, contra el reloj que trae quien llama.
            options={
                "require": ["iss", "aud", "exp", "iat", "sub"],
                "verify_exp": False,
                "verify_iat": False,
                "verify_nbf": False,
            },
        )
    except jwt.InvalidSignatureError as exc:
        raise FalloSmart("La firma del id_token no es válida") from exc
    except jwt.InvalidIssuerError as exc:
        raise FalloSmart("El emisor del id_token no es el del expediente") from exc
    except jwt.InvalidAudienceError as exc:
        raise FalloSmart("El id_token no está dirigido a HolonMed (aud)") from exc
    except jwt.MissingRequiredClaimError as exc:
        raise FalloSmart(f"Al id_token le falta el claim '{exc.claim}'") from exc
    except jwt.PyJWTError as exc:
        raise FalloSmart("El id_token no se pudo verificar") from exc
    aud = claims["aud"]
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != client_id:
        raise FalloSmart("El id_token tiene varios destinatarios y azp no es HolonMed")
    exp, iat = claims["exp"], claims["iat"]
    if not isinstance(exp, (int, float)) or not isinstance(iat, (int, float)):
        raise FalloSmart("exp o iat del id_token no son instantes")
    if exp <= ahora - margen:
        raise FalloSmart("El id_token caducó")
    if iat > ahora + margen or iat < ahora - EDAD_MAXIMA_IAT - margen:
        raise FalloSmart("El instante de emisión (iat) del id_token no es razonable")
    recibido = claims.get("nonce")
    if not isinstance(recibido, str) or not iguales(recibido, nonce):
        raise FalloSmart("El nonce del id_token no es el que emitió HolonMed")
    return claims


def practitioner_de(fhir_user: Any, base: str) -> tuple[str, str]:
    """(absoluto, relativo) del Practitioner de `fhirUser`, o un alto.

    El absoluto se compara con la base normalizada más '/', no por prefijo
    suelto: '<base>-otro/Practitioner/1' no es de este expediente.
    """
    if not isinstance(fhir_user, str) or not fhir_user.strip():
        raise FalloSmart("El id_token no trae fhirUser")
    valor = fhir_user.strip()
    base = base_normalizada(base)
    if "://" in valor:
        if not valor.startswith(base + "/"):
            raise FalloSmart("fhirUser apunta a otro servidor, no al expediente")
        relativo = valor[len(base) + 1 :]
    else:
        relativo = valor
    tipo, barra, id_ = relativo.partition("/")
    if tipo in _NO_PROFESIONAL or (barra and tipo != "Practitioner"):
        raise FalloSmart("Quien aprueba debe ser un profesional (Practitioner)")
    if tipo != "Practitioner" or not _ID.match(id_):
        raise FalloSmart("fhirUser no es una referencia a un Practitioner")
    return f"{base}/Practitioner/{id_}", f"Practitioner/{id_}"


def comprobar_respuesta_token(
    respuesta: Any,
    *,
    configuracion: ConfiguracionSmart,
    jwks: Any,
    base: str,
    client_id: str,
    nonce: str,
    ahora: float,
    margen: int,
) -> TokenComprobado:
    """Cada fila de la tabla de la sección 5 menos la ficha, en orden."""
    if not isinstance(respuesta, Mapping):
        raise FalloSmart("La respuesta del token no es un objeto JSON")
    tipo = respuesta.get("token_type")
    acceso = respuesta.get("access_token")
    if not isinstance(tipo, str) or tipo.casefold() != "bearer":
        raise FalloSmart("El token no es de tipo Bearer")
    if not isinstance(acceso, str) or not acceso:
        raise FalloSmart("La respuesta del token no trae access_token")
    expira_en = respuesta.get("expires_in")
    if (
        isinstance(expira_en, bool)
        or not isinstance(expira_en, (int, float))
        or expira_en <= 0
    ):
        raise FalloSmart("La respuesta del token no declara su caducidad (expires_in)")
    texto_scope = respuesta.get("scope")
    if not isinstance(texto_scope, str) or not texto_scope.strip():
        raise FalloSmart("La respuesta del token no declara los scopes concedidos")
    concedidos = scopes(texto_scope)
    falta = faltantes(concedidos, SCOPES_DE_SESION)
    if falta:
        raise FalloSmart(f"El servidor no concedió: {', '.join(falta)}")
    paciente = respuesta.get("patient")
    if not isinstance(paciente, str) or not _ID.match(paciente):
        raise FalloSmart("La respuesta del token no trae el paciente en contexto")
    claims = verificar_id_token(
        respuesta.get("id_token"),
        jwks=jwks,
        issuer=configuracion.issuer,
        client_id=client_id,
        nonce=nonce,
        ahora=ahora,
        margen=margen,
    )
    absoluto, relativo = practitioner_de(claims.get("fhirUser"), base)
    return TokenComprobado(
        access_token=acceso,
        expira=ahora + float(expira_en),
        scopes=concedidos,
        paciente=f"Patient/{paciente}",
        fhir_user=absoluto,
        practitioner=relativo,
        iss=configuracion.issuer,
        emitido=ahora,
    )


def comprobar_ficha(recurso: Any, practitioner: str) -> str:
    """La ficha del expediente: existe, es ese Practitioner y está activa.

    Devuelve el nombre que se mostrará, sacado de la ficha y de nada más.
    """
    if not isinstance(recurso, Mapping) or recurso.get("resourceType") != "Practitioner":
        raise FalloSmart("La ficha de quien aprueba no es un Practitioner")
    if f"Practitioner/{recurso.get('id')}" != practitioner:
        raise FalloSmart("La ficha devuelta es de otro Practitioner")
    if recurso.get("active") is False:
        raise FalloSmart("La ficha de quien aprueba está inactiva")
    return nombre_de_ficha(recurso) or practitioner


def nombre_de_ficha(recurso: Mapping[str, Any]) -> str | None:
    for nombre in recurso.get("name") or []:
        if not isinstance(nombre, Mapping):
            continue
        if isinstance(nombre.get("text"), str) and nombre["text"].strip():
            return str(nombre["text"]).strip()
        partes = [
            *(p for p in nombre.get("prefix") or [] if isinstance(p, str)),
            *(p for p in nombre.get("given") or [] if isinstance(p, str)),
        ]
        if isinstance(nombre.get("family"), str):
            partes.append(nombre["family"])
        if partes:
            return " ".join(partes)
    return None
