"""Single sign-on providers read from the environment."""

from __future__ import annotations

import pytest

from cognis.config import load_config
from cognis.sso_config import SsoProviderConfig, load_sso_providers


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.startswith("COGNIS_SSO_") or name == "COGNIS_PUBLIC_BASE_URL":
            monkeypatch.delenv(name)


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for name, value in values.items():
        monkeypatch.setenv(f"COGNIS_SSO_{name}", value)


def test_no_providers_by_default() -> None:
    assert load_sso_providers() == ()


def test_each_kind_of_provider_is_read_with_its_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(
        monkeypatch,
        PROVIDERS="google, microsoft,github,gitlab,company-id",
        GOOGLE_CLIENT_ID="g",
        GOOGLE_CLIENT_SECRET="gs",
        GOOGLE_HOSTED_DOMAIN="Example.com",
        MICROSOFT_CLIENT_ID="m",
        MICROSOFT_CLIENT_SECRET="ms",
        MICROSOFT_TENANT="organizations",
        GITHUB_CLIENT_ID="h",
        GITHUB_CLIENT_SECRET="hs",
        GITHUB_URL="https://git.example.com/",
        GITLAB_CLIENT_ID="l",
        COMPANY_ID_NAME="Company account",
        COMPANY_ID_ISSUER="https://id.example.com/realms/main",
        COMPANY_ID_CLIENT_ID="c",
        COMPANY_ID_SCOPES="openid,email profile groups",
        COMPANY_ID_TRUST_EMAIL="true",
    )

    google, microsoft, github, gitlab, company = load_sso_providers()

    assert google == SsoProviderConfig(
        id="google",
        type="google",
        name="Google",
        client_id="g",
        client_secret="gs",
        hosted_domain="example.com",
        scopes=("openid", "email", "profile"),
    )
    assert (microsoft.type, microsoft.tenant, microsoft.name) == (
        "microsoft",
        "organizations",
        "Microsoft",
    )
    assert (github.type, github.url, github.scopes) == (
        "github",
        "https://git.example.com",
        ("read:user", "user:email"),
    )
    assert (gitlab.type, gitlab.issuer, gitlab.client_secret) == (
        "gitlab",
        "https://gitlab.com",
        "",
    )
    assert company == SsoProviderConfig(
        id="company-id",
        type="oidc",
        name="Company account",
        client_id="c",
        issuer="https://id.example.com/realms/main",
        scopes=("openid", "email", "profile", "groups"),
        trust_email=True,
    )
    assert company.callback_path == "/api/auth/sso/company-id/callback"
    # The secret never shows up in a log line that prints the configuration.
    assert "gs" not in repr(google)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"PROVIDERS": "Google"}, "not a valid provider ID"),
        ({"PROVIDERS": "links"}, "not a valid provider ID"),
        ({"PROVIDERS": "a,a"}, "twice"),
        ({"PROVIDERS": "x", "X_TYPE": "saml"}, "TYPE must be one of"),
        ({"PROVIDERS": "x", "X_ISSUER": "https://id.example.com"}, "CLIENT_ID is required"),
        ({"PROVIDERS": "x", "X_CLIENT_ID": "c"}, "ISSUER must be an https URL"),
        (
            {"PROVIDERS": "x", "X_CLIENT_ID": "c", "X_ISSUER": "http://id.example.com"},
            "ISSUER must be an https URL",
        ),
        ({"PROVIDERS": "google", "GOOGLE_CLIENT_ID": "c"}, "CLIENT_SECRET is required"),
        (
            {
                "PROVIDERS": "github",
                "GITHUB_CLIENT_ID": "c",
                "GITHUB_CLIENT_SECRET": "s",
                "GITHUB_ISSUER": "https://github.com",
            },
            "ISSUER does not apply",
        ),
        (
            {"PROVIDERS": "microsoft", "MICROSOFT_CLIENT_ID": "c", "MICROSOFT_CLIENT_SECRET": "s"},
            "TENANT must be",
        ),
        (
            {
                "PROVIDERS": "x",
                "X_CLIENT_ID": "c",
                "X_ISSUER": "https://id.example.com",
                "X_SCOPES": "email",
            },
            "must contain 'openid'",
        ),
        (
            {
                "PROVIDERS": "a,b",
                "A_CLIENT_ID": "c",
                "A_ISSUER": "https://id.example.com",
                "B_CLIENT_ID": "c",
                "B_ISSUER": "https://id.example.com",
            },
            "same issuer",
        ),
    ],
)
def test_incomplete_or_unsafe_configuration_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str], message: str
) -> None:
    _env(monkeypatch, **values)
    with pytest.raises(ValueError, match=message):
        load_sso_providers()


def test_a_loopback_issuer_may_use_plain_http(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(
        monkeypatch, PROVIDERS="dev", DEV_CLIENT_ID="c", DEV_ISSUER="http://localhost:8180/realms/x"
    )
    (provider,) = load_sso_providers()
    assert provider.issuer == "http://localhost:8180/realms/x"


def test_providers_need_the_public_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    _env(monkeypatch, PROVIDERS="github", GITHUB_CLIENT_ID="c", GITHUB_CLIENT_SECRET="s")
    with pytest.raises(ValueError, match="COGNIS_PUBLIC_BASE_URL"):
        load_config()
    # Codes and the attempt cookie must not cross a network in the clear.
    monkeypatch.setenv("COGNIS_PUBLIC_BASE_URL", "http://cognis.example.com")
    with pytest.raises(ValueError, match="COGNIS_PUBLIC_BASE_URL must be an https URL"):
        load_config()
    for address in ("https://cognis.example.com", "http://127.0.0.1:8000"):
        monkeypatch.setenv("COGNIS_PUBLIC_BASE_URL", address)
        assert [provider.id for provider in load_config().sso_providers] == ["github"]
