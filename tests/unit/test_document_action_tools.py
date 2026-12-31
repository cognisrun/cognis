"""Agents run a document's declared actions through the real router and action admission."""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import func, select

from cognis.core.artifact_access import artifact_authorized_for_conversation
from cognis.core.artifact_revisions import ContentActor, write_artifact_document
from cognis.core.tool_router import ToolRouter
from cognis.models.agent import (
    AgentCapabilities,
    AgentDefinition,
    AgentPermissions,
    Permission,
)
from cognis.models.session import SessionModel
from cognis.models.tool import ToolCall
from cognis.store.feedback_models import FeedbackSubjectRow
from cognis.store.models import ArtifactRecordRow, DeliverableActionRun
from cognis.store.project_queries import upsert_project_agent
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_managed_conversation_link,
    create_project,
    create_project_grant,
    revoke_project_grant,
)
from cognis.tools.builtin.document_action_tools import (
    DOCUMENT_ACTION_TOOLS,
    handle_document_action_tool,
)
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.unit.test_document_chat import chat, payload, publish  # noqa: F401
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401


def _router(h, actions, decision: str = "approve") -> tuple[ToolRouter, AsyncMock]:
    evaluate = AsyncMock(
        return_value=SimpleNamespace(
            decision=decision,
            reasoning=f"Intaris said {decision}.",
            risk=None,
            path=None,
            latency_ms=0,
            call_id="eval_1",
            session_status=None,
            status_reason=None,
        )
    )
    router = ToolRouter(
        guardrails=SimpleNamespace(evaluate=evaluate),
        non_bypassable_patterns=[],
        artifact_store=h.store,
        session_factory=h.factory,
    )
    router.configure_rich_actions(actions)
    return router, evaluate


async def _call(
    router,
    agent_id: str,
    conversation_id: str,
    name: str,
    arguments: dict,
    *,
    guardrails: str = "intaris",
    tools=DOCUMENT_ACTION_TOOLS,
):
    registry = ToolRegistry()
    for tool in tools:
        registry.register(RegisteredTool(definition=tool))
    agent = AgentDefinition(
        agent_id=agent_id,
        owner_email=OWNER,
        name="Agent",
        tools={},
        permissions=AgentPermissions(tool_permissions={"*": Permission.ALLOW}),
        capabilities=AgentCapabilities(guardrails_backend=guardrails),
    )
    session = SessionModel(
        session_id=f"sess_{uuid4().hex[:8]}",
        conversation_id=conversation_id,
        user_email=OWNER,
        agent_id=agent_id,
    )
    call = ToolCall(call_id=f"call_{uuid4().hex[:8]}", name=name, arguments=arguments)
    return await router.execute(call, session, agent, registry, None)


async def _runs(h) -> int:
    async with h.factory() as db:
        return await db.scalar(select(func.count()).select_from(DeliverableActionRun))


@pytest.mark.asyncio
async def test_owner_agent_runs_an_action_and_follows_it(chat):  # noqa: F811
    h, service, _client = chat
    first = await publish(h)
    head = await publish(h, supersedes=first.deliverable_id)
    router, evaluate = _router(h, service.actions)
    arguments = {
        "deliverable_id": first.deliverable_id,
        "action": "add_bag",
        "inputs": {"grams": 500},
        "idempotency_key": "bag-1",
    }

    ran = await _call(router, h.agent_id, h.conversation_id, "deliverable_action_run", arguments)

    assert not ran.is_error, ran.output
    evaluate.assert_awaited_once()
    result = ran.metadata
    # An older reference runs the current revision, as the person who uses the agent.
    assert (result["deliverable_id"], result["action"]) == (head.deliverable_id, "add_bag")
    async with h.factory() as db:
        run = await db.get(DeliverableActionRun, result["run_id"])
    assert (run.triggered_by, run.surface, run.inputs) == (f"user:{OWNER}", "owner", {"grams": 500})

    again = await _call(router, h.agent_id, h.conversation_id, "deliverable_action_run", arguments)
    assert again.metadata["run_id"] == result["run_id"]
    assert await _runs(h) == 1

    got = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        "deliverable_action_get",
        {"deliverable_id": head.deliverable_id, "run_id": result["run_id"]},
    )
    assert not got.is_error, got.output
    assert got.metadata["run_id"] == result["run_id"]

    invalid = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        "deliverable_action_run",
        {"deliverable_id": head.deliverable_id, "action": "add_bag", "inputs": {"grams": 5000}},
    )
    assert invalid.is_error and invalid.metadata["error"] == "invalid_inputs"
    assert await _runs(h) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["deny", "escalate"])
