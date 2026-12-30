"""A scripted OpenID Connect provider for single sign-on tests."""

from __future__ import annotations

import base64
import hashlib
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jose import jwt

ISSUER = "https://idp.example.com/realms/main"
CLIENT_ID = "cognis"
CLIENT_SECRET = "s3cr3t/with+reserved chars"
REDIRECT_URI = "https://cognis.example.com/api/auth/oidc/callback"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _uint(value: int) -> str:
    return b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def _pem(private_key: Any) -> str:
    return private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _rsa_key(key_id: str) -> tuple[str, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = private_key.public_key().public_numbers()
    return _pem(private_key), {
        "kty": "RSA",
        "kid": key_id,
        "use": "sig",
        "n": _uint(numbers.n),
        "e": _uint(numbers.e),
    }


def _ec_key(key_id: str) -> tuple[str, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    numbers = private_key.public_key().public_numbers()
    return _pem(private_key), {
        "kty": "EC",
        "kid": key_id,
        "use": "sig",
        "crv": "P-256",
        "x": b64url(numbers.x.to_bytes(32, "big")),
        "y": b64url(numbers.y.to_bytes(32, "big")),
    }


# Key generation is the slow part of this module; the keys are public test material.
RSA_KEY_1 = _rsa_key("rsa-1")
RSA_KEY_2 = _rsa_key("rsa-2")
EC_KEY = _ec_key("ec-1")


class FakeProvider:
    """Answers discovery, JWKS, token and UserInfo requests like a provider."""

    def __init__(self, *, algorithm: str = "RS256", key: tuple[str, dict[str, Any]] = RSA_KEY_1):
        self.algorithm = algorithm
        self.private_pem, self.jwk = key
        self.keys: list[dict[str, Any]] = [self.jwk]
        self.metadata_overrides: dict[str, Any] = {}
        self.claims: dict[str, Any] = {}
        self.drop_claims: set[str] = set()
        self.nonce = ""
        self.code_challenge: str | None = None
        self.id_token_override: str | None = None
        self.token_status = 200
        self.token_error: dict[str, Any] | None = None
        self.include_access_token = True
        self.userinfo: dict[str, Any] | None = None
        self.userinfo_status = 200
        self.down = False
        self.discovery_status = 200
        self.keys_status = 200
        self.attempts = 0
        self.calls: list[str] = []
        self.token_requests: list[httpx.Request] = []

    def metadata(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/keys",
            "userinfo_endpoint": f"{ISSUER}/userinfo",
            "id_token_signing_alg_values_supported": ["RS256", "ES256", "HS256"],
            "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
        }
        document.update(self.metadata_overrides)
        return {name: value for name, value in document.items() if value is not None}

    def authorize(self, authorization_url: str) -> str:
        """Sign the person in at the provider and return the authorization code."""
        query = parse_qs(urlsplit(authorization_url).query)
        assert query["response_type"] == ["code"]
        assert query["code_challenge_method"] == ["S256"]
        self.nonce = query["nonce"][0]
        self.code_challenge = query["code_challenge"][0]
        return "code-1"

    def id_token(self) -> str:
        if self.id_token_override is not None:
            return self.id_token_override
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": "subject-1",
            "iat": now,
            "exp": now + 300,
            "nonce": self.nonce,
            "email": "Ada@Example.com",
            "email_verified": True,
            "name": "Ada Lovelace",
        }
        claims.update(self.claims)
        for name in self.drop_claims:
            claims.pop(name, None)
        return jwt.encode(
            claims, self.private_pem, algorithm=self.algorithm, headers={"kid": self.jwk["kid"]}
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.attempts += 1
        if self.down:
            raise httpx.ConnectError("provider is down", request=request)
        path = request.url.path.removeprefix("/realms/main")
        self.calls.append(path)
        if path == "/.well-known/openid-configuration":
            return httpx.Response(self.discovery_status, json=self.metadata())
        if path == "/keys":
            return httpx.Response(self.keys_status, json={"keys": self.keys})
        if path == "/token":
            self.token_requests.append(request)
            if self.token_error is not None:
                return httpx.Response(self.token_status, json=self.token_error)
            form = parse_qs(request.content.decode())
            if self.code_challenge is not None and self.code_challenge != b64url(
                hashlib.sha256(form["code_verifier"][0].encode()).digest()
            ):
                # The code was not requested by whoever presents it.
                return httpx.Response(400, json={"error": "invalid_grant"})
            payload: dict[str, Any] = {"token_type": "Bearer", "id_token": self.id_token()}
            if self.include_access_token:
                payload["access_token"] = "access-1"
            return httpx.Response(self.token_status, json=payload)
        if path == "/userinfo":
            assert request.headers["authorization"] == "Bearer access-1"
            return httpx.Response(self.userinfo_status, json=self.userinfo or {})
        return httpx.Response(404, json={"error": "not_found"})
