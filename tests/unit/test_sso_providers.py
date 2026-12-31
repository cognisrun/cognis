"""Identity provider clients against scripted OpenID Connect and GitHub servers."""

from __future__ import annotations

import base64
import json
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from jose import jwt

from cognis.providers.auth.github import GithubProvider
from cognis.providers.auth.oidc import MICROSOFT_CONSUMERS_TENANT, OidcProvider
from cognis.providers.auth.sso import SsoIdentity, SsoProviderError
from cognis.sso_config import SsoProviderConfig
from tests.unit.sso_fake_provider import (
    CLIENT_ID,
    CLIENT_SECRET,
    EC_KEY,
    ISSUER,
    REDIRECT_URI,
    RSA_KEY_2,
    FakeGithub,
    FakeProvider,
    b64url,
    challenge_of,
)

TENANT = "8d0f4c1e-2b3a-4c5d-9e8f-0a1b2c3d4e5f"
OTHER_TENANT = "11111111-2222-4333-8444-555555555555"


class Clock:
    """A monotonic clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _config(**changes: Any) -> SsoProviderConfig:
    values: dict[str, Any] = {
        "id": "company",
        "type": "oidc",
        "name": "Company",
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "issuer": ISSUER,
        "scopes": ("openid", "email", "profile"),
    }
    values.update(changes)
    return SsoProviderConfig(**values)


def _client(provider: FakeProvider, *, clock: Clock | None = None, **changes: Any) -> OidcProvider:
    return OidcProvider(
        _config(**changes),
        redirect_uri=REDIRECT_URI,
        transport=httpx.MockTransport(provider.handler),
        monotonic=clock or Clock(),
    )


class Request:
    """What the browser's attempt keeps between the two requests."""

    def __init__(self) -> None:
        self.state = secrets.token_urlsafe(32)
        self.nonce = secrets.token_urlsafe(32)
        self.verifier = secrets.token_urlsafe(32)


async def _url(client: OidcProvider | GithubProvider, request: Request) -> str:
    return await client.authorization_url(
        state=request.state, nonce=request.nonce, code_challenge=challenge_of(request.verifier)
    )


async def _sign_in(client: OidcProvider, provider: FakeProvider) -> SsoIdentity:
    request = Request()
    code = provider.authorize(await _url(client, request))
    return await client.authenticate(code=code, code_verifier=request.verifier, nonce=request.nonce)


def _form(request: httpx.Request) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(request.content.decode()).items()}


async def test_a_code_requested_by_someone_else_is_refused() -> None:
    """PKCE: the verifier of another request does not redeem the code."""
    provider = FakeProvider()
    client = _client(provider)
    try:
        request, other = Request(), Request()
        code = provider.authorize(await _url(client, request))
        with pytest.raises(SsoProviderError) as failure:
            await client.authenticate(code=code, code_verifier=other.verifier, nonce=request.nonce)
    finally:
        await client.aclose()
    assert (failure.value.code, failure.value.reason) == ("expired", "token_invalid_grant")


