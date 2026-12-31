"""Agent routing suggests one of the caller's primary agents and keeps the default when unsure."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.api.app import create_app
from cognis.core.agent_routing import AgentRoutingError, route_agent
from cognis.store.database import create_session_factory
from cognis.store.models import Agent, Base, ProjectAgentRow, ProjectRow, User
from cognis.tools.builtin.conversations import build_conversation_tool_handlers
from cognis.tools.registry import ToolExecutionContext

OWNER = "owner@example.com"
OTHER = "other@example.com"
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def _agent(agent_id: str, owner: str, age_days: int, **values: Any) -> Agent:
    return Agent(
        agent_id=agent_id,
        owner_email=owner,
        name=agent_id.title(),
        description=f"{agent_id} description",
        created_at=EPOCH + timedelta(days=age_days),
        **values,
    )


@pytest_asyncio.fixture
async def factory(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/routing.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)
    async with session_factory() as db:
        db.add_all([User(email=OWNER), User(email=OTHER)])
        await db.flush()
        db.add_all(
            [
                _agent("main", OWNER, 0),
                _agent("coder", OWNER, 1, personality={"purpose": "Writes and reviews code"}),
                _agent("writer", OWNER, 2),
                _agent("secondary", OWNER, 3, agent_type="secondary"),
                _agent("disabled", OWNER, 4, status="disabled"),
                _agent("foreign", OTHER, 0),
            ]
        )
        await db.flush()
        db.add(ProjectRow(project_id="proj", owner_email=OWNER, name="Project"))
        await db.flush()
        db.add_all(
            [
                ProjectAgentRow(project_id="proj", agent_id="writer", added_by=OWNER),
                ProjectAgentRow(project_id="proj", agent_id="coder", added_by=OWNER),
                ProjectAgentRow(project_id="proj", agent_id="secondary", added_by=OWNER),
            ]
        )
        await db.commit()
    yield session_factory
    await engine.dispose()


def _answer(choice: str, confidence: float, probabilities: dict[str, float]) -> dict[str, Any]:
    return {
        "model": "routes/classifier",
        "answers": {
            "agent": {
                "type": "choice",
                "choice": choice,
                "confidence": confidence,
                "probabilities": probabilities,
            }
        },
    }


def _llm(response: dict[str, Any]) -> Any:
    return SimpleNamespace(classify=AsyncMock(return_value=response))


async def test_confident_choice_maps_to_response_and_hides_foreign_and_non_primary_agents(factory):
    llm = _llm(
        _answer(
            "select:coder",
            0.9,
            {"keep_default": 0.07, "select:coder": 0.9, "select:writer": 0.03},
        )
    )

    decision = await route_agent(
        llm, factory, user_email=OWNER, text="Fix the failing test in the parser"
    )

    assert decision.agent_id == "coder"
    assert decision.reason == "classified"
    assert decision.confidence == 0.9
    # The remainder spread over the other agents is noise, not a suggestion.
    assert decision.alternatives == []
    request = llm.classify.call_args.args[0]
    assert set(request.questions["agent"].criteria) == {
        "keep_default",
        "select:coder",
        "select:writer",
    }
    assert "Writes and reviews code" in request.model_dump_json()
    assert llm.classify.call_args.kwargs["acting_user_email"] == OWNER


async def test_low_confidence_keeps_the_default(factory):
    llm = _llm(
        _answer(
            "select:coder", 0.5, {"keep_default": 0.4, "select:coder": 0.5, "select:writer": 0.1}
        )
    )

    decision = await route_agent(llm, factory, user_email=OWNER, text="Something vague")

    assert (decision.agent_id, decision.reason) == ("main", "low_confidence")
    assert decision.confidence == 0.4
    # The rejected pick scored higher than the kept default; offering it would contradict the choice.
    assert decision.alternatives == []


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        # The classifier kept the default and one agent came close: offer it, not the far one.
        (
            _answer(
                "keep_default",
                0.4,
                {"keep_default": 0.4, "select:coder": 0.36, "select:writer": 0.24},
            ),
            ("main", "default", [("coder", 0.36)]),
        ),
        # A confident pick whose runner-up is far behind offers nothing.
        (
            _answer(
                "select:writer",
                0.55,
                {"keep_default": 0.35, "select:coder": 0.1, "select:writer": 0.55},
            ),
            ("writer", "classified", []),
        ),
        (
            _answer(
                "select:coder",
                0.56,
                {"keep_default": 0.44, "select:coder": 0.56, "select:writer": 0.0},
            ),
            ("coder", "classified", [("main", 0.44)]),
        ),
        # A gap of exactly 0.15 counts as close despite float subtraction.
        (
            _answer(
                "keep_default",
                0.4,
                {"keep_default": 0.4, "select:coder": 0.25, "select:writer": 0.35},
            ),
            ("main", "default", [("writer", 0.35), ("coder", 0.25)]),
        ),
        # Just over the gap stays out, whatever the precision of the probabilities.
        (
            _answer(
                "select:coder",
                0.5500004,
                {"keep_default": 0.4000001, "select:coder": 0.5500004, "select:writer": 0.0499995},
            ),
            ("coder", "classified", []),
        ),
    ],
)
async def test_only_agents_close_to_the_choice_are_offered(factory, answer, expected):
    decision = await route_agent(_llm(answer), factory, user_email=OWNER, text="Look at this")

    assert (decision.agent_id, decision.reason, decision.alternatives) == expected


async def test_project_limits_candidates_to_assigned_agents(factory):
    llm = _llm(_answer("select:writer", 0.95, {"keep_default": 0.05, "select:writer": 0.95}))

    decision = await route_agent(
        llm, factory, user_email=OWNER, text="Draft the announcement", project_id="proj"
    )

    assert decision.agent_id == "writer"
    criteria = llm.classify.call_args.args[0].questions["agent"].criteria
    # The project's first agent (alphabetical without a default) is the default.
    assert set(criteria) == {"keep_default", "select:writer"}
    assert "Coder" in criteria["keep_default"]


async def test_single_candidate_and_empty_text_make_no_model_call(factory):
    llm = _llm({})
    async with factory() as db:
        for agent_id in ("coder", "secondary"):
            await db.delete(await db.get(ProjectAgentRow, ("proj", agent_id)))
        await db.commit()

    single = await route_agent(llm, factory, user_email=OWNER, text="anything", project_id="proj")
    empty = await route_agent(llm, factory, user_email=OWNER, text="  \n ")

    assert (single.agent_id, single.reason, single.confidence) == (
        "writer",
        "single_candidate",
        None,
    )
    assert (empty.agent_id, empty.reason) == ("main", "empty_text")
    llm.classify.assert_not_awaited()


async def test_classifier_failure_keeps_the_default(factory):
    llm = SimpleNamespace(classify=AsyncMock(side_effect=RuntimeError("provider down")))

    decision = await route_agent(llm, factory, user_email=OWNER, text="Review this change")

    assert (decision.agent_id, decision.reason, decision.confidence) == (
        "main",
        "classifier_failure",
        None,
    )


async def test_foreign_project_is_not_found_and_other_users_never_see_owner_agents(factory):
    llm = _llm({})

    with pytest.raises(AgentRoutingError) as caught:
        await route_agent(llm, factory, user_email=OTHER, text="hello", project_id="proj")
    assert caught.value.status_code == 404

    own = await route_agent(llm, factory, user_email=OTHER, text="hello")
    assert (own.agent_id, own.reason) == ("foreign", "single_candidate")
    llm.classify.assert_not_awaited()


async def test_tool_routes_for_the_calling_user_only(factory):
    llm = _llm(
        _answer(
            "select:coder",
            0.9,
            {"keep_default": 0.44, "select:coder": 0.56, "select:writer": 0.0},
        )
    )
    handler = build_conversation_tool_handlers(factory, None, llm=llm)["route_conversation_agent"]
    context = ToolExecutionContext(
        executor_handle=SimpleNamespace(executor_id="controller"),
        runtime_metadata={"user_email": OWNER},
    )

    result = await handler({"text": "Refactor the parser"}, context)

    assert result["agent_id"] == "coder"
    assert result["alternatives"] == [{"agent_id": "main", "confidence": 0.44}]


def test_endpoint_returns_contract_and_rate_limits_per_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        app = client.app

        async def seed() -> None:
            async with app.state.session_factory() as db:
                db.add(User(email=OWNER))
                await db.flush()
                db.add_all([_agent("main", OWNER, 0), _agent("coder", OWNER, 1)])
                await db.commit()

        client.portal.call(seed)
        app.state.providers.llm.classify = AsyncMock(
            return_value=_answer("select:coder", 0.56, {"keep_default": 0.44, "select:coder": 0.56})
        )
        token = app.state.auth_provider.sign_access_token(OWNER, "Owner", "user")
        headers = {"Authorization": f"Bearer {token}"}

        response = client.post(
            "/api/v1/conversations/route", json={"text": "Fix the parser"}, headers=headers
        )

        assert response.status_code == 200
        assert response.json() == {
            "agent_id": "coder",
            "confidence": 0.56,
            "reason": "classified",
            "alternatives": [{"agent_id": "main", "confidence": 0.44}],
        }
        statuses = [
            client.post(
                "/api/v1/conversations/route", json={"text": "Fix the parser"}, headers=headers
            ).status_code
            for _ in range(30)
        ]
        assert statuses[-1] == 429
