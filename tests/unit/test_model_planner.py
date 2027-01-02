from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.api.models import ModelRoutingUpdateRequest
from cognis.core.events import EventBus
from cognis.core.inbox import InboxItem, InboxService
from cognis.core.management_access import ManagementActor
from cognis.core.model_offers import accept_offer, dismiss_offer, list_offers
from cognis.core.model_planner import ModelPlanner, companions_required
from cognis.core.routing_management import put_bindings
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import (
    Agent,
    Base,
    InboxNotificationRow,
    InferenceRoute,
    LLMProvider,
    ModelOffer,
    ModelRouting,
    User,
)

ADMIN = "admin@example.com"


@pytest_asyncio.fixture
async def factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/models.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = create_session_factory(engine)
    async with sessions() as session:
        session.add_all([User(email=SYSTEM_USER_EMAIL), User(email=ADMIN, role="admin")])
        await session.commit()
    yield sessions
    await engine.dispose()


async def add_provider(
    factory: async_sessionmaker[AsyncSession],
    provider_id: str,
    preset: str,
    models: list[dict[str, Any] | str],
    *,
    owner: str = SYSTEM_USER_EMAIL,
) -> None:
    entries = [{"model_id": m} if isinstance(m, str) else m for m in models]
    async with factory() as session:
        provider = await session.get(LLMProvider, provider_id)
        if provider is None:
            session.add(
                LLMProvider(
                    provider_id=provider_id,
                    display_name=provider_id,
                    location="cloud",
                    backend="litellm",
                    owner_email=owner,
                    config={"preset": preset, "models": entries},
                )
            )
        else:
            provider.config = {"preset": preset, "models": entries}
        await session.commit()


async def grades(
    factory: async_sessionmaker[AsyncSession], owner: str = SYSTEM_USER_EMAIL
) -> dict[str, list[tuple[str, str]]]:
    async with factory() as session:
        rows = await session.scalars(
            select(InferenceRoute).where(InferenceRoute.owner_email == owner)
        )
        return {
            row.name: [(t["provider_id"], t["model"]) for t in row.config["targets"]]
            for row in rows
        }


async def roles(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, tuple[str | None, str, str | None]]:
    async with factory() as session:
        rows = await session.scalars(select(ModelRouting))
        return {
            row.task_type: (row.provider_id, row.model, (row.selection or {}).get("mode"))
            for row in rows
        }


CLAUDE = ["claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6", "claude-fable-5"]


async def inbox(factory: async_sessionmaker[AsyncSession], user: str = ADMIN) -> list[InboxItem]:
    """What the person's inbox shows them."""
    return (await InboxService(factory, EventBus()).list_page(user, limit=100)).items


async def problems(
    factory: async_sessionmaker[AsyncSession], user: str = ADMIN
) -> list[tuple[str, str | None, bool]]:
    """The person's open model problems: kind, offer or role, and whether Fix it is there."""
    return [
        (
            item.kind,
            item.subject.code or item.subject.capability if item.subject else None,
            item.fix_available,
        )
        for item in await inbox(factory, user)
        if item.resolved_at is None and item.kind not in INFORMATIONAL
    ]


INFORMATIONAL = {"model.updated_automatically", "model.retired_migrated", "capability.added"}


