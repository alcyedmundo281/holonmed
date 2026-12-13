"""Un servidor de autorización SMART y un expediente FHIR de mentira.

Todo es sintético y sin red: las llaves se generan en cada prueba (nunca se
versiona una llave privada) y el servidor es un `httpx.MockTransport`.
"""

import json
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

BASE = "https://expediente.invalid/fhir"
EMISOR = "https://expediente.invalid/auth"
CLIENTE = "holonmed-prueba"
RETORNO = "http://localhost:8000/api/smart/retorno"
PACIENTE = "sintetico-1"
PRACTITIONER = "pr-1"
TOKEN = "TOKEN-SINTETICO-a1b2c3d4e5f6"
CODIGO = "CODIGO-SINTETICO-0f9e8d7c"


class Llaves:
    def __init__(self) -> None:
        self.rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.ec = ec.generate_private_key(ec.SECP256R1())

    def jwks(self) -> dict[str, Any]:
        r = json.loads(RSAAlgorithm.to_jwk(self.rsa.public_key()))
        r.update(kid="rsa-1", use="sig", alg="RS256")
        e = json.loads(ECAlgorithm.to_jwk(self.ec.public_key()))
        e.update(kid="ec-1", use="sig", alg="ES256")
        return {"keys": [r, e]}

    def firmar(self, claims: dict[str, Any], alg: str = "RS256", **cabecera) -> str:
        if alg == "RS256":
            llave: Any = self.rsa
            cabecera.setdefault("kid", "rsa-1")
        elif alg == "ES256":
            llave = self.ec
            cabecera.setdefault("kid", "ec-1")
        else:
            llave = "secreto-compartido-de-prueba-con-longitud-suficiente"
        return jwt.encode(claims, llave, algorithm=alg, headers=cabecera)


def configuracion() -> dict[str, Any]:
    return {
        "issuer": EMISOR,
        "authorization_endpoint": f"{EMISOR}/authorize",
        "token_endpoint": f"{EMISOR}/token",
        "jwks_uri": f"{EMISOR}/jwks",
        "code_challenge_methods_supported": ["S256"],
        "capabilities": [
            "launch-standalone",
            "client-public",
            "context-standalone-patient",
            "sso-openid-connect",
            "permission-v2",
        ],
    }


SCOPES_CONCEDIDOS = (
    "openid fhirUser launch/patient patient/Condition.cru patient/Observation.c "
    "patient/ServiceRequest.c patient/Communication.c patient/Provenance.c "
    "user/Practitioner.r"
)


def claims(nonce_emitido: str, ahora: float | None = None, **cambios) -> dict[str, Any]:
    ahora = time.time() if ahora is None else ahora
    nonce = nonce_emitido
    base = {
        "iss": EMISOR,
        "sub": "usuario-sintetico",
        "aud": CLIENTE,
        "exp": int(ahora) + 300,
        "iat": int(ahora),
        "nonce": nonce,
        "fhirUser": f"{BASE}/Practitioner/{PRACTITIONER}",
    }
    base.update(cambios)
    return {k: v for k, v in base.items() if v is not None}


def respuesta_token(
    llaves: Llaves, nonce: str, *, alg: str = "RS256", claims_extra=None, **cambios
) -> dict[str, Any]:
    cuerpo: dict[str, Any] = {
        "token_type": "Bearer",
        "access_token": TOKEN,
        "expires_in": 3600,
        "scope": SCOPES_CONCEDIDOS,
        "patient": PACIENTE,
        "id_token": llaves.firmar(claims(nonce, **(claims_extra or {})), alg=alg),
    }
    cuerpo.update(cambios)
    return {k: v for k, v in cuerpo.items() if v is not None}


def ficha(id_: str = PRACTITIONER, activa: bool | None = True) -> dict[str, Any]:
    recurso: dict[str, Any] = {
        "resourceType": "Practitioner",
        "id": id_,
        "name": [{"prefix": ["Dra."], "given": ["Sintética"], "family": "Uno"}],
    }
    if activa is not None:
        recurso["active"] = activa
    return recurso


class Expediente:
    """Servidor de autorización y servidor FHIR a la vez, con perillas.

    Guarda cada petición. `token_extra` cambia la respuesta del token y
    `claims_extra` los claims del id_token; `alg` cambia la firma.
    """

    def __init__(self) -> None:
        self.llaves = Llaves()
        self.peticiones: list[httpx.Request] = []
        self.config: dict[str, Any] | None = configuracion()
        self.token_extra: dict[str, Any] = {}
        self.claims_extra: dict[str, Any] = {}
        self.alg = "RS256"
        self.ficha: dict[str, Any] | None = ficha()
        self.ficha_status = 200
        self.condicion: dict[str, Any] | None = None
        self.transaccion_status = 200
        self.nonces: list[str] = []

    @property
    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def autorizar(self, url_autorizacion: str) -> dict[str, str]:
        """Lo que haría el navegador: 'iniciar sesión' y volver con code y state."""
        q = parse_qs(urlparse(url_autorizacion).query)
        self.nonces.append(q["nonce"][0])
        return {"code": CODIGO, "state": q["state"][0]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.peticiones.append(request)
        url = str(request.url)
        if url == f"{BASE}/.well-known/smart-configuration":
            if self.config is None:
                return httpx.Response(404)
            return httpx.Response(200, json=self.config)
        if url == f"{EMISOR}/jwks":
            return httpx.Response(200, json=self.llaves.jwks())
        if url == f"{EMISOR}/token":
            form = parse_qs(request.content.decode())
            if form.get("code") != [CODIGO]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            cuerpo = respuesta_token(
                self.llaves,
                self.nonces[-1],
                alg=self.alg,
                claims_extra=self.claims_extra,
            )
            cuerpo.update(self.token_extra)
            return httpx.Response(
                200, json={k: v for k, v in cuerpo.items() if v is not None}
            )
        if url.startswith(f"{BASE}/Practitioner/"):
            if self.ficha is None:
                return httpx.Response(404)
            return httpx.Response(self.ficha_status, json=self.ficha)
        if url.startswith(f"{BASE}/Condition/") and request.method == "GET":
            if self.condicion is None:
                return httpx.Response(404)
            return httpx.Response(200, json=self.condicion)
        if url.rstrip("/") == BASE and request.method == "POST":
            if self.transaccion_status != 200:
                return httpx.Response(self.transaccion_status)
            bundle = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "resourceType": "Bundle",
                    "type": "transaction-response",
                    "entry": [
                        {
                            "response": {
                                "status": "201 Created",
                                "location": (
                                    f"{e['request']['url'].split('/')[0]}/"
                                    f"{uuid.uuid4().hex[:8]}/_history/1"
                                ),
                            }
                        }
                        for e in bundle["entry"]
                    ],
                },
            )
        return httpx.Response(404)

    def transacciones(self) -> list[httpx.Request]:
        return [
            r
            for r in self.peticiones
            if r.method == "POST" and str(r.url).rstrip("/") == BASE
        ]
