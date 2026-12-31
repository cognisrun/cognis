"""What two instances say to each other when a person signs in to one with the other.

The person has an account on both (docs/specs/08-federation.md, section 16.2). A is the
instance where they sign in, K is their home. It is the authorization code flow of OpenID
Connect, reduced to one use:

1. A sends the browser to ``AUTHORIZE_PATH`` on K (:class:`AuthorizationRequest`).
2. K asks the person and sends the browser back to ``CALLBACK_PATH`` on A
   (:class:`AuthorizationResponse`).
3. A posts the code to ``TOKEN_PATH`` on K (:class:`CodeExchange`) and gets an ID token.

Everything here comes from a browser or another instance, so parsing refuses whatever A and
K do not write themselves. The errors never quote it.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qsl, urlencode

from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin
from cognis.core.federation.wire import encode_base64url

# The browser opens the first two. They are below /api/, because the web app's service
# worker answers other paths itself, also in releases that do not know them yet.
AUTHORIZE_PATH: Final = "/api/auth/home-login/authorize"
CALLBACK_PATH: Final = "/api/auth/home-login/callback"
TOKEN_PATH: Final = "/federation/v1/login/token"

# Types of the two tokens. Neither can stand in for the other or for a request token.
CLIENT_TOKEN_TYPE: Final = "cognis-login-client+jwt"
ID_TOKEN_TYPE: Final = "cognis-login-id+jwt"

CODE_LIFETIME_SECONDS: Final = 60
MAX_EXCHANGE_BYTES: Final = 8 * 1024
MAX_ANSWER_BYTES: Final = 16 * 1024

_ASSERTION_URN: Final = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
_SECRET = re.compile(r"[A-Za-z0-9_-]{43,128}")
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
_MAX_FIELDS = 16


def new_secret() -> str:
    """Return 256 random bits for a code, a state, a nonce or a PKCE verifier."""
    return secrets.token_urlsafe(32)


def code_challenge(verifier: str) -> str:
    """Return the S256 challenge of a PKCE verifier (RFC 7636)."""
    return encode_base64url(hashlib.sha256(verifier.encode("ascii")).digest())


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """A asks K who the person in this browser is."""

    client: InstanceOrigin
    state: str
    nonce: str
    challenge: str

    def url(self, home: InstanceOrigin) -> str:
        """Return the address on the home instance that the browser opens."""
        query = urlencode(
            {
                "response_type": "code",
                "scope": "openid",
                "client_id": self.client,
                "redirect_uri": f"{self.client}{CALLBACK_PATH}",
                "state": self.state,
                "nonce": self.nonce,
                "code_challenge": self.challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{home}{AUTHORIZE_PATH}?{query}"

    @classmethod
    def parse(cls, query: bytes) -> AuthorizationRequest:
        """Read what A sent, or raise ``ValueError``.

        The answer can only go to ``CALLBACK_PATH`` on the origin that is the client, so
        there is no redirect address to choose.
        """
        fields = _fields(query)
        client = canonicalize_origin(fields["client_id"])
        if (
            fields["client_id"] != client
            or fields["redirect_uri"] != f"{client}{CALLBACK_PATH}"
            or fields["response_type"] != "code"
            or fields["scope"] != "openid"
            or fields["code_challenge_method"] != "S256"
        ):
            raise ValueError("The sign-in request is not supported")
        return cls(
            client=client,
            state=_matching(_SECRET, fields["state"]),
            nonce=_matching(_SECRET, fields["nonce"]),
            challenge=_matching(_CHALLENGE, fields["code_challenge"]),
        )


@dataclass(frozen=True, slots=True)
class AuthorizationResponse:
    """What the browser brings back from K: a code, or that the person refused."""

    # Who answers (RFC 9207). A compares it with whom it asked.
    issuer: InstanceOrigin
    state: str
    # None when the person refused.
    code: str | None

    def url(self, client: InstanceOrigin) -> str:
        """Return the address on A that the browser opens."""
        outcome = {"error": "access_denied"} if self.code is None else {"code": self.code}
        query = urlencode({**outcome, "state": self.state, "iss": self.issuer})
        return f"{client}{CALLBACK_PATH}?{query}"

    @classmethod
    def parse(cls, query: bytes) -> AuthorizationResponse:
        """Read what the browser brought, or raise ``ValueError``."""
        fields = _fields(query)
        code = fields.get("code")
        if (code is None) == ("error" not in fields):
            raise ValueError("Neither a code nor an error, or both")
        return cls(
            issuer=canonicalize_origin(fields["iss"]),
            state=_matching(_SECRET, fields["state"]),
            code=None if code is None else _matching(_SECRET, code),
        )


@dataclass(frozen=True, slots=True)
class CodeExchange:
    """A redeems a code on K. ``assertion`` proves that it is A (``private_key_jwt``)."""

    code: str
    verifier: str
    redirect_uri: str
    assertion: str

    def body(self) -> bytes:
        """Return the form that is posted."""
        return urlencode(
            {
                "grant_type": "authorization_code",
                "code": self.code,
                "code_verifier": self.verifier,
                "redirect_uri": self.redirect_uri,
                "client_assertion_type": _ASSERTION_URN,
                "client_assertion": self.assertion,
            }
        ).encode("ascii")

    @classmethod
    def parse(cls, body: bytes) -> CodeExchange:
        """Read the form, or raise ``ValueError``."""
        fields = _fields(body)
        if (
            fields["grant_type"] != "authorization_code"
            or fields["client_assertion_type"] != _ASSERTION_URN
        ):
            raise ValueError("The exchange is not supported")
        return cls(
            code=_matching(_SECRET, fields["code"]),
            verifier=_matching(_SECRET, fields["code_verifier"]),
            redirect_uri=fields["redirect_uri"],
            assertion=fields["client_assertion"],
        )


def _fields(data: bytes) -> _Fields:
    """Read form fields. A repeated one is refused, because readers disagree which counts."""
    pairs = parse_qsl(
        data.decode("ascii"),
        keep_blank_values=True,
        strict_parsing=True,
        errors="strict",
        max_num_fields=_MAX_FIELDS,
    )
    fields = _Fields(pairs)
    if len(fields) != len(pairs):
        raise ValueError("A field is repeated")
    return fields


class _Fields(dict[str, str]):
    def __missing__(self, name: str) -> str:
        # Only names that this module asks for, never what was sent.
        raise ValueError(f"The field {name} is missing")


def _matching(pattern: re.Pattern[str], value: str) -> str:
    if pattern.fullmatch(value) is None:
        raise ValueError("A field has an unexpected form")
    return value
