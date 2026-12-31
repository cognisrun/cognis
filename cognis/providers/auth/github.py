"""Sign-in with GitHub or GitHub Enterprise Server (OAuth 2.0; GitHub has no ID token).

The person is who the API names with the access token the code exchange returned: the
numeric user ID is the subject, and the primary address counts only when GitHub verified it.
The exchange needs the client secret, so only Cognis can turn a code into a token.
"""

from __future__ import annotations

from typing import Any, Final
from urllib.parse import urlencode

import httpx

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
from cognis.sso_config import SsoProviderConfig

logger = get_logger(__name__)

GITHUB_URL: Final = "https://github.com"
_GITHUB_API: Final = "https://api.github.com"
_API_HEADERS: Final = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
# Answered with HTTP 200 by GitHub's token endpoint.
_EXPIRED_CODE_ERRORS: Final = frozenset({"bad_verification_code", "invalid_grant"})


class GithubProvider:
    """OAuth client for one GitHub OAuth app or GitHub App."""

    def __init__(
        self,
        config: SsoProviderConfig,
        *,
        redirect_uri: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self._redirect_uri = redirect_uri
        self._issuer = config.url or GITHUB_URL
        self._api = f"{config.url}/api/v3" if config.url else _GITHUB_API
        self._http = SsoHttp(transport)
        self._error: str | None = None
        self._answered = False

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._http.aclose()

    async def health(self) -> ProviderHealth:
        """Report the last outcome of a sign-in without contacting GitHub."""
        name = f"sso:{self.config.id}"
        if self._error is not None:
            return ProviderHealth(name=name, status="unhealthy", error=self._error)
        return ProviderHealth(name=name, status="healthy" if self._answered else "unknown")

    async def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        """Return where the browser signs in. GitHub has no nonce; state and PKCE bind it."""
        query = urlencode(
            {
                "client_id": self.config.client_id,
                "redirect_uri": self._redirect_uri,
                "scope": " ".join(self.config.scopes),
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                # Nobody creates a GitHub account on the way to Cognis.
                "allow_signup": "false",
            }
        )
        return f"{self._issuer}/login/oauth/authorize?{query}"

    def accepts_response_issuer(self, issuer: str | None) -> bool:
        """GitHub does not send ``iss``; anything else that names an issuer must be GitHub."""
        return issuer is None or issuer == self._issuer

    async def authenticate(self, *, code: str, code_verifier: str, nonce: str) -> SsoIdentity:
        """Exchange the code and ask the API who the token belongs to."""
        try:
            identity = await self._authenticate(code=code, code_verifier=code_verifier)
        except SsoProviderError as exc:
            if exc.code == "unavailable":
                self._error = exc.reason
            raise
        self._error = None
        self._answered = True
        return identity

    async def _authenticate(self, *, code: str, code_verifier: str) -> SsoIdentity:
        token = await self._exchange_code(code=code, code_verifier=code_verifier)
        headers = {**_API_HEADERS, "Authorization": f"Bearer {token}"}
        status, user = await self._http.request_json(
            "GET", f"{self._api}/user", what="user", headers=headers
        )
        if status != 200 or not isinstance(user, dict):
            raise SsoProviderError("unavailable", "user_request_failed")
        subject = valid_subject(user.get("id"))
        if subject is None:
            raise SsoProviderError("unavailable", "user_id_invalid")
        email, verified = await self._primary_email(headers)
        return SsoIdentity(
            issuer=self._issuer,
            subject=subject,
            email=email,
            email_verified=verified,
            name=clean_name(user.get("name"), user.get("login")),
        )

    async def _exchange_code(self, *, code: str, code_verifier: str) -> str:
        status, payload = await self._http.request_json(
            "POST",
            f"{self._issuer}/login/oauth/access_token",
            what="token",
            data={
                "client_id": self.config.client_id,
                "client_secret": self.config.client_secret,
                "code": code,
                "redirect_uri": self._redirect_uri,
                "code_verifier": code_verifier,
            },
        )
        error = payload.get("error") if isinstance(payload, dict) else None
        if error in _EXPIRED_CODE_ERRORS:
            raise SsoProviderError("expired", "token_invalid_grant")
        if error == "access_denied":
            raise SsoProviderError("provider_denied", "token_access_denied")
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if status != 200 or error is not None or not isinstance(token, str) or not token:
            logger.warning(
                "sso: the token endpoint rejected the code exchange",
                extra={
                    "extra_data": {
                        "provider": self.config.id,
                        "status_code": status,
                        "oauth_error": oauth_error_label(error),
                    }
                },
            )
            raise SsoProviderError("unavailable", "token_endpoint_rejected")
        return token

    async def _primary_email(self, headers: dict[str, str]) -> tuple[str | None, bool]:
        """The primary address and whether GitHub verified it; nothing without the scope."""
        status, emails = await self._http.request_json(
            "GET", f"{self._api}/user/emails", what="emails", headers=headers
        )
        if status != 200 or not isinstance(emails, list):
            return None, False
        for entry in emails:
            if isinstance(entry, dict) and entry.get("primary") is True:
                email = clean_email(entry.get("email"))
                return email, email is not None and _verified(entry)
        return None, False


def _verified(entry: dict[str, Any]) -> bool:
    return entry.get("verified") is True
