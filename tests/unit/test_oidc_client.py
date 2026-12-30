"""The single sign-on client against a scripted OpenID Connect provider."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from jose import jwt

from cognis.providers.auth.oidc import (
    OidcClient,
    OidcClientSettings,
    OidcError,
    _profile_claims,
)
from tests.unit.oidc_fake_provider import (
    CLIENT_ID,
    CLIENT_SECRET,
    EC_KEY,
    ISSUER,
    REDIRECT_URI,
    RSA_KEY_2,
    FakeProvider,
    b64url,
)


class Clock:
    """A monotonic clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _client(
    provider: FakeProvider,
    *,
    client_secret: str = CLIENT_SECRET,
    clock: Clock | None = None,
) -> OidcClient:
    return OidcClient(
        OidcClientSettings(
            issuer=ISSUER,
            client_id=CLIENT_ID,
            client_secret=client_secret,
            scopes=("openid", "email", "profile"),
            redirect_uri=REDIRECT_URI,
        ),
        transport=httpx.MockTransport(provider.handler),
        monotonic=clock or Clock(),
    )


async def _sign_in(client: OidcClient, provider: FakeProvider) -> Any:
    request = await client.authorization_request()
    code = provider.authorize(request.url)
    return await client.authenticate(
        code=code, code_verifier=request.code_verifier, nonce=request.nonce
    )


async def test_a_code_requested_by_someone_else_is_refused() -> None:
    """PKCE: the verifier of another request does not redeem the code."""
    provider = FakeProvider()
    client = _client(provider)
    try:
        request = await client.authorization_request()
        other = await client.authorization_request()
        code = provider.authorize(request.url)
        with pytest.raises(OidcError) as failure:
            await client.authenticate(
                code=code, code_verifier=other.code_verifier, nonce=request.nonce
            )
    finally:
        await client.aclose()
    assert (failure.value.code, failure.value.reason) == ("expired", "token_invalid_grant")


def _form(request: httpx.Request) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(request.content.decode()).items()}


