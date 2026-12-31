"""An api process evaluates and renders on a worker process, or fails visibly."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from docx import Document
from fastapi import FastAPI

import cognis.api.routes.internal_offload as internal_offload
from cognis.api.middleware import AuthenticationMiddleware
from cognis.core.artifact_revisions import ContentActor, write_artifact_document
from cognis.core.controller_directory import ControllerInstanceDirectory
from cognis.core.controller_runtime import ControllerRuntime
from cognis.core.deliverable_authoring import resolve_deliverable_authoring
from cognis.core.deliverable_writes import write_deliverable_document
from cognis.core.evaluation_runtime import EvaluationError, EvaluationRuntime
from cognis.core.events import EventBus
from cognis.core.lineage_events import LineageEvents
from cognis.core.rich_data import RichDataService
from cognis.core.worker_offload import OFFLOAD_PATH, TARGET_HEADER, WorkerOffload, encode_frames
from cognis.knowledgebase.extraction import (
    KnowledgebaseExtractionUnavailable,
    extract_artifact_bytes_bounded,
)
from cognis.providers.auth.jwt import JWTAuthProvider
from cognis.rendering.deliverables import DeliverableRenderError, render_pdf_bytes
from cognis.rendering.render_worker import set_render_offload
from cognis.store.queries import create_conversation

WORKER_URL = "http://worker.test"
DEAD_WORKER_URL = "http://dead.test"
OWNER = ContentActor("owner@example.com", "agent-owner", "conv-offload", None)


def _auth(tmp_path: Path) -> JWTAuthProvider:
    key = ec.generate_private_key(ec.SECP256R1())
    private, public = tmp_path / "private.pem", tmp_path / "public.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return JWTAuthProvider(private, public)


async def _stock(factory: Any, stock: int, supersedes: str | None = None) -> Any:
    source, _ = await write_artifact_document(
        session_factory=factory,
        artifact_store=factory.artifact_store,
        actor=OWNER,
        content=b'{"stock":%d}' % stock,
        filename="state.json",
        mime_type="application/json",
        kind="file",
        purpose="artifact_write",
        supersedes=supersedes,
    )
    return source


async def _coffee_dashboard(factory: Any) -> tuple[Any, Any]:
    async with factory() as session:
        await create_conversation(
            session,
            OWNER.user_email,
            OWNER.agent_id,
            "agent_direct",
            conversation_id=OWNER.conversation_id,
        )
        await session.commit()
    source = await _stock(factory, 750)
    authoring = await resolve_deliverable_authoring(
        {
            "action": "rich",
            "payload": {
                "title": "Coffee",
                "params": {"factor": {"type": "number", "min": 1, "max": 2, "default": 1}},
                "data_sources": {"state": {"artifact": source.artifact_id}},
                "blocks": [
                    {
                        "type": "metric",
                        "label": "Stock",
                        "value": {"query": "SELECT stock * $factor AS value FROM state"},
                    }
                ],
            },
        },
        session_factory=factory,
        artifact_store=factory.artifact_store,
        owner_email=OWNER.user_email,
        conversation_id=OWNER.conversation_id,
        agent_id=OWNER.agent_id,
    )
    row = await write_deliverable_document(
        session_factory=factory,
        artifact_store=factory.artifact_store,
        actor=OWNER,
        turn_id="coffee",
        step_run_id=None,
        authoring=authoring,
    )
    return row, source


class _Peers(httpx.AsyncBaseTransport):
    """The pod network: the worker answers in-process, a dead worker refuses connections."""

    def __init__(self, worker: FastAPI) -> None:
        self._worker = httpx.ASGITransport(app=worker)
        self.dead_attempts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "dead.test":
            self.dead_attempts += 1
            raise httpx.ConnectError("connection refused", request=request)
        return await self._worker.handle_async_request(request)


@pytest.fixture
async def cluster(task_continuation_db, tmp_path: Path):
    """One api controller and one worker sharing a database, worker served in-process."""
    factory = task_continuation_db
    auth = _auth(tmp_path)
    api_identity, worker_identity = ControllerRuntime("cognis-0"), ControllerRuntime("worker-0")
    api_directory = ControllerInstanceDirectory(
        factory, api_identity, internal_url="http://api.test", process_role="api"
    )
    worker_directory = ControllerInstanceDirectory(
        factory, worker_identity, internal_url=WORKER_URL, process_role="worker"
    )
    await api_directory.mark_ready()
    worker_runtime = EvaluationRuntime(workers=1, queue_size=0)
    worker_service = RichDataService(factory, factory.artifact_store, worker_runtime)
    worker = FastAPI()
    worker.add_middleware(AuthenticationMiddleware)
    worker.include_router(internal_offload.router)
    worker.state.auth_provider = auth
    worker.state.controller_runtime = worker_identity
    worker.state.controller_directory = worker_directory
    worker.state.rich_data_service = worker_service
    peers = _Peers(worker)
    peer_client = httpx.AsyncClient(transport=peers)
    offload = WorkerOffload(api_directory, auth, api_identity.owner_id, client=peer_client)
    api_service = RichDataService(
        factory, factory.artifact_store, EvaluationRuntime(), offload=offload
    )
    # Authoring checks the document in the worker's own (local) service.
    publisher = LineageEvents(EventBus(), "offload-test")
    factory.configure(info={"rich_data_service": worker_service, "lineage_events": publisher})
    row, source = await _coffee_dashboard(factory)
    try:
        yield SimpleNamespace(
            factory=factory,
            api=api_service,
            worker=worker_directory,
            worker_runtime=worker_runtime,
            peers=peers,
            client=httpx.AsyncClient(transport=peers, base_url=WORKER_URL),
            row=row,
            source=source,
            auth=auth,
        )
    finally:
        await publisher.close()
        await offload.aclose()
        await worker_runtime.close()
        await worker_service.close()


async def test_api_process_evaluates_on_the_worker_and_its_caches(cluster) -> None:
    await cluster.worker.mark_ready()

    first: dict[str, float] = {}
    doubled = await cluster.api.evaluate(cluster.row, {"factor": 2}, timing=first)
    (block,) = doubled.blocks.values()
    assert block.status == "fresh"
    assert block.fields["value"] == 1500
    assert doubled.params == {"factor": 2}

    # The worker answers the same revision and parameters from its response cache.
    again: dict[str, float] = {}
    repeated = await cluster.api.evaluate(cluster.row, {"factor": 2}, timing=again)
    assert again.get("response_cache") == 1
    assert repeated.model_dump() == doubled.model_dump()

    # A new revision of the source is never answered from that cache.
    await _stock(cluster.factory, 800, supersedes=cluster.source.artifact_id)
    updated = await cluster.api.evaluate(cluster.row, {"factor": 2})
    assert [block.fields["value"] for block in updated.blocks.values()] == [1600]


async def test_api_process_fails_visibly_without_a_ready_worker(cluster) -> None:
    with pytest.raises(EvaluationError, match="evaluation_worker_unavailable"):
        await cluster.api.evaluate(cluster.row, {"factor": 1})

    set_render_offload(cluster.api._offload)
    try:
        with pytest.raises(DeliverableRenderError, match="render_worker_unavailable"):
            await render_pdf_bytes("<html><body>report</body></html>")
    finally:
        set_render_offload(None)


async def test_unreachable_worker_is_passed_over_for_a_ready_one(cluster) -> None:
    await cluster.worker.mark_ready()
    # A worker that died without leaving the directory; its row still reads ready.
    dead = ControllerInstanceDirectory(
        cluster.factory,
        ControllerRuntime("worker-1"),
        internal_url=DEAD_WORKER_URL,
        process_role="worker",
    )
    await dead.mark_ready()

    for factor in (1, 2):
        response = await cluster.api.schema_changes(f"CREATE TABLE t{factor} (x INT)")
        assert response == {f"t{factor}"}
    # Each job was tried on the dead worker at most once, then the worker was skipped.
    assert cluster.peers.dead_attempts == 1


async def test_api_process_extracts_document_text_on_a_worker_or_asks_to_retry(cluster) -> None:
    offload = cluster.api._offload  # noqa: SLF001

    class _FromApi:
        async def render_job(self, *args: Any, **kwargs: Any) -> Any:
            # The in-process worker shares the module: it must run its job locally.
            set_render_offload(None)
            try:
                return await offload.render_job(*args, **kwargs)
            finally:
                set_render_offload(self)

    source = Document()
    source.add_paragraph("quarterly figures")
    content = io.BytesIO()
    source.save(content)

    async def extract() -> list[str]:
        document = await extract_artifact_bytes_bounded(
            content.getvalue(), filename="notes.docx", mime_type="application/octet-stream"
        )
        return [span.text for span in document.spans]

    set_render_offload(_FromApi())
    try:
        with pytest.raises(KnowledgebaseExtractionUnavailable):
            await extract()
        await cluster.worker.mark_ready()
        assert await extract() == ["quarterly figures"]
    finally:
        set_render_offload(None)


async def test_worker_backpressure_reaches_the_api_caller(cluster) -> None:
    await cluster.worker.mark_ready()

    # The worker's only evaluation slot is taken, so it refuses at once.
    async with cluster.worker_runtime.admit():
        with pytest.raises(EvaluationError, match="evaluation_busy"):
            await cluster.api.evaluate(cluster.row, {"factor": 1})


async def test_worker_serves_only_live_controllers(cluster) -> None:
    await cluster.worker.mark_ready()
    client, auth = cluster.client, cluster.auth
    worker_owner = cluster.worker._identity.owner_id  # noqa: SLF001
    url = OFFLOAD_PATH + "rich.schema_changes"
    body = encode_frames({"sql": "SELECT 1"})
    live_api = "Bearer " + auth.sign_controller_jwt("cognis-0:" + "x")

    unauthenticated = await client.post(url, content=body, headers={TARGET_HEADER: worker_owner})
    assert unauthenticated.status_code == 401

    stranger = await client.post(
        url,
        content=body,
        headers={
            "Authorization": "Bearer " + auth.sign_controller_jwt("ghost:boot_1"),
            TARGET_HEADER: worker_owner,
        },
    )
    assert stranger.status_code == 403

    as_user = await client.post(
        url,
        content=body,
        headers={
            "Authorization": "Bearer "
            + auth.sign_access_token("owner@example.com", "Owner", "user"),
            TARGET_HEADER: worker_owner,
        },
    )
    assert as_user.status_code == 401

    earlier_incarnation = await client.post(
        url,
        content=body,
        headers={"Authorization": live_api, TARGET_HEADER: "worker-0:boot_earlier"},
    )
    assert earlier_incarnation.status_code == 409


async def test_caller_leaving_cancels_the_worker_job(
    cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    await cluster.worker.mark_ready()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def slow_job(*_args: Any) -> Any:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(internal_offload, "serve", slow_job)
    api_owner = cluster.api._offload._owner_id  # noqa: SLF001
    body = encode_frames({"sql": "SELECT 1"})
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive() -> dict[str, Any]:
        if messages:
            return messages.pop()
        await started.wait()
        return {"type": "http.disconnect"}

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    app = FastAPI()
    app.include_router(internal_offload.router)
    app.state.auth_provider = cluster.auth
    app.state.controller_runtime = cluster.worker._identity  # noqa: SLF001
    app.state.controller_directory = cluster.worker
    app.state.rich_data_service = None
    headers = [
        (b"authorization", b"Bearer " + cluster.auth.sign_controller_jwt(api_owner).encode()),
        (TARGET_HEADER.lower().encode(), cluster.worker._identity.owner_id.encode()),  # noqa: SLF001
        (b"content-length", str(len(body)).encode()),
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": OFFLOAD_PATH + "rich.schema_changes",
        "raw_path": (OFFLOAD_PATH + "rich.schema_changes").encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 1),
        "server": ("worker.test", 80),
    }

    await asyncio.wait_for(app(scope, receive, send), 10)

    assert cancelled.is_set()
    assert sent[0]["status"] == 499
