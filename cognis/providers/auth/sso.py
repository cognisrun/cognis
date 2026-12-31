"""Identity providers for single sign-on: what every kind answers, and how to build one.

A provider keeps nothing per sign-in. The caller carries ``state``, ``nonce`` and the PKCE
verifier between the two requests, so any controller replica can finish a sign-in that
another one started.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol

import httpx

from cognis import json_codec as json
from cognis.models.config import ProviderHealth
from cognis.sso_config import SsoProviderConfig

SsoProviderErrorCode = Literal["unavailable", "provider_denied", "expired"]

_HTTP_TIMEOUT_SECONDS: Final = 10.0
_MAX_RESPONSE_BYTES: Final = 1024 * 1024
MAX_SUBJECT_LENGTH: Final = 255
_MAX_EMAIL_LENGTH: Final = 320
_MAX_NAME_LENGTH: Final = 200


class SsoProviderError(Exception):
    """A step at the identity provider failed.

    ``code`` is what the person is told. ``reason`` is a content-free label for logs.
    """

    def __init__(self, code: SsoProviderErrorCode, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class SsoIdentity:
    """Who signed in at the provider, validated.

    ``(issuer, subject)`` names the person for good. The email is used only to find the
    account of a first sign-in, and only when ``email_verified``.
    """

    issuer: str
    subject: str
    email: str | None
    email_verified: bool
    name: str | None


class SsoProvider(Protocol):
    """One configured identity provider."""

    config: SsoProviderConfig

    async def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        """Return where the browser signs in."""
        ...

    def accepts_response_issuer(self, issuer: str | None) -> bool:
        """Whether the ``iss`` of an authorization response (RFC 9207) may come from here."""
        ...

    async def authenticate(self, *, code: str, code_verifier: str, nonce: str) -> SsoIdentity:
        """Exchange an authorization code and return who signed in."""
        ...

    async def health(self) -> ProviderHealth:
        """Report the last outcome of talking to the provider, without contacting it."""
        ...

    async def aclose(self) -> None:
        """Close the HTTP client."""
        ...


def build_sso_provider(
    config: SsoProviderConfig,
    *,
    redirect_uri: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> SsoProvider:
    """Return the client for one configured provider."""
    if config.type == "github":
        from cognis.providers.auth.github import GithubProvider

        return GithubProvider(config, redirect_uri=redirect_uri, transport=transport)
    from cognis.providers.auth.oidc import OidcProvider

    return OidcProvider(config, redirect_uri=redirect_uri, transport=transport)


class SsoHttp:
    """HTTPS to one provider: bounded answers, no redirects, no retries."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None) -> None:
        # Every endpoint is requested exactly as the provider published it.
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(_HTTP_TIMEOUT_SECONDS),
            follow_redirects=False,
            headers={"Accept": "application/json"},
        )

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    async def request_json(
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
            async with self._client.stream(method, url, data=data, headers=headers) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_RESPONSE_BYTES:
                        raise SsoProviderError("unavailable", f"{what}_response_too_large")
                status = response.status_code
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise SsoProviderError("unavailable", f"{what}_unreachable") from exc
        try:
            return status, json.loads(bytes(body))
        except ValueError:
            return status, None


def clean_email(value: object) -> str | None:
    """An email claim as a string, or None when there is none that could be one."""
    if not isinstance(value, str):
        return None
    email = value.strip()
    if not email or len(email) > _MAX_EMAIL_LENGTH or "@" not in email:
        return None
    return email


def clean_name(*candidates: object) -> str | None:
    """The first printable, non-empty name among the candidates."""
    for candidate in candidates:
        if isinstance(candidate, str):
            name = "".join(character for character in candidate if character.isprintable())
            if name.strip():
                return name.strip()[:_MAX_NAME_LENGTH]
    return None


def valid_subject(value: object) -> str | None:
    """A provider's subject identifier, when it is one that can be stored."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        return None
    subject = str(value)
    if not subject or len(subject) > MAX_SUBJECT_LENGTH or not subject.isprintable():
        return None
    return subject


def oauth_error_label(error: object) -> str | None:
    """An OAuth error code is logged only when it looks like one."""
    if isinstance(error, str) and 0 < len(error) <= 40 and error.replace("_", "").isalnum():
        return error
    return None
