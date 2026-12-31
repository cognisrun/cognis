"""Generated command descriptions through their HTTP routes; only the model is a fake."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI, Request
from sqlalchemy import inspect

from cognis.api.authentication import AuthenticatedUser
from cognis.api.routes.command_descriptions import router
from cognis.bootstrap import run_schema_bootstrap
from cognis.core.command_descriptions import CommandDescriptionService
from cognis.store.database import create_engine
from cognis.store.models import Session
from tests.unit.test_agent_hooks import factory  # noqa: F401

OWNER = "owner@hooks.test"
OTHER = "other@hooks.test"
CONVERSATION = "conv-hooks"
URL = "/api/v1/command-descriptions"


class _LLM:
    def __init__(self) -> None:
        self.answer: Any = "List changed files\nIgnored second line"
        self.requests: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
        self.gate: asyncio.Event | None = None

    async def generate(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.requests.append((messages, kwargs))
        answer = f"{self.answer}" if len(self.requests) == 1 else f"Later: {self.answer}"
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"choices": [{"message": {"content": answer if self.answer else ""}}]}


@pytest_asyncio.fixture
async def api(factory) -> AsyncIterator[tuple[Any, _LLM, Any]]:  # noqa: F811
    llm = _LLM()
    app = FastAPI()

    @app.middleware("http")
    async def authenticate(request: Request, call_next: Any) -> Any:
        email = request.headers["x-user"]
        role = "viewer" if email.startswith("viewer") else "user"
        request.state.user = AuthenticatedUser(email, role)
        return await call_next(request)

    app.include_router(router)
    app.state.command_descriptions = CommandDescriptionService(session_factory=factory, llm=llm)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, llm, factory


async def _describe(client: Any, *, user: str = OWNER, **scope: Any) -> httpx.Response:
    return await client.post(
        URL,
        headers={"x-user": user},
        json={"call_id": "call-1", "command": "git diff --name-only", **scope},
    )


@pytest.mark.asyncio
async def test_a_command_is_described_once_and_shown_in_every_scope(api: Any) -> None:
    client, llm, factory = api  # noqa: F811
    async with factory() as db:
        db.add(
            Session(
                session_id="sess-child",
                conversation_id=CONVERSATION,
                user_email=OWNER,
                agent_id="agent-hooks",
                status="active",
            )
        )
        await db.commit()

    first = await _describe(client, session_id="sess-child")
    assert first.status_code == 200, first.text
    assert first.json() == {"call_id": "call-1", "description": "List changed files"}
    again = await _describe(client, conversation_id=CONVERSATION)
    assert again.json() == first.json()
    assert len(llm.requests) == 1
    messages, kwargs = llm.requests[0]
    assert messages[-1] == {"role": "user", "content": "git diff --name-only"}
    assert kwargs["acting_user_email"] == OWNER

    for scope in ({"conversation_id": CONVERSATION}, {"session_id": "sess-child"}):
        listed = await client.get(URL, headers={"x-user": OWNER}, params=scope)
        assert listed.json() == {
            "conversation_id": CONVERSATION,
            "descriptions": {"call-1": "List changed files"},
        }


@pytest.mark.asyncio
async def test_descriptions_belong_to_the_conversations_owner(api: Any) -> None:
    client, llm, _ = api
    assert (await _describe(client, user=OTHER, conversation_id=CONVERSATION)).status_code == 404
    listed = await client.get(
        URL, headers={"x-user": OTHER}, params={"conversation_id": CONVERSATION}
    )
    assert listed.status_code == 404
    assert (await _describe(client, user="viewer@hooks.test")).status_code == 403
    assert (await _describe(client)).status_code == 404
    assert llm.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["", RuntimeError("provider down")])
async def test_a_failed_description_is_an_error_and_can_be_repeated(api: Any, answer: Any) -> None:
    client, llm, _ = api
    llm.answer = answer
    failed = await _describe(client, conversation_id=CONVERSATION)
    assert failed.status_code == 502
    assert failed.json()["detail"]["code"] == "description_failed"

    llm.answer = "List changed files"
    repeated = await _describe(client, conversation_id=CONVERSATION)
    assert repeated.json()["description"] == "Later: List changed files"


@pytest.mark.asyncio
async def test_concurrent_requests_agree_on_one_description(api: Any) -> None:
    client, llm, _ = api
    llm.gate = asyncio.Event()
    requests = [
        asyncio.create_task(_describe(client, conversation_id=CONVERSATION)) for _ in range(2)
    ]
    while len(llm.requests) < 2:
        await asyncio.sleep(0.01)
    llm.gate.set()
    answers = {(await request).json()["description"] for request in requests}
    assert len(answers) == 1


def _shape(sync: Any) -> dict[str, Any]:
    inspector = inspect(sync)
    if not inspector.has_table("command_descriptions"):
        return {}
    return {
        "columns": {
            column["name"]: (str(column["type"]), column["nullable"])
            for column in inspector.get_columns("command_descriptions")
        },
        "key": inspector.get_pk_constraint("command_descriptions")["constrained_columns"],
        "foreign_keys": [
            (key["constrained_columns"], key["referred_table"], key["options"])
            for key in inspector.get_foreign_keys("command_descriptions")
        ],
    }


async def _exercise_migration(engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.251_command_descriptions")
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)

    def exercise(sync: Any) -> None:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(sync)))
        bootstrapped = _shape(sync)
        assert bootstrapped["key"] == ["conversation_id", "call_id"]
        assert bootstrapped["foreign_keys"] == [
            (["conversation_id"], "conversations", {"ondelete": "CASCADE"})
        ]
        # The bootstrap of a starting controller may have created the table already.
        migration.upgrade()
        assert _shape(sync) == bootstrapped
        migration.downgrade()
        assert _shape(sync) == {}
        migration.upgrade()
        assert _shape(sync) == bootstrapped

    async with engine.begin() as connection:
        await connection.run_sync(exercise)


@pytest.mark.asyncio
async def test_migration_matches_the_bootstrap_sqlite(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}")
    try:
        await _exercise_migration(engine, monkeypatch)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_matches_the_bootstrap_postgresql(
    postgres_migration_engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _exercise_migration(postgres_migration_engine, monkeypatch)
