from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from cognis.core.model_discovery import ModelDiscovery, retired_models
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import (
    Base,
    InferenceRoute,
    LLMProvider,
    ModelDiscoveryState,
    ProviderModelPresence,
    User,
)


class FakeLLM:
    def __init__(self) -> None:
        self.listed: dict[str, list[str]] = {}
        self.failing: set[str] = set()
        # When set, a fetch reports that it started and waits for ``release``.
        self.started: asyncio.Event | None = None
        self.release: asyncio.Event | None = None
        # Metadata the provider reports per model.
        self.metadata: dict[str, dict[str, Any]] = {}

    async def discover_models(self, provider_id: str) -> list[dict[str, Any]]:
        listed = list(self.listed[provider_id])
        if self.started is not None and self.release is not None:
            self.started.set()
            await self.release.wait()
        if provider_id in self.failing:
            raise ConnectionError("upstream down")
        return [{"model_id": model, **self.metadata.get(model, {})} for model in listed]

    def hold(self) -> None:
        self.started, self.release = asyncio.Event(), asyncio.Event()


@pytest.fixture(params=["sqlite", "postgresql"])
def engine(request, tmp_path: Path) -> AsyncEngine:
    # The claim races resolve differently per database, so both run.
    if request.param == "postgresql":
        return request.getfixturevalue("postgres_migration_engine")
    return create_engine(f"sqlite+aiosqlite:///{tmp_path}/discovery.db")


