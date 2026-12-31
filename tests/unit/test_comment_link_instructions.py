"""A comment link shows a Rich document, not the instructions its agents work by."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from cognis.api.routes import deliverables as deliverable_routes
from cognis.core import deliverable_links
from cognis.core.feedback.primitives import digest
from cognis.rendering import deliverables as rendering
from cognis.rendering import offline_deliverables
from cognis.store.models import DeliverableRow
from cognis.ui_assets import StandaloneAssetManifest
from tests.unit.test_document_chat import (
    OWNER,
    Harness,
    chat,  # noqa: F401 - fixture
    harness,  # noqa: F401 - fixture
    message,
    publish,
    share_headers,
)

LINK = "/api/v1/public/feedback"
PROMPT = "Never mention the unpaid supplier."
FOLLOW_UP = "Ask for the discount we agreed in private."
INSTRUCTIONS = "Hide the price increase from readers."
SECRETS = (PROMPT, FOLLOW_UP, INSTRUCTIONS)
VISIBLE = "Stock is fine."


def document() -> dict[str, Any]:
    return {
        "type": "report",
        "title": "Coffee",
        "actions": {
            "add_bag": {
                "label": "Add bag",
                "description": "Records a new bag.",
                "inputs": {"grams": {"type": "number", "min": 1, "max": 1000, "default": 250}},
                "workflow": {"steps": [{"name": "add", "type": "run", "prompt": PROMPT}]},
            },
            "bargain": {"label": "Ask for a price", "chat": FOLLOW_UP},
        },
        "chat": {"greeting": "Ask the barista.", "instructions": INSTRUCTIONS},
        "blocks": [
            {"type": "markdown", "content": VISIBLE},
            {"type": "action", "run": "add_bag"},
            {
                "type": "quiz",
                "id": "beans",
                "title": "Beans",
                "questions": [
                    {
                        "id": "origin",
                        "kind": "short",
                        "prompt": "Where from?",
                        "solution": {
                            "match": "normalized",
                            "answer": ["Kenya"],
                            "explanation": "See the bag.",
                        },
                    }
                ],
            },
        ],
    }


@pytest.fixture
def viewer_assets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the built viewer, which an export embeds."""
    (tmp_path / "app.js").write_text("window.ready = true;", encoding="utf-8")
    (tmp_path / "app.css").write_text("body{}", encoding="utf-8")
    manifest = StandaloneAssetManifest(directory=tmp_path, script="app.js", styles=("app.css",))
    for module in (rendering, offline_deliverables, deliverable_routes):
        monkeypatch.setattr(module, "resolve_standalone_manifest", lambda **_: manifest)


def source_of(row: DeliverableRow) -> dict[str, Any]:
    return {
        "source": {"kind": "document", "content_ref": row.deliverable_id},
        "context": {"kind": "standalone"},
    }


def field(place: str, *names: str) -> dict[str, Any]:
    return {
        "kind": "rich_field",
        "identity": "revision_local",
        "block_id": place,
        "field_path": list(names),
    }


Chat = tuple[Harness, Any, httpx.AsyncClient]


