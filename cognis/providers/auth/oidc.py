"""OpenID Connect relying party: generic providers, GitLab, Google and Microsoft Entra ID.

Owned state: each provider's metadata and signing keys, cached in memory and fetched again
when they expire. External side effects: HTTPS requests to the provider (discovery, JWKS,
token, UserInfo). The token request is never retried, because an authorization code is
single-use.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit

import httpx
from jose import ExpiredSignatureError, JWSError, JWTError, jws, jwt

from cognis.logging import get_logger
from cognis.models.config import ProviderHealth
from cognis.providers.auth.sso import (
    SsoHttp,
    SsoIdentity,
    SsoProviderError,
    clean_email,
    clean_name,
    oauth_error_label,
    valid_subject,
)
from cognis.sso_config import MICROSOFT_SHARED_TENANTS, SsoProviderConfig, sso_url_allowed

logger = get_logger(__name__)

# Asymmetric signatures only: a shared-secret algorithm would let anyone who knows the
# client secret mint an ID token.
ID_TOKEN_ALGORITHMS: Final[tuple[str, ...]] = (
    "RS256",
    "RS384",
    "RS512",
    "ES256",
    "ES384",
    "ES512",
)
GOOGLE_ISSUER: Final = "https://accounts.google.com"
_GMAIL_DOMAINS: Final = frozenset({"gmail.com", "googlemail.com"})
# Google documents both forms for the ``iss`` of its ID tokens.
_GOOGLE_ISSUERS: Final = frozenset({GOOGLE_ISSUER, "accounts.google.com"})
MICROSOFT_AUTHORITY: Final = "https://login.microsoftonline.com"
# The tenant of personal Microsoft accounts.
MICROSOFT_CONSUMERS_TENANT: Final = "9188040d-6c67-4c5b-b112-36a304b66dad"
_TENANT_PLACEHOLDER: Final = "{tenantid}"
_TENANT_ID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MICROSOFT_ISSUER: Final = re.compile(
    r"https://login\.microsoftonline\.com/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{12}/v2\.0"
)
_KEY_TYPE_BY_FAMILY: Final[dict[str, str]] = {"RS": "RSA", "ES": "EC"}
_METADATA_TTL_SECONDS: Final = 3600.0
_JWKS_TTL_SECONDS: Final = 3600.0
# After a failed refresh, and between two refreshes forced by an unknown key ID.
_RETRY_COOLDOWN_SECONDS: Final = 60.0
# After a failure with nothing cached: a provider that is down is asked this often, not
# once per sign-in attempt.
_FAILURE_COOLDOWN_SECONDS: Final = 5.0
_MAX_SIGNING_KEYS: Final = 64
_CLOCK_LEEWAY_SECONDS: Final = 60


@dataclass(frozen=True)
class _ProviderMetadata:
    # As the discovery document reports it; Microsoft's shared tenants report a template.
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


class OidcProvider:
    """Authorization-code client (with PKCE) for one OpenID Connect provider."""

    def __init__(
        self,
        config: SsoProviderConfig,
        *,
        redirect_uri: str,
        transport: httpx.AsyncBaseTransport | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._redirect_uri = redirect_uri
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._http = SsoHttp(transport)
        self._lock = asyncio.Lock()
        self._metadata: _ProviderMetadata | None = None
        self._metadata_valid_until = 0.0
        self._metadata_retry_at = 0.0
        self._metadata_error: str | None = None
        self._keys: tuple[dict[str, Any], ...] = ()
        self._keys_valid_until = 0.0
        self._keys_retry_at = 0.0
        self._keys_error: str | None = None

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._http.aclose()

    async def health(self) -> ProviderHealth:
        """Report the last metadata or key fetch outcome without contacting the provider."""
        name = f"sso:{self.config.id}"
        error = self._metadata_error or self._keys_error
        if error is not None:
            return ProviderHealth(name=name, status="unhealthy", error=error)
        if self._metadata is None:
            return ProviderHealth(name=name, status="unknown")
        return ProviderHealth(name=name, status="healthy")

    async def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        """Return where the browser signs in."""
        metadata = await self._provider_metadata()
        parameters = {
            "response_type": "code",
            "client_id": self.config.client_id,
            "redirect_uri": self._redirect_uri,
            "scope": " ".join(self.config.scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        if self.config.hosted_domain:
            # Google preselects accounts of the domain; the ``hd`` claim is checked anyway.
            parameters["hd"] = self.config.hosted_domain
        return _with_query(metadata.authorization_endpoint, parameters)

    def accepts_response_issuer(self, issuer: str | None) -> bool:
        """Whether the ``iss`` of an authorization response (RFC 9207) may come from here."""
        if issuer is None:
            return True
        if self.config.type == "google":
            return issuer in _GOOGLE_ISSUERS
        if self.config.type == "microsoft":
            discovered = self._metadata.issuer if self._metadata is not None else None
            if discovered is not None and _TENANT_PLACEHOLDER not in discovered:
                # One tenant: only its own issuer.
                return issuer == discovered
            return _MICROSOFT_ISSUER.fullmatch(issuer) is not None
        return issuer == self.config.issuer

    async def authenticate(self, *, code: str, code_verifier: str, nonce: str) -> SsoIdentity:
        """Exchange an authorization code and return the validated identity."""
        metadata = await self._provider_metadata()
        tokens = await self._exchange_code(metadata, code=code, code_verifier=code_verifier)
        claims, issuer = await self._validate_id_token(metadata, tokens, nonce=nonce)
        subject = str(claims["sub"])
        email = self._email(claims)
        name = clean_name(claims.get("name"), _full_name(claims))
        if email is None and metadata.userinfo_endpoint and tokens.access_token:
            profile = await self._userinfo(
                metadata.userinfo_endpoint, tokens.access_token, subject=subject
            )
            email = clean_email(profile.get("email"))
            # The ID token decides for Microsoft and Google; UserInfo only adds the address.
            if self.config.type in {"oidc", "gitlab"}:
                claims = {**claims, "email_verified": profile.get("email_verified")}
            name = name or clean_name(profile.get("name"), _full_name(profile))
        return SsoIdentity(
            issuer=issuer,
            subject=subject,
            email=email,
            email_verified=email is not None and self._email_verified(claims),
            name=name,
        )

    def _email(self, claims: dict[str, Any]) -> str | None:
        email = clean_email(claims.get("email"))
        if email is None and self._microsoft_own_tenant():
            # The sign-in name of an account in the tenant's own directory.
            email = clean_email(claims.get("preferred_username"))
        return email

    def _email_verified(self, claims: dict[str, Any]) -> bool:
        """Whether the provider vouches that the address belongs to this person now."""
        if self.config.type == "microsoft":
            if self._microsoft_own_tenant():
                # The tenant's administrators own its directory and its addresses.
                return True
            # Shared authorities: only with the optional claim xms_edov (email domain owner
            # verified). Any tenant's administrator can set the plain email claim, and a
            # personal account's address was confirmed once, at sign-up.
            return _truthy(claims.get("xms_edov"))
        if self.config.type == "google":
            # Google is authoritative for Gmail and for Workspace accounts (hd); for any other
            # address it only once confirmed that the person received mail there.
            email = clean_email(claims.get("email"))
            authoritative = isinstance(claims.get("hd"), str) and bool(claims["hd"])
            if email is not None and email.rsplit("@", 1)[1].lower() in _GMAIL_DOMAINS:
                authoritative = True
            return authoritative and _truthy(claims.get("email_verified"))
        if self.config.type in {"oidc", "gitlab"} and self.config.trust_email:
            return True
        return _truthy(claims.get("email_verified"))

    def _microsoft_own_tenant(self) -> bool:
        return (
            self.config.type == "microsoft"
            and self.config.tenant.lower() not in MICROSOFT_SHARED_TENANTS
        )

    def _discovery_url(self) -> str:
        if self.config.type == "google":
            base = GOOGLE_ISSUER
        elif self.config.type == "microsoft":
            base = f"{MICROSOFT_AUTHORITY}/{self.config.tenant}/v2.0"
        else:
            base = self.config.issuer.rstrip("/")
        return base + "/.well-known/openid-configuration"

    def _discovered_issuer_matches(self, reported: object) -> bool:
        if not isinstance(reported, str):
            return False
        if self.config.type == "google":
            return reported == GOOGLE_ISSUER
        if self.config.type != "microsoft":
            return reported == self.config.issuer
        tenant = self.config.tenant.lower()
        if tenant in {"common", "organizations"}:
            return reported == f"{MICROSOFT_AUTHORITY}/{_TENANT_PLACEHOLDER}/v2.0"
        if tenant == "consumers":
            return reported == f"{MICROSOFT_AUTHORITY}/{MICROSOFT_CONSUMERS_TENANT}/v2.0"
        if _TENANT_ID.fullmatch(tenant):
            return reported == f"{MICROSOFT_AUTHORITY}/{tenant}/v2.0"
        # A tenant named by one of its domains reports its ID, which the URL fixed.
        return _MICROSOFT_ISSUER.fullmatch(reported) is not None

    def _token_issuer(self, metadata: _ProviderMetadata, claims: dict[str, Any]) -> str:
        """The issuer that names the person, or raise when the token's ``iss`` is not it."""
        issuer = claims.get("iss")
        if self.config.type == "google":
            if issuer in _GOOGLE_ISSUERS:
                return GOOGLE_ISSUER
        elif _TENANT_PLACEHOLDER in metadata.issuer:
            tenant = claims.get("tid")
            if isinstance(tenant, str) and _TENANT_ID.fullmatch(tenant):
                tenant_issuer = metadata.issuer.replace(_TENANT_PLACEHOLDER, tenant)
                if issuer == tenant_issuer:
                    return tenant_issuer
        elif issuer == metadata.issuer:
            return metadata.issuer
        raise SsoProviderError("unavailable", "id_token_issuer_rejected")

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
                raise SsoProviderError("unavailable", self._metadata_error or "discovery_failed")
            try:
                metadata = await self._discover()
            except SsoProviderError as exc:
                self._metadata_error = exc.reason
                if cached is None:
                    self._metadata_retry_at = self._monotonic() + _FAILURE_COOLDOWN_SECONDS
                    raise
                # A provider that answered before keeps working through a failed refresh.
                self._metadata_valid_until = self._monotonic() + _RETRY_COOLDOWN_SECONDS
                logger.warning(
                    "sso: provider metadata refresh failed, keeping the cached copy",
                    extra={"extra_data": {"provider": self.config.id, "reason": exc.reason}},
                )
                return cached
            self._metadata = metadata
            self._metadata_valid_until = self._monotonic() + _METADATA_TTL_SECONDS
            self._metadata_error = None
            return metadata

    async def _discover(self) -> _ProviderMetadata:
        status, document = await self._http.request_json(
            "GET", self._discovery_url(), what="discovery"
        )
        if status != 200 or not isinstance(document, dict):
            raise SsoProviderError("unavailable", "discovery_failed")
        if not self._discovered_issuer_matches(document.get("issuer")):
            # The issuer is deployment configuration, not user data.
            logger.warning(
                "sso: the provider reports another issuer than configured",
                extra={
                    "extra_data": {
                        "provider": self.config.id,
                        "reported_issuer": repr(document.get("issuer"))[:200],
                    }
                },
            )
            raise SsoProviderError("unavailable", "discovery_issuer_mismatch")
        endpoints: dict[str, str] = {}
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = document.get(name)
            if not isinstance(value, str) or not sso_url_allowed(value, allow_query=True):
                raise SsoProviderError("unavailable", "discovery_endpoint_invalid")
            endpoints[name] = value
        userinfo = document.get("userinfo_endpoint")
        if not isinstance(userinfo, str) or not sso_url_allowed(userinfo, allow_query=True):
            userinfo = None
        advertised = document.get("id_token_signing_alg_values_supported")
        algorithms = (
            tuple(name for name in ID_TOKEN_ALGORITHMS if name in advertised)
            if isinstance(advertised, list)
            else ID_TOKEN_ALGORITHMS
        )
        if not algorithms:
            raise SsoProviderError("unavailable", "discovery_no_supported_algorithm")
        methods = document.get("token_endpoint_auth_methods_supported")
        return _ProviderMetadata(
            issuer=str(document["issuer"]),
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
        config = self.config
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._redirect_uri,
            "code_verifier": code_verifier,
        }
        headers: dict[str, str] = {}
        if not config.client_secret:
            form["client_id"] = config.client_id
        elif "client_secret_basic" in metadata.token_auth_methods:
            # RFC 6749 section 2.3.1: both parts are form-encoded before base64.
            pair = f"{quote_plus(config.client_id)}:{quote_plus(config.client_secret)}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode("ascii")
        elif "client_secret_post" in metadata.token_auth_methods:
            form["client_id"] = config.client_id
            form["client_secret"] = config.client_secret
        else:
            raise SsoProviderError("unavailable", "token_auth_method_unsupported")
        status, payload = await self._http.request_json(
            "POST", metadata.token_endpoint, what="token", data=form, headers=headers
        )
        if status != 200:
            error = payload.get("error") if isinstance(payload, dict) else None
            if error == "invalid_grant":
                # The code was used already or is too old: the person starts again.
                raise SsoProviderError("expired", "token_invalid_grant")
            if error == "access_denied":
                raise SsoProviderError("provider_denied", "token_access_denied")
            logger.warning(
                "sso: the token endpoint rejected the code exchange",
                extra={
                    "extra_data": {
                        "provider": config.id,
                        "status_code": status,
                        "oauth_error": oauth_error_label(error),
                    }
                },
            )
            raise SsoProviderError("unavailable", "token_endpoint_rejected")
        if not isinstance(payload, dict):
            raise SsoProviderError("unavailable", "token_response_invalid")
        id_token = payload.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise SsoProviderError("unavailable", "token_response_without_id_token")
        access_token = payload.get("access_token")
        return _TokenResponse(
            id_token=id_token,
            access_token=access_token if isinstance(access_token, str) and access_token else None,
        )

    async def _validate_id_token(
        self, metadata: _ProviderMetadata, tokens: _TokenResponse, *, nonce: str
    ) -> tuple[dict[str, Any], str]:
        try:
            header = jwt.get_unverified_header(tokens.id_token)
        except JWTError as exc:
            raise SsoProviderError("unavailable", "id_token_malformed") from exc
        algorithm = header.get("alg")
        if not isinstance(algorithm, str) or algorithm not in metadata.id_token_algorithms:
            raise SsoProviderError("unavailable", "id_token_algorithm_rejected")
        key_id = header.get("kid")
        candidates = await self._signing_keys(
            metadata, key_id=key_id if isinstance(key_id, str) else None, algorithm=algorithm
        )
        if not candidates:
            raise SsoProviderError("unavailable", "id_token_key_unknown")
        key_set = {"keys": candidates}
        try:
            # Checked on its own so a bad signature is never reported as a bad claim.
            jws.verify(tokens.id_token, key_set, algorithms=[algorithm])
        except JWSError as exc:
            raise SsoProviderError("unavailable", "id_token_signature_rejected") from exc
        try:
            claims: dict[str, Any] = jwt.decode(
                tokens.id_token,
                key_set,
                algorithms=[algorithm],
                audience=self.config.client_id,
                # Checked below: Google has two forms, Microsoft's shared tenants a template.
                issuer=None,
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
            raise SsoProviderError("unavailable", "id_token_expired") from exc
        except JWTError as exc:
            raise SsoProviderError("unavailable", "id_token_claims_rejected") from exc

        issuer = self._token_issuer(metadata, claims)
        audience = claims.get("aud")
        authorized_party = claims.get("azp")
        if authorized_party is not None and authorized_party != self.config.client_id:
            raise SsoProviderError("unavailable", "id_token_authorized_party_rejected")
        if isinstance(audience, list) and len(audience) > 1 and authorized_party is None:
            raise SsoProviderError("unavailable", "id_token_authorized_party_missing")
        issued_at = claims.get("iat")
        if (
            isinstance(issued_at, bool)
            or not isinstance(issued_at, int | float)
            or issued_at > self._wall_clock() + _CLOCK_LEEWAY_SECONDS
        ):
            raise SsoProviderError("unavailable", "id_token_issued_in_future")
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(
            token_nonce.encode(), nonce.encode()
        ):
            # The response does not belong to the request this browser started.
            raise SsoProviderError("expired", "id_token_nonce_mismatch")
        subject = claims.get("sub")
        if not isinstance(subject, str) or valid_subject(subject) is None:
            raise SsoProviderError("unavailable", "id_token_subject_invalid")
        if self.config.hosted_domain and claims.get("hd") != self.config.hosted_domain:
            raise SsoProviderError("provider_denied", "id_token_hosted_domain_rejected")
        return claims, issuer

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
                raise SsoProviderError("unavailable", self._keys_error or "jwks_failed")
            try:
                keys = await self._fetch_keys(metadata.jwks_uri)
            except SsoProviderError as exc:
                self._keys_error = exc.reason
                if not self._keys:
                    self._keys_retry_at = self._monotonic() + _FAILURE_COOLDOWN_SECONDS
                    raise
                # Keys that verified before keep working through a failed refresh.
                self._keys_retry_at = self._monotonic() + _RETRY_COOLDOWN_SECONDS
                logger.warning(
                    "sso: signing key refresh failed, keeping the cached keys",
                    extra={"extra_data": {"provider": self.config.id, "reason": exc.reason}},
                )
                return self._keys
            finished = self._monotonic()
            self._keys = keys
            self._keys_valid_until = finished + _JWKS_TTL_SECONDS
            self._keys_retry_at = finished + _RETRY_COOLDOWN_SECONDS
            self._keys_error = None
            return keys

    async def _fetch_keys(self, jwks_uri: str) -> tuple[dict[str, Any], ...]:
        status, document = await self._http.request_json("GET", jwks_uri, what="jwks")
        raw_keys = document.get("keys") if isinstance(document, dict) else None
        if status != 200 or not isinstance(raw_keys, list):
            raise SsoProviderError("unavailable", "jwks_failed")
        keys = tuple(
            key
            for key in raw_keys
            if isinstance(key, dict) and key.get("kty") in _KEY_TYPE_BY_FAMILY.values()
        )[:_MAX_SIGNING_KEYS]
        if not keys:
            raise SsoProviderError("unavailable", "jwks_without_signing_keys")
        return keys

    async def _userinfo(self, endpoint: str, access_token: str, *, subject: str) -> dict[str, Any]:
        try:
            status, payload = await self._http.request_json(
                "GET",
                endpoint,
                what="userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except SsoProviderError as exc:
            # Optional source: a first sign-in then fails for the missing email.
            logger.warning(
                "sso: the UserInfo request failed",
                extra={"extra_data": {"provider": self.config.id, "reason": exc.reason}},
            )
            return {}
        if status != 200 or not isinstance(payload, dict):
            return {}
        if payload.get("sub") != subject:
            # OpenID Connect Core 5.3.2: a response for another subject must not be used.
            raise SsoProviderError("unavailable", "userinfo_subject_mismatch")
        return payload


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


def _full_name(claims: dict[str, Any]) -> str:
    parts = [claims.get("given_name"), claims.get("family_name")]
    return " ".join(part.strip() for part in parts if isinstance(part, str) and part.strip())


def _truthy(value: object) -> bool:
    """A boolean claim; some providers send it as a string."""
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")