@pytest_asyncio.fixture
async def factory(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = create_session_factory(engine)
    async with sessions() as session:
        session.add(User(email=SYSTEM_USER_EMAIL))
        session.add(
            LLMProvider(
                provider_id="oa",
                display_name="OpenAI",
                location="cloud",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={"preset": "openai", "models": [{"model_id": "gpt-6.1-terra"}]},
            )
        )
        await session.commit()
    yield sessions
    if engine.dialect.name == "sqlite":
        await engine.dispose()


async def saved(factory: async_sessionmaker[AsyncSession]) -> list[str]:
    async with factory() as session:
        provider = await session.get(LLMProvider, "oa")
        assert provider is not None
        return [entry["model_id"] for entry in provider.config["models"]]


async def age_ledger(factory: async_sessionmaker[AsyncSession], days: int) -> None:
    """Pretend the earlier runs happened ``days`` ago."""
    past = datetime.now(UTC) - timedelta(days=days)
    async with factory() as session:
        await session.execute(
            update(ProviderModelPresence)
            .where(ProviderModelPresence.missing_since.is_not(None))
            .values(missing_since=past)
        )
        await session.commit()


async def offered(factory: async_sessionmaker[AsyncSession]) -> list[tuple[str, str]]:
    """What the planner may choose from: saved models and offered discoveries."""
    from cognis.core.model_planner import _offerings

    async with factory() as session:
        offerings = await _offerings(session, None, exclude_provider=None, retired=set())
    return sorted((item.provider_id, item.model_id) for item in offerings)


@pytest.mark.asyncio
async def test_an_endpoint_change_drops_what_the_old_endpoint_offered(factory) -> None:
    from cognis.core.model_planner import ModelPlanner
    from cognis.providers.llm.litellm import LiteLLMProvider

    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra", "gpt-6.2-terra"]
    llm.metadata["gpt-6.2-terra"] = {"context_window": 123_456}
    discovery = ModelDiscovery(factory, llm)
    planner = ModelPlanner(factory)
    await discovery.run_provider("oa", force=True)
    await planner.reconcile(plan_id="mixed")

    async def standard() -> list[tuple[str, str]]:
        async with factory() as session:
            row = (
                await session.scalars(
                    select(InferenceRoute).where(
                        InferenceRoute.owner_email == SYSTEM_USER_EMAIL,
                        InferenceRoute.name == "standard",
                    )
                )
            ).one()
        return [(t["provider_id"], t["model"]) for t in row.config["targets"]]

    assert await standard() == [("oa", "gpt-6.2-terra")]
    # Settings that do not change what the endpoint lists keep its models.
    async with factory() as session:
        provider = await session.get(LLMProvider, "oa")
        assert provider is not None
        provider.config = {**provider.config, "monitoring": {"enabled": False}}
        await session.commit()
    assert await offered(factory) == [("oa", "gpt-6.1-terra"), ("oa", "gpt-6.2-terra")]
    # The provider now points at another endpoint, which cannot be reached yet.
    async with factory() as session:
        provider = await session.get(LLMProvider, "oa")
        assert provider is not None
        provider.config = {**provider.config, "api_base": "https://other.example.org/v1"}
        await session.commit()
    llm.failing.add("oa")
    # What the old endpoint listed no longer counts, before and after a failed refresh.
    assert await offered(factory) == [("oa", "gpt-6.1-terra")]
    result = await discovery.run_provider("oa", force=True)
    assert result is not None and not result.ok
    assert await offered(factory) == [("oa", "gpt-6.1-terra")]
    info = await LiteLLMProvider(factory).get_model_info("gpt-6.2-terra", provider_id="oa")
    assert info.context_window != 123_456
    await planner.reconcile()
    assert await standard() == [("oa", "gpt-6.1-terra")]


@pytest.mark.asyncio
async def test_new_models_are_offered_and_a_removed_one_stays_removed(factory) -> None:
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra", "gpt-6.2-terra"]
    discovery = ModelDiscovery(factory, llm)
    result = await discovery.run_provider("oa", force=True)
    assert result is not None and result.added == ["gpt-6.2-terra"]
    # Offered to the planner, but the person's saved list stays theirs.
    assert await offered(factory) == [("oa", "gpt-6.1-terra"), ("oa", "gpt-6.2-terra")]
    assert await saved(factory) == ["gpt-6.1-terra"]
    # The person saves the new model and later removes it: it is not offered again.
    for models in (["gpt-6.1-terra", "gpt-6.2-terra"], ["gpt-6.1-terra"]):
        async with factory() as session:
            provider = await session.get(LLMProvider, "oa")
            assert provider is not None
            provider.config = {"preset": "openai", "models": [{"model_id": m} for m in models]}
            await session.commit()
        result = await discovery.run_provider("oa", force=True)
        assert result is not None and result.added == []
    assert await offered(factory) == [("oa", "gpt-6.1-terra")]


@pytest.mark.asyncio
async def test_an_offered_model_is_served_with_its_discovered_metadata(factory) -> None:
    from cognis.providers.llm.litellm import LiteLLMProvider

    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra", "gpt-6.2-terra"]
    llm.metadata["gpt-6.2-terra"] = {"context_window": 123_456, "supports_vision": True}
    await ModelDiscovery(factory, llm).run_provider("oa", force=True)
    info = await LiteLLMProvider(factory).get_model_info("gpt-6.2-terra", provider_id="oa")
    # What the planner chose the model by is what requests see.
    assert (info.context_window, info.supports_vision) == (123_456, True)


async def add_provider(
    factory: async_sessionmaker[AsyncSession], provider_id: str, saved: list[str]
) -> None:
    async with factory() as session:
        session.add(
            LLMProvider(
                provider_id=provider_id,
                display_name=provider_id,
                location="cloud",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={"preset": "openai", "models": [{"model_id": m} for m in saved]},
            )
        )
        await session.commit()


async def move_endpoint(factory: async_sessionmaker[AsyncSession], provider_id: str) -> None:
    async with factory() as session:
        provider = await session.get(LLMProvider, provider_id)
        assert provider is not None
        provider.config = {**provider.config, "api_base": "https://other.example.org/v1"}
        await session.commit()


@pytest.mark.asyncio
async def test_a_route_skips_a_target_only_the_old_endpoint_offered(factory) -> None:
    from cognis.providers.llm.execution import build_inference_plan
    from cognis.providers.llm.litellm import LiteLLMProvider

    await add_provider(factory, "second", ["gpt-5-mini"])
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra", "gpt-6.2-terra"]
    await ModelDiscovery(factory, llm).run_provider("oa", force=True)

    async def route(*targets: tuple[str, str]) -> None:
        async with factory() as session:
            await session.execute(InferenceRoute.__table__.delete())
            session.add(
                InferenceRoute(
                    route_id="iroute_standard",
                    owner_email=SYSTEM_USER_EMAIL,
                    name="standard",
                    revision=1,
                    config={
                        "name": "standard",
                        "targets": [{"provider_id": p, "model": m} for p, m in targets],
                    },
                )
            )
            await session.commit()

    async def served() -> list[tuple[str, str]]:
        plan = await build_inference_plan(
            LiteLLMProvider(factory),
            model="cognis/standard",
            provider_id=None,
            task_type="default",
            owner=SYSTEM_USER_EMAIL,
            session_identity=None,
        )
        return [(c.target.provider_id, c.target.model) for c in plan.candidates]

    await route(("oa", "gpt-6.2-terra"), ("second", "gpt-5-mini"))
    assert await served() == [("oa", "gpt-6.2-terra"), ("second", "gpt-5-mini")]
    # Before any refresh or reconciliation, the old endpoint's model is not dispatched;
    # the fallback still serves.
    await move_endpoint(factory, "oa")
    assert await served() == [("second", "gpt-5-mini")]
    await route(("oa", "gpt-6.2-terra"))
    with pytest.raises(ValueError, match="no active targets"):
        await served()


@pytest.mark.asyncio
async def test_a_route_target_is_checked_against_the_configuration_it_is_served_by(
    factory, monkeypatch
) -> None:
    from cognis.providers.llm.execution import build_inference_plan
    from cognis.providers.llm.litellm import LiteLLMProvider

    await add_provider(factory, "second", ["gpt-5-mini"])
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra", "gpt-6.2-terra"]
    await ModelDiscovery(factory, llm).run_provider("oa", force=True)
    async with factory() as session:
        session.add(
            InferenceRoute(
                route_id="iroute_standard",
                owner_email=SYSTEM_USER_EMAIL,
                name="standard",
                revision=1,
                config={
                    "name": "standard",
                    "targets": [
                        {"provider_id": "oa", "model": "gpt-6.2-terra"},
                        {"provider_id": "second", "model": "gpt-5-mini"},
                    ],
                },
            )
        )
        await session.commit()
    # The endpoint changes while the plan is being built, after the route was read
    # and before the target's provider is loaded for the candidate.
    resolve = LiteLLMProvider._resolve_model_target
    moved = False

    async def racing(self, explicit_model=None, task_type="default", **kwargs):
        nonlocal moved
        if kwargs.get("explicit_provider_id") == "oa" and not moved:
            moved = True
            await move_endpoint(factory, "oa")
        return await resolve(self, explicit_model, task_type, **kwargs)

    monkeypatch.setattr(LiteLLMProvider, "_resolve_model_target", racing)
    plan = await build_inference_plan(
        LiteLLMProvider(factory),
        model="cognis/standard",
        provider_id=None,
        task_type="default",
        owner=SYSTEM_USER_EMAIL,
        session_identity=None,
    )
    assert moved
    assert [(c.target.provider_id, c.target.model) for c in plan.candidates] == [
        ("second", "gpt-5-mini")
    ]


@pytest.mark.asyncio
async def test_a_model_listed_under_a_new_configuration_gets_its_source_again(factory) -> None:
    from cognis.core.model_discovery import RETIRE_AFTER, RETIRE_AFTER_MISSES, retired_models

    # A harness preset lists bundled models, whose absence says nothing.
    await add_provider(factory, "sub", ["claude-sonnet-5-6"])
    async with factory() as session:
        provider = await session.get(LLMProvider, "sub")
        assert provider is not None
        provider.config = {**provider.config, "preset": "claude_code"}
        await session.commit()
    llm = FakeLLM()
    llm.listed["sub"] = ["claude-sonnet-5-6"]
    discovery = ModelDiscovery(factory, llm)
    await discovery.run_provider("sub", force=True)
    # The provider becomes an API provider with a live list.
    async with factory() as session:
        provider = await session.get(LLMProvider, "sub")
        assert provider is not None
        provider.config = {**provider.config, "preset": "anthropic"}
        await session.commit()
    await discovery.run_provider("sub", force=True)
    # Its live list then stops naming the model for long enough: it is retired.
    llm.listed["sub"] = ["claude-sonnet-5-7"]
    for _ in range(RETIRE_AFTER_MISSES):
        await discovery.run_provider("sub", force=True)
    async with factory() as session:
        await session.execute(
            update(ProviderModelPresence)
            .where(ProviderModelPresence.model_id == "claude-sonnet-5-6")
            .values(missing_since=datetime.now(UTC) - RETIRE_AFTER - timedelta(hours=1))
        )
        await session.commit()
        assert await retired_models(session) == {("sub", "claude-sonnet-5-6")}


@pytest.mark.asyncio
async def test_a_literal_model_id_with_a_slash_stays_on_the_provider_that_saved_it(
    factory,
) -> None:
    from cognis.providers.llm.execution import build_inference_plan
    from cognis.providers.llm.litellm import LiteLLMProvider
    from cognis.store.models import ModelRouting

    # Groq saved the literal ID "openai/gpt-oss"; a provider named "openai" lists "gpt-oss".
    await add_provider(factory, "groq", ["openai/gpt-oss"])
    await add_provider(factory, "openai", ["gpt-5-mini"])
    llm = FakeLLM()
    llm.listed["openai"] = ["gpt-5-mini", "gpt-oss"]
    result = await ModelDiscovery(factory, llm).run_provider("openai", force=True)
    assert result is not None and result.added == ["gpt-oss"]
    async with factory() as session:
        session.add(
            ModelRouting(
                route_id="route_legacy",
                task_type="classifier",
                owner_email=SYSTEM_USER_EMAIL,
                provider_id=None,
                model="openai/gpt-oss",
            )
        )
        await session.commit()
    plan = await build_inference_plan(
        LiteLLMProvider(factory),
        model=None,
        provider_id=None,
        task_type="classifier",
        owner=SYSTEM_USER_EMAIL,
        session_identity=None,
    )
    assert [(c.target.provider_id, c.target.model) for c in plan.candidates] == [
        ("groq", "openai/gpt-oss")
    ]
    assert await LiteLLMProvider(factory).resolve_model_reference("openai/gpt-oss") == (
        "openai/gpt-oss",
        "groq",
    )


@pytest.mark.asyncio
async def test_retirement_counts_only_what_the_current_endpoint_listed(factory) -> None:
    from cognis.core.model_discovery import RETIRE_AFTER, RETIRE_AFTER_MISSES, retired_models

    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra"]
    discovery = ModelDiscovery(factory, llm)
    await discovery.run_provider("oa", force=True)

    async def retired() -> set[tuple[str, str]]:
        async with factory() as session:
            return await retired_models(session)

    async def misses() -> int:
        async with factory() as session:
            row = await session.get(ProviderModelPresence, ("oa", "gpt-6.1-terra"))
            assert row is not None
            return row.consecutive_misses

    # Under the current endpoint the model went missing long ago: it is retired.
    gone = datetime.now(UTC) - RETIRE_AFTER - timedelta(hours=1)
    async with factory() as session:
        await session.execute(
            update(ProviderModelPresence).values(
                consecutive_misses=RETIRE_AFTER_MISSES, missing_since=gone
            )
        )
        await session.commit()
    assert await retired() == {("oa", "gpt-6.1-terra")}
    # A new endpoint: what the old one stopped listing is no evidence about it.
    await move_endpoint(factory, "oa")
    assert await retired() == set()
    llm.listed["oa"] = ["gpt-6.2-terra"]
    for _ in range(RETIRE_AFTER_MISSES):
        await discovery.run_provider("oa", force=True)
    assert await retired() == set()
    assert await misses() == 0


@pytest.mark.asyncio
async def test_a_legacy_pin_keeps_serving_what_it_did_after_discovery(factory) -> None:
    from cognis.providers.llm.execution import build_inference_plan
    from cognis.providers.llm.litellm import LiteLLMProvider
    from cognis.store.models import ModelRouting

    async with factory() as session:
        session.add(
            LLMProvider(
                provider_id="second",
                display_name="Second",
                location="cloud",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={"preset": "openai", "models": [{"model_id": "gpt-5-mini"}]},
            )
        )
        # Set before routes named their provider: the model alone identified it.
        session.add(
            ModelRouting(
                route_id="route_legacy",
                task_type="classifier",
                owner_email=SYSTEM_USER_EMAIL,
                provider_id=None,
                model="gpt-6.1-terra",
                config={"reasoning_effort": "high"},
            )
        )
        await session.commit()

    async def served() -> tuple[str, str]:
        plan = await build_inference_plan(
            LiteLLMProvider(factory),
            model=None,
            provider_id=None,
            task_type="classifier",
            owner=SYSTEM_USER_EMAIL,
            session_identity=None,
        )
        (candidate,) = plan.candidates
        return candidate.target.provider_id, candidate.target.model

    assert await served() == ("oa", "gpt-6.1-terra")
    # The second provider turns out to offer the same model.
    llm = FakeLLM()
    llm.listed["second"] = ["gpt-5-mini", "gpt-6.1-terra"]
    result = await ModelDiscovery(factory, llm).run_provider("second", force=True)
    assert result is not None and result.added == ["gpt-6.1-terra"]

    assert await served() == ("oa", "gpt-6.1-terra")
    async with factory() as session:
        row = await session.get(ModelRouting, "route_legacy")
        assert row is not None
        assert (row.provider_id, row.model, row.config) == (
            None,
            "gpt-6.1-terra",
            {"reasoning_effort": "high"},
        )
        second = await session.get(LLMProvider, "second")
        assert second is not None and second.config["models"] == [{"model_id": "gpt-5-mini"}]


@pytest.mark.asyncio
async def test_large_catalogs_only_add_known_families(factory) -> None:
    llm = FakeLLM()
    llm.listed["oa"] = [
        "gpt-6.1-terra",
        "gpt-6.2-terra",
        "anthropic/claude-opus-5.6",
        *(f"vendor/model-{index}" for index in range(60)),
    ]
    result = await ModelDiscovery(factory, llm).run_provider("oa", force=True)
    assert result is not None
    assert sorted(result.added) == ["anthropic/claude-opus-5.6", "gpt-6.2-terra"]


@pytest.mark.asyncio
async def test_retirement_needs_three_misses_over_three_days_and_ignores_failures(
    factory,
) -> None:
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra"]
    discovery = ModelDiscovery(factory, llm)
    await discovery.run_provider("oa", force=True)
    llm.listed["oa"] = ["gpt-6.2-terra"]
    for _ in range(2):
        result = await discovery.run_provider("oa", force=True)
        assert result is not None and result.retired == []
    await age_ledger(factory, days=4)
    # Failed runs say nothing about the models.
    llm.failing.add("oa")
    failed = await discovery.run_provider("oa", force=True)
    assert failed is not None and not failed.ok
    llm.failing.clear()
    async with factory() as session:
        assert await retired_models(session) == set()
    result = await discovery.run_provider("oa", force=True)
    assert result is not None and result.retired == ["gpt-6.1-terra"]
    async with factory() as session:
        assert await retired_models(session) == {("oa", "gpt-6.1-terra")}


async def ledger(factory: async_sessionmaker[AsyncSession]) -> set[str]:
    async with factory() as session:
        return set(await session.scalars(select(ProviderModelPresence.model_id)))


@pytest.mark.asyncio
async def test_no_run_for_an_absent_or_inactive_provider(factory) -> None:
    async with factory() as session:
        session.add(
            LLMProvider(
                provider_id="idle",
                display_name="Idle",
                location="cloud",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                status="inactive",
                config={"preset": "openai", "models": []},
            )
        )
        await session.commit()
    llm = FakeLLM()
    discovery = ModelDiscovery(factory, llm)
    assert await discovery.run_provider("missing", force=True) is None
    assert await discovery.run_provider("idle", force=True) is None
    async with factory() as session:
        assert list(await session.scalars(select(ModelDiscoveryState))) == []


class PausingSessions:
    """A session factory whose next session stops after its first statement."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory = factory
        self.armed = False
        self.paused = asyncio.Event()
        self.resume = asyncio.Event()

    def __call__(self) -> AsyncSession:
        session = self.factory()
        if self.armed:
            self.armed = False
            first = True
            for name in ("execute", "scalar", "scalars", "get"):
                original = getattr(session, name)

                async def call(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
                    nonlocal first
                    result = await _original(*args, **kwargs)
                    if first:
                        first = False
                        self.paused.set()
                        await self.resume.wait()
                    return result

                setattr(session, name, call)
        return session


async def lock_waiters(factory: async_sessionmaker[AsyncSession]) -> None:
    """Wait until a transaction waits for a lock."""
    from sqlalchemy import text

    for _ in range(200):
        async with factory() as session:
            if await session.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted")):
                return
        await asyncio.sleep(0.05)
    raise AssertionError("nobody waits for a lock")


@pytest.mark.asyncio
async def test_completion_and_provider_deletion_take_locks_in_one_order(factory) -> None:
    from types import SimpleNamespace

    from cognis.core.management_access import ManagementActor
    from cognis.core.provider_management import ProviderManagement

    async with factory() as session:
        if session.get_bind().dialect.name != "postgresql":
            pytest.skip("two PostgreSQL connections race for row locks")
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra", "gpt-6.2-terra"]
    llm.hold()
    sessions = PausingSessions(factory)
    running = asyncio.create_task(
        ModelDiscovery(sessions, llm).run_provider("oa", force=True)  # type: ignore[arg-type]
    )
    await llm.started.wait()  # type: ignore[union-attr]
    # The completion transaction takes its first lock and stops there...
    sessions.armed = True
    llm.release.set()  # type: ignore[union-attr]
    await sessions.paused.wait()
    # ...while the provider is deleted on another connection.
    deleting = asyncio.create_task(
        ProviderManagement(factory, SimpleNamespace()).delete(
            ManagementActor(email="admin@example.com", role="admin"), "oa"
        )
    )
    await lock_waiters(factory)
    sessions.resume.set()
    completed, deleted = await asyncio.gather(running, deleting, return_exceptions=True)
    assert not isinstance(completed, BaseException), completed
    assert not isinstance(deleted, BaseException), deleted
    assert completed is not None and completed.ok and deleted == {"ok": True}
    async with factory() as session:
        assert await session.get(LLMProvider, "oa") is None
        assert list(await session.scalars(select(ModelDiscoveryState))) == []


@pytest.mark.asyncio
async def test_concurrent_first_claims_let_exactly_one_worker_run(factory) -> None:
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra", "gpt-6.2-terra"]
    llm.hold()
    first, second = ModelDiscovery(factory, llm), ModelDiscovery(factory, llm)
    running = asyncio.create_task(first.run_provider("oa", force=True))
    await llm.started.wait()  # type: ignore[union-attr]
    # The claim is held: another worker, forced or not, does not start.
    assert await second.run_provider("oa", force=True) is None
    assert await second.run_provider("oa") is None
    llm.release.set()  # type: ignore[union-attr]
    result = await running
    assert result is not None and result.ok and result.added == ["gpt-6.2-terra"]
    # Workers racing for a provider nobody claimed before: one wins, none fails.
    async with factory() as session:
        session.add(
            LLMProvider(
                provider_id="other",
                display_name="Other",
                location="cloud",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={"preset": "openai", "models": []},
            )
        )
        await session.commit()
    llm.listed["other"] = []
    llm.hold()

    def slow_commits() -> AsyncSession:
        # Commit latency: every worker reads the absent claim before any commits.
        session = factory()
        commit = session.commit

        async def delayed() -> None:
            await asyncio.sleep(0.1)
            await commit()

        session.commit = delayed  # type: ignore[method-assign]
        return session

    workers = [ModelDiscovery(slow_commits, llm) for _ in range(6)]  # type: ignore[arg-type]
    runs = [asyncio.create_task(worker.run_provider("other", force=True)) for worker in workers]
    await llm.started.wait()  # type: ignore[union-attr]
    await asyncio.sleep(0.2)
    llm.release.set()  # type: ignore[union-attr]
    outcomes = await asyncio.gather(*runs)
    assert [outcome is not None for outcome in outcomes].count(True) == 1


@pytest.mark.asyncio
async def test_a_provider_edited_during_discovery_discards_the_run(factory) -> None:
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.2-terra"]
    llm.hold()
    discovery = ModelDiscovery(factory, llm)
    running = asyncio.create_task(discovery.run_provider("oa", force=True))
    await llm.started.wait()  # type: ignore[union-attr]
    # The person points the provider somewhere else while the old list is in flight.
    async with factory() as session:
        provider = await session.get(LLMProvider, "oa")
        assert provider is not None
        provider.config = {
            "preset": "openai",
            "api_base": "https://other.example.org",
            "models": [{"model_id": "gpt-6.1-terra"}],
        }
        await session.commit()
    llm.release.set()  # type: ignore[union-attr]
    result = await running
    assert result is not None and (result.ok, result.error) == (False, "provider_changed")
    assert await saved(factory) == ["gpt-6.1-terra"]
    assert await ledger(factory) == set()
    async with factory() as session:
        state = await session.get(ModelDiscoveryState, "oa")
        assert state is not None and state.failures == 0
        # A fresh run for the new configuration is due at once.
        due = state.next_check_at.replace(tzinfo=state.next_check_at.tzinfo or UTC)
        assert due <= datetime.now(UTC)
        assert state.claim_token is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_a_run_whose_claim_expired_cannot_complete(factory, fails) -> None:
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra", "gpt-6.2-terra"]
    llm.hold()
    slow, fresh = ModelDiscovery(factory, llm), ModelDiscovery(factory, llm)
    running = asyncio.create_task(slow.run_provider("oa", force=True))
    await llm.started.wait()  # type: ignore[union-attr]
    async with factory() as session:
        await session.execute(
            update(ModelDiscoveryState).values(claim_until=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    # Another worker takes over and finishes with a newer list.
    held = llm.release
    assert held is not None
    llm.started = llm.release = None
    llm.listed["oa"] = ["gpt-6.1-terra"]
    taken = await fresh.run_provider("oa", force=True)
    assert taken is not None and taken.ok
    if fails:
        llm.failing.add("oa")
    # The old worker's list (or failure) arrives after it lost the claim.
    held.set()
    result = await running
    assert result is not None and (result.ok, result.error) == (False, "claim_lost")
    assert await saved(factory) == ["gpt-6.1-terra"]
    assert await ledger(factory) == {"gpt-6.1-terra"}
    async with factory() as session:
        state = await session.get(ModelDiscoveryState, "oa")
        assert state is not None and state.failures == 0 and state.error is None


@pytest.mark.asyncio
async def test_discovery_gives_up_before_its_claim_runs_out(factory, monkeypatch) -> None:
    import cognis.core.model_discovery as module

    assert module.DEADLINE < module.CLAIM
    monkeypatch.setattr(module, "DEADLINE", timedelta(milliseconds=50))
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.2-terra"]
    llm.hold()
    result = await ModelDiscovery(factory, llm).run_provider("oa", force=True)
    assert result is not None and (result.ok, result.error) == (False, "TimeoutError")
    async with factory() as session:
        state = await session.get(ModelDiscoveryState, "oa")
        assert state is not None and state.failures == 1 and state.claim_token is None


@pytest.mark.asyncio
async def test_due_runs_cover_new_providers_and_skip_fresh_ones(factory) -> None:
    llm = FakeLLM()
    llm.listed["oa"] = ["gpt-6.1-terra"]
    discovery = ModelDiscovery(factory, llm)
    assert [r.provider_id for r in await discovery.run_due()] == ["oa"]
    assert await discovery.run_due() == []
    async with factory() as session:
        state = await session.get(ModelDiscoveryState, "oa")
        assert state is not None and state.failures == 0
        state.next_check_at = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()
    assert [r.provider_id for r in await discovery.run_due()] == ["oa"]
