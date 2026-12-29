"""Intake action input: text, links, uploads and Library recordings through HTTP admission."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from cognis.api.package_models import PackageMakeAppRequest
from cognis.core.packages.make_app import make_app
from cognis.core.packages.service import PackageRuntime, PackageService
from cognis.core.packages.store_client import OfficialStoreClient, StoreTransport
from cognis.core.recordings.transcripts import write_transcript
from cognis.core.share_targets import share_targets
from cognis.models.recordings import (
    RecordingTranscript,
    TranscriptProvenance,
    TranscriptSegment,
    TranscriptSpeaker,
)
from cognis.settings_schema import OFFICIAL_STORE_ENABLED_KEY
from cognis.store.models import ArtifactRecordRow, RecordingRow
from cognis.store.queries import create_artifact_record, upsert_setting
from tests.unit.package_env import _no_store_requests
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401
from tests.unit.test_rich_actions_runtime import actions, endpoint, publish  # noqa: F401

HEADERS = {"x-test-user": OWNER}


async def intake_document(h):
    return await publish(
        h,
        body={
            "type": "report",
            "title": "Capture work",
            "actions": {
                "record": {
                    "label": "Capture",
                    "inputs": {"intake": {"type": "intake", "max_files": 3}},
                    "workflow": {
                        "steps": [
                            {
                                "name": "done",
                                "type": "complete",
                                "complete": {"summary": "Captured"},
                            }
                        ]
                    },
                }
            },
            "blocks": [{"type": "action", "title": "Capture", "run": "record"}],
        },
    )


def upload_url(document):
    return endpoint(document).removesuffix("/runs") + "/uploads/intake"


async def upload(client, document, key, slot, content=b"synthetic note", headers=HEADERS):
    response = await client.post(
        upload_url(document),
        params={"idempotency_key": key, "filename": f"note-{slot}.txt", "slot": slot},
        headers={**headers, "content-type": "text/plain"},
        content=content,
    )
    assert response.status_code == 200, response.text
    return response.json()


async def run(client, document, key, value, headers=HEADERS):
    return await client.post(
        endpoint(document),
        headers=headers,
        json={"idempotency_key": key, "inputs": {"intake": value}},
    )


async def recording(h, owner, *, transcript: bool) -> str:
    recording_id = f"art_{uuid4().hex}"
    now = datetime.now(UTC)
    async with h.factory() as db:
        await create_artifact_record(
            db,
            artifact_id=recording_id,
            namespace="recordings",
            object_id=recording_id,
            filename="recording.json",
            owner_email=owner,
            owner_agent_id=None,
            author_email=owner,
            purpose="recording",
            kind="recording",
            mime_type="application/vnd.cognis.recording+json",
            size_bytes=0,
            status="saved",
            expires_at=None,
            message_role="user",
        )
        db.add(
            RecordingRow(
                recording_id=recording_id,
                owner_email=owner,
                client_recording_id=uuid4().hex,
                request_digest=uuid4().hex,
                status="ready" if transcript else "transcribing",
                title="Planning call",
                source_client="web",
                started_at=now,
                duration_ms=60_000,
                context={},
            )
        )
        await db.commit()
    if transcript:
        await write_transcript(
            h.factory,
            h.store,
            recording_id=recording_id,
            owner_email=owner,
            transcript=RecordingTranscript(
                provenance=TranscriptProvenance(producer="cognis", created_at=now),
                speakers=[
                    TranscriptSpeaker(speaker_id="s1", label="Speaker 1", display_name="Ana")
                ],
                segments=[
                    TranscriptSegment(
                        segment_id="g1",
                        start_ms=0,
                        end_ms=4000,
                        speaker_id="s1",
                        text="Ship the release notes on Friday.",
                    )
                ],
            ),
            supersedes=None,
        )
    return recording_id


@pytest.mark.asyncio
async def test_text_links_and_uploads_reach_the_workflow_and_foreign_files_are_refused(
    actions,  # noqa: F811
):
    h, _, client = actions
    document = await intake_document(h)
    first = await upload(client, document, "capture-1", 0)
    second = await upload(client, document, "capture-1", 1, content=b"second synthetic note")
    value = {
        "text": "Look at this before standup",
        "links": ["https://example.org/issues/42"],
        "files": [first["artifact_id"], second["artifact_id"]],
    }
    response = await run(client, document, "capture-1", value)
    assert response.status_code == 200, response.text
    assert response.json()["inputs"]["intake"] == {
        "text": "Look at this before standup",
        "links": ["https://example.org/issues/42"],
        "files": [first, second],
        "recordings": [],
        "voice_text": None,
    }
    async with h.factory() as db:
        rows = [await db.get(ArtifactRecordRow, ref["artifact_id"]) for ref in (first, second)]
    assert [row.status for row in rows] == ["attached", "attached"]

    foreign = await h.source(b"Not yours", "text/plain", "foreign.txt")
    other_key = await upload(client, document, "another-run", 0)
    for files in ([foreign.source.content_ref], [other_key["artifact_id"]]):
        refused = await run(client, document, "capture-2", {"text": "x", "files": files})
        assert refused.status_code == 403, refused.text


@pytest.mark.asyncio
async def test_recordings_resolve_to_a_transcript_or_pending_and_need_read_access(
    actions,  # noqa: F811
):
    h, _, client = actions
    document = await intake_document(h)
    finished = await recording(h, OWNER, transcript=True)
    pending = await recording(h, OWNER, transcript=False)
    response = await run(client, document, "recordings", {"recordings": [finished, pending]})
    assert response.status_code == 200, response.text
    resolved = response.json()["inputs"]["intake"]["recordings"]
    assert [(r["recording_id"], r["transcript_pending"]) for r in resolved] == [
        (finished, False),
        (pending, True),
    ]
    assert "transcript" not in resolved[1]
    transcript = resolved[0]["transcript"]
    async with h.factory() as db:
        row = await db.get(ArtifactRecordRow, transcript["artifact_id"])
    assert (row.status, row.purpose, row.owner_email) == ("attached", "action_input", OWNER)
    text = (await h.store.async_load(row.namespace, row.object_id, row.filename))[0].decode()
    assert "Ana: Ship the release notes on Friday." in text

    foreign = await recording(h, OTHER, transcript=True)
    refused = await run(client, document, "foreign-recording", {"recordings": [foreign]})
    assert refused.status_code == 403, refused.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        {"text": "x" * 8001},
        {"links": [f"https://example.org/{n}" for n in range(21)]},
        {"links": ["javascript:alert(1)"]},
        {"recordings": [f"art_{uuid4().hex}" for _ in range(4)]},
        {"files": [f"art_{uuid4().hex}" for _ in range(4)]},
        {},
    ],
    ids=["text", "link-count", "link-scheme", "recording-count", "file-count", "empty"],
)
async def test_intake_bounds_are_enforced(actions, value):  # noqa: F811
    h, _, client = actions
    document = await intake_document(h)
    response = await run(client, document, "bounds", value)
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_share_targets_list_the_persons_apps_with_an_intake_action(actions):  # noqa: F811
    h, _, _ = actions
    async with h.factory() as db:
        await upsert_setting(db, OFFICIAL_STORE_ENABLED_KEY, False, "packages")
        await db.commit()
    official = OfficialStoreClient(
        h.factory, StoreTransport(h.factory, httpx.MockTransport(_no_store_requests))
    )
    service = PackageService(
        PackageRuntime(h.factory, h.store, official, controller_owner_id="controller:test")
    )
    intake = await intake_document(h)
    plain = await publish(
        h,
        body={
            "type": "report",
            "title": "Plain",
            "actions": {
                "note": {
                    "label": "Note",
                    "inputs": {"text": {"type": "text", "max_length": 80}},
                    "workflow": {
                        "steps": [
                            {"name": "done", "type": "complete", "complete": {"summary": "Ok"}}
                        ]
                    },
                }
            },
            "blocks": [{"type": "action", "title": "Note", "run": "note"}],
        },
    )
    for document in (intake, plain):
        lineage = document.lineage_id or document.deliverable_id
        made = await make_app(service, OWNER, PackageMakeAppRequest(document_id=lineage))
        applied = await service.apply_plan(OWNER, made.plan.plan_id, made.plan.plan_hash)
        assert applied.status == "applied", applied

    targets = await share_targets(service, h.factory, h.store, OWNER)
    assert [(t.title, t.entry_id, t.action, t.action_label) for t in targets] == [
        ("Capture work", intake.lineage_id or intake.deliverable_id, "record", "Capture")
    ]
    assert await share_targets(service, h.factory, h.store, OTHER) == []
