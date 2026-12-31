"""Configuration rules and model metadata of the Claude Code and Codex presets."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from fastapi import HTTPException

from cognis.core.provider_management import validate_provider
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm import litellm as litellm_module
from cognis.providers.llm.harness_presets import with_default_harness_models
from cognis.providers.llm.litellm import LiteLLMProvider
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, LLMProvider, User

PRESETS = ["claude_code", "codex_cli"]


def _config(preset: str = "claude_code", **changes: Any) -> dict[str, Any]:
    return {
        "preset": preset,
        "credential_kind": "api_key",
        "auth_config": {"mode": "secret", "secret_name": "claude-token"},
        "executor_id": "exec-1",
        **changes,
    }


@pytest.mark.parametrize("preset", PRESETS)
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"auth_config": {"mode": "env", "env_var": "ANTHROPIC_API_KEY"}},
        {"executor_id": None, "executor_labels": {"zone": "lab"}},
    ],
)
def test_valid_harness_provider(preset: str, changes: dict[str, Any]) -> None:
    validate_provider("executor", _config(preset, **changes))


@pytest.mark.parametrize("preset", PRESETS)
@pytest.mark.parametrize(
    ("location", "changes", "message"),
    [
        ("controller", {}, "must use executor execution location"),
        (None, {}, "must use executor execution location"),
        ("executor", {"credential_kind": None}, "credential_kind must be one of"),
        ("executor", {"credential_kind": "oauth"}, "credential_kind must be one of"),
        ("executor", {"auth_config": None}, "need auth_config"),
        ("executor", {"auth_config": {"mode": "oauth"}}, "need auth_config"),
        ("executor", {"auth_config": {"mode": "secret", "secret_name": " "}}, "need auth_config"),
        ("executor", {"auth_config": {"mode": "env"}}, "need auth_config"),
        ("executor", {"executor_id": None}, "must specify executor_id or executor_labels"),
        ("executor", {"executor_labels": {"zone": "lab"}}, "not both"),
    ],
)
def test_invalid_harness_provider(
    preset: str, location: str | None, changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(HTTPException) as error:
        validate_provider(location, _config(preset, **changes))
    assert error.value.status_code == 400
    assert message in str(error.value.detail)


def test_subscriptions_use_what_each_vendor_gives() -> None:
    pasted = {"mode": "secret", "secret_name": "claude-token"}
    sign_in = {"mode": "oauth", "provider": "chatgpt"}
    for preset, valid, refused in (
        ("claude_code", pasted, sign_in),
        ("codex_cli", sign_in, pasted),
    ):
        subscription = {"credential_kind": "subscription_token"}
        validate_provider("executor", _config(preset, **subscription, auth_config=valid))
        with pytest.raises(HTTPException, match="auth_config"):
            validate_provider("executor", _config(preset, **subscription, auth_config=refused))
    with pytest.raises(HTTPException, match="provider 'chatgpt'"):
        validate_provider(
            "executor", _config("codex_cli", **subscription, auth_config={"mode": "oauth"})
        )


def test_only_a_harness_provider_without_models_gets_the_catalog() -> None:
    codex = with_default_harness_models({"preset": "codex_cli", "models": []})
    assert codex["default_model"] == codex["models"][0]["model_id"] == "gpt-6.3-astra"
    chosen = {"preset": "claude_code", "default_model": "claude-opus-5"}
    assert with_default_harness_models(chosen)["default_model"] == "claude-opus-5"
    for untouched in (
        {"preset": "claude_code", "models": [{"model_id": "claude-opus-5"}]},
        {"preset": "anthropic"},
    ):
        assert with_default_harness_models(untouched) == untouched


@pytest_asyncio.fixture
async def llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LiteLLMProvider]:
    async def no_network(*_: Any, **__: Any) -> Any:
        raise AssertionError("model metadata of a harness must not ask the account")

    monkeypatch.setattr(litellm_module.httpx.AsyncClient, "send", no_network)
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    async with factory() as session:
        session.add(User(email=SYSTEM_USER_EMAIL, name="System", password_hash="h"))
        await session.flush()
        for preset, location, config in (
            ("anthropic", "controller", {"preset": "anthropic"}),
            ("claude_code", "executor", _config("claude_code")),
            ("codex_cli", "executor", _config("codex_cli")),
        ):
            session.add(
                LLMProvider(
                    provider_id=preset,
                    display_name=preset,
                    location=location,
                    backend="litellm",
                    owner_email=SYSTEM_USER_EMAIL,
                    config=config,
                )
            )
        await session.commit()
    yield LiteLLMProvider(factory, SimpleNamespace())
    await engine.dispose()


@pytest.mark.asyncio
async def test_claude_code_model_is_the_anthropic_model_with_its_own_context_owner(
    llm: LiteLLMProvider,
) -> None:
    native = await llm.get_model_info("claude-opus-5", "anthropic")
    harness = await llm.get_model_info("claude-opus-5", "claude_code")

    assert (native.context_owner, harness.context_owner) == ("cognis", "harness")
    assert harness.supports_vision is True
    assert {"low", "medium", "high"} <= set(harness.reasoning_efforts)
    assert "none" not in harness.reasoning_efforts
    assert harness.input_cost_per_mtok == native.input_cost_per_mtok
    assert harness.output_cost_per_mtok == native.output_cost_per_mtok
    assert harness.input_cost_per_mtok and harness.output_cost_per_mtok
    assert harness.context_window == native.context_window
    # Cognis does not build the provider request, so none of its native features apply.
    assert harness.supports_defer_loading is False
    assert harness.supports_fast_mode is False


@pytest.mark.asyncio
async def test_harness_models_come_from_the_catalog(llm: LiteLLMProvider) -> None:
    for provider_id in PRESETS:
        entries = await llm.discover_models(provider_id)
        assert entries
        assert {entry["context_owner"] for entry in entries} == {"harness"}
        info = await llm.get_model_info(entries[0]["model_id"], provider_id)
        assert info.context_owner == "harness"
        assert info.reasoning_efforts == entries[0]["reasoning_efforts"]
