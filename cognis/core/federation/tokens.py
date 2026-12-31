"""Tokens between instances: signer and verifier (spec section 6.3).

Most of them prove one request. The sign-in with the home instance has two further kinds
(spec section 16.2), which prove who signed them in the same way.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final, Literal, Protocol

from cryptography.hazmat.primitives.asymmetric import ec
from jose import JWSError, jws, jwt
from jose.backends.cryptography_backend import CryptographyECKey
from prometheus_client import Counter

from cognis.core.federation.identity import (
    FederatedHandle,
    InstanceOrigin,
    InvalidIdentityError,
    canonicalize_origin,
    origin_authority,
    parse_handle,
)
from cognis.core.federation.keys import KEY_ID_PATTERN
from cognis.core.federation.local import LocalInstance
from cognis.core.federation.wire import decode_base64url, encode_base64url, load_json_object
from cognis.logging import get_logger

logger = get_logger(__name__)

ALGORITHM: Final = "ES256"
# Other tokens signed with the federation key have another type, so none of them can
# stand in for a request token.
TOKEN_TYPE: Final = "cognis-federation+jwt"
TOKEN_LIFETIME_SECONDS: Final = 60
CLOCK_SKEW_SECONDS: Final = 30
MAX_TARGET_LENGTH: Final = 4096
_MAX_AUTHORIZATION_BYTES: Final = 8192

# The instance itself as the acting principal, not a person on it.
INSTANCE_SUBJECT: Final = "instance"
Subject = FederatedHandle | Literal["instance"]

# Unix time in seconds.
Clock = Callable[[], float]
# "Is federation active toward this origin": mode, trust and block lists.
PolicyCheck = Callable[[InstanceOrigin], Awaitable[bool]]

_KEY_ID = re.compile(KEY_ID_PATTERN)
_TOKEN_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
_DIGITS = re.compile(rb"[0-9]{1,18}")
# Visible ASCII without the fragment separator, which never reaches a server, and
# without the two characters that JSON escaping would double.
_TARGET = re.compile(r"/[!$-\[\]-~]*")
_REQUEST_CLAIMS = ("sub", "jti", "htm", "htu", "bsh")

INBOUND_REQUESTS = Counter(
    "cognis_federation_inbound_requests_total",
    "Requests from other instances by verification outcome",
    ["outcome"],
)


class RefusalReason(StrEnum):
    """Why a request was refused. For logs and metrics only, never for the caller."""

    MALFORMED_REQUEST = "malformed_request"
    BODY_TOO_LARGE = "body_too_large"
    MALFORMED_TOKEN = "malformed_token"
    UNSUPPORTED_ALGORITHM = "unsupported_algorithm"
    WRONG_TOKEN_TYPE = "wrong_token_type"
    INVALID_ISSUER = "invalid_issuer"
    ISSUER_NOT_ALLOWED = "issuer_not_allowed"
    DISCOVERY_FAILED = "discovery_failed"
    DISCOVERY_RECENTLY_FAILED = "discovery_recently_failed"
    FETCH_INTERVAL = "fetch_interval"
    CLIENT_FETCH_BUDGET = "client_fetch_budget"
    FETCH_CAPACITY = "fetch_capacity"
    UNKNOWN_KEY = "unknown_key"
    INVALID_SIGNATURE = "invalid_signature"
    WRONG_AUDIENCE = "wrong_audience"
    INVALID_LIFETIME = "invalid_lifetime"
    NOT_YET_VALID = "not_yet_valid"
    EXPIRED = "expired"
    METHOD_MISMATCH = "method_mismatch"
    TARGET_MISMATCH = "target_mismatch"
    BODY_MISMATCH = "body_mismatch"
    INVALID_SUBJECT = "invalid_subject"
    INSTANCE_SUBJECT_NOT_ALLOWED = "instance_subject_not_allowed"
    FOREIGN_SUBJECT = "foreign_subject"


class FederationAuthError(Exception):
    """A request from another instance was refused.

    Every refusal is identical and carries no reason, so a response built from it
    cannot reveal the block list, the key state or the failed check.
    """

    def __init__(self) -> None:
        super().__init__("Unauthorized")


class KeyUnavailableError(Exception):
    """The issuer's key could not be obtained. Internal to verification."""

    def __init__(self, reason: RefusalReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class IssuerKey:
    """A key of the instance that a token names as its issuer."""

    public_key: ec.EllipticCurvePublicKey
    # Awaited once a request signed with this key is verified.
    confirm: Callable[[], Awaitable[None]]


class VerificationKeySource(Protocol):
    """Where the verifier finds the keys of the instance that issued a token."""

    async def resolve(self, origin: InstanceOrigin, kid: str, *, client_ip: str) -> IssuerKey:
        """Return the origin's own key ``kid``, or raise :class:`KeyUnavailableError`.

        The token is not verified yet, so ``client_ip`` pays for any fetch.
        """
        ...


@dataclass(frozen=True, slots=True)
class InboundRequest:
    """The parts of an ASGI request that a token binds, exactly as received."""

    method: str
    raw_path: bytes
    query_string: bytes
    headers: Sequence[tuple[bytes, bytes]]
    client_ip: str
    body: AsyncIterable[bytes]


@dataclass(frozen=True, slots=True)
class VerifiedRequest:
    """A request whose sender is proven. It is not yet authorized for anything."""

    issuer: InstanceOrigin
    subject: Subject
    token_id: str
    # The bytes the signature covers; endpoints must not read the request again.
    body: bytes


@dataclass(frozen=True, slots=True)
class ProvenToken:
    """A token that ``issuer`` signed for this instance just now. Its claims prove nothing yet."""

    issuer: InstanceOrigin
    claims: Mapping[str, str]


class RequestSigner:
    """Signs this instance's requests to other instances, and its tokens for them."""

    def __init__(self, local: LocalInstance, *, clock: Clock = time.time) -> None:
        self._local = local
        self._clock = clock

    async def refresh(self) -> None:
        """Take over the key that signs now. Await it right before :meth:`sign`."""
        await self._local.refresh()

    def sign(
        self,
        *,
        audience: InstanceOrigin,
        subject: Subject,
        method: str,
        target: str,
        body: bytes,
    ) -> str:
        """Return a token for one request.

        ``target`` is the raw path and query exactly as they will be sent. Raises
        ``ValueError`` for a request that no receiver could verify.
        """
        origin = self._local.origin
        check_request_target(target)
        if audience == origin:
            raise ValueError("An instance does not federate with itself")
        if isinstance(subject, FederatedHandle) and subject.host != origin_authority(origin):
            raise ValueError("The subject is not a person on this instance")
        return self._encode(
            TOKEN_TYPE,
            audience,
            {"sub": str(subject), "htm": method, "htu": target, "bsh": _body_hash(body)},
        )

    async def sign_token(
        self, token_type: str, *, audience: InstanceOrigin, claims: Mapping[str, str]
    ) -> str:
        """Return a token of another type, which lives as long as a request token.

        The rotation of the key relies on that lifetime (spec section 6.2).
        """
        if token_type == TOKEN_TYPE:
            raise ValueError("Request tokens are signed for one request")
        await self.refresh()
        return self._encode(token_type, audience, claims)

    def _encode(self, token_type: str, audience: InstanceOrigin, claims: Mapping[str, str]) -> str:
        issued_at = int(self._clock())
        key_set = self._local.key_set
        token: str = jwt.encode(
            {
                **claims,
                "iss": self._local.origin,
                "aud": audience,
                "iat": issued_at,
                "exp": issued_at + TOKEN_LIFETIME_SECONDS,
                "jti": secrets.token_urlsafe(16),
            },
            CryptographyECKey(key_set.active_private_key, ALGORITHM),
            algorithm=ALGORITHM,
            headers={"typ": token_type, "kid": key_set.active_kid},
        )
        return token


class RequestVerifier:
    """Verifies requests from other instances, in the order the spec requires."""

    def __init__(
        self,
        *,
        origin: InstanceOrigin,
        is_active_toward: PolicyCheck,
        keys: VerificationKeySource,
        clock: Clock = time.time,
    ) -> None:
        self._origin = origin
        self._is_active_toward = is_active_toward
        self._keys = keys
        self._clock = clock

    async def verify(
        self,
        request: InboundRequest,
        *,
        max_body_bytes: int,
        allow_instance_subject: bool = False,
    ) -> VerifiedRequest:
        """Return the proven sender and body, or raise :class:`FederationAuthError`.

        Only the events, profile and directory endpoints may set ``allow_instance_subject``.
        """
        return await self._reported(self._verify(request, max_body_bytes, allow_instance_subject))

    async def verify_token(
        self,
        token: str,
        *,
        token_type: str,
        claims: Sequence[str],
        client_ip: str,
        is_accepted: PolicyCheck | None = None,
    ) -> ProvenToken:
        """Prove who signed a token of another type, or raise :class:`FederationAuthError`.

        ``claims`` names the string claims that it must have. ``is_accepted`` decides about
        its issuer, by default whether federation is active toward it. It is not counted:
        strangers cause it, and the public counters would tell them whom an instance trusts.
        """
        return await self._reported(
            self._verify_token(token, token_type, claims, is_accepted, client_ip), counted=False
        )

    async def _reported[T](self, verification: Awaitable[T], *, counted: bool = True) -> T:
        """Count and log how a verification ended, and make every refusal look the same."""
        refusal: _Refusal | None = None
        try:
            verified = await verification
        except _Refusal as exc:
            refusal = exc
        # Raised outside the handler, so the error has no context that names the reason.
        if refusal is not None:
            if counted:
                INBOUND_REQUESTS.labels(outcome=refusal.reason.value).inc()
            logger.info(
                "Refused a request from another instance",
                extra={
                    "extra_data": {
                        "reason": refusal.reason.value,
                        "claimed_instance": refusal.claimed_issuer,
                    }
                },
            )
            raise FederationAuthError
        if counted:
            INBOUND_REQUESTS.labels(outcome="verified").inc()
        return verified

    async def _verify(
        self, request: InboundRequest, max_body_bytes: int, allow_instance_subject: bool
    ) -> VerifiedRequest:
        # 1. Cap the body. It is read in step 5, once the sender is proven.
        declared = _single_header(request, b"content-length")
        if declared is not None:
            if _DIGITS.fullmatch(declared) is None:
                raise _Refusal(RefusalReason.MALFORMED_REQUEST)
            if int(declared) > max_body_bytes:
                raise _Refusal(RefusalReason.BODY_TOO_LARGE)

        # 2. Parse without trusting; stop here when federation is not active.
        token = _parse_token(_bearer_token(request), TOKEN_TYPE, _REQUEST_CLAIMS)
        claims = token.claims
        if not claims["htu"].isascii():
            raise _Refusal(RefusalReason.MALFORMED_TOKEN)
        issuer, key = await self._prove(token, self._is_active_toward, request.client_ip)

        # 5. The token covers exactly this request.
        if claims["htm"] != request.method:
            raise _Refusal(RefusalReason.METHOD_MISMATCH, issuer)
        if claims["htu"].encode() != _raw_target(request):
            raise _Refusal(RefusalReason.TARGET_MISMATCH, issuer)
        body = await read_body(request.body, max_body_bytes)
        if body is None:
            raise _Refusal(RefusalReason.BODY_TOO_LARGE, issuer)
        if claims["bsh"] != _body_hash(body):
            raise _Refusal(RefusalReason.BODY_MISMATCH, issuer)

        # 6. An instance speaks only for itself and its own people.
        subject = _parse_subject(claims["sub"], issuer, allow_instance_subject)

        await key.confirm()
        return VerifiedRequest(issuer=issuer, subject=subject, token_id=claims["jti"], body=body)

    async def _verify_token(
        self,
        value: str,
        token_type: str,
        claims: Sequence[str],
        is_accepted: PolicyCheck | None,
        client_ip: str,
    ) -> ProvenToken:
        if len(value) > _MAX_AUTHORIZATION_BYTES:
            raise _Refusal(RefusalReason.MALFORMED_TOKEN)
        token = _parse_token(value, token_type, ("jti", *claims))
        issuer, key = await self._prove(token, is_accepted or self._is_active_toward, client_ip)
        await key.confirm()
        return ProvenToken(issuer, token.claims)

    async def _prove(
        self, token: _ParsedToken, is_accepted: PolicyCheck, client_ip: str
    ) -> tuple[InstanceOrigin, IssuerKey]:
        """Check who signed the token, for whom and when: steps 2 to 4 of every verification."""
        try:
            issuer = canonicalize_origin(token.claims["iss"])
        except InvalidIdentityError:
            raise _Refusal(RefusalReason.INVALID_ISSUER) from None
        if issuer == self._origin or not await is_accepted(issuer):
            raise _Refusal(RefusalReason.ISSUER_NOT_ALLOWED, issuer)

        # 3. Only the issuer's own keys can verify the token.
        try:
            key = await self._keys.resolve(issuer, token.kid, client_ip=client_ip)
        except KeyUnavailableError as exc:
            raise _Refusal(exc.reason, issuer) from None

        # 4. Signature, audience and time. The claims are checked here because the
        # JWT library accepts a missing ``aud`` and never refuses a future ``iat``.
        try:
            jws.verify(
                token.encoded,
                CryptographyECKey(key.public_key, ALGORITHM),
                algorithms=[ALGORITHM],
            )
        except JWSError:
            raise _Refusal(RefusalReason.INVALID_SIGNATURE, issuer) from None
        if not self._is_own_origin(token.claims["aud"]):
            raise _Refusal(RefusalReason.WRONG_AUDIENCE, issuer)
        if not 0 < token.exp - token.iat <= TOKEN_LIFETIME_SECONDS:
            raise _Refusal(RefusalReason.INVALID_LIFETIME, issuer)
        now = self._clock()
        if token.iat > now + CLOCK_SKEW_SECONDS:
            raise _Refusal(RefusalReason.NOT_YET_VALID, issuer)
        if token.exp <= now - CLOCK_SKEW_SECONDS:
            raise _Refusal(RefusalReason.EXPIRED, issuer)
        return issuer, key

    def _is_own_origin(self, audience: str) -> bool:
        try:
            return canonicalize_origin(audience) == self._origin
        except InvalidIdentityError:
            return False


def check_request_target(target: str) -> None:
    """Raise ``ValueError`` for a raw path and query that cannot be signed.

    ASGI servers do not report the lone ``?`` of an empty query, so a receiver
    could not rebuild such a target.
    """
    path, separator, query = target.partition("?")
    if (
        len(target) > MAX_TARGET_LENGTH
        or _TARGET.fullmatch(target) is None
        or (separator and not query)
    ):
        raise ValueError(f"The request target cannot be signed: {path[:64]!r}")


class _Refusal(Exception):
    def __init__(self, reason: RefusalReason, claimed_issuer: InstanceOrigin | None = None) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.claimed_issuer = claimed_issuer


@dataclass(frozen=True, slots=True)
class _ParsedToken:
    """A well-formed token of the expected type. Nothing in it is verified yet."""

    encoded: str
    kid: str
    claims: Mapping[str, str]
    iat: int
    exp: int


def _single_header(request: InboundRequest, name: bytes) -> bytes | None:
    values = [value for key, value in request.headers if key.lower() == name]
    if len(values) > 1:
        raise _Refusal(RefusalReason.MALFORMED_REQUEST)
    return values[0] if values else None


def _bearer_token(request: InboundRequest) -> str:
    value = _single_header(request, b"authorization")
    if value is None or len(value) > _MAX_AUTHORIZATION_BYTES or not value.isascii():
        raise _Refusal(RefusalReason.MALFORMED_REQUEST)
    scheme, _, token = value.decode("ascii").partition(" ")
    if scheme.lower() != "bearer":
        raise _Refusal(RefusalReason.MALFORMED_REQUEST)
    return token


def _parse_token(token: str, token_type: str, names: Sequence[str]) -> _ParsedToken:
    """Read a token that is not verified yet. ``names`` are its claims besides iss and aud."""
    try:
        encoded_header, encoded_claims, signature = token.split(".")
        header = load_json_object(decode_base64url(encoded_header))
        members = load_json_object(decode_base64url(encoded_claims))
        decode_base64url(signature)
    except ValueError:
        raise _Refusal(RefusalReason.MALFORMED_TOKEN) from None
    if header.get("alg") != ALGORITHM:
        raise _Refusal(RefusalReason.UNSUPPORTED_ALGORITHM)
    if header.get("typ") != token_type:
        raise _Refusal(RefusalReason.WRONG_TOKEN_TYPE)
    kid = header.get("kid")
    # No critical extension is supported, and one must not be ignored (RFC 7515).
    if "crit" in header or not isinstance(kid, str) or _KEY_ID.fullmatch(kid) is None:
        raise _Refusal(RefusalReason.MALFORMED_TOKEN)
    claims = {name: _claim(members, name, str) for name in ("iss", "aud", *names)}
    if _TOKEN_ID.fullmatch(claims["jti"]) is None:
        raise _Refusal(RefusalReason.MALFORMED_TOKEN)
    return _ParsedToken(
        token, kid, claims, _claim(members, "iat", int), _claim(members, "exp", int)
    )


def _claim(members: dict[str, Any], name: str, kind: type) -> Any:
    value = members.get(name)
    # An exact type check: bool is an int, and a list ``aud`` is not supported.
    if type(value) is not kind:
        raise _Refusal(RefusalReason.MALFORMED_TOKEN)
    return value


def _raw_target(request: InboundRequest) -> bytes:
    if not request.query_string:
        return request.raw_path
    return request.raw_path + b"?" + request.query_string


async def read_body(chunks: AsyncIterable[bytes], limit: int) -> bytes | None:
    """Read the body, or return None once it exceeds the limit."""
    body = bytearray()
    async for chunk in chunks:
        if len(body) + len(chunk) > limit:
            return None
        body += chunk
    return bytes(body)


def _body_hash(body: bytes) -> str:
    return encode_base64url(hashlib.sha256(body).digest())


def _parse_subject(value: str, issuer: InstanceOrigin, allow_instance: bool) -> Subject:
    if value == INSTANCE_SUBJECT:
        if not allow_instance:
            raise _Refusal(RefusalReason.INSTANCE_SUBJECT_NOT_ALLOWED, issuer)
        return INSTANCE_SUBJECT
    try:
        if not value.startswith("@"):
            raise InvalidIdentityError("The subject is not a handle")
        handle = parse_handle(value)
    except InvalidIdentityError:
        raise _Refusal(RefusalReason.INVALID_SUBJECT, issuer) from None
    if handle.host != origin_authority(issuer):
        raise _Refusal(RefusalReason.FOREIGN_SUBJECT, issuer)
    return handle
