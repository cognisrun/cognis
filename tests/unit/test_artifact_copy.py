"""artifact_copy: keep an action upload under an app purpose that Rich blocks show."""

from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import duckdb
import pytest
from sqlalchemy import func, select

from cognis.api import runtime_support
from cognis.core import content_lifecycle
from cognis.core.session import SessionManager
from cognis.core.tool_router import ToolRouter
from cognis.models.task import TaskStatus
from cognis.store.models import Agent, ArtifactRecordRow
from cognis.tools.builtin.artifact_tools import handle_artifact_tool
from cognis.tools.registry import ToolRegistry
from tests.unit.content_trash_env import (
    AGENT,
    CHAT,
    OTHER,
    OTHER_AGENT,
    OTHER_CHAT,
    person,
    png,
    postgres_env,
    trash_env,  # noqa: F401
)
from tests.unit.content_trash_env import OWNER as TRASH_OWNER
from tests.unit.test_feedback_runtime import OWNER, harness  # noqa: F401
from tests.unit.test_rich_action_files import image_bytes, upload, upload_url
from tests.unit.test_rich_actions_execution import _NetworkIntaris, _NoExecutors, _start
from tests.unit.test_rich_actions_runtime import actions, endpoint, publish  # noqa: F401
from tests.unit.test_workflow_deterministic_execution import (
    _DeterministicAgentLoop,
    _engine_runtime,
)


def _photo_action_document(ledger_ref: str) -> dict:
    """A document whose action copies an uploaded photo and records the copy."""
    return {
        "type": "report",
        "title": "Family photos",
        "data_sources": {"ledger": {"artifact": ledger_ref}},
        "actions": {
            "record": {
                "label": "Add photo",
                "inputs": {"photo": {"type": "file", "accept": ["image/png"]}},
                "workflow": {
                    "steps": [
                        {
                            "name": "copy",
                            "type": "tool_call",
                            "tool_call": {
                                "tool": "artifact_copy",
                                "allow_side_effects": True,
                                "args": {
                                    "source_artifact_id": "{{ inputs.photo[0].artifact_id }}",
                                    "purpose": "family_photo",
                                },
                            },
                        },
                        {
                            "name": "save",
                            "type": "tool_call",
                            "tool_call": {
                                "tool": "data_sql",
                                "allow_side_effects": True,
                                "args": {
                                    "sources": {"db": "{{ sources.ledger }}"},
                                    "sql": "INSERT INTO db.photos VALUES ($photo)",
                                    "params": {"photo": "{{ steps.copy.outputs.artifact_id }}"},
                                    "commit": "Add photo",
                                },
                            },
                        },
                    ]
                },
            }
        },
        "blocks": [
            {"type": "action", "title": "Photo", "run": "record"},
            {
                "type": "data_table",
                "row_key": "photo",
                "columns": [
                    {
                        "key": "photo",
                        "label": "Photo",
                        "format": "image",
                        "image_purpose": "family_photo",
                    }
                ],
                "rows": {"query": "SELECT photo FROM ledger.photos"},
            },
        ],
    }


async def _builtin_engine(h, tmp_path):
    """The real workflow engine with runtime planning and no executor."""
    intaris = _NetworkIntaris(delay=0)
    router = ToolRouter(guardrails=intaris, artifact_store=h.store, session_factory=h.factory)

    class RoutedLoop(_DeterministicAgentLoop):
        async def execute_controller_tool(self, ctx, call):
            return await router.execute(
                call,
                ctx.session,
                ctx.agent,
                ctx.tool_registry,
                executor=ctx.executor_connection,
                workflow_step_scope=ctx.workflow_step_scope,
                workflow_executor_id=ctx.active_executor_id,
            )

    _, _, engine, _, _ = await _engine_runtime(
        tmp_path, agent_loop=RoutedLoop(), database_engine=h.engine
    )
    providers = engine._providers
    providers.guardrails = intaris
    providers._session_factory = h.factory
    providers.executor = SimpleNamespace(websocket=_NoExecutors(), status_provider=None)
    engine._session_manager = SessionManager(
        h.factory, providers, SimpleNamespace(evict=AsyncMock())
    )
    engine._step_runtime_factory = runtime_support.build_step_runtime_factory(
        providers=providers,
        shared_registry=ToolRegistry(),
        shared_connection=None,
        session_factory=h.factory,
        artifact_store=h.store,
    )
    return engine