async def test_intaris_decides_before_an_action_runs(chat, decision):  # noqa: F811
    h, service, _client = chat
    row = await publish(h)
    router, _evaluate = _router(h, service.actions, decision)

    refused = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        "deliverable_action_run",
        {"deliverable_id": row.deliverable_id, "action": "reorder"},
    )

    assert refused.is_error and refused.metadata["evaluation"]["decision"] == decision
    assert await _runs(h) == 0


@pytest.mark.asyncio
async def test_an_agent_without_guardrails_runs_actions(chat):  # noqa: F811
    h, service, _client = chat
    row = await publish(h)
    router, evaluate = _router(h, service.actions)

    ran = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        "deliverable_action_run",
        {"deliverable_id": row.deliverable_id, "action": "reorder"},
        guardrails="none",
    )

    assert not ran.is_error, ran.output
    assert ran.metadata["action"] == "reorder"
    evaluate.assert_not_awaited()
    assert await _runs(h) == 1


def _png(color: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 3), color).save(buffer, "PNG")
    return buffer.getvalue()


def _with_photo_action() -> dict:
    body = payload()
    body["actions"]["photo"] = {
        "label": "Add photo",
        "inputs": {"photo": {"type": "file", "accept": ["image/png"]}},
        "workflow": {"steps": [{"name": "store", "type": "run", "prompt": "Store it."}]},
    }
    return body


async def _saved_file(
    h, content: bytes, *, owner: str = OWNER, mime: str = "image/png", agent_id: str | None = None
) -> str:
    row, _view = await write_artifact_document(
        session_factory=h.factory,
        artifact_store=h.store,
        actor=ContentActor(owner, agent_id or h.agent_id, None, None),
        content=content,
        filename="crop.png",
        mime_type=mime,
        kind="image",
        purpose="artifact_write",
    )
    return row.artifact_id


@pytest.mark.asyncio
async def test_a_saved_file_is_copied_into_a_file_input(chat):  # noqa: F811
    h, service, _client = chat
    row = await publish(h, _with_photo_action())
    router, _evaluate = _router(h, service.actions)
    red, blue = _png("red"), _png("blue")
    first, second = await _saved_file(h, red), await _saved_file(h, blue)

    async def run(source: str):
        return await _call(
            router,
            h.agent_id,
            h.conversation_id,
            "deliverable_action_run",
            {
                "deliverable_id": row.deliverable_id,
                "action": "photo",
                "inputs": {"photo": [source]},
                "idempotency_key": "crop-1",
            },
        )

    ran = await run(first)

    assert not ran.is_error, ran.output
    (given,) = ran.metadata["inputs"]["photo"]
    assert given["artifact_id"] != first
    async with h.factory() as db:
        copy = await db.get(ArtifactRecordRow, given["artifact_id"])
        source = await db.get(ArtifactRecordRow, first)
    assert (copy.purpose, copy.status, copy.owner_email) == ("action_input", "attached", OWNER)
    assert (await h.store.async_load(copy.namespace, copy.object_id, copy.filename))[0] == red
    assert source.purpose == "artifact_write"
    assert (await run(first)).metadata["run_id"] == ran.metadata["run_id"]
    # A file with a newer revision is refused, so a repeat cannot copy other content.
    revised, _view = await write_artifact_document(
        session_factory=h.factory,
        artifact_store=h.store,
        actor=ContentActor(OWNER, h.agent_id, None, None),
        content=_png("green"),
        filename="crop.png",
        mime_type="image/png",
        kind="image",
        purpose="artifact_write",
        supersedes=first,
    )
    stale = await run(first)
    assert stale.is_error and stale.metadata["error"] == "file_revised", stale.output
    assert revised.artifact_id in stale.metadata["message"]
    # The same key with another file must not answer with the first file's run.
    other = await run(second)
    assert not other.is_error, other.output
    copied = other.metadata["inputs"]["photo"][0]["artifact_id"]
    async with h.factory() as db:
        copy = await db.get(ArtifactRecordRow, copied)
    assert (await h.store.async_load(copy.namespace, copy.object_id, copy.filename))[0] == blue