async def test_the_authorization_url_carries_state_nonce_and_pkce() -> None:
    provider = FakeProvider()
    provider.metadata_overrides["authorization_endpoint"] = (
        "https://idp.example.com/authorize?tenant=main"
    )
    client = _client(provider)
    try:
        request = Request()
        url = urlsplit(await _url(client, request))
        await _url(client, Request())
    finally:
        await client.aclose()

    query = {name: values[0] for name, values in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://idp.example.com/authorize"
    # A query the provider published on its endpoint is kept.
    assert query == {
        "tenant": "main",
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": "openid email profile",
        "state": request.state,
        "nonce": request.nonce,
        "code_challenge": challenge_of(request.verifier),
        "code_challenge_method": "S256",
    }
    # The metadata is fetched once and reused.
    assert provider.calls == ["/.well-known/openid-configuration"]


async def test_authenticate_returns_the_validated_identity() -> None:
    provider = FakeProvider()
    client = _client(provider)
    try:
        request = Request()
        code = provider.authorize(await _url(client, request))
        identity = await client.authenticate(
            code=code, code_verifier=request.verifier, nonce=request.nonce
        )
        health = await client.health()
    finally:
        await client.aclose()

    assert identity == SsoIdentity(
        issuer=ISSUER,
        subject="subject-1",
        email="Ada@Example.com",
        email_verified=True,
        name="Ada Lovelace",
    )
    assert (health.name, health.status) == ("sso:company", "healthy")
    (token_request,) = provider.token_requests
    assert _form(token_request) == {
        "grant_type": "authorization_code",
        "code": "code-1",
        "redirect_uri": REDIRECT_URI,
        "code_verifier": request.verifier,
    }
    # client_secret_basic: both parts are form-encoded before base64.
    scheme, _, encoded = token_request.headers["authorization"].partition(" ")
    assert scheme == "Basic"
    assert base64.b64decode(encoded).decode() == "cognis:s3cr3t%2Fwith%2Breserved+chars"
    # The email came with the ID token, so UserInfo is not asked.
    assert "/userinfo" not in provider.calls


async def test_elliptic_curve_signatures_are_accepted() -> None:
    provider = FakeProvider(algorithm="ES256", key=EC_KEY)
    client = _client(provider)
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert identity.subject == "subject-1"


async def test_a_public_client_sends_only_its_client_id() -> None:
    provider = FakeProvider()
    client = _client(provider, client_secret="")
    try:
        await _sign_in(client, provider)
    finally:
        await client.aclose()
    (token_request,) = provider.token_requests
    assert "authorization" not in token_request.headers
    form = _form(token_request)
    assert form["client_id"] == CLIENT_ID
    assert "client_secret" not in form


async def test_client_secret_post_is_used_when_basic_is_not_offered() -> None:
    provider = FakeProvider()
    provider.metadata_overrides["token_endpoint_auth_methods_supported"] = ["client_secret_post"]
    client = _client(provider)
    try:
        await _sign_in(client, provider)
    finally:
        await client.aclose()
    (token_request,) = provider.token_requests
    assert "authorization" not in token_request.headers
    form = _form(token_request)
    assert (form["client_id"], form["client_secret"]) == (CLIENT_ID, CLIENT_SECRET)


async def test_unsupported_client_authentication_is_refused_before_sending_the_code() -> None:
    provider = FakeProvider()
    provider.metadata_overrides["token_endpoint_auth_methods_supported"] = ["private_key_jwt"]
    client = _client(provider)
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert failure.value.reason == "token_auth_method_unsupported"
    assert provider.token_requests == []


@pytest.mark.parametrize(
    ("claims", "dropped", "code", "reason"),
    [
        ({"aud": "another-client"}, (), "unavailable", "id_token_claims_rejected"),
        ({"iss": "https://evil.example.com"}, (), "unavailable", "id_token_issuer_rejected"),
        ({"exp": int(time.time()) - 3600}, (), "unavailable", "id_token_expired"),
        ({"nonce": "another-request"}, (), "expired", "id_token_nonce_mismatch"),
        ({}, ("nonce",), "expired", "id_token_nonce_mismatch"),
        ({"azp": "another-client"}, (), "unavailable", "id_token_authorized_party_rejected"),
        (
            {"aud": [CLIENT_ID, "another-client"]},
            (),
            "unavailable",
            "id_token_authorized_party_missing",
        ),
        ({"iat": int(time.time()) + 3600}, (), "unavailable", "id_token_issued_in_future"),
        ({}, ("sub",), "unavailable", "id_token_claims_rejected"),
        ({}, ("iss",), "unavailable", "id_token_claims_rejected"),
        ({"sub": "s" * 256}, (), "unavailable", "id_token_subject_invalid"),
        ({"sub": "line\nbreak"}, (), "unavailable", "id_token_subject_invalid"),
        ({}, ("exp",), "unavailable", "id_token_claims_rejected"),
    ],
)
async def test_id_tokens_with_unacceptable_claims_are_rejected(
    claims: dict[str, Any], dropped: tuple[str, ...], code: str, reason: str
) -> None:
    provider = FakeProvider()
    provider.claims = claims
    provider.drop_claims = set(dropped)
    client = _client(provider)
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert (failure.value.code, failure.value.reason) == (code, reason)


async def test_several_audiences_are_accepted_with_the_authorized_party() -> None:
    provider = FakeProvider()
    provider.claims = {"aud": [CLIENT_ID, "another-client"], "azp": CLIENT_ID}
    client = _client(provider)
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert identity.subject == "subject-1"


async def test_a_token_signed_with_the_client_secret_is_rejected() -> None:
    """An HMAC token would let anyone who knows the client secret sign in as anybody."""
    provider = FakeProvider()
    client = _client(provider)
    try:
        request = Request()
        await _url(client, request)
        now = int(time.time())
        provider.id_token_override = jwt.encode(
            {
                "iss": ISSUER,
                "aud": CLIENT_ID,
                "sub": "subject-1",
                "iat": now,
                "exp": now + 300,
                "nonce": request.nonce,
            },
            CLIENT_SECRET,
            algorithm="HS256",
        )
        with pytest.raises(SsoProviderError) as failure:
            await client.authenticate(
                code="code-1", code_verifier=request.verifier, nonce=request.nonce
            )
    finally:
        await client.aclose()
    assert failure.value.reason == "id_token_algorithm_rejected"


async def test_an_unsigned_token_is_rejected() -> None:
    provider = FakeProvider()
    client = _client(provider)
    try:
        request = Request()
        await _url(client, request)
        now = int(time.time())
        header = b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
        payload = b64url(
            json.dumps(
                {
                    "iss": ISSUER,
                    "aud": CLIENT_ID,
                    "sub": "subject-1",
                    "iat": now,
                    "exp": now + 300,
                    "nonce": request.nonce,
                }
            ).encode()
        )
        provider.id_token_override = f"{header}.{payload}."
        with pytest.raises(SsoProviderError) as failure:
            await client.authenticate(
                code="code-1", code_verifier=request.verifier, nonce=request.nonce
            )
    finally:
        await client.aclose()
    assert failure.value.reason == "id_token_algorithm_rejected"


async def test_a_token_signed_by_an_unpublished_key_is_rejected() -> None:
    provider = FakeProvider()
    # The token names the published key ID but is signed with another key.
    provider.private_pem = RSA_KEY_2[0]
    client = _client(provider)
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert failure.value.reason == "id_token_signature_rejected"


async def test_rotated_keys_are_fetched_again_but_not_on_every_unknown_key() -> None:
    provider = FakeProvider()
    clock = Clock()
    client = _client(provider, clock=clock)
    try:
        await _sign_in(client, provider)
        assert provider.calls.count("/keys") == 1

        provider.private_pem, provider.jwk = RSA_KEY_2
        provider.keys = [provider.jwk]
        # Right after a fetch an unknown key ID does not trigger another one.
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
        assert failure.value.reason == "id_token_key_unknown"
        assert provider.calls.count("/keys") == 1

        clock.now += 61
        identity = await _sign_in(client, provider)
        assert identity.subject == "subject-1"
        assert provider.calls.count("/keys") == 2
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"issuer": f"{ISSUER}/"}, "discovery_issuer_mismatch"),
        ({"token_endpoint": "http://idp.example.com/token"}, "discovery_endpoint_invalid"),
        ({"jwks_uri": None}, "discovery_endpoint_invalid"),
        ({"authorization_endpoint": "javascript:alert(1)"}, "discovery_endpoint_invalid"),
        (
            {"id_token_signing_alg_values_supported": ["HS256", "none"]},
            "discovery_no_supported_algorithm",
        ),
    ],
)
async def test_unusable_provider_metadata_is_rejected(
    overrides: dict[str, Any], reason: str
) -> None:
    provider = FakeProvider()
    provider.metadata_overrides = overrides
    client = _client(provider)
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _url(client, Request())
        health = await client.health()
    finally:
        await client.aclose()
    assert (failure.value.code, failure.value.reason) == ("unavailable", reason)
    assert (health.status, health.error) == ("unhealthy", reason)