@pytest.mark.asyncio
async def test_an_action_upload_is_copied_to_a_purpose_the_table_shows(actions, tmp_path):  # noqa: F811
    from cognis.core.task_queue import _row_to_task_model
    from cognis.store.models import Task

    h, service, client = actions
    ledger = tmp_path / "ledger.duckdb"
    with duckdb.connect(str(ledger)) as connection:
        connection.execute("CREATE TABLE photos (photo VARCHAR)")
    source = await h.source(ledger.read_bytes(), "application/vnd.duckdb", "ledger.duckdb")
    document = await publish(h, body=_photo_action_document(source.source.content_ref))
    async with h.factory() as db:
        (await db.get(Agent, h.agent_id)).status = "active"
        await db.commit()
    headers = {"x-test-user": OWNER}
    uploaded = await upload(client, upload_url(document), headers, "family-photo")
    assert uploaded.status_code == 200, uploaded.text
    upload_id = uploaded.json()["artifact_id"]
    admitted = await client.post(
        endpoint(document),
        headers=headers,
        json={"idempotency_key": "family-photo", "inputs": {"photo": [upload_id]}},
    )
    assert admitted.status_code == 200, admitted.text
    async with h.factory() as db:
        task = _row_to_task_model(await db.get(Task, admitted.json()["task_id"]))
        before = await db.get(ArtifactRecordRow, upload_id)
        original = (before.purpose, before.status, before.owner_email, before.content_hash)
    engine = await _builtin_engine(h, tmp_path)
    task = await _start(h, task)
    workflow = await service.registry.get(task.workflow_id, owner_email=OWNER)

    result = await engine.execute_workflow(task, workflow)

    assert result.status == TaskStatus.COMPLETED, result.workflow_state.step_outputs
    copy_id = result.workflow_state.step_outputs["copy"]["outputs"]["artifact_id"]
    assert copy_id != upload_id
    async with h.factory() as db:
        copy = await db.get(ArtifactRecordRow, copy_id)
        kept = await db.get(ArtifactRecordRow, upload_id)
        assert (copy.purpose, copy.owner_email, copy.mime_type, copy.status) == (
            "family_photo",
            OWNER,
            "image/png",
            "attached",
        )
        assert copy.content_hash == hashlib.sha256(image_bytes()).hexdigest()
        assert (kept.purpose, kept.status, kept.owner_email, kept.content_hash) == original
    assert original[:2] == ("action_input", "attached")
    stored, _ = await h.store.async_load(kept.namespace, kept.object_id, kept.filename)
    assert stored == image_bytes()

    # The next step recorded the copy, and the table's image_purpose shows it.
    data = (
        await client.get(f"/api/v1/deliverables/{document.deliverable_id}/data", headers=headers)
    ).json()
    key = "media_" + copy_id.removeprefix("art_")
    table = data["blocks"]["$.blocks[1]"]["fields"]
    assert table["rows"] == [{"photo": copy_id}]
    assert {"key": key} in table["columns"][0]["images"]
    assert data["media_manifest"][key]["artifact_ref"] == copy_id
    shown = await client.get(
        f"/api/v1/deliverables/{document.deliverable_id}/media/{key}", headers=headers
    )
    assert shown.status_code == 200
    assert shown.content == image_bytes()


async def _copy(env, source: str, purpose: str = "family_photo", *, owner=TRASH_OWNER):
    return await handle_artifact_tool(
        "artifact_copy",
        {"source_artifact_id": source, "purpose": purpose},
        llm=None,
        artifact_store=env.store,
        session_factory=env.factory,
        user_email=owner,
        runtime_metadata={"conversation_id": CHAT, "agent_id": AGENT, "session_id": None},
        source_tool_call_id=uuid4().hex,
    )


async def _artifact_count(env) -> int:
    async with env.factory() as session:
        return int(await session.scalar(select(func.count()).select_from(ArtifactRecordRow)))


@pytest.mark.asyncio
async def test_lazy_media_copy_rechecks_file_access(trash_env, monkeypatch):  # noqa: F811
    env = trash_env
    own = await env.file(conversation_id=CHAT, purpose="tool_artifact")
    foreign = await env.file(owner=OTHER, owner_agent_id=OTHER_AGENT, conversation_id=OTHER_CHAT)
    ref = f"tool_artifact:{uuid4().hex}:media:1"
    resolve = AsyncMock()
    monkeypatch.setattr(
        "cognis.tools.builtin.artifact_tools.materialize_tool_artifact_ref", resolve
    )
    resolve.return_value = SimpleNamespace(is_error=False, metadata={"artifact_id": own})
    copied = await _copy(env, ref, "cognis__my_day__news")
    assert not copied.is_error, copied.output
    assert json.loads(copied.output)["purpose"] == "cognis__my_day__news"
    count = await _artifact_count(env)
    resolve.return_value = SimpleNamespace(is_error=False, metadata={"artifact_id": foreign})
    assert (await _copy(env, ref)).is_error
    assert await _artifact_count(env) == count


