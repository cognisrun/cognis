"""Agents preview a document's custom block through the real router, data evaluation and store."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select, update

from cognis.core.content_projects import move_conversation_documents
from cognis.core.document_chat import DocumentChat
from cognis.core.tool_router import ToolRouter
from cognis.models.feedback import DocumentSourceRef
from cognis.models.rich_data import DeliverableDataResponse
from cognis.models.tool import ToolResult
from cognis.store.models import ArtifactRecordRow, Conversation, DeliverableRow
from cognis.store.project_queries import upsert_project_agent
from cognis.store.queries import create_agent, create_conversation, create_project
from cognis.tools.builtin import custom_preview_tools
from tests.unit.test_document_action_tools import _call as _call_tool
from tests.unit.test_document_action_tools import _router
from tests.unit.test_document_chat import chat, publish  # noqa: F401
from tests.unit.test_feedback_runtime import OWNER, Harness, harness  # noqa: F401

PREVIEW_TOOL = custom_preview_tools.DELIVERABLE_CUSTOM_PREVIEW_TOOL
PREVIEW = PREVIEW_TOOL.name
STOCK = b'{"total": 1, "beans": ["Kenya"], "note": ""}'
SOURCE = "<p id=out></p><script>cognis.on('data', d => out.textContent = d.total)</script>"
type ChatFixture = tuple[Harness, DocumentChat, httpx.AsyncClient]


def document(source_ref: str, **block: object) -> dict[str, Any]:
    return {
        "type": "report",
        "title": "Coffee",
        "data_sources": {"stock": {"artifact": source_ref}},
        "params": {"process": {"type": "enum", "options": ["All", "Washed"], "default": "All"}},
        "actions": {
            "log": {
                "label": "Log a brew",
                "inputs": {
                    "grams": {"type": "number", "min": 1, "max": 60, "default": 18},
                    "bean": {"type": "enum", "options": {"bind": "{{ data.stock.beans }}"}},
                },
                "workflow": {"steps": [{"name": "log", "type": "run", "prompt": "Log it."}]},
            }
        },
        "blocks": [
            {"type": "markdown", "content": "Stock."},
            {
                "type": "custom",
                "title": "Brew <planner>",
                "source": SOURCE,
                "data": {
                    "total": {"bind": "{{ data.stock.total }}"},
                    "chosen": {"bind": "{{ params.process }}"},
                    "note": {"bind": "{{ data.stock.note }}"},
                },
                "params": ["process"],
                "actions": ["log"],
                "links": ["example.org"],
                "fallback": "Open the live document.",
                **block,
            },
        ],
    }


def embedded(html: str, name: str) -> dict[str, Any]:
    """A JSON constant the preview host builds the nested frame from."""
    match = re.search(rf"const {name} = (.*?);\n", html)
    assert match, f"{name} not found"
    value = json.loads(match.group(1))
    assert isinstance(value, dict)
    return value


async def _call(
    router: ToolRouter, agent_id: str, conversation_id: str, name: str, args: dict[str, Any]
) -> ToolResult:
    result = await _call_tool(router, agent_id, conversation_id, name, args, tools=[PREVIEW_TOOL])
    assert isinstance(result, ToolResult)
    return result


async def preview_html(h: Harness, metadata: dict[str, Any]) -> str:
    async with h.factory() as db:
        row = await db.get(ArtifactRecordRow, metadata["artifact_id"])
    assert row is not None and row.mime_type.startswith("text/html")
    content, *_ = await h.store.async_load(row.namespace, row.object_id, row.filename)
    return content.decode()


@pytest.mark.asyncio
async def test_preview_renders_the_block_with_the_persons_evaluated_data(
    chat: ChatFixture,  # noqa: F811
) -> None:
    h, service, _client = chat
    source = await h.source(
        b'{"total": 42, "beans": ["Kenya", "Peru"], "note": "__FRAME__ </script>"}',
        "application/json",
        "stock.json",
    )
    assert isinstance(source.source, DocumentSourceRef)
    first = await publish(h, document(source.source.content_ref))
    router, _evaluate = _router(h, service.actions)

    result = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        PREVIEW,
        {"deliverable_id": first.deliverable_id, "params": {"process": "Washed"}, "theme": "dark"},
    )

    assert not result.is_error, result.output
    assert result.metadata is not None
    assert result.metadata["block_path"] == "$.blocks[1]"
    assert result.metadata["params"] == {"process": "Washed"}
    html = await preview_html(h, result.metadata)
    assert embedded(html, "state") == {
        "data": {"total": 42, "chosen": "Washed", "note": "__FRAME__ </script>"},
        "params": {"process": "Washed"},
        "status": "fresh",
        "error": None,
        "can_act": True,
    }
    frame = embedded(html, "frame")
    assert frame["source"] == SOURCE
    assert frame["libraries"] == []
    assert frame["theme"]["mode"] == "dark"
    assert frame["theme"]["tokens"]["--cognis-surface"] == "rgb(14, 20, 30)"
    inputs = frame["actions"]["log"]["inputs"]
    assert inputs["grams"]["max"] == 60
    # Choices evaluated from the data, as the viewer gives them to the frame.
    assert inputs["bean"]["options"] == ["Kenya", "Peru"]
    assert "<title>Preview: Brew &lt;planner&gt;</title>" in html
    assert 'sandbox="allow-scripts"' in html
    assert "window.__cognisPreview" in html


@pytest.mark.asyncio
async def test_preview_refuses_an_agent_without_access_and_writes_nothing(
    chat: ChatFixture,  # noqa: F811
) -> None:
    h, service, _client = chat
    source = await h.source(STOCK, "application/json", "stock.json")
    assert isinstance(source.source, DocumentSourceRef)
    row = await publish(h, document(source.source.content_ref))
    router, _evaluate = _router(h, service.actions)
    stranger = uuid4().hex
    async with h.factory() as db:
        await create_agent(db, agent_id=stranger, owner_email=OWNER, name="Other", status="active")
        conversation = await create_conversation(db, OWNER, stranger, "web")
        await db.commit()
        before = await db.scalar(select(func.count()).select_from(ArtifactRecordRow))

    refused = await _call(
        router,
        stranger,
        conversation.conversation_id,
        PREVIEW,
        {"deliverable_id": row.deliverable_id},
    )
    missing = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        PREVIEW,
        {"deliverable_id": row.deliverable_id, "block": 1},
    )

    assert refused.is_error and refused.metadata is not None
    assert refused.metadata["error"] in {"access_denied", "not_found"}
    assert missing.is_error and missing.metadata is not None
    assert missing.metadata["error"] == "not_found"
    async with h.factory() as db:
        assert await db.scalar(select(func.count()).select_from(ArtifactRecordRow)) == before


@pytest.mark.asyncio
async def test_a_private_documents_preview_never_joins_another_project(
    chat: ChatFixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h, service, _client = chat
    source = await h.source(STOCK, "application/json", "stock.json")
    assert isinstance(source.source, DocumentSourceRef)
    private = await publish(h, document(source.source.content_ref))
    assert private.project_id is None
    router, _evaluate = _router(h, service.actions)
    async with h.factory() as db:
        await create_project(db, owner_email=OWNER, name="Family", project_id="proj_family")
        await upsert_project_agent(
            db,
            project_id="proj_family",
            agent_id=h.agent_id,
            added_by=OWNER,
            is_default=True,
            shared_with_members=True,
        )
        shared = await create_conversation(
            db,
            user_email=OWNER,
            agent_id=h.agent_id,
            context_type="web",
            project_id="proj_family",
            visibility="project",
        )
        await db.commit()
        before = await db.scalar(select(func.count()).select_from(ArtifactRecordRow))

    refused = await _call(
        router,
        h.agent_id,
        shared.conversation_id,
        PREVIEW,
        {"deliverable_id": private.deliverable_id},
    )

    assert refused.is_error and refused.metadata is not None
    assert refused.metadata["error"] == "project_mismatch"
    async with h.factory() as db:
        assert await db.scalar(select(func.count()).select_from(ArtifactRecordRow)) == before

    # The chat is shared while the data is being evaluated: nothing is saved.
    racing_chat = await _private_chat(h)
    evaluate = service.actions.data.evaluate

    async def share_then_evaluate(*args: Any, **kwargs: Any) -> DeliverableDataResponse:
        async with h.factory() as db:
            await db.execute(
                update(Conversation)
                .where(Conversation.conversation_id == racing_chat)
                .values(project_id="proj_family", visibility="project")
            )
            await db.commit()
        return await evaluate(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service.actions.data, "evaluate", share_then_evaluate)
        raced = await _call(
            router, h.agent_id, racing_chat, PREVIEW, {"deliverable_id": private.deliverable_id}
        )
    assert raced.is_error and raced.metadata is not None
    assert raced.metadata["error"] == "project_mismatch"
    async with h.factory() as db:
        assert await db.scalar(select(func.count()).select_from(ArtifactRecordRow)) == before

    # A project document is made private while its data is being evaluated: nothing is
    # saved in the project.
    async with h.factory() as db:
        await db.execute(
            update(DeliverableRow)
            .where(DeliverableRow.deliverable_id == private.deliverable_id)
            .values(project_id="proj_family")
        )
        await db.commit()

    async def unshare_then_evaluate(*args: Any, **kwargs: Any) -> DeliverableDataResponse:
        async with h.factory() as db:
            await db.execute(
                update(DeliverableRow)
                .where(DeliverableRow.deliverable_id == private.deliverable_id)
                .values(project_id=None)
            )
            await db.commit()
        return await evaluate(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service.actions.data, "evaluate", unshare_then_evaluate)
        unshared = await _call(
            router,
            h.agent_id,
            shared.conversation_id,
            PREVIEW,
            {"deliverable_id": private.deliverable_id},
        )
    assert unshared.is_error, unshared.output
    async with h.factory() as db:
        assert await db.scalar(select(func.count()).select_from(ArtifactRecordRow)) == before

    # A preview saved in a private chat stays private when that chat is shared later.
    later_chat = await _private_chat(h)
    saved = await _call(
        router, h.agent_id, later_chat, PREVIEW, {"deliverable_id": private.deliverable_id}
    )
    assert not saved.is_error, saved.output
    assert saved.metadata is not None
    async with h.factory() as db:
        await move_conversation_documents(db, later_chat, old_scope=None, new_scope="proj_family")
        await db.commit()
        row = await db.get(ArtifactRecordRow, saved.metadata["artifact_id"])
        assert row is not None and row.project_id is None


async def _private_chat(h: Harness) -> str:
    async with h.factory() as db:
        conversation = await create_conversation(
            db, user_email=OWNER, agent_id=h.agent_id, context_type="web"
        )
        await db.commit()
        return conversation.conversation_id


@pytest.mark.asyncio
async def test_preview_inlines_the_declared_libraries(
    chat: ChatFixture,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h, service, _client = chat
    build = tmp_path / "standalone"
    (build / ".vite").mkdir(parents=True)
    (build / "assets").mkdir()
    manifest: dict[str, dict[str, Any]] = {
        "src/standalone.ts": {"file": "assets/standalone-AbCd1234.js", "isEntry": True},
    }
    pins = json.loads(custom_preview_tools._LIBRARY_PINS_PATH.read_bytes())
    code = {
        "three": "window.THREE = { OrbitControls: class {} };\r\n",
        "chartjs": "window.Chart = 'pinned chart';",
        "d3": "window.d3 = 'pinned d3';",
    }
    files = {}
    for name, script in code.items():
        relative = f"assets/{name}-AbCd1234.txt"
        manifest[pins[name]["source"]] = {"file": relative}
        files[name] = build / relative
        raw = script.encode("utf-8")
        files[name].write_bytes(raw)
        pins[name]["integrity"] = (
            "sha384-" + base64.b64encode(hashlib.sha384(raw).digest()).decode()
        )
    pins_path = tmp_path / "custom-library-pins.json"
    pins_path.write_text(json.dumps(pins))
    monkeypatch.setattr(custom_preview_tools, "_LIBRARY_PINS_PATH", pins_path)
    (build / "assets" / "standalone-AbCd1234.js").write_text("")
    (build / ".vite" / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr("cognis.ui_assets.resolve_standalone_build_dir", lambda: build)
    source = await h.source(STOCK, "application/json", "stock.json")
    assert isinstance(source.source, DocumentSourceRef)
    with_libraries = await publish(h, document(source.source.content_ref, libraries=list(code)))
    with_d3 = await publish(h, document(source.source.content_ref, libraries=["d3"]))
    router, _evaluate = _router(h, service.actions)

    args = {"deliverable_id": with_libraries.deliverable_id}
    inlined = await _call(router, h.agent_id, h.conversation_id, PREVIEW, args)
    assert not inlined.is_error, inlined.output
    assert inlined.metadata is not None
    frame = embedded(await preview_html(h, inlined.metadata), "frame")
    assert frame["libraries"] == list(code.values())

    async with h.factory() as db:
        before = await db.scalar(select(func.count()).select_from(ArtifactRecordRow))
    for name, file in files.items():
        file.write_bytes(code[name].encode("utf-8") + b"\n// changed bytes")
        refused = await _call(router, h.agent_id, h.conversation_id, PREVIEW, args)
        assert refused.is_error and refused.metadata is not None
        assert refused.metadata["error"] == "library_integrity_mismatch"
        assert f"The {name} library failed its integrity check." in refused.output
        file.write_bytes(code[name].encode("utf-8"))
    async with h.factory() as db:
        assert await db.scalar(select(func.count()).select_from(ArtifactRecordRow)) == before

    files["d3"].unlink()
    unavailable = await _call(
        router,
        h.agent_id,
        h.conversation_id,
        PREVIEW,
        {"deliverable_id": with_d3.deliverable_id},
    )

    assert unavailable.is_error and unavailable.metadata is not None
    assert unavailable.metadata["error"] == "libraries_unavailable"