@pytest.mark.asyncio
async def test_files_the_agent_may_not_give_are_refused(chat):  # noqa: F811
    h, service, _client = chat
    row = await publish(h, _with_photo_action())
    router, _evaluate = _router(h, service.actions)
    foreign = await _saved_file(h, _png("red"), owner=OTHER)
    # Another person's file in a shared project: readable, but not the person's to publish.
    async with h.factory() as db:
        project = await create_project(db, owner_email=OTHER, name="Theirs")
        await upsert_project_agent(
            db, project_id=project.project_id, agent_id=h.agent_id, added_by=OTHER, is_default=True
        )
        await create_project_grant(
            db,
            project_id=project.project_id,
            granted_by=OTHER,
            grantee_user_email=OWNER,
            permission="member",
        )
        await db.commit()
    shared = await _saved_file(h, _png("blue"), owner=OTHER)
    async with h.factory() as db:
        (await db.get(ArtifactRecordRow, shared)).project_id = project.project_id
        await db.commit()
        assert await artifact_authorized_for_conversation(
            db,
            artifact=await db.get(ArtifactRecordRow, shared),
            owner_email=OWNER,
            conversation_id=h.conversation_id,
            agent_id=h.agent_id,
        )
    text = await _saved_file(h, b"not an image", mime="text/plain")
    disguised = await _saved_file(h, b"not an image")

    for value, code in (
        ([foreign], "file_not_found"),
        ([shared], "file_not_found"),
        (["art_" + "0" * 32], "file_not_found"),
        ([text], "invalid_mime"),
        ([disguised], "invalid_mime"),
        (foreign, "invalid_inputs"),
    ):
        refused = await _call(
            router,
            h.agent_id,
            h.conversation_id,
            "deliverable_action_run",
            {"deliverable_id": row.deliverable_id, "action": "photo", "inputs": {"photo": value}},
        )
        assert refused.is_error and refused.metadata["error"] == code, refused.output
    assert await _runs(h) == 0


@pytest.mark.asyncio
async def test_a_persons_file_does_not_go_to_another_persons_document(chat):  # noqa: F811
    h, service, _client = chat
    async with h.factory() as db:
        project = await create_project(db, owner_email=OWNER, name="Shared")
        await upsert_project_agent(
            db, project_id=project.project_id, agent_id=h.agent_id, added_by=OWNER, is_default=True
        )
        await create_project_grant(
            db,
            project_id=project.project_id,
            granted_by=OWNER,
            grantee_user_email=OTHER,
            permission="member",
        )
        theirs = uuid4().hex
        await create_agent(db, agent_id=theirs, owner_email=OTHER, name="Theirs", status="active")
        await upsert_project_agent(
            db, project_id=project.project_id, agent_id=theirs, added_by=OWNER, is_default=False
        )
        await db.commit()
    row = await publish(h, _with_photo_action(), project_id=project.project_id)
    mine = await _saved_file(h, _png("red"), owner=OTHER, agent_id=theirs)

    refused = await handle_document_action_tool(
        "deliverable_action_run",
        {"deliverable_id": row.deliverable_id, "action": "photo", "inputs": {"photo": [mine]}},
        actions=service.actions,
        session_factory=h.factory,
        user_email=OTHER,
        runtime_metadata={"agent_id": theirs},
        source_tool_call_id="call_shared",
    )

    assert refused.is_error and refused.metadata["error"] == "file_inputs_unsupported"
    assert await _runs(h) == 0


@pytest.mark.asyncio
async def test_access_revoked_while_a_file_is_copied_refuses_the_run(chat, monkeypatch):  # noqa: F811
    h, service, _client = chat
    async with h.factory() as db:
        project = await create_project(db, owner_email=OTHER, name="Theirs")
        await upsert_project_agent(
            db, project_id=project.project_id, agent_id=h.agent_id, added_by=OTHER, is_default=True
        )
        grant = await create_project_grant(
            db,
            project_id=project.project_id,
            granted_by=OTHER,
            grantee_user_email=OWNER,
            permission="member",
        )
        await db.commit()
    row = await publish(h, _with_photo_action())
    mine = await _saved_file(h, _png("red"))
    async with h.factory() as db:
        source = await db.get(ArtifactRecordRow, mine)
        source.project_id = project.project_id
        source_object = source.object_id
        await db.commit()
    load = h.store.async_load

    async def revoke_then_load(*args):
        if args[1] == source_object:
            async with h.factory() as db:
                await revoke_project_grant(db, grant.grant_id)
                await db.commit()
        return await load(*args)

    monkeypatch.setattr(h.store, "async_load", revoke_then_load)
    router, _evaluate = _router(h, service.actions)

    refused = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        "deliverable_action_run",
        {"deliverable_id": row.deliverable_id, "action": "photo", "inputs": {"photo": [mine]}},
    )

    assert refused.is_error and refused.metadata["error"] == "file_not_found", refused.output
    assert await _runs(h) == 0


@pytest.mark.asyncio
async def test_following_an_unknown_run_changes_nothing(chat):  # noqa: F811
    h, service, _client = chat
    row = await publish(h)
    router, _evaluate = _router(h, service.actions)
    async with h.factory() as db:
        subjects = await db.scalar(select(func.count()).select_from(FeedbackSubjectRow))

    missing = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        "deliverable_action_get",
        {"deliverable_id": row.deliverable_id, "run_id": "run_unknown"},
    )

    assert missing.is_error and missing.metadata["error"] == "not_found"
    async with h.factory() as db:
        assert await db.scalar(select(func.count()).select_from(FeedbackSubjectRow)) == subjects