@pytest.mark.asyncio
async def test_a_copy_needs_a_source_the_agent_may_read(trash_env):  # noqa: F811
    env = trash_env
    own = await env.file(conversation_id=CHAT, purpose="action_input")
    foreign = await env.file(owner=OTHER, owner_agent_id=OTHER_AGENT, conversation_id=OTHER_CHAT)

    copied = await _copy(env, own)
    assert not copied.is_error, copied.output
    assert json.loads(copied.output)["purpose"] == "family_photo"

    count = await _artifact_count(env)
    refused = await _copy(env, foreign)
    assert refused.is_error
    assert "family_photo" not in refused.output
    assert await _artifact_count(env) == count


@pytest.mark.asyncio
@pytest.mark.parametrize("purpose", ["action_input", "tool_output", "conversation_deliverable"])
async def test_a_copy_refuses_purposes_cognis_reserves(trash_env, purpose):  # noqa: F811
    env = trash_env
    own = await env.file(conversation_id=CHAT)
    count = await _artifact_count(env)

    refused = await _copy(env, own, purpose)

    assert refused.is_error
    assert json.loads(refused.output)["reason"] == "invalid_purpose"
    assert await _artifact_count(env) == count


@pytest.mark.asyncio
async def test_a_trashed_source_is_not_copied(trash_env):  # noqa: F811
    env = trash_env
    own = await env.file(conversation_id=CHAT)
    await env.service.trash(person(), "artifact", own)
    count = await _artifact_count(env)

    refused = await _copy(env, own)

    assert refused.is_error
    assert await _artifact_count(env) == count


@pytest.mark.asyncio
async def test_any_readable_file_is_copied_byte_for_byte(trash_env):  # noqa: F811
    env = trash_env
    # Not valid JSON and naming a draft: an upload need not pass authoring checks.
    content = b'{"note": "see drf_0123456789abcdef0123456789abcdef'
    own = await env.file(conversation_id=CHAT, content=content, mime="application/json")

    copied = await _copy(env, own, "coffee_note")

    assert not copied.is_error, copied.output
    payload = json.loads(copied.output)
    assert (payload["mime_type"], payload["size_bytes"]) == ("application/json", len(content))
    async with env.factory() as session:
        row = await session.get(ArtifactRecordRow, payload["artifact_id"])
    stored, _ = await env.store.async_load(row.namespace, row.object_id, row.filename)
    assert stored == content


@pytest.mark.asyncio
async def test_a_copy_waits_for_a_running_trash_and_then_refuses(tmp_path, monkeypatch):
    # SQLite serializes writers database-wide; the row lock matters on PostgreSQL.
    async with postgres_env(tmp_path) as env:
        own = await env.file(conversation_id=CHAT, content=png(4, 4))
        count = await _artifact_count(env)
        locked, release = asyncio.Event(), asyncio.Event()
        check = content_lifecycle.content_uses

        async def paused_check(*args, **kwargs):
            uses = await check(*args, **kwargs)
            locked.set()
            await release.wait()
            return uses

        monkeypatch.setattr(content_lifecycle, "content_uses", paused_check)
        trashing = asyncio.create_task(env.service.trash(person(), "artifact", own))
        try:
            await asyncio.wait_for(locked.wait(), timeout=10)
            copying = asyncio.create_task(_copy(env, own))
            done, _ = await asyncio.wait({copying}, timeout=1.0)
        finally:
            release.set()
        await asyncio.wait_for(trashing, timeout=15)

        assert not done, "the copy did not wait for the Trash"
        refused = await asyncio.wait_for(copying, timeout=15)
        assert refused.is_error
        assert await env.status(own) == "trashed"
        assert await _artifact_count(env) == count


@pytest.mark.asyncio
async def test_a_source_trashed_during_the_copy_is_not_copied(trash_env, monkeypatch):  # noqa: F811
    env = trash_env
    own = await env.file(conversation_id=CHAT, content=png(4, 4))
    load = env.store.async_load

    async def load_then_trash(*args, **kwargs):
        loaded = await load(*args, **kwargs)
        await env.service.trash(person(), "artifact", own)
        return loaded

    monkeypatch.setattr(env.store, "async_load", load_then_trash)
    count = await _artifact_count(env)

    refused = await _copy(env, own)

    assert refused.is_error
    assert await env.status(own) == "trashed"
    assert await _artifact_count(env) == count
