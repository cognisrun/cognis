"""Single sign-on providers, read from the environment (docs/specs/07-security-identity.md).

Pure: no I/O besides reading ``os.environ``. A provider is registered at an identity
provider with its client ID and secret, which are infrastructure configuration.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Final, Literal, cast
from urllib.parse import urlsplit

SsoProviderType = Literal["oidc", "gitlab", "google", "microsoft", "github"]

SSO_PROVIDER_TYPES: Final[tuple[SsoProviderType, ...]] = (
    "oidc",
    "gitlab",
    "google",
    "microsoft",
    "github",
)
_DEFAULT_NAMES: Final[dict[SsoProviderType, str]] = {
    "oidc": "Single sign-on",
    "gitlab": "GitLab",
    "google": "Google",
    "microsoft": "Microsoft",
    "github": "GitHub",
}
_OIDC_SCOPES: Final = ("openid", "email", "profile")
_GITHUB_SCOPES: Final = ("read:user", "user:email")
# Route segments next to /api/auth/sso/{provider}/...
_RESERVED_IDS: Final = frozenset({"finish", "link", "links"})
_PROVIDER_ID: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")
# RFC 6749 scope-token characters.
_SCOPE_TOKEN: Final = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]+")
_LOOPBACK_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1"})
# Entra ID: a tenant ID, a verified domain of a tenant, or one of the shared authorities.
MICROSOFT_SHARED_TENANTS: Final = frozenset({"common", "organizations", "consumers"})
_MICROSOFT_TENANT: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,252}[A-Za-z0-9])?")
_HOSTED_DOMAIN: Final = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")
_MAX_NAME_LENGTH: Final = 60
_MAX_PROVIDERS: Final = 16


@dataclass(frozen=True)
class SsoProviderConfig:
    """One identity provider that people can sign in with."""

    id: str
    type: SsoProviderType
    name: str
    client_id: str
    client_secret: str = field(default="", repr=False)
    # oidc and gitlab: the issuer exactly as the provider reports it.
    issuer: str = ""
    # microsoft: tenant ID or domain, or common, organizations or consumers.
    tenant: str = ""
    # google: only accounts of this Google Workspace domain.
    hosted_domain: str = ""
    # github: GitHub Enterprise Server address; empty means github.com.
    url: str = ""
    scopes: tuple[str, ...] = ()
    # oidc and gitlab: accept an email the provider did not mark as verified.
    trust_email: bool = False

    @property
    def callback_path(self) -> str:
        """The path of the redirect URI to register at the provider."""
        return f"/api/auth/sso/{self.id}/callback"


def sso_url_allowed(url: str, *, allow_query: bool = False) -> bool:
    """Whether an identity provider URL is absolute and uses TLS.

    Plain HTTP is accepted for a loopback host only, for local development.
    """
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    if not hostname or port == 0 or parsed.username is not None or parsed.password is not None:
        return False
    if parsed.fragment or (parsed.query and not allow_query):
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and hostname in _LOOPBACK_HOSTS


def load_sso_providers() -> tuple[SsoProviderConfig, ...]:
    """Read ``COGNIS_SSO_PROVIDERS`` and each provider's ``COGNIS_SSO_<ID>_*`` variables."""
    raw = os.environ.get("COGNIS_SSO_PROVIDERS", "")
    ids = [value.strip() for value in raw.split(",") if value.strip()]
    if len(ids) > _MAX_PROVIDERS:
        raise ValueError(f"COGNIS_SSO_PROVIDERS lists more than {_MAX_PROVIDERS} providers")
    if len(set(ids)) != len(ids):
        raise ValueError("COGNIS_SSO_PROVIDERS lists a provider twice")
    providers = tuple(_provider(provider_id) for provider_id in ids)
    issuers = [provider.issuer for provider in providers if provider.issuer]
    if len(set(issuers)) != len(issuers):
        raise ValueError("Two single sign-on providers have the same issuer")
    return providers


