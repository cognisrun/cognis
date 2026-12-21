"""Links to Cognis apps and documents: chat chips, channel text and public link previews."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from cognis.api.authentication import AuthenticatedUser
from cognis.api.routes.link_previews import router as link_previews_router
from cognis.channels.delivery import ChannelDeliveryService
from cognis.core.events import EventBus
from cognis.core.link_previews import document_page_head
from cognis.core.packages.service import PackageService
from cognis.models.channel import ChannelCapabilities, OutboundMessage
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    DeliverableRow,
    DocumentDraftRow,
    WorkflowRow,
)
from cognis.store.queries import (
    create_conversation,
    create_managed_conversation_link,
    create_project,
    create_project_grant,
    create_schedule,
    create_session,
    create_step_run,
    create_task,
)
from tests.unit.package_env import (
    ATLAS,
    BROOK,
    OTHER,
    OWNER,
    VIEWER,
    PackageEnv,
    package_env,
)
from tests.unit.test_journal_package import ledger_of, make_service
from tests.unit.test_project_apps import OUTSIDER, configure_in_project, seed_project

pytestmark = pytest.mark.asyncio

BASE = "https://cognis.example.org"


async def add_document(env: PackageEnv, title: str, *, status: str = "delivered") -> str:
    """A plain Markdown document of the owner, outside any app."""
    document_id = f"dlv_{uuid.uuid4().hex}"
    async with env.factory() as db:
        db.add(
            DeliverableRow(
                deliverable_id=document_id,
                owner_email=OWNER,
                title=title,
                format="markdown",
                storage_object_id=document_id,
                content_mime="text/markdown",
                content_hash="stored",
                status=status,
            )
        )
        await db.commit()
    return document_id


def link_app(env: PackageEnv, service: PackageService, email: dict[str, str]) -> FastAPI:
    app = FastAPI()
    app.include_router(link_previews_router)
    app.state.session_factory = env.factory
    app.state.package_service = service
    app.state.config = type("Config", (), {"public_base_url": BASE})()

    @app.middleware("http")
    async def authenticate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.user = AuthenticatedUser(email["current"], "user")
        return await call_next(request)

    return app


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_links_show_the_app_or_document_the_reader_may_open(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)
        dashboard = (await ledger_of(env, configuration))["dashboard"]
        notes = await add_document(env, "Release notes")
        deleted = await add_document(env, "Gone", status="deleted")
        email = {"current": OWNER}
        links = [
            f"/d/{dashboard}?from=apps",
            f"{BASE}/d/{dashboard}",
            f"/apps/{configuration}",
            f"/library/deliverable/{notes}",
            f"/d/{deleted}",
            "https://example.com/d/not-ours",
        ]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=link_app(env, service, email)),
            base_url="http://test",
        ) as client:

            async def resolve() -> list[dict[str, Any]]:
                response = await client.post("/api/v1/link-previews", json={"links": links})
                assert response.status_code == 200
                return list(response.json()["items"])

            app_doc, absolute, app_page, plain, gone = await resolve()
            # The external URL is not a Cognis link, so it gets no item at all.
            assert [item["link"] for item in (app_doc, absolute, app_page, plain, gone)] == links[
                :5
            ]
            for item in (app_doc, absolute):
                assert (item["available"], item["kind"]) == (True, "app")
                assert item["app"]["title"] == "Journal"
                assert item["app"]["configuration_id"] == configuration
                assert item["app"]["icon_url"].endswith("/media/media/icon.svg")
                assert item["open_href"] == f"/d/{dashboard}"
                assert item["document"]["lineage_id"] == dashboard
            assert (app_page["kind"], app_page["document"]) == ("app", None)
            assert app_page["open_href"] == f"/d/{dashboard}"
            assert (plain["kind"], plain["app"], plain["document"]["title"]) == (
                "document",
                None,
                "Release notes",
            )
            assert plain["open_href"] == f"/d/{notes}"
            assert gone == unavailable(f"/d/{deleted}")

            # A project member reads the project's app, but not the owner's private document.
            email["current"] = OTHER
            app_doc, _absolute, app_page, plain, _gone = await resolve()
            assert (app_doc["kind"], app_page["kind"], plain["available"]) == ("app", "app", False)
            # Someone outside the project sees every target as unavailable.
            email["current"] = OUTSIDER
            assert {item["available"] for item in await resolve()} == {False}


def _hex(n: int = 32) -> str:
    return uuid.uuid4().hex[:n]


async def seed_objects(env: PackageEnv) -> dict[str, str]:
    """One of each kind of object Alice's agents write about, by kind."""
    ids = {
        "project": f"proj_{_hex()}",
        "conversation": f"conv_{_hex()}",
        "private": f"conv_{_hex()}",
        "work": f"conv_{_hex()}",
        "main": f"conv_{_hex()}",
        "managed": f"mconv_{_hex(24)}",
        "session": f"sess_{_hex()}",
        "task": f"task_{_hex()}",
        "fired": f"task_sched_{_hex()}",
        "schedule": f"sched_{_hex()}",
        "step_run": f"sr_{_hex()}",
        "workflow": f"wf_{_hex(12)}",
        "draft": f"drf_{_hex()}",
        "artifact": f"att_{_hex()}",
        "trashed_revision": f"art_{_hex()}",
        "expired_revision": f"art_{_hex()}",
        "older_revision": f"art_{_hex()}",
    }
    older_head = f"art_{_hex()}"
    async with env.factory() as db:
        agent = await db.get(Agent, ATLAS)
        assert agent is not None
        agent.display_name = "LaForge"
        await create_project(db, owner_email=OWNER, name="Launch", project_id=ids["project"])
        await create_project_grant(
            db,
            project_id=ids["project"],
            granted_by=OWNER,
            grantee_user_email=OTHER,
            permission="member",
        )
        planning = await create_conversation(
            db,
            OWNER,
            ATLAS,
            "web",
            title="Release planning",
            conversation_id=ids["conversation"],
            project_id=ids["project"],
        )
        planning.icon = "lucide:rocket"
        main = await create_conversation(
            db,
            OWNER,
            ATLAS,
            "web",
            title="Main",
            context_data={"kind": "agent_direct"},
            conversation_id=ids["main"],
        )
        main.icon = "lucide:house"
        await create_conversation(
            db,
            OWNER,
            ATLAS,
            "web",
            title="Salary review",
            conversation_id=ids["private"],
            project_id=ids["project"],
            visibility="private",
        )
        work = await create_conversation(
            db, OWNER, BROOK, "agent_work", title="Round 3", conversation_id=ids["work"]
        )
        work.icon = "lucide:flask-conical"
        await create_session(db, ids["work"], OWNER, BROOK, session_id=ids["session"])
        await create_managed_conversation_link(
            db,
            link_id=ids["managed"],
            user_email=OWNER,
            controller_agent_id=ATLAS,
            controller_conversation_id=ids["conversation"],
            controller_session_id=f"sess_{_hex()}",
            target_agent_id=BROOK,
            target_conversation_id=ids["work"],
            target_session_id=ids["session"],
            title="Round 3 branch",
            # The link row still says the last turn completed; the scheduler knows better.
            turn_state="completed",
        )
        for task_id, title, status in (
            (ids["task"], "Weekly report", "failed"),
            (ids["fired"], "Morning brief", "completed"),
        ):
            await create_task(
                db,
                task_id=task_id,
                created_by=OWNER,
                agent_id=ATLAS,
                title=title,
                status=status,
                project_id=ids["project"],
            )
        await create_step_run(
            db,
            step_run_id=ids["step_run"],
            task_id=ids["task"],
            step_name="Collect numbers",
            step_type="agent",
            agent_id=ATLAS,
            status="failed",
        )
        await create_schedule(
            db,
            schedule_id=ids["schedule"],
            name="Morning brief",
            cron_expr="0 8 * * *",
            timezone="Europe/Prague",
            agent_id=ATLAS,
            task_template={"title": "Morning brief"},
            next_fire_at=datetime(2026, 12, 18, 7, 0, tzinfo=UTC),
            created_by=OWNER,
        )
        db.add(
            WorkflowRow(
                workflow_id=ids["workflow"],
                name="Review loop",
                version=1,
                definition={},
                owner_email=OWNER,
            )
        )
        db.add(
            DocumentDraftRow(
                draft_id=ids["draft"],
                kind="artifact",
                owner_email=OWNER,
                agent_id=ATLAS,
                conversation_id=ids["conversation"],
                filename="mockup.html",
                mime_type="text/html",
                content=b"<p>draft</p>",
                version=1,
                updated_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        db.add(
            ArtifactRecordRow(
                artifact_id=ids["artifact"],
                namespace="artifacts",
                object_id=ids["artifact"],
                owner_email=OWNER,
                filename="notes.txt",
                kind="file",
                mime_type="text/plain",
                size_bytes=4,
                purpose="attachment",
                status="attached",
            )
        )
        # Documents whose first revision is in Trash, expired or simply older, while the
        # second is readable.
        expired = datetime.now(UTC) - timedelta(hours=1)
        for lineage, revision, artifact_id, status, expires_at in (
            (ids["trashed_revision"], 1, ids["trashed_revision"], "trashed", None),
            (ids["trashed_revision"], 2, f"art_{_hex()}", "saved", None),
            (ids["expired_revision"], 1, ids["expired_revision"], "saved", expired),
            (ids["expired_revision"], 2, f"art_{_hex()}", "saved", None),
            (ids["older_revision"], 1, ids["older_revision"], "saved", None),
            (ids["older_revision"], 2, older_head, "saved", None),
        ):
            db.add(
                ArtifactRecordRow(
                    artifact_id=artifact_id,
                    lineage_id=lineage,
                    revision=revision,
                    expires_at=expires_at,
                    namespace="artifacts",
                    object_id=artifact_id,
                    owner_email=OWNER,
                    filename="plan.md",
                    kind="file",
                    mime_type="text/markdown",
                    size_bytes=4,
                    purpose="user_upload",
                    status=status,
                )
            )
        await db.commit()
    ids["older_head"] = older_head
    return ids


def unavailable(link: str) -> dict[str, Any]:
    return {
        "link": link,
        "available": False,
        "kind": None,
        "open_href": None,
        "app": None,
        "document": None,
        "object": None,
    }


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_bare_ids_resolve_each_kind_as_the_reader_may_see_it(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        ids = await seed_objects(env)
        notes = await add_document(env, "Release notes")
        email = {"current": OWNER}
        named = [*ids.values(), notes]
        app = link_app(env, await make_service(env), email)

        class Scheduler:
            """The worker's chat has a turn running somewhere in the cluster."""

            async def durable_running_turn_states(
                self, conversation_ids: list[str], *, session: Any = None
            ) -> dict[str, dict[str, Any]]:
                return {
                    conversation_id: {"turn_id": "turn_live", "status": "waiting"}
                    for conversation_id in conversation_ids
                    if conversation_id == ids["work"]
                }

        app.state.turn_scheduler = Scheduler()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            async def resolve(links: list[str]) -> dict[str, dict[str, Any]]:
                response = await client.post("/api/v1/link-previews", json={"links": links})
                assert response.status_code == 200
                return {item["link"]: item for item in response.json()["items"]}

            items = await resolve(named)
            # A draft is readable only by the agent writing it, and a revision in Trash does
            # not answer for its readable sibling: both look like IDs that do not exist.
            hidden = [ids["draft"], ids["trashed_revision"], ids["expired_revision"]]
            assert [items[ref] for ref in hidden] == [unavailable(ref) for ref in hidden]
            assert all(items[ref]["available"] for ref in named if ref not in hidden)

            def shown(key: str) -> tuple[Any, ...]:
                item = items[ids[key]]
                found = item["object"]
                agent = (found["agent"] or {}).get("name")
                return item["kind"], found["title"], found["status"], agent, item["open_href"]

            assert shown("conversation") == (
                "conversation",
                "Release planning",
                None,
                "LaForge",
                f"/chat/{ids['conversation']}",
            )
            # The worker's chat waits on a provider retry; its managed link only knows a turn is on.
            assert shown("work")[2] == "waiting"

            def topic(key: str) -> tuple[Any, ...]:
                found = items[ids[key]]["object"]
                return found["icon"], found["agent_main_chat"]

            # Chats show their topic icon; an agent's main chat has no topic, only the agent.
            assert topic("conversation") == ("lucide:rocket", False)
            assert topic("managed") == ("lucide:flask-conical", False)
            assert topic("main") == (None, True)
            assert shown("main")[1] == "LaForge"
            assert topic("task") == (None, False)
            # A managed conversation opens its target, with its own title and live turn.
            assert shown("managed") == (
                "managed_conversation",
                "Round 3 branch",
                "running",
                BROOK,
                f"/chat/{ids['work']}",
            )
            assert shown("session")[::2] == ("session", "active", f"/chat/{ids['work']}")
            assert shown("task") == (
                "task",
                "Weekly report",
                "failed",
                "LaForge",
                f"/tasks/{ids['task']}",
            )
            assert shown("fired")[:3] == ("task", "Morning brief", "completed")
            assert shown("schedule") == (
                "schedule",
                "Morning brief",
                None,
                "LaForge",
                f"/schedules/{ids['schedule']}",
            )
            schedule = items[ids["schedule"]]["object"]
            assert schedule["timezone"] == "Europe/Prague"
            # An explicit UTC instant on both databases, so every browser reads 08:00 in Prague.
            assert datetime.fromisoformat(schedule["next_run_at"]) == datetime(
                2026, 12, 18, 7, 0, tzinfo=UTC
            )
            assert shown("project") == (
                "project",
                "Launch",
                None,
                None,
                f"/projects/{ids['project']}",
            )
            assert shown("step_run") == (
                "step_run",
                "Collect numbers",
                "failed",
                "LaForge",
                f"/tasks/{ids['task']}",
            )
            assert items[ids["step_run"]]["object"]["parent_title"] == "Weekly report"
            # The workflows page cannot open one workflow, so its chip opens nothing.
            assert shown("workflow") == ("workflow", "Review loop", None, None, None)
            artifact = items[ids["artifact"]]
            assert (artifact["kind"], artifact["document"]["title"], artifact["open_href"]) == (
                "document",
                "notes.txt",
                f"/library/artifact/{ids['artifact']}",
            )
            assert items[notes]["document"]["title"] == "Release notes"
            # An older live revision still names its document and opens the current one.
            older = items[ids["older_revision"]]
            assert (older["document"]["id"], older["open_href"]) == (
                ids["older_head"],
                f"/d/{ids['older_head']}",
            )

            # A project member reads the project, its shared chat and task, nothing private.
            email["current"] = OTHER
            items = await resolve(named)
            readable = {key for key, ref in ids.items() if items[ref]["available"]}
            assert readable == {"project", "conversation", "task", "fired"}

            # Someone with no access gets exactly what an ID that does not exist gets.
            email["current"] = OUTSIDER
            missing = [
                ref[: ref.rindex("_") + 1] + "0" * len(ref.rsplit("_", 1)[1]) for ref in named
            ]
            items = await resolve(named + missing)
            assert [items[ref] for ref in named + missing] == [
                unavailable(ref) for ref in named + missing
            ]


async def test_only_whole_ids_resolve_and_a_batch_is_bounded(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        email = {"current": OWNER}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=link_app(env, await make_service(env), email)),
            base_url="http://test",
        ) as client:
            near_misses = [
                "conv_xyz",
                f"art_{_hex(31)}",
                f"art_{_hex()}0",
                f"ART_{_hex()}",
                f"mconv_{_hex()}",
                f"task_{_hex()}.",
            ]
            response = await client.post("/api/v1/link-previews", json={"links": near_misses})
            assert response.json() == {"items": []}
            many = [f"conv_{_hex()}" for _ in range(101)]
            assert (
                await client.post("/api/v1/link-previews", json={"links": many})
            ).status_code == 422
            response = await client.post("/api/v1/link-previews", json={"links": many[:100]})
            assert len(response.json()["items"]) == 100


class _Adapter:
    capabilities = ChannelCapabilities(supports_markdown=False, max_message_length=4000)

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_message(self, message: OutboundMessage) -> str:
        self.sent.append(message.content)
        return "msg-1"


async def test_channels_name_the_app_and_document_behind_a_link(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)
        dashboard = (await ledger_of(env, configuration))["dashboard"]
        notes = await add_document(env, "Release notes")
        deleted = await add_document(env, "Gone", status="deleted")
        adapter = _Adapter()

        class _Manager:
            _artifact_store = None

            def find_adapter_for_channel(self, *_args: str) -> tuple[object, object]:
                return adapter, object()

        delivery = ChannelDeliveryService(
            session_factory=env.factory,
            event_bus=EventBus(),
            channel_manager_ref=_Manager,
            public_base_url=BASE,
            package_service=service,
        )
        content = (
            f"Morning edition: [Ranní vydání · 16. 12.](/d/{dashboard}?from=apps)\n"
            f"Notes: {BASE}/library/deliverable/{notes}\n"
            f"Old: /d/{deleted}\n"
            f"Code stays: `/d/{notes}`\n"
            "Elsewhere: https://example.com/page"
        )

        async def send(reader: str) -> str:
            adapter.sent.clear()
            status = await delivery._send_to_route(  # noqa: SLF001
                channel_type="signal",
                account_id="acct-1",
                chat_id="chat-1",
                thread_id=None,
                content=content,
                link_reader_email=reader,
            )
            assert status == "sent"
            (sent,) = adapter.sent
            return sent

        assert await send(OWNER) == (
            f"Morning edition: Journal — Ranní vydání · 16. 12.: {BASE}/d/{dashboard}?from=apps\n"
            f"Notes: Release notes: {BASE}/library/deliverable/{notes}\n"
            f"Old: /d/{deleted}\n"
            f"Code stays: `/d/{notes}`\n"
            "Elsewhere: https://example.com/page"
        )
        # Someone who cannot read the targets gets the text as written.
        assert await send(OUTSIDER) == content


async def test_a_public_preview_shows_only_the_app_name_and_icon(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)
        dashboard = (await ledger_of(env, configuration))["dashboard"]
        notes = await add_document(env, "Private salary review")
        async with env.factory() as db:
            row = await db.get(DeliverableRow, dashboard)
            assert row is not None
            row.title = "Evening edition for Alice"
            await db.commit()

        head = await document_page_head(env.factory, service, f"/d/{dashboard}", BASE)
        assert head is not None
        assert '<meta property="og:title" content="Journal">' in head
        assert (
            f'<meta property="og:image" content="{BASE}/api/v1/public/link-previews/{dashboard}/icon.png">'
            in (head)
        )
        # Nothing the reader would need a session for: no document title, project or owner.
        for private in ("Evening edition", "Marketing", OWNER, VIEWER):
            assert private not in head
        # A document outside an app, an unknown one and other pages keep the plain page.
        assert await document_page_head(env.factory, service, f"/d/{notes}", BASE) is None
        assert (
            await document_page_head(env.factory, service, f"/d/dlv_{uuid.uuid4().hex}", BASE)
            is None
        )
        assert await document_page_head(env.factory, service, "/apps", BASE) is None

        # The preview image is the package's icon as a PNG, served without a session.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=link_app(env, service, {"current": ""})),
            base_url="http://test",
        ) as client:
            icon = await client.get(f"/api/v1/public/link-previews/{dashboard}/icon.png")
            assert icon.status_code == 200
            assert icon.headers["content-type"] == "image/png"
            assert icon.content.startswith(b"\x89PNG\r\n\x1a\n")
            assert (
                await client.get(f"/api/v1/public/link-previews/{notes}/icon.png")
            ).status_code == 404