async def test_a_redirecting_discovery_document_is_not_followed() -> None:
    provider = FakeProvider()
    provider.discovery_status = 302
    client = _client(provider)
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _url(client, Request())
    finally:
        await client.aclose()
    assert failure.value.reason == "discovery_failed"
    assert provider.calls == ["/.well-known/openid-configuration"]


async def test_an_unreachable_provider_is_unavailable_and_recovers() -> None:
    provider = FakeProvider()
    provider.down = True
    clock = Clock()
    client = _client(provider, clock=clock)
    try:
        assert (await client.health()).status == "unknown"
        with pytest.raises(SsoProviderError) as failure:
            await _url(client, Request())
        assert (failure.value.code, failure.value.reason) == (
            "unavailable",
            "discovery_unreachable",
        )
        assert (await client.health()).status == "unhealthy"
        assert provider.attempts == 1

        # A provider that is down is not asked again for every sign-in attempt.
        provider.down = False
        with pytest.raises(SsoProviderError):
            await _url(client, Request())
        assert provider.attempts == 1

        clock.now += 6
        await _sign_in(client, provider)
        assert (await client.health()).status == "healthy"
    finally:
        await client.aclose()


async def test_cached_signing_keys_and_metadata_survive_a_failed_refresh() -> None:
    provider = FakeProvider()
    clock = Clock()
    client = _client(provider, clock=clock)
    try:
        await _sign_in(client, provider)
        clock.now += 3601
        provider.keys_status = 503
        provider.discovery_status = 503
        await _sign_in(client, provider)
        assert provider.calls.count("/keys") == 2
        assert provider.calls.count("/.well-known/openid-configuration") == 2
        # The failed refreshes are not repeated for every sign-in.
        await _sign_in(client, provider)
        assert provider.calls.count("/keys") == 2
        assert provider.calls.count("/.well-known/openid-configuration") == 2
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("error", "code", "reason"),
    [
        ("invalid_grant", "expired", "token_invalid_grant"),
        ("access_denied", "provider_denied", "token_access_denied"),
        ("invalid_client", "unavailable", "token_endpoint_rejected"),
    ],
)
async def test_token_endpoint_errors_are_classified(error: str, code: str, reason: str) -> None:
    provider = FakeProvider()
    provider.token_status = 400
    provider.token_error = {"error": error, "error_description": "never shown or logged"}
    client = _client(provider)
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert (failure.value.code, failure.value.reason) == (code, reason)
    # A single-use code is never sent twice.
    assert len(provider.token_requests) == 1


