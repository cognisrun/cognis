"""The live viewer's WebSocket watch admits exactly whom the REST data route serves.

The embedded viewer pairs ``watch_document`` with ``GET /deliverables/{id}/data`` and
``/definition`` and sends the same ``accessor_conversation_id`` to both. Every case
asserts the expected outcome and that the watch and the data route agree.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI

from cognis.api.routes import deliverables
from cognis.api.websocket import AuthenticatedWebSocket, _handle_document_watch
from cognis.core.artifact_revisions import ContentActor
from cognis.core.deliverable_authoring import resolve_deliverable_authoring
from cognis.core.deliverable_writes import (
    publish_human_rich_document,
    write_deliverable_document,
)
from cognis.core.document_watches import DocumentWatches
from cognis.core.events import EventBus
from cognis.store.deliverable_storage import delete_deliverable_payload
from cognis.store.models import CONTENT_TRASHED_STATUS, DeliverableRow, ProjectGrantRow
from cognis.store.queries import (
    create_conversation,
    create_managed_conversation_link,
    revoke_project_grant,
)
from tests.unit.package_env import ATLAS, BROOK, CEDAR, OTHER, OWNER, PackageEnv, package_env
from tests.unit.test_journal_package import NEW_CONFIG, ledger_of, make_service, plan
from tests.unit.test_project_apps import OUTSIDER, configure_in_project, seed_project

pytestmark = pytest.mark.asyncio

BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
READABLE, REFUSED, PAYLOAD_UNAVAILABLE = 200, 404, 409


@dataclass
class Viewer:
    env: PackageEnv
    app: FastAPI
    client: httpx.AsyncClient

    async def watch(
        self,
        email: str,
        deliverable_id: str,
        accessor: str | None = None,
        mode: str = "follow",
    ) -> Any:
        """The revision a new watch reports first, or None when it is unavailable."""
        messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        class Socket:
            async def send_json(self, value: dict[str, Any]) -> None:
                messages.put_nowait(value)

            async def send_text(self, text: str) -> None:
                messages.put_nowait(json.loads(text))

            async def close(self, **_kwargs: Any) -> None:
                pass

        connection = AuthenticatedWebSocket(
            connection_id=f"watch-{uuid.uuid4().hex}",
            websocket=Socket(),  # type: ignore[arg-type]
            user_email=email,
            role="user",
        )
        message: dict[str, Any] = {
            "type": "watch_document",
            "view_id": "live-view",
            "deliverable_id": deliverable_id,
            "mode": mode,
        }
        if accessor is not None:
            message["accessor_conversation_id"] = accessor
        try:
            await _handle_document_watch(
                self.app, SimpleNamespace(send_error=None), connection, message
            )
            first = await asyncio.wait_for(messages.get(), 10)
        finally:
            self.app.state.document_watches.unwatch(connection.connection_id)
            await connection.close()
        return None if first.get("unavailable") else first["head_id"]

    async def data(self, email: str, deliverable_id: str, accessor: str | None = None) -> int:
        self.app.state.current_user = SimpleNamespace(email=email, role="user")
        params = {"accessor_conversation_id": accessor} if accessor else {}
        response = await self.client.get(
            f"/api/v1/deliverables/{deliverable_id}/data", params=params
        )
        return response.status_code

    async def outcome(
        self, email: str, deliverable_id: str, accessor: str | None = None
    ) -> tuple[Any, int]:
        return (
            await self.watch(email, deliverable_id, accessor),
            await self.data(email, deliverable_id, accessor),
        )


@asynccontextmanager
async def viewer(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Viewer]:
    async with package_env(tmp_path, backend) as env:
        bus = EventBus()
        app = FastAPI()
        app.include_router(deliverables.router)
        app.state.session_factory = env.factory
        app.state.artifact_store = env.store
        app.state.document_watches = DocumentWatches(env.factory, bus, env.store)
        app.state.event_bus = bus
        app.state.current_user = SimpleNamespace(email=OWNER, role="user")
        current = lambda request: request.app.state.current_user  # noqa: E731
        monkeypatch.setattr(deliverables, "require_current_user", current)
        monkeypatch.setattr("cognis.api.common.require_current_user", current)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                yield Viewer(env, app, client)
        finally:
            await app.state.document_watches.close()


async def install_personal_app(env: PackageEnv) -> str:
    """Install the journal app through package apply; return its dashboard's ID."""
    service = await make_service(env)
    planned = await plan(service, action="configure", config=NEW_CONFIG)
    result = await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)
    assert result.status == "applied"
    assert result.configuration_id is not None
    return (await ledger_of(env, result.configuration_id))["dashboard"]


async def dashboard_row(env: PackageEnv, deliverable_id: str) -> DeliverableRow:
    async with env.factory() as db:
        row = await db.get(DeliverableRow, deliverable_id)
    assert row is not None
    return row


