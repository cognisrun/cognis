"""The controller's environment belongs to the instance, not to personal providers."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from cognis.api.app import create_app
from cognis.core.system_management import (
    SystemManagementDependencies,
    handle_system_management_tool,
)
from cognis.models.config import ModelInfo
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.credential_policy import (
    ProviderCredentialError,
    personal_request_kwargs,
    personal_wire_model,
)
from cognis.providers.llm.errors import LLMStreamProviderError
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import LLMProvider, User
from cognis.store.queries import create_llm_provider, create_user

INSTANCE_VALUE = "synthetic-instance-value"
OWN_VALUE = "synthetic-own-value"
ENV_NAME = "SYNTHETIC_CONTROLLER_VARIABLE"
ENV_AUTH = {"mode": "env", "env_var": ENV_NAME}
FORBIDDEN = "provider_environment_forbidden"
USERS = {
    "admin@example.com": "admin",
    "alice@example.com": "user",
    "viewer@example.com": "viewer",
}


class Endpoint:
    """A loopback model server that records what reaches it."""

    def __init__(self) -> None:
        self.received: list[str] = []
        # Status and body of every POST answer.
        self.post_answer: tuple[int, dict[str, Any]] = (400, {"data": [{"id": "gpt-4o"}]})
        endpoint = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                length = int(self.headers.get("content-length", 0))
                body = self.rfile.read(length).decode()
                endpoint.received.append(f"{self.path}\n{self.headers}\n{body}")
                status, answer = (
                    (200, {"data": [{"id": "gpt-4o"}]})
                    if self.command == "GET"
                    else endpoint.post_answer
                )
                payload = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _answer  # noqa: N815

            def log_message(self, *args: Any) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def text(self) -> str:
        return "\n".join(self.received)


@pytest.fixture
def endpoint() -> Iterator[Endpoint]:
    server = Endpoint()
    yield server
    server.server.shutdown()
    server.server.server_close()


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> Iterator[TestClient]:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    for name in (
        ENV_NAME,
        "OPENAI_API_KEY",
        "GROQ_API_KEY",
        "LITELLM_PROXY_API_KEY",
        "AZURE_OPENAI_AD_TOKEN",
        "OR_SITE_URL",
        "OR_APP_NAME",
    ):
        monkeypatch.setenv(name, INSTANCE_VALUE)
    caplog.set_level(logging.DEBUG, logger="cognis")
    with TestClient(create_app()) as test_client:
        app = test_client.app

        async def seed() -> None:
            async with app.state.session_factory() as session:
                for email, role in USERS.items():
                    await create_user(
                        session, email=email, name=email, password_hash="x", role=role
                    )
                await session.commit()

        test_client.portal.call(seed)
        yield test_client
    assert INSTANCE_VALUE not in caplog.text


def headers(client: TestClient, email: str) -> dict[str, str]:
    token = client.app.state.auth_provider.sign_access_token(email, "Name", USERS[email])
    return {"Authorization": f"Bearer {token}"}


def config(url: str, auth: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "preset": "openai",
        "base_url": url,
        "default_model": "gpt-4o",
        "models": [{"model_id": "gpt-4o"}],
        **({"auth_config": auth} if auth else {}),
        **extra,
    }


def store(
    client: TestClient, owner: str, value: dict[str, Any], *, location: str = "controller"
) -> None:
    async def write() -> None:
        async with client.app.state.session_factory() as session:
            await create_llm_provider(
                session,
                provider_id="stored",
                display_name="Stored",
                location=location,
                backend="litellm",
                owner_email=owner,
                config=value,
                status="active",
            )
            await session.commit()

    client.portal.call(write)


def store_secret(client: TestClient, value: str, owner: str, scope: str) -> None:
    async def write() -> None:
        await client.app.state.providers.secrets.set_secret("model-key", value, owner, scope=scope)

    client.portal.call(write)


def create(client: TestClient, email: str, value: dict[str, Any]) -> Any:
    return client.post(
        "/api/v1/llm-providers",
        headers=headers(client, email),
        json={
            "provider_id": "created",
            "display_name": "Created",
            "location": "controller",
            "backend": "litellm",
            "config": value,
        },
    )


def use(client: TestClient, email: str) -> tuple[Any, Any]:
    """Discover the models of the stored provider and test its connection."""

    base = "/api/v1/llm-providers/stored"
    auth = headers(client, email)
    discovered = client.post(f"{base}/discover-models", headers=auth)
    tested = client.post(f"{base}/test", headers=auth)
    assert INSTANCE_VALUE not in discovered.text + tested.text
    return discovered, tested


@pytest.mark.parametrize("email", ["admin@example.com", "alice@example.com"])
@pytest.mark.parametrize("mode", ["env", " ENV "])
def test_create_personal_provider_with_environment_is_refused(
    client: TestClient, endpoint: Endpoint, email: str, mode: str
) -> None:
    response = create(client, email, config(endpoint.url, {**ENV_AUTH, "mode": mode}))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == FORBIDDEN
    assert "Store the key as a credential" in response.json()["error"]["message"]
    listed = client.get("/api/v1/llm-providers", headers=headers(client, email))
    assert "created" not in [item["provider_id"] for item in listed.json()["items"]]


def test_viewer_cannot_create_or_preview(client: TestClient, endpoint: Endpoint) -> None:
    assert create(client, "viewer@example.com", config(endpoint.url, ENV_AUTH)).status_code == 403
    for route in ("discover-models-preview", "enrich-models-preview"):
        response = client.post(
            f"/api/v1/llm-providers/{route}",
            headers=headers(client, "viewer@example.com"),
            json={
                "preset": "openai",
                "base_url": endpoint.url,
                "env_var": ENV_NAME,
                "model_ids": ["gpt-4o"],
            },
        )
        assert response.status_code == 403
    assert endpoint.received == []


def test_only_administrators_create_shared_providers_with_environment(
    client: TestClient, endpoint: Endpoint
) -> None:
    shared = config(endpoint.url, ENV_AUTH, scope="system")
    assert create(client, "alice@example.com", shared).status_code == 403
    response = create(client, "admin@example.com", shared)
    assert response.status_code == 200
    assert response.json()["owner_email"] == SYSTEM_USER_EMAIL


def test_update_and_change_of_owner_follow_the_rule(client: TestClient, endpoint: Endpoint) -> None:
    store(client, SYSTEM_USER_EMAIL, config(endpoint.url, ENV_AUTH, scope="system"))
    url = "/api/v1/llm-providers/stored"
    admin = headers(client, "admin@example.com")

    for change in (
        {"owner_scope": "user"},
        {"owner_scope": "user", "config": config(endpoint.url, ENV_AUTH, scope="user")},
    ):
        response = client.put(url, headers=admin, json=change)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == FORBIDDEN
    assert client.get(url, headers=admin).json()["owner_email"] == SYSTEM_USER_EMAIL

    stored_key = {"mode": "secret", "secret_name": "model-key"}
    response = client.put(
        url,
        headers=admin,
        json={"owner_scope": "user", "config": config(endpoint.url, stored_key, scope="user")},
    )
    assert response.status_code == 200
    assert response.json()["owner_email"] == "admin@example.com"

    response = client.put(url, headers=admin, json={"config": config(endpoint.url, ENV_AUTH)})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == FORBIDDEN


@pytest.mark.parametrize("email", ["admin@example.com", "alice@example.com"])
def test_stored_personal_provider_is_refused_before_any_request(
    client: TestClient, endpoint: Endpoint, email: str
) -> None:
    store(client, email, config(endpoint.url, ENV_AUTH))

    discovered, tested = use(client, email)

    assert discovered.status_code == 400
    assert discovered.json()["error"]["code"] == FORBIDDEN
    assert tested.json()["ok"] is False
    assert "Store the key as a credential" in tested.json()["error_detail"]
    assert endpoint.received == []
    # It can still be disabled.
    response = client.put(
        "/api/v1/llm-providers/stored",
        headers=headers(client, email),
        json={"status": "disabled"},
    )
    assert response.status_code == 200


def test_provider_that_became_personal_in_the_store_is_refused(
    client: TestClient, endpoint: Endpoint
) -> None:
    store(client, SYSTEM_USER_EMAIL, config(endpoint.url, ENV_AUTH))

    async def change_owner() -> None:
        async with client.app.state.session_factory() as session:
            await session.execute(update(LLMProvider).values(owner_email="alice@example.com"))
            await session.commit()

    client.portal.call(change_owner)

    discovered, _ = use(client, "alice@example.com")
    assert discovered.json()["error"]["code"] == FORBIDDEN
    assert endpoint.received == []


def test_personal_provider_has_no_implicit_vendor_key(
    client: TestClient, endpoint: Endpoint
) -> None:
    store(client, "alice@example.com", config(endpoint.url))

    discovered, tested = use(client, "alice@example.com")

    assert discovered.json()["error"]["code"] == "provider_credential_missing"
    assert tested.json()["ok"] is False
    assert "no usable credential" in tested.json()["error_detail"]
    assert endpoint.received == []


@pytest.mark.parametrize("auth", [ENV_AUTH, None])
def test_shared_provider_keeps_using_the_environment(
    client: TestClient, endpoint: Endpoint, auth: dict[str, Any] | None
) -> None:
    store(client, SYSTEM_USER_EMAIL, config(endpoint.url, auth))

    discovered, _ = use(client, "admin@example.com")

    assert discovered.status_code == 200
    sent = [request for request in endpoint.received if "Say hello" in request]
    assert sent
    assert all(f"Bearer {INSTANCE_VALUE}" in request for request in sent)


@pytest.mark.parametrize("preset", ["openai_compatible", "litellm_proxy"])
@pytest.mark.parametrize("path", ["", "/api.groq.com/openai/v1"])
def test_keyless_personal_provider_never_sends_an_instance_key(
    client: TestClient, endpoint: Endpoint, preset: str, path: str
) -> None:
    value = config(endpoint.url + path, {"mode": "none"}, preset=preset)
    store(client, "alice@example.com", value)

    use(client, "alice@example.com")

    assert any("gpt-4o" in request for request in endpoint.received)
    assert INSTANCE_VALUE not in endpoint.text


def test_preview_follows_the_future_owner(client: TestClient, endpoint: Endpoint) -> None:
    payload = {
        "preset": "openai",
        "base_url": endpoint.url,
        "env_var": ENV_NAME,
        "model_ids": ["gpt-4o"],
    }
    for route in ("discover-models-preview", "enrich-models-preview"):
        url = f"/api/v1/llm-providers/{route}"
        for scope in ({}, {"owner_scope": "user"}, {"owner_scope": "system"}):
            response = client.post(
                url, headers=headers(client, "alice@example.com"), json={**payload, **scope}
            )
            assert response.status_code == 403
        admin = headers(client, "admin@example.com")
        for scope in ({}, {"owner_scope": "user"}):
            response = client.post(url, headers=admin, json={**payload, **scope})
            assert response.status_code == 400
            assert response.json()["error"]["code"] == FORBIDDEN
        assert INSTANCE_VALUE not in endpoint.text

    shared = {**payload, "owner_scope": "system"}
    response = client.post(
        "/api/v1/llm-providers/discover-models-preview", headers=admin, json=shared
    )
    assert response.status_code == 200
    assert INSTANCE_VALUE not in response.text
    assert f"Bearer {INSTANCE_VALUE}" in endpoint.text
    response = client.post(
        "/api/v1/llm-providers/enrich-models-preview", headers=admin, json=shared
    )
    assert response.status_code == 200


def test_user_cannot_send_a_system_secret(client: TestClient, endpoint: Endpoint) -> None:
    store_secret(client, INSTANCE_VALUE, SYSTEM_USER_EMAIL, "system")
    store(
        client,
        "alice@example.com",
        config(endpoint.url, {"mode": "secret", "secret_name": "model-key"}),
    )

    discovered, _ = use(client, "alice@example.com")
    assert discovered.json()["error"]["code"] == "provider_credential_missing"
    assert "model-key" in discovered.json()["error"]["message"]
    assert "Store your own secret" in discovered.json()["error"]["message"]
    assert endpoint.received == []

    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    discovered, _ = use(client, "alice@example.com")
    assert discovered.status_code == 200
    assert f"Bearer {OWN_VALUE}" in endpoint.text


def test_administrator_reads_system_secrets_only_while_active(
    client: TestClient, endpoint: Endpoint
) -> None:
    store_secret(client, OWN_VALUE, SYSTEM_USER_EMAIL, "system")
    store(
        client,
        "admin@example.com",
        config(endpoint.url, {"mode": "secret", "secret_name": "model-key"}),
    )
    llm = client.app.state.providers.llm
    client.portal.call(llm.discover_models, "stored")
    assert f"Bearer {OWN_VALUE}" in endpoint.text

    async def demote() -> None:
        async with client.app.state.session_factory() as session:
            await session.execute(
                update(User).where(User.email == "admin@example.com").values(role="user")
            )
            await session.commit()

    client.portal.call(demote)
    endpoint.received.clear()
    with pytest.raises(ProviderCredentialError):
        client.portal.call(llm.discover_models, "stored")
    assert endpoint.received == []


def test_stored_key_cannot_name_a_controller_variable(
    client: TestClient, endpoint: Endpoint
) -> None:
    store_secret(client, f"os.environ/{ENV_NAME}", "alice@example.com", "user")
    store(
        client,
        "alice@example.com",
        config(endpoint.url, {"mode": "secret", "secret_name": "model-key"}),
    )

    discovered, _ = use(client, "alice@example.com")

    assert discovered.json()["error"]["code"] == FORBIDDEN
    assert endpoint.received == []


def test_spoken_text_is_sent_as_written(client: TestClient, endpoint: Endpoint) -> None:
    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    store(
        client,
        "alice@example.com",
        config(endpoint.url, {"mode": "secret", "secret_name": "model-key"}, default_model="tts-1"),
    )
    text = f"os.environ/{ENV_NAME}"

    async def speak() -> None:
        await client.app.state.providers.llm.synthesize(
            text,
            voice="alloy",
            model="tts-1",
            provider_id="stored",
            acting_user_email="alice@example.com",
        )

    with pytest.raises(Exception):  # noqa: B017 - the endpoint answers 400
        client.portal.call(speak)
    assert text in endpoint.text
    assert INSTANCE_VALUE not in endpoint.text


@pytest.mark.parametrize("email", ["admin@example.com", "alice@example.com"])
def test_personal_bedrock_cannot_use_the_controller_identity(
    client: TestClient, email: str
) -> None:
    store(client, email, {"preset": "bedrock", "default_model": "anthropic.claude-3-haiku"})

    discovered, tested = use(client, email)

    assert discovered.status_code == 400
    assert discovered.json()["error"]["code"] == FORBIDDEN
    assert tested.json()["ok"] is False
    assert "AWS identity" in tested.json()["error_detail"]


@pytest.mark.parametrize("email", ["admin@example.com", "alice@example.com"])
def test_manage_providers_follows_the_rule(
    client: TestClient, endpoint: Endpoint, email: str
) -> None:
    app = client.app
    dependencies = SystemManagementDependencies(
        session_factory=app.state.session_factory,
        llm=app.state.providers.llm,
        settings=None,
        executors=None,
        provider_monitor=None,
        provider_test_cooldowns={},
        provider_test_results={},
        step_profiles=None,
    )

    async def manage(action: str, **arguments: Any) -> Any:
        return await handle_system_management_tool(
            name="manage_providers",
            arguments={"action": action, **arguments},
            deps=dependencies,
            access=RuntimeAccessContext(
                user_email=email, agent_id="primary", agent_owner_email=email
            ),
        )

    def run(action: str, **arguments: Any) -> str:
        async def step() -> Any:
            return await manage(action, **arguments)

        result = client.portal.call(step)
        text = result.output
        assert INSTANCE_VALUE not in text
        return text

    provider = {
        "provider_id": "created",
        "display_name": "Created",
        "location": "controller",
        "backend": "litellm",
    }
    created = run("create", payload={**provider, "config": config(endpoint.url, ENV_AUTH)})
    assert "Store the key as a credential" in created
    own = config(endpoint.url, {"mode": "secret", "secret_name": "model-key"})
    run("create", payload={**provider, "config": own})

    async def stored_provider() -> Any:
        async with app.state.session_factory() as session:
            return await session.get(LLMProvider, "created")

    row = client.portal.call(stored_provider)
    assert row.owner_email == email
    changed = run(
        "update",
        provider_id="created",
        expected_updated_at=row.updated_at.isoformat(),
        payload={"config": config(endpoint.url, ENV_AUTH)},
    )
    assert "Store the key as a credential" in changed
    assert client.portal.call(stored_provider).config["auth_config"]["mode"] == "secret"

    store(client, email, config(endpoint.url, ENV_AUTH))
    assert "Store the key as a credential" in run("discover_models", provider_id="stored")
    assert endpoint.received == []


@pytest.mark.parametrize(
    ("preset", "model"),
    [
        ("", "azure/gpt-4o"),
        ("", "vertex_ai/gemini-pro"),
        ("", "unknown-vendor/model"),
        ("openai", "azure/gpt-4o"),
        ("openai_compatible", "azure/gpt-4o"),
        ("litellm_proxy", "azure/gpt-4o"),
    ],
)
def test_model_name_cannot_select_a_controller_identity(
    client: TestClient, endpoint: Endpoint, preset: str, model: str
) -> None:
    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    auth = {"mode": "secret", "secret_name": "model-key"}
    store(
        client,
        "alice@example.com",
        config(endpoint.url, auth, preset=preset, default_model=model, api_version="2024-02-01"),
    )

    _, tested = use(client, "alice@example.com")

    assert INSTANCE_VALUE not in endpoint.text
    if model.partition("/")[0] in {"azure", "vertex_ai"} and not preset:
        assert "cannot use this model vendor" in tested.json()["error_detail"]
        assert not any("Say hello" in request for request in endpoint.received)


def test_personal_key_is_never_sent_to_another_vendor() -> None:
    assert personal_wire_model("cohere/command-r", "", has_endpoint=False) == "cohere/command-r"
    with pytest.raises(ProviderCredentialError):
        personal_wire_model("unknown-vendor/model", "", has_endpoint=False)


def test_shared_provider_may_name_variables_in_its_configuration(
    client: TestClient, endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SYNTHETIC_ENDPOINT", endpoint.url)
    value = config("os.environ/SYNTHETIC_ENDPOINT", ENV_AUTH, preset="")
    store(client, SYSTEM_USER_EMAIL, value)

    use(client, "admin@example.com")

    assert any("Say hello" in request for request in endpoint.received)


def test_personal_chatgpt_provider_with_environment_is_refused(client: TestClient) -> None:
    store(
        client,
        "alice@example.com",
        {"preset": "chatgpt", "default_model": "gpt-5", "auth_config": ENV_AUTH},
    )

    _, tested = use(client, "alice@example.com")

    assert "Store the key as a credential" in tested.json()["error_detail"]


@pytest.mark.parametrize(
    ("preset", "model"), [("", "azure/gpt-4o"), ("systemone", "~typesafe/jev-latest")]
)
def test_metadata_of_a_personal_provider_stays_available(
    client: TestClient, preset: str, model: str
) -> None:
    store(
        client,
        "alice@example.com",
        {"preset": preset, "default_model": model, "models": [{"model_id": model}]},
    )

    async def read() -> Any:
        return await client.app.state.providers.llm.get_model_info(
            model, provider_id="stored", acting_user_email="alice@example.com"
        )

    assert client.portal.call(read).model_id == model


@pytest.mark.parametrize(
    ("preset", "model"), [("openrouter", "vendor/model"), ("", "openrouter/vendor/model")]
)
def test_openrouter_request_carries_nothing_from_the_environment(
    client: TestClient, endpoint: Endpoint, preset: str, model: str
) -> None:
    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    auth = {"mode": "secret", "secret_name": "model-key"}
    store(
        client,
        "alice@example.com",
        config(
            endpoint.url,
            auth,
            preset=preset,
            default_model=model,
            extra_headers={"x-title": "Own title"},
        ),
    )

    use(client, "alice@example.com")

    sent = [request for request in endpoint.received if "Say hello" in request]
    assert sent
    assert "Own title" in sent[0]
    assert INSTANCE_VALUE not in endpoint.text


OWN_KEY = {"mode": "secret", "secret_name": "model-key"}
SUBSCRIPTION = {"mode": "oauth", "provider": "anthropic_subscription"}


def rewrite_stored(client: TestClient, value: dict[str, Any]) -> None:
    """Change the stored row directly, as an earlier release may have written it."""

    async def write() -> None:
        async with client.app.state.session_factory() as session:
            await session.execute(
                update(LLMProvider).where(LLMProvider.provider_id == "stored").values(config=value)
            )
            await session.commit()

    client.portal.call(write)


def call(client: TestClient, method: str, *args: Any, **kwargs: Any) -> Any:
    async def run() -> Any:
        return await getattr(client.app.state.providers.llm, method)(*args, **kwargs)

    return client.portal.call(run)


def test_preset_has_one_spelling(client: TestClient, endpoint: Endpoint) -> None:
    response = create(client, "alice@example.com", config(endpoint.url, OWN_KEY, preset=" OpenAI "))
    assert response.json()["config"]["preset"] == "openai"

    store(client, "alice@example.com", config(endpoint.url, OWN_KEY))
    rewrite_stored(client, config(endpoint.url, OWN_KEY, preset="OpenRouter "))
    detail = client.get(
        "/api/v1/llm-providers/stored", headers=headers(client, "alice@example.com")
    )
    assert detail.json()["config"]["preset"] == "openrouter"


@pytest.mark.parametrize("preset", ["Anthropic", "anthropic"])
def test_subscription_sign_in_serves_only_its_own_transport(
    client: TestClient, endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch, preset: str
) -> None:
    # Where LiteLLM sends a request that has no endpoint of its own.
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE", "ANTHROPIC_API_BASE"):
        monkeypatch.setenv(name, endpoint.url)
    model = "text-embedding-3-small"
    value = {
        "preset": "anthropic",
        "auth_config": SUBSCRIPTION,
        "default_model": model,
        "models": [{"model_id": model}],
    }
    store(client, "alice@example.com", value)
    rewrite_stored(client, {**value, "preset": preset})

    with pytest.raises(LLMStreamProviderError, match="only be used for chat"):
        call(
            client,
            "embed_response",
            ["hello"],
            model=model,
            provider_id="stored",
            acting_user_email="alice@example.com",
        )
    assert endpoint.received == []


def test_stored_noncanonical_preset_keeps_its_route(client: TestClient, endpoint: Endpoint) -> None:
    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    value = config(endpoint.url, OWN_KEY, default_model="openrouter/vendor/model")
    store(client, "alice@example.com", value)
    rewrite_stored(client, {**value, "preset": "OpenAI"})

    use(client, "alice@example.com")

    sent = [request for request in endpoint.received if "Say hello" in request]
    assert sent
    assert f"Bearer {OWN_VALUE}" in sent[0]
    assert INSTANCE_VALUE not in endpoint.text


def test_personal_provider_never_takes_its_endpoint_from_the_environment(
    client: TestClient, endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_BASE", endpoint.url)
    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    model = "openrouter/vendor/model"
    store(
        client,
        "alice@example.com",
        {
            "preset": "",
            "auth_config": OWN_KEY,
            "default_model": model,
            "models": [{"model_id": model}],
        },
    )

    discovered, tested = use(client, "alice@example.com")

    assert discovered.json()["error"]["code"] == "provider_endpoint_required"
    assert "needs its own endpoint" in tested.json()["error_detail"]
    assert endpoint.received == []


def test_personal_request_names_the_public_endpoint() -> None:
    sent = personal_request_kwargs({"api_key": "own"}, preset="openai", location="controller")

    assert sent["api_base"] == "https://api.openai.com/v1"


def test_personal_anthropic_catalog_and_probe_keep_their_endpoints(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    store(client, "alice@example.com", {"preset": "anthropic", "auth_config": OWN_KEY})
    requested: list[str] = []
    real_client = httpx.AsyncClient

    def recording_client(**kwargs: Any) -> httpx.AsyncClient:
        def answer(request: httpx.Request) -> httpx.Response:
            requested.append(str(request.url))
            return httpx.Response(200, json={"data": []})

        return real_client(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", recording_client)

    discovered = client.post(
        "/api/v1/llm-providers/stored/discover-models",
        headers=headers(client, "alice@example.com"),
    )
    assert discovered.status_code == 200
    assert discovered.json()["models"]
    assert requested == []

    async def probe() -> Any:
        async with client.app.state.session_factory() as session:
            row = await session.get(LLMProvider, "stored")
        return await client.app.state.providers.llm.check_provider_connectivity(row)

    assert client.portal.call(probe)["status"] == "healthy"
    assert requested == ["https://api.anthropic.com/v1/models"]


def test_personal_sign_in_never_leaves_its_own_transport(
    client: TestClient, endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE", "ANTHROPIC_API_BASE"):
        monkeypatch.setenv(name, endpoint.url)
    model = "claude-sonnet-4-5"
    store(
        client,
        "alice@example.com",
        {
            "preset": "anthropic",
            "auth_config": SUBSCRIPTION,
            "default_model": model,
            "models": [{"model_id": model}],
        },
    )

    with pytest.raises(LLMStreamProviderError, match="only be used for chat"):
        call(
            client,
            "generate",
            [{"role": "user", "content": "hello"}],
            model=model,
            provider_id="stored",
            acting_user_email="alice@example.com",
            cognis_llm_api="responses",
        )
    assert endpoint.received == []


def test_shared_endpoint_reference_may_be_padded(
    client: TestClient, endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SYNTHETIC_ENDPOINT", endpoint.url)
    value = config(" os.environ/SYNTHETIC_ENDPOINT ", ENV_AUTH, preset="openai_compatible")
    store(client, SYSTEM_USER_EMAIL, value)

    use(client, "admin@example.com")

    assert any("Say hello" in request for request in endpoint.received)


@pytest.mark.parametrize(
    ("preset", "model", "path"),
    [
        ("openai", "gpt-4o", "/v1/chat/completions"),
        ("openai_compatible", "gpt-4o", "/v1/chat/completions"),
        ("gemini", "gemini-2.0-flash", "/v1beta/"),
    ],
)
def test_shared_endpoint_may_name_a_variable(
    client: TestClient,
    endpoint: Endpoint,
    monkeypatch: pytest.MonkeyPatch,
    preset: str,
    model: str,
    path: str,
) -> None:
    monkeypatch.setenv("SYNTHETIC_ENDPOINT", endpoint.url)
    value = config(
        "os.environ/SYNTHETIC_ENDPOINT",
        ENV_AUTH,
        preset=preset,
        default_model=model,
        models=[{"model_id": model}],
    )
    store(client, SYSTEM_USER_EMAIL, value)

    use(client, "admin@example.com")

    sent = [request for request in endpoint.received if "Say hello" in request]
    assert sent
    assert sent[0].startswith(path)


@pytest.mark.parametrize(
    ("preset", "path"), [("litellm_proxy", "/model/info"), ("ollama", "/api/show")]
)
def test_shared_metadata_reads_the_resolved_endpoint(
    client: TestClient,
    endpoint: Endpoint,
    monkeypatch: pytest.MonkeyPatch,
    preset: str,
    path: str,
) -> None:
    monkeypatch.setenv("SYNTHETIC_ENDPOINT", endpoint.url)
    value = config(
        "os.environ/SYNTHETIC_ENDPOINT",
        ENV_AUTH,
        preset=preset,
        default_model="llama3",
        models=[{"model_id": "llama3"}],
    )
    store(client, SYSTEM_USER_EMAIL, value)

    call(client, "get_model_info", "llama3", provider_id="stored")

    assert any(request.startswith(path) for request in endpoint.received)


def test_tool_exposure_never_refuses(client: TestClient) -> None:
    model = "azure/gpt-4o"
    store(
        client,
        "alice@example.com",
        {"preset": "", "default_model": model, "models": [{"model_id": model}]},
    )

    contract = call(
        client,
        "resolve_tool_exposure_contract",
        model_id=model,
        model_info=ModelInfo(model_id=model),
        provider_id="stored",
        allow_tool_search=False,
    )

    assert contract is not None


def test_upstream_error_text_is_sanitized(client: TestClient, endpoint: Endpoint) -> None:
    endpoint.post_answer = (
        401,
        {"error": {"message": "Incorrect API key provided: sk-synthetic-leaked-key"}},
    )
    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    store(
        client,
        "alice@example.com",
        config(
            endpoint.url, OWN_KEY, default_model="whisper-1", models=[{"model_id": "whisper-1"}]
        ),
    )

    with pytest.raises(LLMStreamProviderError) as failed:
        call(
            client,
            "transcribe",
            b"RIFF",
            mime_type="audio/wav",
            filename="a.wav",
            model="whisper-1",
            provider_id="stored",
            acting_user_email="alice@example.com",
        )

    message = str(failed.value.payload.get("message"))
    assert "Incorrect API key provided" in message
    assert "sk-synthetic-leaked-key" not in message


def test_upstream_echo_of_the_sent_key_is_redacted(client: TestClient, endpoint: Endpoint) -> None:
    # A key without a recognisable format, echoed by the service that rejected it.
    endpoint.post_answer = (401, {"error": {"message": f"Key {OWN_VALUE} was rejected"}})
    store_secret(client, OWN_VALUE, "alice@example.com", "user")
    store(
        client,
        "alice@example.com",
        config(
            endpoint.url, OWN_KEY, default_model="whisper-1", models=[{"model_id": "whisper-1"}]
        ),
    )

    with pytest.raises(LLMStreamProviderError) as failed:
        call(
            client,
            "transcribe",
            b"RIFF",
            mime_type="audio/wav",
            filename="a.wav",
            model="whisper-1",
            provider_id="stored",
            acting_user_email="alice@example.com",
        )
    _, tested = use(client, "alice@example.com")

    assert "was rejected" in str(failed.value.payload.get("message"))
    assert OWN_VALUE not in str(failed.value.payload.get("message"))
    assert tested.json()["ok"] is False
    assert OWN_VALUE not in tested.text


def manage_as(client: TestClient, email: str) -> Any:
    """Run ``manage_providers`` for an agent of ``email`` and return its output text."""

    app = client.app
    dependencies = SystemManagementDependencies(
        session_factory=app.state.session_factory,
        llm=app.state.providers.llm,
        settings=None,
        executors=None,
        provider_monitor=None,
        provider_test_cooldowns={},
        provider_test_results={},
        step_profiles=None,
    )

    def run(action: str, **arguments: Any) -> str:
        async def step() -> Any:
            return await handle_system_management_tool(
                name="manage_providers",
                arguments={"action": action, **arguments},
                deps=dependencies,
                access=RuntimeAccessContext(
                    user_email=email, agent_id="primary", agent_owner_email=email
                ),
            )

        return str(client.portal.call(step).output)

    return run


SHARED_HEADERS = {"X-Upstream-Token": "synthetic-header-value"}
REDACTED_TEXT = ("synthetic-header-value", ENV_NAME, "SYNTHETIC_ENDPOINT", "shared-model-key")


@pytest.mark.parametrize("auth", [ENV_AUTH, {"mode": "secret", "secret_name": "shared-model-key"}])
def test_shared_configuration_shows_its_secrets_only_to_administrators(
    client: TestClient, auth: dict[str, Any]
) -> None:
    shared = config("os.environ/SYNTHETIC_ENDPOINT", auth, extra_headers=SHARED_HEADERS)
    store(client, SYSTEM_USER_EMAIL, shared)
    url = "/api/v1/llm-providers"

    for email in ("alice@example.com", "viewer@example.com"):
        signed_in = headers(client, email)
        listed = client.get(url, headers=signed_in).json()["items"]
        shown = [
            next(item for item in listed if item["provider_id"] == "stored"),
            client.get(f"{url}/stored", headers=signed_in).json(),
        ]
        for item in shown:
            assert not any(text in json.dumps(item) for text in REDACTED_TEXT)
            assert list(item["config"]["extra_headers"]) == list(SHARED_HEADERS)
            assert item["config"]["auth_config"]["mode"] == auth["mode"]
        tool = manage_as(client, email)
        for output in (tool("list"), tool("get", provider_id="stored")):
            assert "X-Upstream-Token" in output
            assert not any(text in output for text in REDACTED_TEXT)

    admin = client.get(f"{url}/stored", headers=headers(client, "admin@example.com")).json()
    # Header values are masked for the managers too; the flag says that one is set.
    assert admin["config"]["extra_headers"] == {"X-Upstream-Token": "[REDACTED]"}
    assert admin["masked_config"] == ["extra_headers.X-Upstream-Token"]
    assert "synthetic-header-value" not in json.dumps(admin)
    assert admin["config"]["auth_config"] == auth
    assert admin["config"]["base_url"] == "os.environ/SYNTHETIC_ENDPOINT"
    admin_tool = manage_as(client, "admin@example.com")("get", provider_id="stored")
    assert "SYNTHETIC_ENDPOINT" in admin_tool
    assert "synthetic-header-value" not in admin_tool


def test_endpoint_credentials_are_masked_for_everyone(client: TestClient) -> None:
    endpoint_url = "https://user:synthetic-url-password@example.org:8443/v1?key=synthetic-query"
    store(client, SYSTEM_USER_EMAIL, config(endpoint_url, ENV_AUTH))
    url = "/api/v1/llm-providers/stored"

    for email in ("alice@example.com", "admin@example.com"):
        shown = client.get(url, headers=headers(client, email)).json()

        assert shown["config"]["base_url"] == (
            "https://REDACTED:REDACTED@example.org:8443/v1?key=REDACTED"
        )
        assert shown["masked_config"] == ["base_url"]
        assert "synthetic-url-password" not in json.dumps(shown)
        assert "synthetic-query" not in json.dumps(shown)


def test_an_update_keeps_the_masked_values_it_sends_back(client: TestClient) -> None:
    endpoint_url = "https://user:synthetic-url-password@example.org/v1?key=synthetic-query"
    stored = config(
        endpoint_url, OWN_KEY, api_base=endpoint_url, extra_headers=dict(SHARED_HEADERS)
    )
    store(client, "alice@example.com", stored)
    url = "/api/v1/llm-providers/stored"
    alice = headers(client, "alice@example.com")

    async def stored_config() -> dict[str, Any]:
        async with client.app.state.session_factory() as session:
            row = await session.get(LLMProvider, "stored")
            assert row is not None
            return dict(row.config)

    # The form sends back what it showed.
    shown = client.get(url, headers=alice).json()
    kept = client.put(url, headers=alice, json={"config": shown["config"]})
    assert kept.status_code == 200, kept.text
    assert client.portal.call(stored_config) == stored

    # So does an agent, through manage_providers.
    current = client.get(url, headers=alice).json()
    updated = manage_as(client, "alice@example.com")(
        "update",
        provider_id="stored",
        expected_updated_at=current["updated_at"],
        payload={"config": {**current["config"], "default_model": "gpt-4o-mini"}},
    )
    assert "synthetic-header-value" not in updated
    assert client.portal.call(stored_config).pop("default_model") == "gpt-4o-mini"
    stored["default_model"] = "gpt-4o-mini"
    assert client.portal.call(stored_config) == stored

    # A new value replaces the stored one; a mask with nothing behind it is refused.
    replaced = {
        **current["config"],
        "extra_headers": {"X-Upstream-Token": "synthetic-new-value"},
        "base_url": "https://example.org/v2",
        "api_base": "https://example.org/v2",
    }
    assert client.put(url, headers=alice, json={"config": replaced}).status_code == 200
    now = client.portal.call(stored_config)
    assert now["extra_headers"] == {"X-Upstream-Token": "synthetic-new-value"}
    assert now["base_url"] == "https://example.org/v2"
    unknown = {**replaced, "extra_headers": {"X-Other": "[REDACTED]"}}
    refused = client.put(url, headers=alice, json={"config": unknown})
    assert refused.status_code == 422


def test_malformed_shared_url_does_not_break_the_list(client: TestClient) -> None:
    store(client, SYSTEM_USER_EMAIL, config("https://example.org:port/v1?key=synthetic-query"))

    listed = client.get("/api/v1/llm-providers", headers=headers(client, "alice@example.com"))

    assert listed.status_code == 200
    assert "synthetic-query" not in listed.text


def test_shared_test_detail_is_shown_only_to_administrators(
    client: TestClient, endpoint: Endpoint
) -> None:
    # The instance's key comes from the environment, so it is not among the values Cognis sent.
    endpoint.post_answer = (401, {"error": {"message": f"Key {INSTANCE_VALUE} was rejected"}})
    store(client, SYSTEM_USER_EMAIL, config(endpoint.url))
    url = "/api/v1/llm-providers/stored"

    tested = client.post(f"{url}/test", headers=headers(client, "admin@example.com"))
    shown = client.get(url, headers=headers(client, "alice@example.com")).json()
    admin = client.get(url, headers=headers(client, "admin@example.com")).json()

    assert tested.json()["ok"] is False
    assert shown["last_test"]["ok"] is False
    assert shown["last_test"]["error_detail"] is None
    assert admin["last_test"]["error_detail"]


def test_personal_secret_name_stays_visible_to_its_owner(client: TestClient) -> None:
    store(client, "alice@example.com", config("https://example.org", OWN_KEY))

    detail = client.get(
        "/api/v1/llm-providers/stored", headers=headers(client, "alice@example.com")
    ).json()

    assert detail["config"]["auth_config"] == OWN_KEY