def _provider(provider_id: str) -> SsoProviderConfig:
    if _PROVIDER_ID.fullmatch(provider_id) is None or provider_id in _RESERVED_IDS:
        raise ValueError(
            f"COGNIS_SSO_PROVIDERS: {provider_id!r} is not a valid provider ID "
            "(lower-case letters, digits and hyphens; not finish, link or links)"
        )
    prefix = "COGNIS_SSO_" + provider_id.upper().replace("-", "_") + "_"

    def env(name: str) -> str:
        return os.environ.get(prefix + name, "").strip()

    kind = env("TYPE").lower() or (provider_id if provider_id in SSO_PROVIDER_TYPES else "oidc")
    if kind not in SSO_PROVIDER_TYPES:
        raise ValueError(f"{prefix}TYPE must be one of {', '.join(SSO_PROVIDER_TYPES)}")
    provider_type = cast(SsoProviderType, kind)
    name = env("NAME") or _DEFAULT_NAMES[provider_type]
    if len(name) > _MAX_NAME_LENGTH or not name.isprintable():
        raise ValueError(f"{prefix}NAME must be at most {_MAX_NAME_LENGTH} printable characters")
    client_id = env("CLIENT_ID")
    if not client_id:
        raise ValueError(f"{prefix}CLIENT_ID is required")
    # Not stripped: a secret is used exactly as given.
    client_secret = os.environ.get(prefix + "CLIENT_SECRET", "")
    if provider_type in {"google", "microsoft", "github"} and not client_secret:
        raise ValueError(f"{prefix}CLIENT_SECRET is required for {provider_type}")

    def only_for(name: str, *types: SsoProviderType) -> None:
        if env(name) and provider_type not in types:
            raise ValueError(f"{prefix}{name} does not apply to type {provider_type}")

    only_for("ISSUER", "oidc", "gitlab")
    only_for("TENANT", "microsoft")
    only_for("HOSTED_DOMAIN", "google")
    only_for("URL", "github")
    only_for("TRUST_EMAIL", "oidc", "gitlab")

    issuer = env("ISSUER") or ("https://gitlab.com" if provider_type == "gitlab" else "")
    if provider_type in {"oidc", "gitlab"} and not sso_url_allowed(issuer):
        raise ValueError(
            f"{prefix}ISSUER must be an https URL without query or fragment "
            "(http is accepted for localhost)"
        )
    tenant = env("TENANT")
    if provider_type == "microsoft" and _MICROSOFT_TENANT.fullmatch(tenant) is None:
        raise ValueError(
            f"{prefix}TENANT must be a tenant ID or domain, or common, organizations or consumers"
        )
    hosted_domain = env("HOSTED_DOMAIN").lower()
    if hosted_domain and _HOSTED_DOMAIN.fullmatch(hosted_domain) is None:
        raise ValueError(f"{prefix}HOSTED_DOMAIN must be a domain such as example.com")
    url = env("URL").rstrip("/")
    if url and (not sso_url_allowed(url) or urlsplit(url).path not in {"", "/"}):
        raise ValueError(f"{prefix}URL must be the https address of a GitHub Enterprise Server")
    scopes = tuple(dict.fromkeys(env("SCOPES").replace(",", " ").split())) or (
        _GITHUB_SCOPES if provider_type == "github" else _OIDC_SCOPES
    )
    if any(_SCOPE_TOKEN.fullmatch(scope) is None for scope in scopes):
        raise ValueError(f"{prefix}SCOPES contains an invalid scope")
    if provider_type != "github" and "openid" not in scopes:
        raise ValueError(f"{prefix}SCOPES must contain 'openid'")
    trust_email = env("TRUST_EMAIL").lower()
    if trust_email not in {"", "true", "false"}:
        raise ValueError(f"{prefix}TRUST_EMAIL must be true or false")
    return SsoProviderConfig(
        id=provider_id,
        type=provider_type,
        name=name,
        client_id=client_id,
        client_secret=client_secret,
        issuer=issuer,
        tenant=tenant,
        hosted_domain=hosted_domain,
        url=url,
        scopes=scopes,
        trust_email=trust_email == "true",
    )