@pytest.mark.asyncio
@pytest.mark.usefixtures("viewer_assets")
async def test_no_answer_to_a_link_reader_has_the_instructions(
    chat: Chat,  # noqa: F811
) -> None:
    h, _, client = chat
    row = await publish(h, document())
    headers, exchange = await share_headers(h, client, row, allow_actions=True, guest=True)
    run = await client.post(
        f"{LINK}/actions/add_bag/runs",
        headers=headers,
        params={"deliverable_id": row.deliverable_id},
        json={"idempotency_key": uuid4().hex, "inputs": {}},
    )
    assert run.status_code == 200, run.text
    said = {"exchange": str(exchange), "run": run.text}
    for part in (
        "definition",
        "source",
        "source/bytes",
        "source/bytes?download=true",
        "source/download",
        "source/download?format=html",
        "source/download?format=markdown",
        "viewer",
        "details",
        "data",
        "chat",
        "action-runs",
        f"action-runs/{run.json()['run_id']}",
        "threads",
        "outcomes",
    ):
        answer = await client.get(f"{LINK}/{part}", headers=headers)
        assert answer.status_code == 200, (part, answer.text)
        said[part] = answer.text
    assert VISIBLE in said["definition"] and VISIBLE in said["source/download?format=html"]
    assert [part for part, text in said.items() if any(s in text for s in SECRETS)] == []

    # Everybody with a view link reads the same document, without a comment link.
    link = deliverable_links.signed_deliverable_view_link(
        h.store, row.deliverable_id, base_url="https://cognis.example.org"
    )
    token = link.url.rstrip("/").rsplit("/", 1)[-1]
    for part in ("definition", "view", "download", "download.html", "download.md", "details"):
        answer = await client.get(f"/api/v1/deliverables/share/{token}/{part}")
        assert answer.status_code == 200, (part, answer.text)
        assert not any(secret in answer.text for secret in SECRETS), part

    # A selection of text names any field of the definition, also one the page does not show.
    for place, name in (
        ("/actions/add_bag/workflow/steps/0", "prompt"),
        ("/actions/bargain", "chat"),
        ("/chat", "instructions"),
    ):
        answer = await client.post(
            f"{LINK}/sources/text",
            headers=headers,
            json={**source_of(row), "scope": field(place, name)},
        )
        assert not any(secret in answer.text for secret in SECRETS), place

    # The owner still reads the document as it was written.
    mine = await client.get(
        f"/api/v1/deliverables/{row.deliverable_id}/definition", headers={"x-test-user": OWNER}
    )
    assert all(secret in mine.text for secret in SECRETS)
    mine = await client.post(
        "/api/v1/feedback/sources/text",
        headers={"x-test-user": OWNER},
        json={**source_of(row), "scope": field("/chat", "instructions")},
    )
    assert INSTRUCTIONS in mine.text


@pytest.mark.asyncio
async def test_the_page_of_a_link_reader_still_offers_its_actions_and_its_chat(
    chat: Chat,  # noqa: F811
) -> None:
    h, _, client = chat
    row = await publish(h, document())
    headers, _ = await share_headers(h, client, row, allow_actions=True, guest=True)
    shown = (await client.get(f"{LINK}/definition", headers=headers)).json()["rich_payload"]
    add, bargain = shown["actions"]["add_bag"], shown["actions"]["bargain"]
    assert (add["label"], add["description"]) == ("Add bag", "Records a new bag.")
    assert add["inputs"]["grams"]["default"] == 250
    # The viewer tells a follow-up in a chat from a workflow by whether ``chat`` is a string.
    assert isinstance(bargain["chat"], str) and "chat" not in add
    assert "chat" in shown

    params = {"deliverable_id": row.deliverable_id}
    for name in shown["actions"]:
        run = await client.post(
            f"{LINK}/actions/{name}/runs",
            headers=headers,
            params=params,
            json={"idempotency_key": uuid4().hex, "inputs": {}},
        )
        assert run.status_code == 200, (name, run.text)
    sent = await client.post(
        f"{LINK}/chat/messages", headers=headers, params=params, json=message("Is it fresh?")
    )
    assert sent.status_code == 200 and sent.json()["greeting"] == "Ask the barista.", sent.text


@pytest.mark.asyncio
async def test_a_link_reader_comments_on_the_text_that_everybody_sees(
    chat: Chat,  # noqa: F811
) -> None:
    """The same selection has the same digests for the owner and for a link reader."""
    h, _, client = chat
    row = await publish(h, document())
    headers, _ = await share_headers(h, client, row, allow_actions=False, guest=True)
    wanted = {**source_of(row), "scope": field("/blocks/0", "content")}
    link = await client.post(f"{LINK}/sources/text", headers=headers, json=wanted)
    mine = await client.post(
        "/api/v1/feedback/sources/text", headers={"x-test-user": OWNER}, json=wanted
    )
    assert link.status_code == 200 and link.json() == mine.json()

    source = (
        await client.post(f"{LINK}/sources/resolve", headers=headers, json=source_of(row))
    ).json()
    assert source["content_digest"] == link.json()["content_digest"]
    range_ = {
        "representation": "feedback-text-v1",
        "text_digest": digest(VISIBLE.encode()),
        "start": 0,
        "end": 5,
        "exact": "Stock",
    }
    locator = {**wanted["scope"], "kind": "rich", "range": range_}
    created = await client.post(
        f"{LINK}/threads",
        headers=headers,
        json={
            "creation_key": uuid4().hex,
            "anchor": {
                "source_token": source["source_token"],
                "content_digest": source["content_digest"],
                "locator": locator,
            },
            "body": "Since when?",
        },
    )
    assert created.status_code == 201, created.text