@BACKENDS
async def test_the_owner_watches_a_newly_installed_app_dashboard(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with viewer(tmp_path, backend, monkeypatch) as live:
        dashboard = await install_personal_app(live.env)
        row = await dashboard_row(live.env, dashboard)
        assert (row.conversation_id, row.owner_email) == (None, OWNER)

        assert await live.outcome(OWNER, dashboard) == (dashboard, READABLE)
        # Another person never reaches someone else's conversation-less document.
        assert await live.outcome(OTHER, dashboard) == (None, REFUSED)

        async with live.env.factory() as db:
            await db.execute(
                sa.update(DeliverableRow)
                .where(DeliverableRow.deliverable_id == dashboard)
                .values(status=CONTENT_TRASHED_STATUS)
            )
            await db.commit()
        assert await live.outcome(OWNER, dashboard) == (None, REFUSED)


@BACKENDS
async def test_a_project_app_dashboard_opens_only_by_the_project_rules(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with viewer(tmp_path, backend, monkeypatch) as live:
        await seed_project(live.env)
        _service, configuration = await configure_in_project(live.env)
        dashboard = (await ledger_of(live.env, configuration))["dashboard"]
        assert (await dashboard_row(live.env, dashboard)).conversation_id is None

        assert await live.outcome(OWNER, dashboard) == (dashboard, READABLE)
        assert await live.outcome(OTHER, dashboard) == (dashboard, READABLE)
        assert await live.outcome(OUTSIDER, dashboard) == (None, REFUSED)

        async with live.env.factory() as db:
            grant = await db.scalar(
                sa.select(ProjectGrantRow).where(ProjectGrantRow.grantee_user_email == OTHER)
            )
            assert grant is not None
            await revoke_project_grant(db, grant.grant_id)
            await db.commit()
        assert await live.outcome(OTHER, dashboard) == (None, REFUSED)


@BACKENDS
async def test_a_revision_whose_payload_is_gone_stays_unavailable_while_its_head_opens(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with viewer(tmp_path, backend, monkeypatch) as live:
        payload = {
            "type": "report",
            "title": "Service book",
            "blocks": [{"type": "metric", "label": "Visits", "value": {"bind": "{{ 3 }}"}}],
        }
        first = await publish_human_rich_document(
            session_factory=live.env.factory,
            artifact_store=live.env.store,
            owner_email=OWNER,
            execution_agent_id=ATLAS,
            payload=payload,
            deliverable_id="dlv_" + "a" * 32,
        )
        head = await publish_human_rich_document(
            session_factory=live.env.factory,
            artifact_store=live.env.store,
            owner_email=OWNER,
            execution_agent_id=ATLAS,
            payload={**payload, "title": "Service book 2"},
            deliverable_id="dlv_" + "b" * 32,
            supersedes=first.deliverable_id,
        )
        await delete_deliverable_payload(live.env.store, first)

        assert await live.outcome(OWNER, head.deliverable_id) == (head.deliverable_id, READABLE)
        # The owner's own older revision is found but has no content to show, like any other
        # document of theirs whose payload is gone; its live view opens nothing either.
        assert await live.outcome(OWNER, first.deliverable_id) == (None, PAYLOAD_UNAVAILABLE)
        assert await live.watch(OWNER, first.deliverable_id, mode="pinned") is None


async def managed_output(env: PackageEnv) -> tuple[str, str]:
    """A Rich document BROOK wrote in a managed child of ATLAS's chat; (document, child chat)."""
    controller = env.conversations[ATLAS]
    async with env.factory() as db:
        child = await create_conversation(db, OWNER, BROOK, "agent_work")
        await create_managed_conversation_link(
            db,
            user_email=OWNER,
            controller_agent_id=ATLAS,
            controller_conversation_id=controller,
            controller_session_id="sess-controller",
            target_agent_id=BROOK,
            target_conversation_id=child.conversation_id,
            target_session_id="sess-child",
            title="Child",
        )
        await db.commit()
    actor = ContentActor(OWNER, BROOK, child.conversation_id, None)
    authoring = await resolve_deliverable_authoring(
        {
            "action": "rich",
            "payload": {
                "title": "Child result",
                "blocks": [{"type": "metric", "label": "Visits", "value": {"bind": "{{ 3 }}"}}],
            },
        },
        session_factory=env.factory,
        artifact_store=env.store,
        owner_email=OWNER,
        conversation_id=child.conversation_id,
        agent_id=BROOK,
    )
    row = await write_deliverable_document(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=actor,
        turn_id="child-turn",
        step_run_id=None,
        authoring=authoring,
    )
    return row.deliverable_id, child.conversation_id


@BACKENDS
async def test_a_managed_output_watches_like_any_document_of_its_owner(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with viewer(tmp_path, backend, monkeypatch) as live:
        document, child = await managed_output(live.env)
        controller, unrelated = live.env.conversations[ATLAS], live.env.conversations[CEDAR]

        # The owner's document opens in every view, whichever chat wrote it; the watch and
        # /data agree for every scope, and another person still gets nothing.
        for scope in (controller, child, None, unrelated):
            assert await live.outcome(OWNER, document, scope) == (document, READABLE)
        assert await live.outcome(OTHER, document, controller) == (None, REFUSED)