@pytest.mark.asyncio
async def test_a_managed_output_runs_only_from_its_own_conversation(chat):  # noqa: F811
    h, service, _client = chat
    row = await publish(h)
    router, _evaluate = _router(h, service.actions)
    async with h.factory() as db:
        other = uuid4().hex
        await create_agent(db, agent_id=other, owner_email=OWNER, name="Other", status="active")
        controller = await create_conversation(db, OWNER, h.agent_id, "web")
        elsewhere = await create_conversation(db, OWNER, other, "web")
        # The document's conversation is a managed child of another chat.
        await create_managed_conversation_link(
            db,
            user_email=OWNER,
            controller_agent_id=h.agent_id,
            controller_conversation_id=controller.conversation_id,
            controller_session_id="sess-controller",
            target_agent_id=h.agent_id,
            target_conversation_id=h.conversation_id,
            target_session_id="sess-target",
            title="Child",
        )
        await db.commit()
    arguments = {"deliverable_id": row.deliverable_id, "action": "reorder"}

    # Another agent of the same person, in its own chat, has no access to the output.
    fenced = await _call(
        router, other, elsewhere.conversation_id, "deliverable_action_run", arguments
    )
    assert fenced.is_error and fenced.metadata["error"] in {"access_denied", "not_found"}
    assert await _runs(h) == 0

    # The managed conversation that wrote the document runs its actions.
    ran = await _call(router, h.agent_id, h.conversation_id, "deliverable_action_run", arguments)
    assert not ran.is_error, ran.output
    assert await _runs(h) == 1


@pytest.mark.asyncio
async def test_an_agent_without_write_access_cannot_run_or_read_runs(chat):  # noqa: F811
    h, service, _client = chat
    row = await publish(h)
    router, _evaluate = _router(h, service.actions)
    ran = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        "deliverable_action_run",
        {"deliverable_id": row.deliverable_id, "action": "reorder"},
    )
    run_id = ran.metadata["run_id"]
    stranger = uuid4().hex
    async with h.factory() as db:
        await create_agent(db, agent_id=stranger, owner_email=OWNER, name="Other", status="active")
        conversation = await create_conversation(db, OWNER, stranger, "web")
        await db.commit()

    run = await _call(
        router,
        stranger,
        conversation.conversation_id,
        "deliverable_action_run",
        {"deliverable_id": row.deliverable_id, "action": "reorder"},
    )
    get = await _call(
        router,
        stranger,
        conversation.conversation_id,
        "deliverable_action_get",
        {"deliverable_id": row.deliverable_id, "run_id": run_id},
    )

    for result in (run, get):
        assert result.is_error
        assert result.metadata["error"] in {"access_denied", "not_found"}
    assert await _runs(h) == 1


@pytest.mark.asyncio
async def test_an_agent_never_writes_the_persons_private_notes(chat):  # noqa: F811
    """The run would carry the person's name, so the note actions are refused before admission."""
    h, service, _client = chat
    body = payload()
    body["actions"]["note"] = {
        "label": "Note",
        "inputs": {
            "key": {"type": "text", "label": "Item", "max_length": 80, "required": True},
            "text": {"type": "text", "label": "Text", "max_length": 80, "required": True},
        },
        "workflow": {"steps": [{"name": "note", "type": "run", "prompt": "Note."}]},
    }
    notes = {
        "list_column": "notes",
        "add": {"run": "note", "inputs": {"key": "key"}, "text_input": "text"},
    }
    body["blocks"].append(
        {
            "type": "data_table",
            "id": "items",
            "layout": "items",
            "row_key": "key",
            "columns": [{"key": key, "label": key} for key in ("title", "notes")],
            "rows": [{"key": "1", "title": "Bag", "notes": "[]"}],
            "item": {"title_column": "title", "detail": {"notes": notes}},
        }
    )
    row = await publish(h, body)
    router, evaluate = _router(h, service.actions)

    async def run(action: str, inputs: dict):
        arguments = {"deliverable_id": row.deliverable_id, "action": action, "inputs": inputs}
        return await _call(
            router, h.agent_id, h.conversation_id, "deliverable_action_run", arguments
        )

    refused = await run("note", {"key": "1", "text": "Call them"})
    assert refused.is_error and refused.metadata["error"] == "notes_by_person"
    assert await _runs(h) == 0
    assert not (await run("add_bag", {"grams": 500})).is_error