async def test_authorization_request_carries_state_nonce_and_pkce() -> None:
    provider = FakeProvider()
    provider.metadata_overrides["authorization_endpoint"] = f"{ISSUER}/authorize?tenant=main"
    client = _client(provider)
    try:
        first = await client.authorization_request()
        second = await client.authorization_request()
    finally:
        await client.aclose()

    url = urlsplit(first.url)
    query = {name: values[0] for name, values in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{ISSUER}/authorize"
    # A query the provider published on its endpoint is kept.
    assert query["tenant"] == "main"
    assert query["response_type"] == "code"
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == REDIRECT_URI
    assert query["scope"] == "openid email profile"
    assert query["state"] == first.state
    assert query["nonce"] == first.nonce
    assert query["code_challenge_method"] == "S256"
    assert query["code_challenge"] == b64url(hashlib.sha256(first.code_verifier.encode()).digest())
    assert 43 <= len(first.code_verifier) <= 128
    assert len({first.state, second.state, first.nonce, second.nonce}) == 4
    assert first.code_verifier != second.code_verifier
    # The metadata is fetched once and reused.
    assert provider.calls == ["/.well-known/openid-configuration"]


async def test_authenticate_returns_the_validated_identity() -> None:
    provider = FakeProvider()
    client = _client(provider)
    try:
        request = await client.authorization_request()
        code = provider.authorize(request.url)
        identity = await client.authenticate(
            code=code, code_verifier=request.code_verifier, nonce=request.nonce
        )
        health = await client.health()
    finally:
        await client.aclose()

    assert identity.issuer == ISSUER
    assert identity.subject == "subject-1"
    assert identity.email == "Ada@Example.com"
    assert identity.email_verified is True
    assert identity.name == "Ada Lovelace"
    assert health.status == "healthy"

    (token_request,) = provider.token_requests
    form = _form(token_request)
    assert form == {
        "grant_type": "authorization_code",
        "code": "code-1",
        "redirect_uri": REDIRECT_URI,
        "code_verifier": request.code_verifier,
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


async def test_public_client_sends_only_its_client_id() -> None:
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
        with pytest.raises(OidcError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert failure.value.reason == "token_auth_method_unsupported"
    assert provider.token_requests == []


@pytest.mark.parametrize(
    ("claims", "dropped", "code", "reason"),
    [
        ({"aud": "another-client"}, (), "unavailable", "id_token_claims_rejected"),
        ({"iss": "https://evil.example.com"}, (), "unavailable", "id_token_claims_rejected"),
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
        with pytest.raises(OidcError) as failure:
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
        request = await client.authorization_request()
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
        with pytest.raises(OidcError) as failure:
            await client.authenticate(
                code="code-1", code_verifier=request.code_verifier, nonce=request.nonce
            )
    finally:
        await client.aclose()
    assert failure.value.reason == "id_token_algorithm_rejected"


async def test_an_unsigned_token_is_rejected() -> None:
    provider = FakeProvider()
    client = _client(provider)
    try:
        request = await client.authorization_request()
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
        with pytest.raises(OidcError) as failure:
            await client.authenticate(
                code="code-1", code_verifier=request.code_verifier, nonce=request.nonce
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
        with pytest.raises(OidcError) as failure:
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

        # The provider rotates to a new key.
        provider.private_pem, provider.jwk = RSA_KEY_2
        provider.keys = [provider.jwk]

        # Right after a fetch an unknown key ID does not trigger another one.
        with pytest.raises(OidcError) as failure:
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
        ({"issuer": "https://idp.example.com/realms/main/"}, "discovery_issuer_mismatch"),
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
        with pytest.raises(OidcError) as failure:
            await client.authorization_request()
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
        with pytest.raises(OidcError) as failure:
            await client.authorization_request()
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
        with pytest.raises(OidcError) as failure:
            await client.authorization_request()
        assert (failure.value.code, failure.value.reason) == (
            "unavailable",
            "discovery_unreachable",
        )
        assert (await client.health()).status == "unhealthy"
        assert provider.attempts == 1

        # A provider that is down is not asked again for every sign-in attempt.
        provider.down = False
        with pytest.raises(OidcError) as failure:
            await client.authorization_request()
        assert failure.value.reason == "discovery_unreachable"
        assert provider.attempts == 1

        clock.now += 6
        await _sign_in(client, provider)
        assert (await client.health()).status == "healthy"
    finally:
        await client.aclose()


async def test_missing_signing_keys_are_fetched_again_after_a_pause() -> None:
    provider = FakeProvider()
    provider.keys_status = 503
    clock = Clock()
    client = _client(provider, clock=clock)
    try:
        with pytest.raises(OidcError) as failure:
            await _sign_in(client, provider)
        assert failure.value.reason == "jwks_failed"
        assert (await client.health()).error == "jwks_failed"
        assert provider.calls.count("/keys") == 1

        provider.keys_status = 200
        with pytest.raises(OidcError) as failure:
            await _sign_in(client, provider)
        assert failure.value.reason == "jwks_failed"
        assert provider.calls.count("/keys") == 1

        clock.now += 6
        await _sign_in(client, provider)
        assert provider.calls.count("/keys") == 2
        assert (await client.health()).status == "healthy"
    finally:
        await client.aclose()


async def test_cached_signing_keys_survive_a_failed_refresh() -> None:
    provider = FakeProvider()
    clock = Clock()
    client = _client(provider, clock=clock)
    try:
        await _sign_in(client, provider)
        clock.now += 3601
        provider.keys_status = 503
        # The keys are too old to trust blindly, the refresh fails, they keep working.
        await _sign_in(client, provider)
        assert provider.calls.count("/keys") == 2
        await _sign_in(client, provider)
        assert provider.calls.count("/keys") == 2
    finally:
        await client.aclose()


async def test_cached_metadata_survives_a_failed_refresh() -> None:
    provider = FakeProvider()
    clock = Clock()
    client = _client(provider, clock=clock)
    try:
        await client.authorization_request()
        clock.now += 3601
        provider.discovery_status = 503
        # The refresh fails, the cached endpoints keep working.
        request = await client.authorization_request()
        assert request.url.startswith(f"{ISSUER}/authorize?")
        assert provider.calls.count("/.well-known/openid-configuration") == 2
        # The failed refresh is not repeated for every sign-in.
        await client.authorization_request()
        assert provider.calls.count("/.well-known/openid-configuration") == 2

        clock.now += 61
        provider.discovery_status = 200
        await client.authorization_request()
        assert provider.calls.count("/.well-known/openid-configuration") == 3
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
        with pytest.raises(OidcError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert (failure.value.code, failure.value.reason) == (code, reason)
    # A single-use code is never sent twice.
    assert len(provider.token_requests) == 1


async def test_a_token_response_without_an_id_token_is_rejected() -> None:
    provider = FakeProvider()
    provider.token_error = {"access_token": "access-1", "token_type": "Bearer"}
    client = _client(provider)
    try:
        with pytest.raises(OidcError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert failure.value.reason == "token_response_without_id_token"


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
        with pytest.raises(OidcError) as failure:
            await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert failure.value.reason == "userinfo_subject_mismatch"


async def test_a_failing_userinfo_endpoint_leaves_the_identity_without_email() -> None:
    provider = FakeProvider()
    provider.drop_claims = {"email", "email_verified"}
    provider.userinfo_status = 500
    client = _client(provider)
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    assert (identity.subject, identity.email, identity.email_verified) == (
        "subject-1",
        None,
        False,
    )


async def test_an_id_token_without_access_token_skips_the_access_token_hash() -> None:
    provider = FakeProvider()
    provider.include_access_token = False
    provider.drop_claims = {"email", "email_verified"}
    client = _client(provider)
    try:
        identity = await _sign_in(client, provider)
    finally:
        await client.aclose()
    # No access token: UserInfo cannot be asked either.
    assert identity.email is None
    assert "/userinfo" not in provider.calls


async def test_an_oversized_response_is_rejected() -> None:
    provider = FakeProvider()
    provider.metadata_overrides["padding"] = "x" * (1024 * 1024 + 1)
    client = _client(provider)
    try:
        with pytest.raises(OidcError) as failure:
            await client.authorization_request()
    finally:
        await client.aclose()
    assert failure.value.reason == "discovery_response_too_large"


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        ({"email": " ada@example.com ", "email_verified": True}, ("ada@example.com", True, None)),
        ({"email": "ada@example.com", "email_verified": "TRUE"}, ("ada@example.com", True, None)),
        ({"email": "ada@example.com", "email_verified": "yes"}, ("ada@example.com", False, None)),
        ({"email": "ada@example.com", "email_verified": 1}, ("ada@example.com", False, None)),
        ({"email": "ada@example.com"}, ("ada@example.com", False, None)),
        ({"email": ["ada@example.com"], "email_verified": True}, (None, True, None)),
        ({"email": "a" * 321, "email_verified": True}, (None, True, None)),
        ({"name": "  Ada\x00 Lovelace  "}, (None, False, "Ada Lovelace")),
        ({"name": 7, "family_name": "Lovelace"}, (None, False, "Lovelace")),
        ({"name": "n" * 300}, (None, False, "n" * 200)),
    ],
)
def test_profile_claims_are_normalized(
    claims: dict[str, Any], expected: tuple[str | None, bool, str | None]
) -> None:
    assert _profile_claims(claims) == expected
