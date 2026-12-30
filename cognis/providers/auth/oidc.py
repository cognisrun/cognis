"""OpenID Connect relying-party client for single sign-on.

Owned state: the provider's metadata and signing keys, cached in memory and
fetched again when they expire. The client keeps nothing per sign-in: the caller
carries ``state``, ``nonce`` and the PKCE verifier between the two requests, so
any controller replica can finish a sign-in another one started.

External side effects: HTTPS requests to the configured provider (discovery,
JWKS, token, UserInfo). The token request is never retried, because an
authorization code is single-use.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Literal
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit

import httpx
from jose import ExpiredSignatureError, JWSError, JWTError, jws, jwt

from cognis import json_codec as json
from cognis.config import oidc_url_allowed
from cognis.logging import get_logger
from cognis.models.config import ProviderHealth

logger = get_logger(__name__)

# Asymmetric signatures only: a shared-secret algorithm would let anyone who
# knows the client secret mint an ID token.
ID_TOKEN_ALGORITHMS: Final[tuple[str, ...]] = (
    "RS256",
    "RS384",
    "RS512",
    "ES256",
    "ES384",
    "ES512",
)
_KEY_TYPE_BY_FAMILY: Final[dict[str, str]] = {"RS": "RSA", "ES": "EC"}
_METADATA_TTL_SECONDS: Final = 3600.0
_JWKS_TTL_SECONDS: Final = 3600.0
# After a failed refresh, and between two refreshes forced by an unknown key ID.
_RETRY_COOLDOWN_SECONDS: Final = 60.0
# After a failure with nothing cached: a provider that is down is asked this
# often, not once per sign-in attempt.
_FAILURE_COOLDOWN_SECONDS: Final = 5.0
_HTTP_TIMEOUT_SECONDS: Final = 10.0
_MAX_RESPONSE_BYTES: Final = 1024 * 1024
_MAX_SIGNING_KEYS: Final = 64
_CLOCK_LEEWAY_SECONDS: Final = 60
_MAX_SUBJECT_LENGTH: Final = 255
_MAX_EMAIL_LENGTH: Final = 320
_MAX_NAME_LENGTH: Final = 200


OidcErrorCode = Literal["unavailable", "provider_denied", "expired"]


class OidcError(Exception):
    """A single sign-on step failed.

    ``code`` is the reason the login page shows. ``reason`` is a content-free
    label for logs and diagnostics.
    """

    def __init__(self, code: OidcErrorCode, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class OidcClientSettings:
    """The registration of Cognis at one provider."""

    issuer: str
    client_id: str
    client_secret: str
    scopes: tuple[str, ...]
    redirect_uri: str


@dataclass(frozen=True)
class OidcAuthorizationRequest:
    """Where to send the browser, and what the callback must present again."""

    url: str
    state: str
    nonce: str
    code_verifier: str


@dataclass(frozen=True)
class OidcIdentity:
    """The validated identity of the person who signed in at the provider."""

    issuer: str
    subject: str
    email: str | None
    email_verified: bool
    name: str | None


@dataclass(frozen=True)
class _ProviderMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None
    id_token_algorithms: tuple[str, ...]
    token_auth_methods: tuple[str, ...]


@dataclass(frozen=True)
class _TokenResponse:
    id_token: str
    access_token: str | None


class OidcClient:
    """Authorization-code client (with PKCE) for one OpenID Connect provider."""

    def __init__(
        self,
        settings: OidcClientSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        # Redirects are never followed: every endpoint is requested exactly as the
        # provider published it.
        self._http = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(_HTTP_TIMEOUT_SECONDS),
            follow_redirects=False,
            headers={"Accept": "application/json"},
        )
        self._lock = asyncio.Lock()
        self._metadata: _ProviderMetadata | None = None
        self._metadata_valid_until = 0.0
        self._metadata_retry_at = 0.0
        self._metadata_error: str | None = None
        self._keys: tuple[dict[str, Any], ...] = ()
        self._keys_valid_until = 0.0
        self._keys_retry_at = 0.0
        self._keys_error: str | None = None

    @property
    def issuer(self) -> str:
        """The configured issuer, which every response must name."""
        return self._settings.issuer

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._http.aclose()

    async def health(self) -> ProviderHealth:
        """Report the last metadata or key fetch outcome without contacting the provider."""
        error = self._metadata_error or self._keys_error
        if error is not None:
            return ProviderHealth(name="sso", status="unhealthy", error=error)
        if self._metadata is None:
            return ProviderHealth(name="sso", status="unknown")
        return ProviderHealth(name="sso", status="healthy")

    async def authorization_request(self) -> OidcAuthorizationRequest:
        """Build the redirect to the provider with fresh state, nonce and PKCE values."""
        metadata = await self._provider_metadata()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        url = _with_query(
            metadata.authorization_endpoint,
            {
                "response_type": "code",
                "client_id": self._settings.client_id,
                "redirect_uri": self._settings.redirect_uri,
                "scope": " ".join(self._settings.scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        return OidcAuthorizationRequest(
            url=url, state=state, nonce=nonce, code_verifier=code_verifier
        )

    async def authenticate(self, *, code: str, code_verifier: str, nonce: str) -> OidcIdentity:
        """Exchange an authorization code and return the validated identity."""
        metadata = await self._provider_metadata()
        tokens = await self._exchange_code(metadata, code=code, code_verifier=code_verifier)
        claims = await self._validate_id_token(metadata, tokens, nonce=nonce)
        subject = str(claims["sub"])
        email, email_verified, name = _profile_claims(claims)
        if email is None and metadata.userinfo_endpoint and tokens.access_token:
            profile = await self._userinfo(
                metadata.userinfo_endpoint, tokens.access_token, subject=subject
            )
            email, email_verified, userinfo_name = _profile_claims(profile)
            name = name or userinfo_name
        return OidcIdentity(
            issuer=metadata.issuer,
            subject=subject,
            email=email,
            email_verified=email_verified,
            name=name,
        )

    async def _provider_metadata(self) -> _ProviderMetadata:
        cached = self._metadata
        if cached is not None and self._monotonic() < self._metadata_valid_until:
            return cached
        async with self._lock:
            cached = self._metadata
            now = self._monotonic()
            if cached is not None and now < self._metadata_valid_until:
                return cached
            if cached is None and now < self._metadata_retry_at:
                raise OidcError("unavailable", self._metadata_error or "discovery_failed")
            try:
                metadata = await self._discover()
            except OidcError as exc:
                self._metadata_error = exc.reason
                if cached is None:
                    self._metadata_retry_at = self._monotonic() + _FAILURE_COOLDOWN_SECONDS
                    raise
                # A provider that answered before keeps working through a failed
                # refresh of its discovery document.
                self._metadata_valid_until = self._monotonic() + _RETRY_COOLDOWN_SECONDS
                logger.warning(
                    "sso: provider metadata refresh failed, keeping the cached copy",
                    extra={"extra_data": {"reason": exc.reason}},
                )
                return cached
            self._metadata = metadata
            self._metadata_valid_until = self._monotonic() + _METADATA_TTL_SECONDS
            self._metadata_error = None
            return metadata

    async def _discover(self) -> _ProviderMetadata:
        issuer = self._settings.issuer
        status, document = await self._request_json(
            "GET", issuer.rstrip("/") + "/.well-known/openid-configuration", what="discovery"
        )
        if status != 200 or not isinstance(document, dict):
            raise OidcError("unavailable", "discovery_failed")
        if document.get("issuer") != issuer:
            # The issuer is deployment configuration, not user data.
            logger.warning(
                "sso: the provider reports another issuer than COGNIS_OIDC_ISSUER",
                extra={"extra_data": {"reported_issuer": repr(document.get("issuer"))[:200]}},
            )
            raise OidcError("unavailable", "discovery_issuer_mismatch")
        endpoints: dict[str, str] = {}
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = document.get(name)
            if not isinstance(value, str) or not oidc_url_allowed(value, allow_query=True):
                raise OidcError("unavailable", "discovery_endpoint_invalid")
            endpoints[name] = value
        userinfo = document.get("userinfo_endpoint")
        if not isinstance(userinfo, str) or not oidc_url_allowed(userinfo, allow_query=True):
            userinfo = None
        advertised = document.get("id_token_signing_alg_values_supported")
        algorithms = (
            tuple(name for name in ID_TOKEN_ALGORITHMS if name in advertised)
            if isinstance(advertised, list)
            else ID_TOKEN_ALGORITHMS
        )
        if not algorithms:
            raise OidcError("unavailable", "discovery_no_supported_algorithm")
        methods = document.get("token_endpoint_auth_methods_supported")
        return _ProviderMetadata(
            issuer=issuer,
            authorization_endpoint=endpoints["authorization_endpoint"],
            token_endpoint=endpoints["token_endpoint"],
            jwks_uri=endpoints["jwks_uri"],
            userinfo_endpoint=userinfo,
            id_token_algorithms=algorithms,
            # RFC 8414: client_secret_basic is the default when none is listed.
            token_auth_methods=(
                tuple(method for method in methods if isinstance(method, str))
                if isinstance(methods, list)
                else ("client_secret_basic",)
            ),
        )

    async def _exchange_code(
        self, metadata: _ProviderMetadata, *, code: str, code_verifier: str
    ) -> _TokenResponse:
        settings = self._settings
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.redirect_uri,
            "code_verifier": code_verifier,
        }
        headers: dict[str, str] = {}
        if not settings.client_secret:
            form["client_id"] = settings.client_id
        elif "client_secret_basic" in metadata.token_auth_methods:
            # RFC 6749 section 2.3.1: both parts are form-encoded before base64.
            pair = f"{quote_plus(settings.client_id)}:{quote_plus(settings.client_secret)}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode("ascii")
        elif "client_secret_post" in metadata.token_auth_methods:
            form["client_id"] = settings.client_id
            form["client_secret"] = settings.client_secret
        else:
            raise OidcError("unavailable", "token_auth_method_unsupported")
        status, payload = await self._request_json(
            "POST", metadata.token_endpoint, what="token", data=form, headers=headers
        )
        if status != 200:
            error = payload.get("error") if isinstance(payload, dict) else None
            if error == "invalid_grant":
                # The code was used already or is too old: the person starts again.
                raise OidcError("expired", "token_invalid_grant")
            if error == "access_denied":
                raise OidcError("provider_denied", "token_access_denied")
            logger.warning(
                "sso: the token endpoint rejected the code exchange",
                extra={
                    "extra_data": {"status_code": status, "oauth_error": _oauth_error_label(error)}
                },
            )
            raise OidcError("unavailable", "token_endpoint_rejected")
        if not isinstance(payload, dict):
            raise OidcError("unavailable", "token_response_invalid")
        id_token = payload.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OidcError("unavailable", "token_response_without_id_token")
        access_token = payload.get("access_token")
        return _TokenResponse(
            id_token=id_token,
            access_token=access_token if isinstance(access_token, str) and access_token else None,
        )

    async def _validate_id_token(
        self, metadata: _ProviderMetadata, tokens: _TokenResponse, *, nonce: str
    ) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(tokens.id_token)
        except JWTError as exc:
            raise OidcError("unavailable", "id_token_malformed") from exc
        algorithm = header.get("alg")
        if not isinstance(algorithm, str) or algorithm not in metadata.id_token_algorithms:
            raise OidcError("unavailable", "id_token_algorithm_rejected")
        key_id = header.get("kid")
        candidates = await self._signing_keys(
            metadata, key_id=key_id if isinstance(key_id, str) else None, algorithm=algorithm
        )
        if not candidates:
            raise OidcError("unavailable", "id_token_key_unknown")
        key_set = {"keys": candidates}
        try:
            # Checked on its own so a bad signature is never reported as a bad claim.
            jws.verify(tokens.id_token, key_set, algorithms=[algorithm])
        except JWSError as exc:
            raise OidcError("unavailable", "id_token_signature_rejected") from exc
        try:
            claims: dict[str, Any] = jwt.decode(
                tokens.id_token,
                key_set,
                algorithms=[algorithm],
                audience=self._settings.client_id,
                issuer=metadata.issuer,
                access_token=tokens.access_token,
                options={
                    "require_aud": True,
                    "require_exp": True,
                    "require_iat": True,
                    "require_iss": True,
                    "require_sub": True,
                    # at_hash can only be compared when an access token came along.
                    "verify_at_hash": tokens.access_token is not None,
                    "leeway": _CLOCK_LEEWAY_SECONDS,
                },
            )
        except ExpiredSignatureError as exc:
            raise OidcError("unavailable", "id_token_expired") from exc
        except JWTError as exc:
            raise OidcError("unavailable", "id_token_claims_rejected") from exc

        audience = claims.get("aud")
        authorized_party = claims.get("azp")
        if authorized_party is not None and authorized_party != self._settings.client_id:
            raise OidcError("unavailable", "id_token_authorized_party_rejected")
        if isinstance(audience, list) and len(audience) > 1 and authorized_party is None:
            raise OidcError("unavailable", "id_token_authorized_party_missing")
        issued_at = claims.get("iat")
        if (
            isinstance(issued_at, bool)
            or not isinstance(issued_at, int | float)
            or issued_at > self._wall_clock() + _CLOCK_LEEWAY_SECONDS
        ):
            raise OidcError("unavailable", "id_token_issued_in_future")
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(
            token_nonce.encode(), nonce.encode()
        ):
            # The response does not belong to the request this browser started.
            raise OidcError("expired", "id_token_nonce_mismatch")
        subject = claims.get("sub")
        if (
            not isinstance(subject, str)
            or not subject
            or len(subject) > _MAX_SUBJECT_LENGTH
            or not subject.isprintable()
        ):
            raise OidcError("unavailable", "id_token_subject_invalid")
        return claims

    async def _signing_keys(
        self, metadata: _ProviderMetadata, *, key_id: str | None, algorithm: str
    ) -> list[dict[str, Any]]:
        keys = await self._provider_keys(metadata, unknown_key=False)
        candidates = _matching_keys(keys, key_id=key_id, algorithm=algorithm)
        if not candidates:
            # The provider may have rotated its keys since the last fetch.
            keys = await self._provider_keys(metadata, unknown_key=True)
            candidates = _matching_keys(keys, key_id=key_id, algorithm=algorithm)
        return candidates

    async def _provider_keys(
        self, metadata: _ProviderMetadata, *, unknown_key: bool
    ) -> tuple[dict[str, Any], ...]:
        async with self._lock:
            now = self._monotonic()
            fresh = bool(self._keys) and now < self._keys_valid_until
            if fresh and not unknown_key:
                return self._keys
            if now < self._keys_retry_at:
                # Fetched or tried moments ago: use what that left.
                if self._keys:
                    return self._keys
                raise OidcError("unavailable", self._keys_error or "jwks_failed")
            try:
                keys = await self._fetch_keys(metadata.jwks_uri)
            except OidcError as exc:
                self._keys_error = exc.reason
                if not self._keys:
                    self._keys_retry_at = self._monotonic() + _FAILURE_COOLDOWN_SECONDS
                    raise
                # Keys that verified before keep working through a failed refresh.
                self._keys_retry_at = self._monotonic() + _RETRY_COOLDOWN_SECONDS
                logger.warning(
                    "sso: signing key refresh failed, keeping the cached keys",
                    extra={"extra_data": {"reason": exc.reason}},
                )
                return self._keys
            finished = self._monotonic()
            self._keys = keys
            self._keys_valid_until = finished + _JWKS_TTL_SECONDS
            self._keys_retry_at = finished + _RETRY_COOLDOWN_SECONDS
            self._keys_error = None
            return keys

    async def _fetch_keys(self, jwks_uri: str) -> tuple[dict[str, Any], ...]:
        status, document = await self._request_json("GET", jwks_uri, what="jwks")
        raw_keys = document.get("keys") if isinstance(document, dict) else None
        if status != 200 or not isinstance(raw_keys, list):
            raise OidcError("unavailable", "jwks_failed")
        keys = tuple(
            key
            for key in raw_keys
            if isinstance(key, dict) and key.get("kty") in _KEY_TYPE_BY_FAMILY.values()
        )[:_MAX_SIGNING_KEYS]
        if not keys:
            raise OidcError("unavailable", "jwks_without_signing_keys")
        return keys

    async def _userinfo(self, endpoint: str, access_token: str, *, subject: str) -> dict[str, Any]:
        try:
            status, payload = await self._request_json(
                "GET",
                endpoint,
                what="userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except OidcError as exc:
            # Optional source: a first sign-in then fails for the missing email.
            logger.warning(
                "sso: the UserInfo request failed",
                extra={"extra_data": {"reason": exc.reason}},
            )
            return {}
        if status != 200 or not isinstance(payload, dict):
            return {}
        if payload.get("sub") != subject:
            # OpenID Connect Core 5.3.2: a response for another subject must not be used.
            raise OidcError("unavailable", "userinfo_subject_mismatch")
        return payload

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        what: str,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        """Return the status and the JSON body, or ``None`` when it is not JSON."""
        try:
            async with self._http.stream(method, url, data=data, headers=headers) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_RESPONSE_BYTES:
                        raise OidcError("unavailable", f"{what}_response_too_large")
                status = response.status_code
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise OidcError("unavailable", f"{what}_unreachable") from exc
        try:
            return status, json.loads(bytes(body))
        except ValueError:
            return status, None


def _with_query(url: str, parameters: dict[str, str]) -> str:
    """Append parameters to a URL that may already carry a query string."""
    parts = urlsplit(url)
    query = [*parse_qsl(parts.query, keep_blank_values=True), *parameters.items()]
    return urlunsplit(parts._replace(query=urlencode(query, safe="", quote_via=quote)))


def _matching_keys(
    keys: tuple[dict[str, Any], ...], *, key_id: str | None, algorithm: str
) -> list[dict[str, Any]]:
    """Keys that may have signed a token with this header."""
    key_type = _KEY_TYPE_BY_FAMILY[algorithm[:2]]
    return [
        key
        for key in keys
        if key.get("kty") == key_type
        and key.get("use", "sig") == "sig"
        and key.get("alg", algorithm) == algorithm
        and (key_id is None or key.get("kid") == key_id)
    ]


def _profile_claims(claims: dict[str, Any]) -> tuple[str | None, bool, str | None]:
    """Extract ``(email, email_verified, name)`` from ID token or UserInfo claims."""
    email = claims.get("email")
    if isinstance(email, str):
        email = email.strip()
    if not isinstance(email, str) or not email or len(email) > _MAX_EMAIL_LENGTH:
        email = None
    verified = claims.get("email_verified")
    # Some providers send the boolean as a string.
    email_verified = verified is True or (
        isinstance(verified, str) and verified.strip().lower() == "true"
    )
    name = claims.get("name")
    if not isinstance(name, str) or not name.strip():
        parts = [claims.get("given_name"), claims.get("family_name")]
        name = " ".join(part.strip() for part in parts if isinstance(part, str) and part.strip())
    name = "".join(character for character in name if character.isprintable()).strip()
    return email, email_verified, name[:_MAX_NAME_LENGTH] or None


def _oauth_error_label(error: object) -> str | None:
    """An OAuth error code is logged only when it looks like one."""
    if isinstance(error, str) and 0 < len(error) <= 40 and error.replace("_", "").isalnum():
        return error
    return None