async def test_userinfo_supplies_an_email_the_id_token_lacks() -> None:
    provider = FakeProvider()
    provider.drop_claims = {"email", "email_verified", "name"}
    provider.userinfo = {
        "sub": "subject-1",
        "email": "ada@example.com",
        "email_verified": "true",
        "given_name": "Ada",
        "family_name": "Lovelace",
    }
    client = _client(provider)
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert (identity.email, identity.email_verified, identity.name) == (
        "ada@example.com",
        True,
        "Ada Lovelace",
    )


async def test_userinfo_for_another_subject_is_rejected() -> None:
    provider = FakeProvider()
    provider.drop_claims = {"email", "email_verified"}
    provider.userinfo = {"sub": "subject-2", "email": "eve@example.com", "email_verified": True}
    client = _client(provider)
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert failure.value.reason == "userinfo_subject_mismatch"


@pytest.mark.parametrize(
    ("claims", "trust_email", "verified"),
    [
        ({"email_verified": True}, False, True),
        ({"email_verified": "TRUE"}, False, True),
        ({"email_verified": "yes"}, False, False),
        ({"email_verified": 1}, False, False),
        ({"email_verified": False}, False, False),
        ({"email_verified": False}, True, True),
    ],
)
async def test_an_email_counts_as_verified_only_when_the_provider_says_so(
    claims: dict[str, Any], trust_email: bool, verified: bool
) -> None:
    provider = FakeProvider()
    provider.claims = claims
    client = _client(provider, trust_email=trust_email)
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert identity.email_verified is verified


async def test_an_oversized_response_is_rejected() -> None:
    provider = FakeProvider()
    provider.metadata_overrides["padding"] = "x" * (1024 * 1024 + 1)
    client = _client(provider)
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _url(client, Request())
    finally:
        await client.aclose()
    assert failure.value.reason == "discovery_response_too_large"


async def test_the_response_issuer_must_be_the_configured_one() -> None:
    client = _client(FakeProvider())
    try:
        assert client.accepts_response_issuer(None)
        assert client.accepts_response_issuer(ISSUER)
        assert not client.accepts_response_issuer("https://evil.example.com")
    finally:
        await client.aclose()


# --- Google ---


async def test_google_accepts_both_issuer_forms_and_names_one() -> None:
    provider = FakeProvider(
        issuer="accounts.google.com", discovery_issuer="https://accounts.google.com"
    )
    client = _client(provider, type="google", issuer="")
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert identity.issuer == "https://accounts.google.com"
    assert provider.calls[0] == "/.well-known/openid-configuration"


