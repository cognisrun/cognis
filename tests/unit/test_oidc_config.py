"""Single sign-on environment configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognis.config import load_config, oidc_url_allowed

_OIDC_VARIABLES = (
    "COGNIS_OIDC_ISSUER",
    "COGNIS_OIDC_CLIENT_ID",
    "COGNIS_OIDC_CLIENT_SECRET",
    "COGNIS_OIDC_SCOPES",
    "COGNIS_OIDC_DISPLAY_NAME",
    "COGNIS_OIDC_TRUST_UNVERIFIED_EMAIL",
    "COGNIS_PUBLIC_BASE_URL",
)


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    for name in _OIDC_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def _configure(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    values = {
        "COGNIS_OIDC_ISSUER": "https://idp.example.com/realms/main",
        "COGNIS_OIDC_CLIENT_ID": "cognis",
        "COGNIS_PUBLIC_BASE_URL": "https://cognis.example.com/",
        **overrides,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_single_sign_on_is_off_by_default() -> None:
    config = load_config()

    assert config.oidc_enabled is False
    assert config.oidc_issuer == ""
    assert config.oidc_scopes == ("openid", "email", "profile")
    assert config.oidc_display_name == "Single sign-on"
    assert config.oidc_trust_unverified_email is False


def test_issuer_and_client_id_enable_single_sign_on(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(
        monkeypatch,
        COGNIS_OIDC_CLIENT_SECRET="keep spaces ",
        COGNIS_OIDC_SCOPES="openid, email groups openid",
        COGNIS_OIDC_DISPLAY_NAME="  Example ID  ",
        COGNIS_OIDC_TRUST_UNVERIFIED_EMAIL="true",
    )

    config = load_config()

    assert config.oidc_enabled is True
    assert config.oidc_issuer == "https://idp.example.com/realms/main"
    assert config.oidc_client_id == "cognis"
    # A secret is kept verbatim.
    assert config.oidc_client_secret == "keep spaces "
    assert config.oidc_scopes == ("openid", "email", "groups")
    assert config.oidc_display_name == "Example ID"
    assert config.oidc_trust_unverified_email is True
    assert config.oidc_redirect_uri == "https://cognis.example.com/api/auth/oidc/callback"


def test_a_trailing_slash_of_the_issuer_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """The issuer must match the provider's own value exactly, so it is never rewritten."""
    _configure(monkeypatch, COGNIS_OIDC_ISSUER="https://tenant.example.com/")

    assert load_config().oidc_issuer == "https://tenant.example.com/"


def test_localhost_may_use_plain_http_for_development(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(
        monkeypatch,
        COGNIS_OIDC_ISSUER="http://localhost:8081/realms/dev",
        COGNIS_PUBLIC_BASE_URL="http://localhost:8080",
    )

    config = load_config()

    assert config.oidc_enabled is True
    assert config.oidc_redirect_uri == "http://localhost:8080/api/auth/oidc/callback"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"COGNIS_OIDC_CLIENT_ID": ""}, "must be set together"),
        ({"COGNIS_OIDC_ISSUER": ""}, "must be set together"),
        ({"COGNIS_OIDC_ISSUER": "http://idp.example.com"}, "COGNIS_OIDC_ISSUER"),
        ({"COGNIS_OIDC_ISSUER": "https://idp.example.com/?tenant=a"}, "COGNIS_OIDC_ISSUER"),
        ({"COGNIS_OIDC_ISSUER": "https://user:pw@idp.example.com"}, "COGNIS_OIDC_ISSUER"),
        ({"COGNIS_OIDC_ISSUER": "idp.example.com"}, "COGNIS_OIDC_ISSUER"),
        ({"COGNIS_OIDC_SCOPES": "email profile"}, "must contain 'openid'"),
        ({"COGNIS_OIDC_SCOPES": 'openid "quoted"'}, "invalid scope"),
        ({"COGNIS_OIDC_DISPLAY_NAME": "x" * 61}, "COGNIS_OIDC_DISPLAY_NAME"),
        ({"COGNIS_OIDC_TRUST_UNVERIFIED_EMAIL": "maybe"}, "must be a boolean"),
        ({"COGNIS_PUBLIC_BASE_URL": ""}, "COGNIS_PUBLIC_BASE_URL"),
        ({"COGNIS_PUBLIC_BASE_URL": "cognis.example.com"}, "COGNIS_PUBLIC_BASE_URL"),
        ({"COGNIS_PUBLIC_BASE_URL": "https://cognis.example.com/?a=b"}, "COGNIS_PUBLIC_BASE_URL"),
    ],
)
def test_an_incomplete_configuration_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str], message: str
) -> None:
    _configure(monkeypatch, **overrides)

    with pytest.raises(ValueError, match=message):
        load_config()


def test_a_secret_alone_does_not_enable_single_sign_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Compose passes unset variables as empty strings next to a templated secret."""
    monkeypatch.setenv("COGNIS_OIDC_ISSUER", "")
    monkeypatch.setenv("COGNIS_OIDC_CLIENT_ID", "")
    monkeypatch.setenv("COGNIS_OIDC_CLIENT_SECRET", "unused")

    assert load_config().oidc_enabled is False


@pytest.mark.parametrize(
    ("url", "allow_query", "allowed"),
    [
        ("https://idp.example.com/realms/main", False, True),
        ("https://idp.example.com:8443/authorize?tenant=a", True, True),
        ("https://idp.example.com/authorize?tenant=a", False, False),
        ("https://idp.example.com/authorize#fragment", True, False),
        ("http://idp.example.com/token", True, False),
        ("http://localhost:8081/token", True, True),
        ("http://127.0.0.1/token", True, True),
        ("http://[::1]:8081/token", True, True),
        ("http://localhost.example.com/token", True, False),
        ("https://user@idp.example.com/token", True, False),
        ("https:///token", True, False),
        ("https://idp.example.com:0/token", True, False),
        ("https://idp.example.com:99999/token", True, False),
        ("javascript:alert(1)", True, False),
        ("", True, False),
    ],
)
def test_single_sign_on_urls_require_tls_outside_localhost(
    url: str, allow_query: bool, allowed: bool
) -> None:
    assert oidc_url_allowed(url, allow_query=allow_query) is allowed
