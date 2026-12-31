"""A chat keeps what its agent attached when another controller goes on with the turn."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from cognis.core.trusted_evidence import authenticated_direct_user_origin
from cognis.store.models import DeliverableRow
from cognis.store.queries import create_conversation, create_deliverable
from tests.unit.a2a_env import (
    OWNER,
    Chunk,
    Controller,
    Gate,
    Instance,
    ModelRequest,
    call,
    fast_takeover,
    instance,
    say,
)
from tests.unit.federation_channels_env import soon


@pytest.fixture(params=["sqlite", "postgres"])
def here(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Instance]:
    fast_takeover(monkeypatch)
    with instance(request.param, tmp_path, monkeypatch) as running:
        yield running


async def timeline(controller: Controller, chat_id: str) -> list[dict[str, Any]]:
    """Return what alice's page shows of a chat."""
    token = controller.app.state.auth_provider.sign_access_token(OWNER, None, "user")

    async def read() -> list[dict[str, Any]]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=controller.app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            answer = await client.get(f"/api/v1/chat/v2/conversations/{chat_id}/snapshot")
            answer.raise_for_status()
            items: list[dict[str, Any]] = answer.json()["timeline"]["items"]
            return items

    return await controller.do(read())


@pytest.mark.parametrize("tool", ["attach_artifact", "write_deliverable"])
async def test_what_the_agent_attached_before_a_crash_is_in_the_chat(
    here: Instance, tool: str
) -> None:
    """The same revision, although there is a newer one by then."""
    agent = await here.one.add_agent("writer")
    chat = await here.one.change(
        lambda session: create_conversation(session, OWNER, agent, "web", title="Ferns")
    )
    writing, made = Gate(), []

    async def revise() -> None:
        """Change what was attached, as somebody else does it."""
        if tool == "attach_artifact":
            await here.one.make_file(agent, revises=made[0])
            return

        async def publish(session: Any) -> None:
            [first] = await session.scalars(select(DeliverableRow))
            await create_deliverable(
                session,
                conversation_id=chat.conversation_id,
                content="# Mosses",
                format="markdown",
                title="Mosses",
                supersedes_deliverable_id=first.deliverable_id,
                artifact_store=here.one.app.state.artifact_store,
            )

        await here.one.change(publish)

    async def answer(request: ModelRequest) -> AsyncIterator[Chunk]:
        if request.tool_results:
            if request.controller == "controller-1":
                await revise()
                await writing.wait()
            yield say("Here it is.")
        elif tool == "attach_artifact":
            made.append(await here.one.make_file(agent))
            yield call(tool, content_ref=made[0])
        else:
            yield call(tool, content="# Ferns", format="markdown", title="Ferns")

    here.world.model.answer = answer
    refused = await here.one.do(
        here.one.app.state.turn_scheduler.submit_turn(
            chat.conversation_id,
            "What grows in deep shade?",
            user_email=OWNER,
            admission_origin=authenticated_direct_user_origin(),
            client_message_id=uuid.uuid4().hex,
        )
    )
    assert refused is None
    # The tool said that it is attached, and the agent writes its answer.
    await writing.until_reached()
    await here.one.crash()
    await here.take_over()

    async def answered() -> bool:
        return any(
            item["kind"] == "message" and item["content"] == "Here it is."
            for item in await timeline(here.two, chat.conversation_id)
        )

    await soon(answered)
    items = await timeline(here.two, chat.conversation_id)
    if tool == "attach_artifact":
        shown = [
            file["artifact_id"]
            for item in items
            if item["kind"] == "message" and item["role"] == "assistant"
            for file in item["attachments"]
        ]
        assert shown == made
    else:
        [document] = [item for item in items if item["kind"] == "assistant_deliverable"]
        assert (document["title"], document["revision"]) == ("Ferns", 1)