@pytest.mark.parametrize(
    ("email", "claims", "verified"),
    [
        ("ada@gmail.com", {}, True),
        ("ada@googlemail.com", {}, True),
        ("ada@example.com", {"hd": "example.com"}, True),
        # A Google account made with an address elsewhere: Google confirmed it once, at
        # sign-up, and does not know who receives its mail now.
        ("ada@example.com", {}, False),
        ("ada@gmail.com", {"email_verified": False}, False),
    ],
)
async def test_google_vouches_only_for_addresses_it_is_authoritative_for(
    email: str, claims: dict[str, Any], verified: bool
) -> None:
    provider = FakeProvider(
        issuer="https://accounts.google.com", discovery_issuer="https://accounts.google.com"
    )
    provider.email = email
    provider.claims = claims
    client = _client(provider, type="google", issuer="")
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert (identity.email, identity.email_verified) == (email, verified)


async def test_google_hosted_domain_is_requested_and_enforced() -> None:
    provider = FakeProvider(
        issuer="https://accounts.google.com", discovery_issuer="https://accounts.google.com"
    )
    client = _client(provider, type="google", issuer="", hosted_domain="example.com")
    try:
        provider.claims = {"hd": "example.com"}
        identity = await _sign_in(client, provider)
        assert parse_qs(urlsplit(provider.authorization_urls[-1]).query)["hd"] == ["example.com"]

        # A personal account, or one of another Workspace domain, has no or another hd.
        provider.claims = {}
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert identity.email == "Ada@Example.com"
    assert (failure.value.code, failure.value.reason) == (
        "provider_denied",
        "id_token_hosted_domain_rejected",
    )


# --- Microsoft Entra ID ---


async def test_microsoft_single_tenant_trusts_the_tenants_addresses() -> None:
    issuer = f"https://login.microsoftonline.com/{TENANT}/v2.0"
    provider = FakeProvider(issuer=issuer)
    # Entra ID sends no email_verified, and only the sign-in name without the email scope.
    provider.drop_claims = {"email", "email_verified"}
    provider.claims = {"preferred_username": "ada@example.com", "tid": TENANT}
    client = _client(provider, type="microsoft", issuer="", tenant=TENANT)
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert (identity.issuer, identity.email, identity.email_verified) == (
        issuer,
        "ada@example.com",
        True,
    )


async def test_microsoft_tenant_named_by_domain_takes_the_discovered_issuer() -> None:
    issuer = f"https://login.microsoftonline.com/{TENANT}/v2.0"
    provider = FakeProvider(issuer=issuer)
    client = _client(provider, type="microsoft", issuer="", tenant="example.onmicrosoft.com")
    try:
        identity = await _sign_in(client, provider)
        # The authorization response of another tenant is not this one's (RFC 9207).
        assert client.accepts_response_issuer(issuer)
        assert not client.accepts_response_issuer(
            f"https://login.microsoftonline.com/{OTHER_TENANT}/v2.0"
        )
        # Another tenant's token is not this tenant's.
        provider.claims = {"iss": f"https://login.microsoftonline.com/{OTHER_TENANT}/v2.0"}
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert identity.issuer == issuer
    assert failure.value.reason == "id_token_issuer_rejected"


@pytest.mark.parametrize(
    ("tenant_id", "claims", "verified"),
    [
        # nOAuth: any tenant's administrator can set the email claim of their users.
        (OTHER_TENANT, {}, False),
        (OTHER_TENANT, {"xms_edov": True}, True),
        # A personal account's address was confirmed once, at sign-up.
        (MICROSOFT_CONSUMERS_TENANT, {}, False),
    ],
)
async def test_microsoft_shared_tenants_verify_addresses_per_account(
    tenant_id: str, claims: dict[str, Any], verified: bool
) -> None:
    template = "https://login.microsoftonline.com/{tenantid}/v2.0"
    provider = FakeProvider(
        issuer=f"https://login.microsoftonline.com/{tenant_id}/v2.0", discovery_issuer=template
    )
    provider.drop_claims = {"email_verified"}
    provider.claims = {"tid": tenant_id, **claims}
    client = _client(provider, type="microsoft", issuer="", tenant="common")
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert identity.issuer == f"https://login.microsoftonline.com/{tenant_id}/v2.0"
    assert identity.email_verified is verified