@pytest.mark.asyncio
async def test_claude_subscription_fills_grades_roles_and_tells_admins(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    planner = ModelPlanner(factory)
    report = await planner.reconcile()
    assert report.plan == "claude_subscription"
    assert await grades(factory) == {
        "fast": [("claude", "claude-haiku-5-5")],
        "standard": [("claude", "claude-sonnet-5-6")],
        "smart": [("claude", "claude-opus-5-6")],
        "frontier": [("claude", "claude-fable-5")],
    }
    assert await roles(factory) == {
        "default": (None, "cognis/smart", "auto"),
        "classifier": (None, "cognis/fast", "auto"),
        "auxiliary_generation": (None, "cognis/fast", "auto"),
        "audio_narrative": (None, "cognis/fast", "auto"),
        "evaluator": (None, "cognis/standard", "auto"),
    }
    # No media model and no companions: those roles stay unset and report as missing.
    assert report.capabilities["image_generation"] is False
    assert report.capabilities["companion_lite"] is False
    async with factory() as session:
        default = (
            await session.scalars(select(ModelRouting).where(ModelRouting.task_type == "default"))
        ).one()
        assert default.config == {"reasoning_effort": "low"}
    # Administrators hear what was configured, as a typed notice without Fix it.
    assert [(i.kind, i.title, i.fix_available) for i in await inbox(factory)] == [
        ("model.updated_automatically", "Models configured", False)
    ]
    # A second run changes nothing and says nothing.
    assert (await planner.reconcile()).changes == []
    assert len(await inbox(factory)) == 1


@pytest.mark.asyncio
async def test_latest_policy_follows_a_new_version_only_on_every_provider(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await add_provider(factory, "router", "openrouter", ["anthropic/claude-sonnet-5.6"])
    planner = ModelPlanner(factory)
    await planner.reconcile(plan_id="mixed")
    assert (await grades(factory))["standard"] == [
        ("claude", "claude-sonnet-5-6"),
        ("router", "anthropic/claude-sonnet-5.6"),
    ]
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await planner.reconcile()
    # OpenRouter does not have 5.7 yet: the grade stays on 5.6 on both providers.
    assert (await grades(factory))["standard"][0] == ("claude", "claude-sonnet-5-6")
    await add_provider(
        factory,
        "router",
        "openrouter",
        ["anthropic/claude-sonnet-5.6", "anthropic/claude-sonnet-5.7"],
    )
    report = await planner.reconcile()
    assert (await grades(factory))["standard"] == [
        ("claude", "claude-sonnet-5-7"),
        ("router", "anthropic/claude-sonnet-5.7"),
    ]
    assert [(c.kind, c.before, c.after) for c in report.changes] == [
        ("grade_switched", "anthropic/claude-sonnet@5.6", "anthropic/claude-sonnet@5.7")
    ]


@pytest.mark.asyncio
async def test_a_person_s_choice_is_pinned_and_gets_an_offer(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    planner = ModelPlanner(factory)
    await planner.reconcile()
    llm = _llm()
    actor = ManagementActor(email=ADMIN, role="admin")
    await put_bindings(
        factory,
        llm,
        actor,
        ModelRoutingUpdateRequest(classifier={"model": "claude/claude-sonnet-5-6"}),
    )
    assert (await roles(factory))["classifier"] == ("claude", "claude-sonnet-5-6", None)
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await planner.reconcile()
    assert (await roles(factory))["classifier"] == ("claude", "claude-sonnet-5-6", None)
    offers = (await list_offers(factory, actor))["offers"]
    async with factory() as session:
        classifier_row = await session.scalar(
            select(ModelRouting.route_id).where(ModelRouting.task_type == "classifier")
        )
    assert [
        (o["subject_type"], o["subject_ref"], o["subject_label"], o["to_model"]) for o in offers
    ] == [("role", classifier_row, "classifier", "anthropic/claude-sonnet@5.7")]
    # The global role's offer is an administrator's system notice, with Fix it.
    assert await problems(factory) == [("model.update_available", offers[0]["offer_id"], True)]
    assert await inbox(factory, "bob@example.com") == []
    result = await accept_offer(planner, actor, offers[0]["offer_id"])
    assert result["changes"] == {"role": "classifier", "model": "claude/claude-sonnet-5-7"}
    assert (await roles(factory))["classifier"] == ("claude", "claude-sonnet-5-7", None)
    # Accepting it resolves the notice at once.
    assert await problems(factory) == []
    # Accepted once: the same version is not offered again.
    await planner.reconcile()
    assert (await list_offers(factory, actor))["offers"] == []
    assert await problems(factory) == []


async def open_classifier_offer(
    factory: async_sessionmaker[AsyncSession], planner: ModelPlanner, actor: ManagementActor
) -> str:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await planner.reconcile()
    await put_bindings(
        factory,
        _llm(),
        actor,
        ModelRoutingUpdateRequest(classifier={"model": "claude/claude-sonnet-5-6"}),
    )
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await planner.reconcile()
    (offer,) = (await list_offers(factory, actor))["offers"]
    return offer["offer_id"]


async def offer_status(factory: async_sessionmaker[AsyncSession], offer_id: str) -> str:
    async with factory() as session:
        row = await session.get(ModelOffer, offer_id)
        assert row is not None
        return row.status


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["retired", "model_changed", "subject_edited"])
async def test_accepting_an_offer_that_no_longer_applies_is_refused(factory, change) -> None:
    from fastapi import HTTPException
    from sqlalchemy import update

    planner = ModelPlanner(factory)
    actor = ManagementActor(email=ADMIN, role="admin")
    offer_id = await open_classifier_offer(factory, planner, actor)
    expected = ("claude", "claude-sonnet-5-6", None)
    if change == "retired":
        await retire(factory, "claude", "claude-sonnet-5-7")
    elif change == "model_changed":
        await put_bindings(
            factory,
            _llm(),
            actor,
            ModelRoutingUpdateRequest(classifier={"model": "claude/claude-haiku-5-5"}),
        )
        expected = ("claude", "claude-haiku-5-5", None)
    else:
        # Same model, but the role was edited after the offer was made.
        async with factory() as session:
            await session.execute(
                update(ModelRouting)
                .where(ModelRouting.task_type == "classifier")
                .values(config={"reasoning_effort": "high"})
            )
            await session.commit()
    with pytest.raises(HTTPException) as refused:
        await accept_offer(planner, actor, offer_id, preview=True)
    assert (refused.value.status_code, refused.value.detail["code"]) == (409, "offer_stale")
    assert await offer_status(factory, offer_id) == "open"
    with pytest.raises(HTTPException) as refused:
        await accept_offer(planner, actor, offer_id)
    assert (refused.value.status_code, refused.value.detail["code"]) == (409, "offer_stale")
    assert (await roles(factory))["classifier"] == expected
    assert await offer_status(factory, offer_id) == "superseded"


@pytest.mark.asyncio
async def test_reconciliation_closes_offers_that_no_longer_apply(factory) -> None:
    planner = ModelPlanner(factory)
    actor = ManagementActor(email=ADMIN, role="admin")
    offer_id = await open_classifier_offer(factory, planner, actor)
    assert await problems(factory) == [("model.update_available", offer_id, True)]
    # The provider stops offering the newer version.
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await planner.reconcile()
    assert await offer_status(factory, offer_id) == "superseded"
    assert (await list_offers(factory, actor))["offers"] == []
    # The problem is gone, so is its notice.
    assert await problems(factory) == []
    # Offered again: the same offer opens again, bound to the role as it is now.
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await planner.reconcile()
    assert [o["offer_id"] for o in (await list_offers(factory, actor))["offers"]] == [offer_id]
    # ...and its notice opens again as a new occurrence.
    assert await problems(factory) == [("model.update_available", offer_id, True)]
    (reopened,) = [i for i in await inbox(factory) if i.kind == "model.update_available"]
    assert reopened.occurrence == 2
    result = await accept_offer(planner, actor, offer_id)
    assert result["changes"] == {"role": "classifier", "model": "claude/claude-sonnet-5-7"}
    assert await offer_status(factory, offer_id) == "accepted"


@pytest.mark.asyncio
async def test_offers_belong_to_the_owner_of_a_same_named_role(factory) -> None:
    alice = "alice@example.com"
    async with factory() as session:
        session.add(User(email=alice))
        await session.commit()
    planner = ModelPlanner(factory)
    admin = ManagementActor(email=ADMIN, role="admin")
    system_offer = await open_classifier_offer(factory, planner, admin)
    # Alice pins her own classifier to the same model and version.
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await planner.reconcile()
    async with factory() as session:
        session.add(
            ModelRouting(
                task_type="classifier",
                owner_email=alice,
                provider_id="claude",
                model="claude-sonnet-5-6",
            )
        )
        await session.commit()
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await planner.reconcile()

    person = ManagementActor(email=alice, role="user")
    (alices,) = (await list_offers(factory, person))["offers"]
    assert alices["offer_id"] != system_offer
    assert [o["offer_id"] for o in (await list_offers(factory, admin))["offers"]] == [system_offer]
    # Each offer's notice goes to whoever decides it.
    assert await problems(factory, alice) == [("model.update_available", alices["offer_id"], True)]
    assert await problems(factory) == [("model.update_available", system_offer, True)]
    await accept_offer(planner, person, alices["offer_id"])
    assert await problems(factory, alice) == []
    assert await problems(factory) == [("model.update_available", system_offer, True)]
    rows = await role_rows(factory)
    assert rows[(alice, "classifier")][:2] == ("claude", "claude-sonnet-5-7")
    assert rows[(SYSTEM_USER_EMAIL, "classifier")][:2] == ("claude", "claude-sonnet-5-6")
    assert await offer_status(factory, system_offer) == "open"
    # The system subject keeps its own offer across passes.
    await planner.reconcile()
    assert await offer_status(factory, system_offer) == "open"


@pytest.mark.asyncio
async def test_a_plan_grade_is_offered_only_versions_its_plan_may_use(factory) -> None:
    from fastapi import HTTPException

    planner = ModelPlanner(factory)
    admin = ManagementActor(email=ADMIN, role="admin")
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await planner.reconcile(plan_id="claude_subscription")
    async with factory() as session:
        standard = (
            await session.scalars(select(InferenceRoute).where(InferenceRoute.name == "standard"))
        ).one()
        standard.selection = {**standard.selection, "version_policy": "pinned"}
        await session.commit()
    limited = {"model_id": "claude-sonnet-5-7", "tier": "limited"}

    # A version the plan would never choose is not offered.
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, limited])
    await planner.reconcile()
    assert (await list_offers(factory, admin))["offers"] == []

    # An offer made while the version was eligible is refused once it is not.
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await planner.reconcile()
    (offer,) = (await list_offers(factory, admin))["offers"]
    assert (offer["subject_label"], offer["to_model"]) == (
        "cognis/standard",
        "anthropic/claude-sonnet@5.7",
    )
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, limited])
    with pytest.raises(HTTPException) as refused:
        await accept_offer(planner, admin, offer["offer_id"])
    assert refused.value.detail["code"] == "offer_stale"
    assert (await grades(factory))["standard"] == [("claude", "claude-sonnet-5-6")]