async def test_microsoft_shared_tenants_bind_the_issuer_to_the_tenant_claim() -> None:
    template = "https://login.microsoftonline.com/{tenantid}/v2.0"
    provider = FakeProvider(
        issuer=f"https://login.microsoftonline.com/{TENANT}/v2.0", discovery_issuer=template
    )
    provider.claims = {"tid": OTHER_TENANT}
    client = _client(provider, type="microsoft", issuer="", tenant="organizations")
    try:
        with pytest.raises(SsoProviderError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert failure.value.reason == "id_token_issuer_rejected"


# --- GitHub ---


def _github(fake: FakeGithub, **changes: Any) -> GithubProvider:
    config = _config(
        id="github",
        type="github",
        name="GitHub",
        issuer="",
        scopes=("read:user", "user:email"),
        **changes,
    )
    return GithubProvider(
        config, redirect_uri=REDIRECT_URI, transport=httpx.MockTransport(fake.handler)
    )


async def _github_sign_in(client: GithubProvider, fake: FakeGithub) -> SsoIdentity:
    request = Request()
    code = fake.authorize(await _url(client, request))
    return await client.authenticate(code=code, code_verifier=request.verifier, nonce=request.nonce)


async def test_github_names_the_person_by_user_id_and_verified_primary_address() -> None:
    fake = FakeGithub()
    client = _github(fake)
    try:
        request = Request()
        url = await _url(client, request)
        code = fake.authorize(url)
        identity = await client.authenticate(
            code=code, code_verifier=request.verifier, nonce=request.nonce
        )
    finally:
        await client.aclose()
    query = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
    assert url.startswith("https://github.com/login/oauth/authorize?")
    assert (query["scope"], query["state"], query["allow_signup"]) == (
        "read:user user:email",
        request.state,
        "false",
    )
    assert identity == SsoIdentity(
        issuer="https://github.com",
        subject="4242",
        email="ada@example.com",
        email_verified=True,
        name="Ada Lovelace",
    )
    (token_request,) = fake.token_requests
    assert _form(token_request)["client_secret"] == CLIENT_SECRET
    assert [request.url.host for request in fake.api_requests] == ["api.github.com"] * 2


@pytest.mark.parametrize(
    ("emails", "expected"),
    [
        (
            [{"email": "ada@example.com", "primary": True, "verified": False}],
            ("ada@example.com", False),
        ),
        ([{"email": "ada@example.com", "primary": False, "verified": True}], (None, False)),
        (None, (None, False)),
    ],
)
async def test_github_addresses_count_only_when_primary_and_verified(
    emails: list[dict[str, Any]] | None, expected: tuple[str | None, bool]
) -> None:
    fake = FakeGithub()
    fake.emails = emails
    client = _github(fake)
    try:
        identity = await _github_sign_in(client, fake)
    finally:
        await client.aclose()
    assert (identity.email, identity.email_verified) == expected


async def test_github_errors_answered_with_http_200_are_classified() -> None:
    fake = FakeGithub()
    fake.token_answer = {"error": "bad_verification_code"}
    client = _github(fake)
    try:
        with pytest.raises(SsoProviderError) as expired:
            await _github_sign_in(client, fake)
        fake.token_answer = {"error": "incorrect_client_credentials"}
        with pytest.raises(SsoProviderError) as broken:
            await _github_sign_in(client, fake)
        health = await client.health()
    finally:
        await client.aclose()
    assert (expired.value.code, broken.value.code) == ("expired", "unavailable")
    assert (health.status, health.error) == ("unhealthy", "token_endpoint_rejected")


async def test_github_enterprise_server_uses_its_own_address() -> None:
    fake = FakeGithub()
    client = _github(fake, url="https://git.example.com")
    try:
        url = await _url(client, Request())
        fake.authorize(url)
        identity = await _github_sign_in(client, fake)
    finally:
        await client.aclose()
    assert url.startswith("https://git.example.com/login/oauth/authorize?")
    assert identity.issuer == "https://git.example.com"
    assert {request.url.path for request in fake.api_requests} == {
        "/api/v3/user",
        "/api/v3/user/emails",
    }