async def recreate_classifier(factory: async_sessionmaker[AsyncSession], model: str) -> None:
    """Delete the system classifier row and pin a new one, as a person resetting it does."""
    from sqlalchemy import delete

    async with factory() as session:
        await session.execute(
            delete(ModelRouting).where(
                ModelRouting.owner_email == SYSTEM_USER_EMAIL,
                ModelRouting.task_type == "classifier",
            )
        )
        session.add(
            ModelRouting(
                task_type="classifier",
                owner_email=SYSTEM_USER_EMAIL,
                provider_id="claude",
                model=model,
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_a_recreated_role_is_a_new_subject_for_offers(factory) -> None:
    planner = ModelPlanner(factory)
    admin = ManagementActor(email=ADMIN, role="admin")
    dismissed = await open_classifier_offer(factory, planner, admin)
    await dismiss_offer(planner, admin, dismissed)
    # Dismissing the offer resolves its notice.
    assert await problems(factory) == []
    await recreate_classifier(factory, "claude-sonnet-5-6")
    await planner.reconcile()
    # The new row was never offered 5.7; the old row's dismissal does not speak for it.
    (offer,) = (await list_offers(factory, admin))["offers"]
    assert offer["offer_id"] != dismissed
    assert await problems(factory) == [("model.update_available", offer["offer_id"], True)]
    assert (offer["subject_label"], offer["to_model"]) == (
        "classifier",
        "anthropic/claude-sonnet@5.7",
    )


@pytest.mark.asyncio
async def test_a_recreated_role_on_a_retired_model_moves_again(factory) -> None:
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    planner = ModelPlanner(factory)
    await planner.reconcile()
    await recreate_classifier(factory, "claude-sonnet-5-6")
    await retire(factory, "claude", "claude-sonnet-5-6")
    await planner.reconcile()
    assert (await roles(factory))["classifier"][:2] == ("claude", "claude-sonnet-5-7")
    # Reset onto the retired model: the new row is moved too.
    await recreate_classifier(factory, "claude-sonnet-5-6")
    await planner.reconcile()
    assert (await roles(factory))["classifier"][:2] == ("claude", "claude-sonnet-5-7")


@pytest.mark.asyncio
async def test_a_route_named_like_a_grade_is_kept_as_pinned(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    async with factory() as session:
        session.add(
            InferenceRoute(
                route_id="iroute_mine",
                owner_email=SYSTEM_USER_EMAIL,
                name="smart",
                revision=3,
                config={
                    "name": "smart",
                    "targets": [{"provider_id": "claude", "model": "claude-sonnet-5-6"}],
                },
            )
        )
        await session.commit()
    planner = ModelPlanner(factory)
    report = await planner.reconcile()
    async with factory() as session:
        row = await session.get(InferenceRoute, "iroute_mine")
        assert row is not None
        assert row.revision == 3 and row.config["targets"][0]["model"] == "claude-sonnet-5-6"
        # Missing selection is pinned; the planner never writes to it.
        assert row.selection is None
    smart = next(view for view in report.grades if view.grade == "smart")
    assert (smart.mode, smart.identity) == ("pinned", "anthropic/claude-sonnet@5.6")


@pytest.mark.asyncio
async def test_companions_and_media_follow_agents_and_providers(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    planner = ModelPlanner(factory)
    await planner.reconcile()
    async with factory() as session:
        session.add(
            Agent(
                agent_id="a1",
                name="a1",
                owner_email=ADMIN,
                capabilities={"memory_backend": "mnemory", "guardrails_backend": "none"},
            )
        )
        await session.commit()
    await planner.reconcile()
    # Claude alone serves no embedding model, so memory has no companion yet.
    assert await problems(factory) == [("capability.missing", "companion_embedding", True)]
    await add_provider(
        factory,
        "oa",
        "openai",
        [
            {"model_id": "gpt-image-2", "supports_image_generation": True},
            {"model_id": "text-embedding-3-small", "supports_embedding": True},
        ],
    )
    report = await planner.reconcile()
    current = await roles(factory)
    assert current["companion_lite"] == (None, "cognis/fast", "auto")
    assert current["companion_smart"] == (None, "cognis/standard", "auto")
    assert current["companion_embedding"] == ("oa", "text-embedding-3-small", "auto")
    assert current["image_generation"] == ("oa", "gpt-image-2", "auto")
    assert ("capability_added", "image_generation") in {(c.kind, c.subject) for c in report.changes}
    assert await problems(factory) == []
    assert "capability.added" in {item.kind for item in await inbox(factory)}


@pytest.mark.asyncio
async def test_removing_a_provider_moves_grades_to_the_remaining_one(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await add_provider(factory, "codex", "chatgpt", ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol"])
    planner = ModelPlanner(factory)
    await planner.reconcile(plan_id="claude_subscription")
    assert (await grades(factory))["smart"] == [("claude", "claude-opus-5-6")]
    async with factory() as session:
        report, _ = await planner.reconcile_in(session, exclude_provider="claude")
        await session.commit()
    # The chosen plan has no models left: the grades follow the remaining provider.
    assert report.plan == "chatgpt_subscription"
    assert (await grades(factory))["smart"] == [("codex", "gpt-6.2-sol")]
    assert (await roles(factory))["default"] == (None, "cognis/smart", "auto")
    # With no provider left at all, grades and their roles go away so the delete passes.
    async with factory() as session:
        await session.delete(await session.get(LLMProvider, "claude"))
        await session.commit()
    async with factory() as session:
        await planner.reconcile_in(session, exclude_provider="codex")
        await session.commit()
    assert await grades(factory) == {}
    assert "default" not in await roles(factory)


def test_companions_required_literals() -> None:
    mnemory = [{"memory_backend": "mnemory", "guardrails_backend": "none"}]
    assert not companions_required(mnemory, mnemory_installed=False)
    assert companions_required([{"memory_backend": "mnemory", "guardrails_backend": "none"}])
    assert companions_required([{"memory_backend": "notes", "guardrails_backend": "intaris"}])
    assert not companions_required(
        [
            {
                "memory_backend": "notes",
                "guardrails_backend": "intaris",
                "intaris_evaluation": "rules",
            }
        ]
    )
    assert not companions_required([{"memory_backend": "notes", "guardrails_backend": "none"}])


@pytest.mark.asyncio
async def test_retired_model_moves_to_newest_of_family_with_a_notice(factory) -> None:
    await add_provider(factory, "oa", "openai", ["gpt-6.1-terra", "gpt-6.2-terra"])
    actor = ManagementActor(email=ADMIN, role="admin")
    await put_bindings(
        factory, _llm(), actor, ModelRoutingUpdateRequest(evaluator={"model": "oa/gpt-6.1-terra"})
    )
    await retire(factory, "oa", "gpt-6.1-terra")
    await ModelPlanner(factory).reconcile()
    assert (await roles(factory))["evaluator"] == ("oa", "gpt-6.2-terra", None)
    async with factory() as session:
        offer = (await session.scalars(select(ModelOffer))).one()
        assert (offer.kind, offer.status, offer.to_model) == (
            "retired",
            "applied_auto",
            "openai/gpt-terra@6.2",
        )


async def route_rows(factory: async_sessionmaker[AsyncSession]) -> dict[tuple[str, str], Any]:
    async with factory() as session:
        return {
            (row.owner_email, row.name): (row.revision, row.config, row.selection)
            for row in await session.scalars(select(InferenceRoute))
        }


async def role_rows(factory: async_sessionmaker[AsyncSession]) -> dict[tuple[str, str], Any]:
    async with factory() as session:
        return {
            (row.owner_email, row.task_type): (
                row.provider_id,
                row.model,
                row.config,
                row.selection,
            )
            for row in await session.scalars(select(ModelRouting))
        }


ROUTER = ["anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.6", "anthropic/claude-opus-5.6"]


async def system_rows(factory: async_sessionmaker[AsyncSession]) -> tuple[Any, ...]:
    """Everything the instance owns that a plan could write."""
    async with factory() as session:
        routes = await session.scalars(
            select(InferenceRoute).where(InferenceRoute.owner_email == SYSTEM_USER_EMAIL)
        )
        roles = await session.scalars(
            select(ModelRouting).where(ModelRouting.owner_email == SYSTEM_USER_EMAIL)
        )
        return (
            sorted((r.name, r.revision, str(r.config)) for r in routes),
            sorted((r.task_type, r.provider_id, r.model) for r in roles),
        )


@pytest.mark.asyncio
async def test_a_personal_plan_writes_only_the_person_s_own_grades(factory) -> None:
    from types import SimpleNamespace

    from fastapi import HTTPException

    from cognis.core.model_plan_management import apply_plan, list_plans

    bob = "bob@example.com"
    async with factory() as session:
        session.add(User(email=bob))
        await session.commit()
    planner = ModelPlanner(factory)
    setup = SimpleNamespace(planner=planner)
    # The instance's shared provider, and Bob's own Claude subscription.
    await add_provider(factory, "router", "openrouter", ROUTER)
    await add_provider(factory, "bobs-claude", "claude_code", CLAUDE, owner=bob)
    # A route he named "smart" before grades existed.
    async with factory() as session:
        session.add(
            InferenceRoute(
                route_id="iroute_bobs_smart",
                owner_email=bob,
                name="smart",
                revision=1,
                config={
                    "name": "smart",
                    "targets": [{"provider_id": "bobs-claude", "model": "claude-haiku-5-5"}],
                },
            )
        )
        await session.commit()
    await planner.reconcile()
    # The instance's grades never take a person's own provider.
    assert {p for targets in (await grades(factory)).values() for p, _ in targets} == {"router"}
    before = await system_rows(factory)
    bobs_route = (await route_rows(factory))[(bob, "smart")]
    person = ManagementActor(email=bob, role="user")

    # Plans for Bob are what his own providers offer; the instance's grades are listed.
    listed = await list_plans(setup, person)
    available = {p["plan_id"]: p["available"] for p in listed["personal_plans"]}
    assert available["claude_subscription"] is True
    assert available["openrouter"] is False
    assert listed["system_grades"] == ["fast", "standard", "smart", "frontier"]
    with pytest.raises(HTTPException) as refused:
        await apply_plan(setup, person, "openrouter", scope="global")
    assert refused.value.status_code == 403
    with pytest.raises(ValueError, match="No provider offers models"):
        await apply_plan(setup, person, "openrouter", scope="user")

    result = await apply_plan(setup, person, "claude_subscription", scope="user")

    assert {(c["subject"], c["after"]) for c in result["changes"]} == {
        ("cognis/fast", "anthropic/claude-haiku@5.5"),
        ("cognis/standard", "anthropic/claude-sonnet@5.6"),
        ("cognis/frontier", "anthropic/claude-fable@5"),
    }
    assert await grades(factory, bob) == {
        "fast": [("bobs-claude", "claude-haiku-5-5")],
        "standard": [("bobs-claude", "claude-sonnet-5-6")],
        "smart": [("bobs-claude", "claude-haiku-5-5")],
        "frontier": [("bobs-claude", "claude-fable-5")],
    }
    # His earlier route is his choice, the instance's rows are untouched.
    assert (await route_rows(factory))[(bob, "smart")] == bobs_route
    assert await system_rows(factory) == before
    # Bob hears about his grades; nobody else does.
    assert [i.kind for i in await inbox(factory, bob)] == ["model.updated_automatically"]
    assert len(await inbox(factory)) == 1  # the admin's one notice of the instance's grades


@pytest.mark.asyncio
async def test_a_person_s_grade_mode_replans_only_their_grades(factory) -> None:
    from types import SimpleNamespace

    from cognis.core.model_plan_management import apply_plan, set_mode

    bob = "bob@example.com"
    async with factory() as session:
        session.add(User(email=bob))
        await session.commit()
    setup = SimpleNamespace(planner=ModelPlanner(factory))
    # The instance has a shared provider but no grades yet; Bob has his own plan.
    await add_provider(factory, "router", "openrouter", ROUTER)
    await add_provider(factory, "bobs-claude", "claude_code", CLAUDE, owner=bob)
    person = ManagementActor(email=bob, role="user")
    await apply_plan(setup, person, "claude_subscription", scope="user")
    await set_mode(setup, person, grade="standard", mode="pinned", scope="user")
    await add_provider(
        factory, "bobs-claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"], owner=bob
    )
    before = await system_rows(factory)

    result = await set_mode(setup, person, grade="standard", mode="auto", scope="user")

    # Back on automatic, his grade follows his plan to the newer version at once...
    assert (await grades(factory, bob))["standard"] == [("bobs-claude", "claude-sonnet-5-7")]
    assert ("cognis/standard", "anthropic/claude-sonnet@5.7") in {
        (c["subject"], c["after"]) for c in result["changes"]
    }
    # ...and nothing of the instance is planned or written on his behalf.
    assert await system_rows(factory) == before
    assert await grades(factory) == {}
    assert await inbox(factory) == []


@pytest.mark.asyncio
async def test_personal_grades_follow_their_owner_s_providers_only(factory) -> None:
    from types import SimpleNamespace

    from cognis.core.model_plan_management import apply_plan

    bob, carol = "bob@example.com", "carol@example.com"
    async with factory() as session:
        session.add_all([User(email=bob), User(email=carol)])
        await session.commit()
    planner = ModelPlanner(factory)
    setup = SimpleNamespace(planner=planner)
    await add_provider(factory, "router", "openrouter", ROUTER)
    await add_provider(factory, "bobs-claude", "claude_code", CLAUDE, owner=bob)
    # Carol has her own provider and a route named like a grade, but no plan.
    await add_provider(factory, "carols-claude", "claude_code", CLAUDE, owner=carol)
    async with factory() as session:
        session.add(
            InferenceRoute(
                route_id="iroute_carols_smart",
                owner_email=carol,
                name="smart",
                revision=1,
                config={
                    "name": "smart",
                    "targets": [{"provider_id": "carols-claude", "model": "claude-haiku-5-5"}],
                },
            )
        )
        await session.commit()
    await planner.reconcile()
    await apply_plan(
        setup, ManagementActor(email=bob, role="user"), "claude_subscription", scope="user"
    )
    instance = await grades(factory)
    assert {p for targets in instance.values() for p, _ in targets} == {"router"}

    # A newer version on Bob's own provider moves his automatic grade, in his scope.
    await add_provider(
        factory, "bobs-claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"], owner=bob
    )
    await planner.reconcile()
    assert (await grades(factory, bob))["standard"] == [("bobs-claude", "claude-sonnet-5-7")]
    assert await grades(factory) == instance
    assert await grades(factory, carol) == {"smart": [("carols-claude", "claude-haiku-5-5")]}

    # Pinned to its version, it is offered the next one; only Bob gets the offer.
    async with factory() as session:
        row = (
            await session.scalars(
                select(InferenceRoute).where(
                    InferenceRoute.owner_email == bob, InferenceRoute.name == "standard"
                )
            )
        ).one()
        row.selection = {**row.selection, "version_policy": "pinned"}
        await session.commit()
    await add_provider(
        factory,
        "bobs-claude",
        "claude_code",
        [*CLAUDE, "claude-sonnet-5-7", "claude-sonnet-5-8"],
        owner=bob,
    )
    await planner.reconcile()
    (offer,) = (await list_offers(factory, ManagementActor(email=bob, role="user")))["offers"]
    assert (offer["subject_label"], offer["to_model"]) == (
        "cognis/standard",
        "anthropic/claude-sonnet@5.8",
    )
    assert (await list_offers(factory, ManagementActor(email=ADMIN, role="admin")))["offers"] == []
    assert await problems(factory, bob) == [("model.update_available", offer["offer_id"], True)]
    assert await problems(factory) == []

    # Its model retired, the grade moves to the successor on Bob's own provider, and
    # the offer it no longer needs closes with its notice.
    async with factory() as session:
        await session.execute(InboxNotificationRow.__table__.delete())
        await session.commit()
    await retire(factory, "bobs-claude", "claude-sonnet-5-7")
    await planner.reconcile()
    assert (await grades(factory, bob))["standard"] == [("bobs-claude", "claude-sonnet-5-8")]
    assert [(i.kind, i.title) for i in await inbox(factory, bob)] == [
        ("model.updated_automatically", "Models updated")
    ]
    assert (await list_offers(factory, ManagementActor(email=bob, role="user")))["offers"] == []
    assert await grades(factory) == instance
    assert await inbox(factory) == []


@pytest.mark.asyncio
async def test_an_admin_sees_only_global_changes_and_people_get_their_own_notices(
    factory,
) -> None:
    from types import SimpleNamespace

    from cognis.core.model_plan_management import apply_plan

    alice = "alice@example.com"
    async with factory() as session:
        session.add(User(email=alice))
        await session.commit()
    planner = ModelPlanner(factory)
    setup = SimpleNamespace(planner=planner)
    admin = ManagementActor(email=ADMIN, role="admin")
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await apply_plan(setup, admin, "claude_subscription")
    async with factory() as session:
        session.add(
            ModelRouting(
                task_type="classifier",
                owner_email=alice,
                provider_id="claude",
                model="claude-sonnet-5-6",
            )
        )
        await session.execute(InboxNotificationRow.__table__.delete())
        await session.commit()
    # Sonnet 5.6 is retired and 5.7 replaces it: the global grade and Alice's own
    # pinned role both move.
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await retire(factory, "claude", "claude-sonnet-5-6")

    result = await apply_plan(setup, admin, "claude_subscription")

    assert [(c["kind"], c["subject"], c["after"]) for c in result["changes"]] == [
        ("grade_switched", "cognis/standard", "anthropic/claude-sonnet@5.7")
    ]
    # Alice's move is hers: her role and her notice, not the admin's result.
    assert (await role_rows(factory))[(alice, "classifier")][:2] == (
        "claude",
        "claude-sonnet-5-7",
    )
    async with factory() as session:
        told = {n.user_email for n in await session.scalars(select(InboxNotificationRow))}
    assert told == {ADMIN, alice}


@pytest.mark.asyncio
async def test_applying_a_plan_keeps_pinned_grades(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await add_provider(factory, "router", "openrouter", ["openai/gpt-oss-120b"])
    planner = ModelPlanner(factory)
    await planner.reconcile(plan_id="claude_subscription")
    async with factory() as session:
        smart = (
            await session.scalars(select(InferenceRoute).where(InferenceRoute.name == "smart"))
        ).one()
        smart.selection = {**smart.selection, "mode": "pinned"}
        await session.commit()
    before = (await route_rows(factory))[(SYSTEM_USER_EMAIL, "smart")]
    await planner.reconcile(plan_id="openrouter")
    assert (await route_rows(factory))[(SYSTEM_USER_EMAIL, "smart")] == before
    assert (await grades(factory))["fast"] == [("router", "openai/gpt-oss-120b")]


@pytest.mark.asyncio
async def test_a_plan_nobody_offers_is_refused_before_anything_changes(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    planner = ModelPlanner(factory)
    await planner.reconcile()
    before = await route_rows(factory), await role_rows(factory)
    with pytest.raises(ValueError, match="chatgpt_subscription"):
        await planner.reconcile(plan_id="chatgpt_subscription")
    assert (await route_rows(factory), await role_rows(factory)) == before


@pytest.mark.asyncio
async def test_subscription_grades_never_gain_providers_outside_the_plan(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await add_provider(
        factory, "router", "openrouter", ["anthropic/claude-sonnet-5.6", "openai/gpt-oss-120b"]
    )
    planner = ModelPlanner(factory)
    await planner.reconcile(plan_id="claude_subscription")
    first = await route_rows(factory), await role_rows(factory)
    assert (await grades(factory))["standard"] == [("claude", "claude-sonnet-5-6")]
    report = await planner.reconcile()
    assert report.changes == []
    assert (await route_rows(factory), await role_rows(factory)) == first


@pytest.mark.asyncio
async def test_a_grade_moves_once_when_a_provider_leaves_and_another_has_a_newer_version(
    factory,
) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    await add_provider(factory, "router", "openrouter", ["anthropic/claude-sonnet-5.6"])
    planner = ModelPlanner(factory)
    await planner.reconcile(plan_id="mixed")
    assert (await grades(factory))["standard"] == [
        ("claude", "claude-sonnet-5-6"),
        ("router", "anthropic/claude-sonnet-5.6"),
    ]
    # OpenRouter stops offering Sonnet while the subscription gains 5.7.
    await add_provider(factory, "router", "openrouter", ["openai/gpt-oss-120b"])
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await planner.reconcile()
    assert (await grades(factory))["standard"] == [("claude", "claude-sonnet-5-7")]
    settled = await route_rows(factory), await role_rows(factory)
    # The same provider data again: no target, revision or role changes.
    assert (await planner.reconcile()).changes == []
    assert (await route_rows(factory), await role_rows(factory)) == settled


async def retire(factory: async_sessionmaker[AsyncSession], provider_id: str, model: str) -> None:
    """The provider's current endpoint stopped listing ``model`` four days ago."""
    from datetime import UTC, datetime, timedelta

    from cognis.providers.llm.discovered_models import provider_revision
    from cognis.store.models import ProviderModelPresence

    gone = datetime.now(UTC) - timedelta(days=4)
    async with factory() as session:
        provider = await session.get(LLMProvider, provider_id)
        assert provider is not None
        session.add(
            ProviderModelPresence(
                provider_id=provider_id,
                model_id=model,
                first_seen_at=gone,
                last_seen_at=gone,
                consecutive_misses=3,
                missing_since=gone,
                saved_once=True,
                source="live",
                provider_revision=provider_revision(provider),
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_a_retired_route_moves_only_to_one_version_every_target_offers(factory) -> None:
    await add_provider(factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    await add_provider(factory, "router", "openrouter", ["anthropic/claude-sonnet-5.6"])
    async with factory() as session:
        session.add(
            InferenceRoute(
                route_id="iroute_review",
                owner_email=SYSTEM_USER_EMAIL,
                name="review",
                revision=1,
                config={
                    "name": "review",
                    "targets": [
                        {"provider_id": "claude", "model": "claude-sonnet-5-6"},
                        {"provider_id": "router", "model": "anthropic/claude-sonnet-5.6"},
                    ],
                },
            )
        )
        await session.commit()
    await retire(factory, "claude", "claude-sonnet-5-6")
    planner = ModelPlanner(factory)
    await planner.reconcile()
    # OpenRouter has no 5.7: the route stays whole and the person is asked.
    assert (await route_rows(factory))[(SYSTEM_USER_EMAIL, "review")][0] == 1
    async with factory() as session:
        offers = list(await session.scalars(select(ModelOffer)))
        notices = list(await session.scalars(select(InboxNotificationRow)))
    assert [(o.kind, o.status, o.to_model) for o in offers] == [("retired", "unresolved", None)]
    assert all("claude-sonnet-5-7" not in (n.body or "") for n in notices)
    assert await problems(factory) == [("model.retired_unresolved", offers[0].offer_id, True)]
    (asked,) = [i for i in await inbox(factory) if i.kind == "model.retired_unresolved"]
    assert asked.severity == "warning"

    await add_provider(
        factory,
        "router",
        "openrouter",
        ["anthropic/claude-sonnet-5.6", "anthropic/claude-sonnet-5.7"],
    )
    await planner.reconcile()
    revision, config, _ = (await route_rows(factory))[(SYSTEM_USER_EMAIL, "review")]
    assert revision == 2
    assert [(t["provider_id"], t["model"]) for t in config["targets"]] == [
        ("claude", "claude-sonnet-5-7"),
        ("router", "anthropic/claude-sonnet-5.7"),
    ]
    async with factory() as session:
        offers = list(await session.scalars(select(ModelOffer).order_by(ModelOffer.created_at)))
    assert [(o.status, o.to_model) for o in offers] == [
        ("superseded", None),
        ("applied_auto", "anthropic/claude-sonnet@5.7"),
    ]
    # The question is answered by the move: its notice is resolved, the move reported.
    assert await problems(factory) == []
    assert "model.retired_migrated" in {item.kind for item in await inbox(factory)}


@pytest_asyncio.fixture
async def pg_factory(
    postgres_migration_engine: Any,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with postgres_migration_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = create_session_factory(postgres_migration_engine)
    async with sessions() as session:
        session.add_all([User(email=SYSTEM_USER_EMAIL), User(email=ADMIN, role="admin")])
        await session.commit()
    yield sessions


async def lock_waiters(factory: async_sessionmaker[AsyncSession], count: int = 1) -> None:
    """Wait until ``count`` transactions wait for a row or advisory lock."""
    import asyncio

    from sqlalchemy import text

    for _ in range(200):
        async with factory() as session:
            waiting = await session.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted"))
        if waiting >= count:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("nobody waits for a lock")


async def standard_grade(factory: async_sessionmaker[AsyncSession]) -> InferenceRoute:
    async with factory() as session:
        return (
            await session.scalars(
                select(InferenceRoute).where(
                    InferenceRoute.owner_email == SYSTEM_USER_EMAIL,
                    InferenceRoute.name == "standard",
                )
            )
        ).one()


@pytest.mark.asyncio
async def test_a_manual_edit_that_commits_first_survives_the_planner(pg_factory) -> None:
    import asyncio

    from sqlalchemy import update

    planner = ModelPlanner(pg_factory)
    await add_provider(pg_factory, "claude", "claude_code", CLAUDE)
    await planner.reconcile()
    before = await standard_grade(pg_factory)
    async with pg_factory() as session:
        notices_before = len(list(await session.scalars(select(InboxNotificationRow))))
    # A newer version makes the planner want to move the automatic grade...
    await add_provider(pg_factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    edited = {
        "name": "standard",
        "targets": [{"provider_id": "claude", "model": "claude-haiku-5-5", "priority": 0}],
    }
    # ...while a person's edit of the same row holds its lock and commits first.
    async with pg_factory() as editor:
        await editor.execute(
            update(InferenceRoute)
            .where(
                InferenceRoute.route_id == before.route_id,
                InferenceRoute.owner_email == SYSTEM_USER_EMAIL,
                InferenceRoute.revision == before.revision,
            )
            .values(
                config=edited,
                selection={**before.selection, "mode": "pinned"},
                revision=before.revision + 1,
            )
        )
        running = asyncio.create_task(planner.reconcile())
        await lock_waiters(pg_factory)
        await editor.commit()
    report = await running

    after = await standard_grade(pg_factory)
    assert (after.revision, after.config, after.selection["mode"]) == (
        before.revision + 1,
        edited,
        "pinned",
    )
    assert not any(change.subject == "cognis/standard" for change in report.changes)
    async with pg_factory() as session:
        notices = list(await session.scalars(select(InboxNotificationRow)))
    assert len(notices) == notices_before


@pytest.mark.asyncio
async def test_a_manual_edit_after_the_planner_committed_is_refused(pg_factory) -> None:
    import asyncio

    from cognis.providers.llm.recovery_policy import NamedRouteConfig
    from cognis.providers.llm.route_store import InferenceRouteStore

    planner = ModelPlanner(pg_factory)
    await add_provider(pg_factory, "claude", "claude_code", CLAUDE)
    await planner.reconcile()
    before = await standard_grade(pg_factory)
    await add_provider(pg_factory, "claude", "claude_code", [*CLAUDE, "claude-sonnet-5-7"])
    # The planner writes the row first and holds it until it commits.
    async with pg_factory() as session:
        _, notices = await planner.reconcile_in(session)
        editing = asyncio.create_task(
            InferenceRouteStore(pg_factory).save(
                NamedRouteConfig(
                    name="standard",
                    targets=[{"provider_id": "claude", "model": "claude-haiku-5-5"}],
                ),
                owner=SYSTEM_USER_EMAIL,
                route_id=before.route_id,
                expected_revision=before.revision,
            )
        )
        await lock_waiters(pg_factory)
        await session.commit()
    with pytest.raises(ValueError, match="changed"):
        await editing
    after = await standard_grade(pg_factory)
    assert after.revision == before.revision + 1
    assert after.config["targets"][0]["model"] == "claude-sonnet-5-7"
    assert notices


def _llm() -> Any:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from cognis.models.config import ModelInfo

    async def resolve(reference: str, **_: Any) -> tuple[str, str]:
        provider, _, model = reference.partition("/")
        return model, provider

    async def info(model: str, provider_id: str | None = None, **_: Any) -> ModelInfo:
        return ModelInfo(model_id=model, supports_tools=True)

    return SimpleNamespace(
        resolve_model_reference=AsyncMock(side_effect=resolve),
        get_model_info=AsyncMock(side_effect=info),
    )


@pytest.mark.asyncio
async def test_system_agents_and_rules_agents_need_no_companions(factory) -> None:
    await add_provider(factory, "claude", "claude_code", CLAUDE)
    async with factory() as session:
        # A stored system agent carries no capabilities of its own.
        session.add(Agent(agent_id="system:x", name="x", owner_email=ADMIN, is_system=True))
        session.add(
            Agent(
                agent_id="a1",
                name="a1",
                owner_email=ADMIN,
                capabilities={"memory_backend": "mnemory", "intaris_evaluation": "rules"},
            )
        )
        await session.commit()
    await ModelPlanner(factory, mnemory_installed=False).reconcile()
    assert await problems(factory) == []
    [notice] = await inbox(factory)
    assert notice.title == "Models configured"
    assert notice.body.splitlines()[0] == (
        "Claude subscription · fast Claude Haiku 5.5, standard Claude Sonnet 5.6, "
        "smart Claude Opus 5.6, frontier Claude Fable 5."
    )
