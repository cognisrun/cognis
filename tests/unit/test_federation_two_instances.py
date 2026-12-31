"""Two complete applications that federate over real TLS connections."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from PIL import Image
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

import cognis.api.app as app_module
import cognis.core.federation.service as service_module
from cognis.core.federation.access import SharedResource, SharedType
from cognis.core.federation.events import EventKind, ResourceMetadata, ResourceType
from cognis.core.federation.identity import (
    InstanceOrigin,
    canonicalize_origin,
    parse_handle,
)
from cognis.core.federation.instances import ensure_instance
from cognis.core.federation.intake import RemoteChange
from cognis.core.federation.key_rotation import KeyRotator
from cognis.core.federation.key_source import RemoteKeySource
from cognis.core.federation.outbox import OutboundEvent, enqueue_events
from cognis.core.federation.package_api import ARCHIVE_TARGET, PACKAGES_PATH
from cognis.core.federation.sharing import FederationSharing
from cognis.core.federation.tokens import (
    INSTANCE_SUBJECT,
    RequestSigner,
    RequestVerifier,
)
from cognis.core.federation.webfinger import WEBFINGER_PATH
from cognis.core.packages.federated_release import federated_package_id
from cognis.core.system_management import handle_system_management_tool
from cognis.http_keepalive import SERVER_KEEPALIVE_SECONDS
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationGrantRow,
    FederationInboundItemRow,
    FederationInstanceRow,
    FederationOutboxRow,
)
from cognis.store.models import InboxNotificationRow, PackageVersionRow, Schedule, Setting
from cognis.store.queries import (
    create_agent,
    create_project,
    create_user,
    disable_user,
    enable_user,
    update_user,
)
from tests.unit.federation_env import postgres_url
from tests.unit.instance_package_fixtures import PACKAGE_ID, notes_release
from tests.unit.test_federation_transport import Authority
from tests.unit.test_package_instances import publish_personal

ADMIN = "admin@example.com"
# The last one is a person's own domain, which is no instance.
HOSTS = ("a.example.org", "b.example.org", "c.example.org", "k.example.org", "example.org")
USE_PATH = "/federation/v1/projects/{grant_id}"
# What an application reads from the environment.
_CONFIGURES = ("COGNIS_", "DATABASE_URL")


class Application:
    """One Cognis instance with one person.

    What it shares in these stories is a project, which the other person reads.
    With several ``replicas``, that many controllers have the same database and address, and
    ``serves`` decides which of them gets a request.
    """

    def __init__(
        self,
        name: str,
        person: str,
        authority: Authority,
        environment: Any,
        *,
        beside: Application | None = None,
        replicas: int = 1,
    ) -> None:
        """``beside`` makes it another controller of that instance, in the same environment."""
        self.person = person
        self._beside = beside
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._socket.getsockname()[1]
        host = f"{name}.example.org"
        self.origin = (
            beside.origin if beside else canonicalize_origin(f"https://{host}:{self.port}")
        )
        environment.setenv("COGNIS_PUBLIC_BASE_URL", self.origin)
        self._environment = environment
        self._variables = {
            name: value for name, value in os.environ.items() if name.startswith(_CONFIGURES)
        }
        self.replicas = []
        for number in range(replicas):
            if replicas > 1:
                environment.setenv("COGNIS_CONTROLLER_ID", f"{name}-{number}")
            app = app_module.create_app()
            self.replicas.append(app)
        self.app = self.replicas[0]
        self.serves: Callable[[Any], int] = lambda scope: 0
        certificate = str(authority.issue(host))
        self._config = uvicorn.Config(
            self._serve,
            interface="asgi3",
            log_config=None,
            ssl_certfile=certificate,
            ssl_keyfile=certificate,
            # As `cognis serve`. With uvicorn's 5 s another instance would use a connection
            # again just when this one closes it, and lose the request.
            timeout_keep_alive=SERVER_KEEPALIVE_SECONDS,
        )
        self.versions: dict[str, int] = {}
        self.received: list[tuple[InstanceOrigin, str, int, str | None]] = []

    async def _serve(self, scope: Any, receive: Any, send: Any) -> None:
        """Pass a request to a replica. The first one starts and stops with the server."""
        number = 0 if scope["type"] == "lifespan" else self.serves(scope)
        await self.replicas[number](scope, receive, send)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        async with self._first_running(), AsyncExitStack() as stack:
            for app in self.replicas[1:]:
                await stack.enter_async_context(app.router.lifespan_context(app))
            yield

    @asynccontextmanager
    async def _first_running(self) -> AsyncIterator[None]:
        await self._start()
        try:
            if self._beside is None:
                async with self.app.state.session_factory() as session:
                    await create_user(session, ADMIN, "Admin", "!", role="admin")
                    await create_user(session, self.email, self.person, "!")
                    await update_user(session, self.email, username=self.person)
                    await session.commit()
            yield
        finally:
            await self._stop()

    async def _start(self) -> None:
        self._server = uvicorn.Server(self._config)
        self._serving = asyncio.create_task(self._server.serve(sockets=[self._socket]))
        async with asyncio.timeout(120):
            while not self._server.started:
                assert not self._serving.done(), "the application did not start"
                await asyncio.sleep(0.05)

    async def _stop(self) -> None:
        self._server.should_exit = True
        await self._serving

    async def restart(self, meanwhile: Callable[[], Awaitable[None]]) -> None:
        """Stop like ``cognis serve`` for a new version, and start again with the same data.

        ``meanwhile`` happens while nobody answers at its address.
        """
        [app] = self.replicas
        app.state.shutdown_coordinator._drain_timeout_seconds = 0.5
        await app.state.shutdown_coordinator.drain()
        await app.state.federation.runtime.client.aclose()
        await self._stop()
        await meanwhile()
        for name, value in self._variables.items():
            self._environment.setenv(name, value)
        self.app = app_module.create_app()
        self.replicas = [self.app]
        self._socket = socket.create_server(("127.0.0.1", self.port))
        await self._start()

    @property
    def email(self) -> str:
        return f"{self.person}@example.com"

    @property
    def federation(self) -> Any:
        return self.app.state.federation

    @property
    def sharing(self) -> FederationSharing:
        return self.app.state.federation_sharing

    @property
    def handle(self) -> str:
        return f"@{self.person}@{self.origin.removeprefix('https://')}"

    def watch_events(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Let chats be only versions, to watch the events themselves."""
        monkeypatch.setitem(self.federation._readers, ResourceType.CHANNEL, self._read)
        monkeypatch.setitem(self.federation._handlers, ResourceType.CHANNEL, self._handle)

    async def _read(self, origin: InstanceOrigin, username: str, resource_id: str) -> Any:
        if resource_id not in self.versions:
            return None
        return ResourceMetadata(
            status="active",
            version=self.versions[resource_id],
            kind="document",
            title=f"Shared with {username}",
            owner_handle=self.handle,
            owner_name=self.person,
            capabilities=[],
        )

    async def _handle(self, change: RemoteChange) -> None:
        assert change.resource is not None
        assert change.resource.title == f"Shared with {self.person}"
        self.received.append(
            (change.origin, change.resource_id, change.resource.version, change.recipient_email)
        )

    async def share(self, other: Application, resource_id: str) -> None:
        """Change a chat that the person on the other instance can see."""
        self.versions[resource_id] = self.versions.get(resource_id, 0) + 1
        async with self.app.state.session_factory() as session:
            event = OutboundEvent(
                instance_id=await ensure_instance(session, other.origin),
                kind=EventKind.RESOURCE_UPDATED,
                resource_type=ResourceType.CHANNEL,
                resource_id=resource_id,
                recipient=other.person,
                version=self.versions[resource_id],
            )
            await enqueue_events(session, [event])
            await session.commit()

    async def ask(self, method: str, path: str, **options: Any) -> Any:
        """Use this instance's API for federation as its person."""
        return await self.api(method, f"/api/v1/federation{path}", **options)

    async def api(self, method: str, path: str, **options: Any) -> Any:
        response = await self.send(method, path, **options)
        assert response.status_code == 200, response.text
        return response.json()

    async def send(self, method: str, path: str, **options: Any) -> httpx.Response:
        """Send a request to this instance's API as its person."""
        token = self.app.state.auth_provider.sign_access_token(self.email, None, "user")
        async with httpx.AsyncClient(
            verify=False,
            base_url=f"https://127.0.0.1:{self.port}",
            headers={"Authorization": f"Bearer {token}"},
        ) as browser:
            return await browser.request(method, path, **options)

    async def share_project(self, project: SharedResource, other: Application) -> str:
        """Share a project with the other person, found by the exact handle."""
        found = await self.ask("GET", "/people", params={"query": other.handle})
        [person] = found["people"]
        return await self.share_with(project, person["target_ref"])

    async def share_with(self, project: SharedResource, target_ref: str) -> str:
        async with self.app.state.session_factory() as session:
            grant = await self.sharing.grants.create(
                session,
                owner_email=self.email,
                resource=project,
                target_ref=target_ref,
                capabilities=["member"],
            )
            await session.commit()
        return grant.grant_id

    async def grant_status(self, grant_id: str) -> str:
        async with self.app.state.session_factory() as session:
            grant = await session.get(FederationGrantRow, grant_id)
        assert grant is not None
        return grant.status

    async def items(self) -> dict[str, str]:
        """The person's items by the grant that each is about."""
        async with self.app.state.session_factory() as session:
            rows = await session.scalars(select(FederationInboundItemRow))
            return {row.remote_id: row.status for row in rows}

    async def item(self, grant_id: str) -> str:
        async with self.app.state.session_factory() as session:
            item_id = await session.scalar(
                select(FederationInboundItemRow.item_id).where(
                    FederationInboundItemRow.remote_id == grant_id
                )
            )
        assert item_id is not None
        return item_id

    async def use(self, other: Application, grant_id: str) -> int:
        """Use what the other person shared, whatever this side believes about it."""
        client = self.federation.runtime.client
        answer = await client.request(
            other.origin,
            "GET",
            USE_PATH.format(grant_id=grant_id),
            subject=parse_handle(self.handle),
            max_response_bytes=64 * 1024,
        )
        return answer.status

    async def manage(self, action: str, **arguments: Any) -> Any:
        result = await handle_system_management_tool(
            name="manage_federation",
            arguments={"action": action, **arguments},
            deps=self.app.state.tool_router.system_management,
            access=RuntimeAccessContext(
                user_email=ADMIN, agent_id="primary", agent_owner_email=ADMIN
            ),
        )
        assert not result.is_error, result.output
        return json.loads(result.output)

    def stop(self) -> None:
        """Stop answering. Its connections end when the other side hangs up."""
        self._server.should_exit = True

    async def publish(self, tmp_path: Path, version: str, **release: Any) -> None:
        """Publish a version of the person's notes app for everyone here."""
        env: Any = SimpleNamespace(
            factory=self.app.state.session_factory, store=self.app.state.artifact_store
        )
        data = notes_release(tmp_path, version, **release)
        await publish_personal(env, data, owner=self.email)

    async def store(self) -> Any:
        """The Store as the person sees it, after the other instances were asked again."""
        await self.app.state.package_service.store.instances.refresh()
        return await self.api("GET", "/api/v1/store/catalog")

    async def offered(self) -> list[Any]:
        """What the Store shows from other instances."""
        return [item for item in (await self.store())["listings"] if item["source"] == "federated"]

    async def refusal(self, method: str, path: str, **options: Any) -> tuple[int, str]:
        response = await self.send(method, path, **options)
        return response.status_code, response.json()["error"]["code"]

    async def releases_from_elsewhere(self) -> list[tuple[str, str]]:
        async with self.app.state.session_factory() as session:
            rows = await session.scalars(
                select(PackageVersionRow).where(PackageVersionRow.source == "federated")
            )
            return [(row.package_id, row.version) for row in rows]

    async def schedules(self) -> list[str]:
        async with self.app.state.session_factory() as session:
            return list(await session.scalars(select(Schedule.name)))

    async def allow_many_requests(self) -> None:
        async with self.app.state.session_factory() as session:
            for limit in ("inbound", "principal"):
                key = f"federation.{limit}_requests_per_minute"
                await session.merge(Setting(key=key, category="federation", value=1_000_000))
            await session.commit()

    async def waiting(self) -> int:
        async with self.app.state.session_factory() as session:
            return await session.scalar(select(func.count()).select_from(FederationOutboxRow)) or 0

    async def last_error(self) -> str | None:
        async with self.app.state.session_factory() as session:
            return await session.scalar(select(FederationInstanceRow.last_error))


class Domain:
    """A plain web server on somebody's own domain. ``serve`` answers its WebFinger path."""

    def __init__(self, authority: Authority) -> None:
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.host = f"example.org:{self._socket.getsockname()[1]}"
        self.asked: list[str] = []
        self.serve: Callable[[Request], Any] = self.nothing
        certificate = str(authority.issue("example.org"))
        self._server = uvicorn.Server(
            uvicorn.Config(
                self._app,
                interface="asgi3",
                lifespan="off",
                log_config=None,
                ssl_certfile=certificate,
                ssl_keyfile=certificate,
            )
        )

    async def _app(self, scope: Any, receive: Any, send: Any) -> None:
        assert scope["type"] == "http"
        request = Request(scope, receive)
        self.asked.append(request.url.path)
        webfinger = request.url.path == WEBFINGER_PATH
        response = await (self.serve if webfinger else self.nothing)(request)
        await response(scope, receive, send)

    @staticmethod
    async def nothing(request: Request) -> Response:
        return Response(status_code=404)

    @staticmethod
    def file(content: Any) -> Callable[[Request], Any]:
        """Serve one small file, whoever is asked for."""

        async def serve(request: Request) -> Response:
            return JSONResponse(content)

        return serve

    @staticmethod
    def forward(target: str) -> Callable[[Request], Any]:
        """Pass the request on, as a reverse proxy does."""
        url = httpx.URL(target)

        async def serve(request: Request) -> Response:
            async with httpx.AsyncClient(verify=False) as proxy:
                answer = await proxy.get(
                    f"https://127.0.0.1:{url.port}{url.path}?{request.url.query}"
                )
            return Response(
                answer.content, answer.status_code, media_type=answer.headers["content-type"]
            )

        return serve

    @staticmethod
    def redirect(target: str) -> Callable[[Request], Any]:
        async def serve(request: Request) -> Response:
            return RedirectResponse(f"{target}?{request.url.query}")

        return serve

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        task = asyncio.create_task(self._server.serve(sockets=[self._socket]))
        try:
            async with asyncio.timeout(30):
                while not self._server.started:
                    assert not task.done(), "the web server did not start"
                    await asyncio.sleep(0.05)
            yield
        finally:
            self._server.should_exit = True
            await task


async def eventually(condition: Callable[[], Any]) -> None:
    # Far below the 30 seconds after which a worker looks again on its own.
    async with asyncio.timeout(15):
        while True:
            result = condition()
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return
            await asyncio.sleep(0.05)


@asynccontextmanager
async def private_database() -> AsyncIterator[str]:
    admin = create_async_engine(postgres_url(), isolation_level="AUTOCOMMIT")
    name = f"federation_{uuid.uuid4().hex}"
    async with admin.connect() as connection:
        await connection.execute(text(f"CREATE DATABASE {name}"))
    try:
        yield make_url(postgres_url()).set(database=name).render_as_string(hide_password=False)
    finally:
        async with admin.connect() as connection:
            await connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        await admin.dispose()


class Clock:
    """The time that both instances have, which a test can move forward."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ahead = 0.0
        for part, clocks in (
            (RequestSigner, {"clock": self.time}),
            (RequestVerifier, {"clock": self.time}),
            (RemoteKeySource, {"clock": self.time, "monotonic": self.monotonic}),
            (KeyRotator, {"clock": self.time}),
        ):
            monkeypatch.setattr(service_module, part.__name__, partial(part, **clocks))

    def time(self) -> float:
        return time.time() + self.ahead

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
def authority(tmp_path: Path) -> Authority:
    return Authority(tmp_path)


@pytest.fixture
async def domain(authority: Authority) -> AsyncIterator[Domain]:
    opened = Domain(authority)
    async with opened.running():
        yield opened


def trust(monkeypatch: pytest.MonkeyPatch, authority: Authority) -> None:
    """Let applications of this process meet on the loopback address, and nothing else."""
    monkeypatch.setenv("COGNIS_INTARIS_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("COGNIS_MNEMORY_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("COGNIS_FEDERATION_CA_FILE", str(authority.path))
    monkeypatch.setenv(
        "COGNIS_FEDERATION_PRIVATE_DESTINATIONS", ",".join(f"{h}=127.0.0.0/8" for h in HOSTS)
    )
    resolve = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *args, **kwargs: resolve(
            "127.0.0.1" if host in HOSTS else host, *args, **kwargs
        ),
    )


@asynccontextmanager
async def two_instances(
    backend: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authority: Authority,
    *,
    replicas: int = 1,
) -> AsyncIterator[tuple[Application, Application]]:
    """Run alice's instance and bob's, each with that many controllers."""
    async with instances(
        backend, tmp_path, monkeypatch, authority, a="alice", b="bob", replicas=replicas
    ) as (a, b):
        yield a, b


@asynccontextmanager
async def instances(
    backend: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authority: Authority,
    *,
    replicas: int = 1,
    **people: str,
) -> AsyncIterator[list[Application]]:
    """Run an instance for each of these people, by its name."""
    trust(monkeypatch, authority)
    async with AsyncExitStack() as stack:
        applications = []
        for name, person in people.items():
            monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / name))
            if backend == "postgres":
                url = await stack.enter_async_context(private_database())
                monkeypatch.setenv("DATABASE_URL", url)
            applications.append(
                Application(name, person, authority, monkeypatch, replicas=replicas)
            )
        for application in applications:
            await stack.enter_async_context(application.running())
        yield applications
        # Hang up first: a server waits 30 seconds for an idle TLS peer to do so.
        for application in applications:
            for app in application.replicas:
                await app.state.federation.runtime.client.aclose()


@pytest.fixture
async def pair(
    backend: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
    authority: Authority,
) -> AsyncIterator[tuple[Application, Application]]:
    async with two_instances(backend, tmp_path, monkeypatch, authority) as applications:
        yield applications


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_two_applications_exchange_events_and_follow_their_policies(
    pair: tuple[Application, Application], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = pair
    for application in pair:
        application.watch_events(monkeypatch)
    # Both ways, each instance meeting the other for the first time.
    await a.share(b, "plan")
    await eventually(lambda: b.received)
    assert b.received == [(a.origin, "plan", 1, "bob@example.com")]
    await b.share(a, "budget")
    await eventually(lambda: a.received)
    assert a.received == [(b.origin, "budget", 1, "alice@example.com")]
    await eventually(a_and_b_are_idle := idle(a, b))

    # A turns federation off: it neither receives nor sends, and B keeps its event.
    await a.manage("set_mode", mode="off")
    async with httpx.AsyncClient(verify=False) as browser:
        port = a.origin.rpartition(":")[2]
        discovery = f"https://127.0.0.1:{port}/.well-known/cognis-federation"
        assert (await browser.get(discovery)).status_code == 404
        await b.share(a, "budget")
        await a.share(b, "plan")
        await eventually(lambda: failed_with(b, "http_404"))
        assert (len(a.received), len(b.received)) == (1, 1)
        assert (await a.waiting(), await b.waiting()) == (1, 1)

        await a.manage("set_mode", mode="open")
        assert (await browser.get(discovery)).status_code == 200
    await a.manage("retry_delivery", origin=b.origin)
    await b.manage("retry_delivery", origin=a.origin)
    await eventually(lambda: len(a.received) == len(b.received) == 2)
    assert a.received[1][1:3] == ("budget", 2)
    assert b.received[1][1:3] == ("plan", 2)
    await eventually(a_and_b_are_idle)

    # A blocks B, and B learns no more than that it was refused.
    await a.manage("block", origin=b.origin)
    await b.share(a, "budget")
    await b.share(a, "budget")
    await a.share(b, "plan")
    await eventually(lambda: failed_with(b, "http_401"))
    assert (len(a.received), len(b.received)) == (2, 2)

    await a.manage("unblock", origin=b.origin)
    await a.manage("retry_delivery", origin=b.origin)
    await b.manage("retry_delivery", origin=a.origin)
    await eventually(lambda: a.received[-1][2] == 4 and b.received[-1][2] == 3)
    await eventually(a_and_b_are_idle)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_people_on_two_applications_share_and_stop_sharing(
    pair: tuple[Application, Application],
) -> None:
    a, b = pair
    picture = BytesIO()
    Image.new("RGB", (800, 400), "teal").save(picture, "PNG")
    image_id = a.app.state.artifact_store.generate_id("img")
    await a.app.state.artifact_store.async_save(
        "avatars", image_id, "image", picture.getvalue(), "image/png", owner_email=a.email
    )
    async with a.app.state.session_factory() as session:
        await update_user(session, a.email, name="Alice Example", avatar_image_id=image_id)
        row = await create_project(session, owner_email=a.email, name="Garden")
        await session.commit()
    garden = SharedResource(SharedType.PROJECT, row.project_id)

    # Share, receive, accept.
    first = await a.share_project(garden, b)
    await eventually(lambda: arrived(b, first, "pending"))
    [item] = (await b.ask("GET", "/items"))["items"]
    assert (item["kind"], item["title"], item["capabilities"]) == (
        "project",
        "Garden",
        ["member"],
    )
    assert (item["owner"]["handle"], item["owner"]["display_name"]) == (a.handle, "Alice Example")
    assert item["owner"]["avatar_url"] is None
    accepted = await b.ask("POST", f"/items/{item['item_id']}/accept")
    assert accepted["status"] == "accepted"
    assert accepted["owner"]["avatar_url"] is not None
    assert await b.use(a, first) == 200
    assert await a.use(b, first) == 404

    # Changes follow: what the grant allows, and what its owner is called.
    async with a.app.state.session_factory() as session:
        await a.sharing.grants.change(
            session, owner_email=a.email, grant_id=first, expected_version=1, capabilities=[]
        )
        await update_user(session, a.email, name="Alice Renamed")
        await session.commit()
    assert await b.use(a, first) == 404

    async def renamed() -> bool:
        [listed] = (await b.ask("GET", "/items"))["items"]
        return (listed["capabilities"], listed["owner"]["display_name"]) == ([], "Alice Renamed")

    await eventually(renamed)
    async with a.app.state.session_factory() as session:
        await a.sharing.grants.change(
            session,
            owner_email=a.email,
            grant_id=first,
            expected_version=2,
            capabilities=["viewer"],
        )
        await session.commit()
    assert await b.use(a, first) == 200

    async def changed_back() -> bool:
        [listed] = (await b.ask("GET", "/items"))["items"]
        return listed["capabilities"] == ["viewer"]

    # If B reads this change while A refuses it, it waits a minute before it asks A again.
    await eventually(changed_back)

    # Off, blocked and disabled each stop it at once, and give it back.
    async def account(change: Any, *arguments: Any) -> None:
        async with a.app.state.session_factory() as session:
            await change(session, a.email, *arguments)
            await session.commit()

    for stop, status, resume in (
        (a.manage("set_mode", mode="off"), 404, a.manage("set_mode", mode="open")),
        (a.manage("block", origin=b.origin), 401, a.manage("unblock", origin=b.origin)),
        (account(disable_user, ADMIN), 404, account(enable_user)),
    ):
        await stop
        assert await b.use(a, first) == status
        opened = await b.ask("GET", f"/items/{item['item_id']}")
        assert (opened["status"], opened["available"]) == ("accepted", False)
        await resume
        assert await b.use(a, first) == 200
    assert (await b.ask("GET", f"/items/{item['item_id']}"))["available"] is True

    # Decline: the owner is told, and nothing of it works any more.
    declined = await b.ask("POST", f"/items/{item['item_id']}/decline")
    assert declined["status"] == "declined"
    await eventually(lambda: ended(a, first, "declined"))
    assert await b.use(a, first) == 404
    async with a.app.state.session_factory() as session:
        [notice] = await session.scalars(
            select(InboxNotificationRow).where(InboxNotificationRow.user_email == a.email)
        )
    assert (notice.kind, b.handle in notice.body) == ("federation.share.declined", True)

    # Revoke: on the next request, and later on the other side's list.
    second = await a.share_project(garden, b)
    await eventually(lambda: arrived(b, second, "pending"))
    await b.ask("POST", f"/items/{await b.item(second)}/accept")
    assert await b.use(a, second) == 200
    async with a.app.state.session_factory() as session:
        await a.sharing.grants.revoke(session, owner_email=a.email, grant_id=second)
        await session.commit()
    assert await b.use(a, second) == 404
    await eventually(lambda: arrived(b, second, "revoked"))

    # While B is off it takes nothing in; afterwards what was sent meanwhile arrives.
    await b.manage("set_mode", mode="off")
    async with a.app.state.session_factory() as session:
        [bob] = await session.scalars(select(FederatedPrincipalRow))
    third = await a.share_with(garden, bob.principal_id)
    await eventually(lambda: failed_with(a, "http_404"))
    assert third not in await b.items()
    await b.manage("set_mode", mode="open")
    await a.manage("retry_delivery", origin=b.origin)
    await eventually(lambda: arrived(b, third, "pending"))

    # A personal block declines what waits and lets nothing else in. Alice sees a decline
    # for what bob had, and nothing at all for what comes later.
    block = await b.ask("POST", "/blocks", json={"target": a.handle})
    assert (await b.items())[third] == "declined"
    await eventually(lambda: ended(a, third, "declined"))
    fourth = await a.share_project(garden, b)
    await eventually(idle(a, b))
    await asyncio.sleep(0.5)
    assert fourth not in await b.items()
    assert await a.grant_status(fourth) == "active"
    assert [entry["block_id"] for entry in await b.ask("GET", "/blocks")] == [block["block_id"]]
    await b.ask("DELETE", f"/blocks/{block['block_id']}")
    assert await b.items() == {first: "declined", second: "revoked", third: "declined"}
    async with b.app.state.session_factory() as session:
        [alice] = await session.scalars(select(FederatedPrincipalRow))
    assert alice.username == "alice"


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_person_is_found_through_their_own_domain(
    domain: Domain, pair: tuple[Application, Application]
) -> None:
    a, b = pair
    short = f"@alice@{domain.host}"

    async def found() -> tuple[Any, list[tuple[str, str | None]]]:
        result = await b.ask("GET", "/people", params={"query": short})
        people = [(person["handle"], person["short_handle"]) for person in result["people"]]
        return result["lookup"], people

    saved = await a.api("PATCH", "/api/auth/me", json={"short_handle": short.upper()})
    assert saved["short_handle"] == short
    # The claim alone is nothing, for nobody.
    check = await a.ask("GET", "/short-handle")
    assert check["state"] == "not_found"
    assert await found() == ("not_found", [])

    # What alice is told to serve works, as a file and as a forwarded request.
    for serve in (domain.file(check["answer"]), domain.forward(check["forward_to"])):
        domain.serve = serve
        assert (await a.ask("GET", "/short-handle"))["state"] == "works"
        assert await found() == ("found", [(a.handle, short)])
        domain.serve = domain.nothing
        assert await found() == ("not_found", [])
    domain.serve = domain.file(check["answer"])
    [alice] = (await b.ask("GET", "/people", params={"query": short}))["people"]
    assert alice["instance"] == a.origin.removeprefix("https://")

    # Sharing goes to the person on the instance and does not need the domain.
    async with b.app.state.session_factory() as session:
        row = await create_project(session, owner_email=b.email, name="Garden")
        await session.commit()
    domain.serve = domain.nothing
    grant = await b.share_with(
        SharedResource(SharedType.PROJECT, row.project_id), alice["target_ref"]
    )
    await eventually(lambda: arrived(a, grant, "pending"))

    # A redirect leads nowhere, also not to the right answer. What the domain confirmed today
    # counts until tomorrow.
    inside = f"{a.origin}{WEBFINGER_PATH}"
    domain.serve = domain.redirect(inside)
    assert (await ask_webfinger(inside, f"acct:{short[1:]}")).status_code == 200
    assert (await a.ask("GET", "/short-handle"))["state"] == "unreachable"
    assert await found() == ("unreachable", [(a.handle, short)])
    # Nobody else can get the name from the domain without claiming it, and alice loses it.
    domain.serve = domain.file(
        {
            "subject": f"acct:{b.handle[1:]}",
            "links": [{"rel": "https://cognis.run/ns/federation", "href": b.origin}],
        }
    )
    assert (await a.ask("GET", "/short-handle"))["points_to"] == b.handle
    assert await found() == ("not_found", [])
    assert set(domain.asked) == {"/federation/v1/profiles/alice", WEBFINGER_PATH}

    # B blocks the domain, and then does not ask it any more.
    await b.manage("block", origin=f"https://{domain.host}")
    domain.asked.clear()
    assert await found() == (None, [])
    [known] = (await b.ask("GET", "/people", params={"query": a.handle}))["people"]
    assert (known["handle"], known["short_handle"], domain.asked) == (a.handle, None, [])


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_instances_that_trust_each_other_share_their_directories(
    pair: tuple[Application, Application],
) -> None:
    a, b = pair

    async def found() -> list[str]:
        await b.sharing.directories.refresh()
        result = await b.ask("GET", "/people", params={"query": "ali"})
        assert result["lookup"] is None
        return [person["handle"] for person in result["people"]]

    await a.api("PATCH", "/api/auth/me", json={"federation_listed": True, "name": "Alice"})
    assert await found() == []
    # One side alone is not enough, whichever it is.
    await b.manage("trust", origin=a.origin)
    assert await found() == []
    await a.manage("trust", origin=b.origin)
    await b.manage("untrust", origin=a.origin)
    assert await found() == []
    await b.manage("trust", origin=a.origin)
    assert await found() == [a.handle]
    detail = await b.manage("instance_detail", origin=a.origin)
    assert (detail["directory_people"], detail["directory_read_at"] is not None) == (1, True)
    # Bob did not choose it, so A learns nothing of him.
    await a.sharing.directories.refresh()
    assert (await a.ask("GET", "/people", params={"query": "bob"}))["people"] == []

    async with b.app.state.session_factory() as session:
        row = await create_project(session, owner_email=b.email, name="Garden")
        await session.commit()
    [alice] = (await b.ask("GET", "/people", params={"query": "ali"}))["people"]
    grant = await b.share_with(
        SharedResource(SharedType.PROJECT, row.project_id), alice["target_ref"]
    )
    await eventually(lambda: arrived(a, grant, "accepted"))
    async with b.app.state.session_factory() as session:
        await b.sharing.grants.revoke(session, owner_email=b.email, grant_id=grant)
        await session.commit()

    # Alice changes her mind, and then A does.
    async def listed() -> int:
        return (await b.manage("instance_detail", origin=a.origin))["directory_people"]

    await a.api("PATCH", "/api/auth/me", json={"federation_listed": False})
    await b.sharing.directories.refresh()
    assert await listed() == 0
    await a.api("PATCH", "/api/auth/me", json={"federation_listed": True})
    await b.sharing.directories.refresh()
    assert await listed() == 1
    await a.manage("untrust", origin=b.origin)
    await b.sharing.directories.refresh()
    assert await listed() == 0


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_an_app_is_offered_found_installed_updated_and_outlives_its_instance(
    pair: tuple[Application, Application], tmp_path: Path
) -> None:
    """Alice made an app on A. Bob gets his own copy on B, the instance K of the specification."""
    a, b = pair
    for side in pair:
        async with side.app.state.session_factory() as session:
            # Nobody here asks the real Cognis Store.
            key = "packages.official_store.enabled"
            await session.merge(Setting(key=key, category="packages", value=False))
            await create_agent(
                session, agent_id="scribe", owner_email=side.email, name="Scribe", status="active"
            )
            await session.commit()
    here = federated_package_id(a.origin, PACKAGE_ID)
    app = f"/api/v1/store/packages/{here}"
    switch = f"/api/v1/store/packages/{PACKAGE_ID}/offer"
    await a.publish(tmp_path / "a", "1.0.0")
    # Bob has an app of the same name.
    own = "local.bob.notes"
    await b.publish(tmp_path / "b", "1.0.0", package_id=own, publisher="local.bob")
    assert (await a.api("GET", f"/api/v1/store/packages/{PACKAGE_ID}"))[
        "offered_to_instances"
    ] is False
    assert (await a.send("PATCH", switch, json={"offered": True})).status_code == 204

    # Both have to trust each other. Until then A answers as if there were nothing.
    assert (await b.store())["instances"] == []
    await b.manage("trust", origin=a.origin)
    catalog = await b.store()
    assert [item["status"] for item in catalog["instances"]] == ["ok"]
    assert await b.offered() == []

    async def ask(package_id: str) -> tuple[int, bytes]:
        answer = await b.federation.runtime.client.request(
            a.origin,
            "GET",
            ARCHIVE_TARGET.format(package_id=package_id, version="1.0.0"),
            subject=INSTANCE_SUBJECT,
            max_response_bytes=10_000_000,
        )
        return answer.status, answer.body

    assert await ask(PACKAGE_ID) == await ask("local.nobody.app")
    assert (await ask(PACKAGE_ID))[0] == 404
    # Whoever does not prove who they are learns no more than that somebody has to.
    async with httpx.AsyncClient(verify=False) as stranger:
        port = a.origin.rpartition(":")[2]
        answer = await stranger.get(f"https://127.0.0.1:{port}{PACKAGES_PATH}")
    assert answer.status_code == 401
    await a.manage("trust", origin=b.origin)

    # Bob finds it, sees who made it and what it can do, and takes it.
    [found] = await b.offered()
    assert (found["package_id"], found["publisher"]["name"]) == (here, "alice")
    assert found["remote"] == {
        "instance": a.origin.removeprefix("https://"),
        "publisher_handle": a.handle,
        "offered": True,
    }
    assert found["icon_url"].startswith("/api/v1/store/media/")
    assert (await b.send("GET", found["icon_url"])).status_code == 200
    page = await b.api("GET", app)
    assert [item["code"] for item in page["capabilities"]] == ["creates_schedules", "runs_agents"]
    assert await b.releases_from_elsewhere() == []
    get = {"audience": {"type": "user"}, "version": "1.0.0"}
    wrong = {**get, "release_digest": "0" * 64}
    assert await b.refusal("POST", f"{app}/install", json=wrong) == (409, "pending_changed")
    shown = {**get, "release_digest": page["versions"][0]["release_digest"]}
    page = await b.api("POST", f"{app}/install", json=shown)
    assert page["got"]["version"] == "1.0.0"
    assert await b.releases_from_elsewhere() == [(here, "1.0.0")]

    async def set_up(setup: str | None = None) -> str:
        wanted = {"package_id": here, "action": "configure", "config": {"agent_id": "scribe"}}
        if setup is not None:
            wanted["configuration_id"] = setup
        plan = await b.api("POST", "/api/v1/package-plans", json=wanted)
        done = await b.api(
            "POST",
            f"/api/v1/package-plans/{plan['plan_id']}/apply",
            json={"plan_hash": plan["plan_hash"]},
        )
        assert done["status"] == "applied", done
        return str(done["configuration_id"])

    # It is his: the schedule and the skill are on his instance, and nothing is on A.
    setup = await set_up()
    assert (await b.schedules(), await a.schedules()) == (["Notes"], [])
    skill = f"/api/v1/skills/pkg.{here}.notes"
    assert "Take a note (1.0.0)." in (await b.send("GET", skill)).text

    # An update that can do more waits for his OK.
    await a.publish(tmp_path / "a", "1.1.0", hosts=["api.example.net"])
    [found] = await b.offered()
    assert (found["update_available"], found["latest_version"]) == (True, "1.1.0")
    [mine] = (await b.api("GET", app))["audiences"]
    assert (mine["update"]["needs_ok"], mine["version"]) == (True, "1.0.0")
    moved = await b.api("POST", f"{app}/update", json={"version": "1.1.0"})
    assert [item["outcome"] for item in moved["changes"]] == ["pending"]
    reviewed = [{"audience": {"type": "user"}, "from_version": "1.0.0"}]
    accept = {"version": "1.1.0", "accept": True, "expected": reviewed}
    moved = await b.api("POST", f"{app}/update", json=accept)
    assert [item["outcome"] for item in moved["changes"]] == ["accepted"]
    assert await set_up(setup) == setup
    assert "Take a note (1.1.0)." in (await b.send("GET", skill)).text
    assert await b.schedules() == ["Notes"]

    # What Alice withdraws is gone for everybody else at once.
    await a.publish(tmp_path / "a", "1.2.0")
    withdraw = f"/api/v1/store/packages/{PACKAGE_ID}/versions/1.2.0/withdraw"
    assert [item["latest_version"] for item in await b.offered()] == ["1.2.0"]
    assert (await a.send("POST", withdraw)).status_code == 204
    refused = await b.refusal("POST", f"{app}/update", json={"version": "1.2.0"})
    assert refused == (409, "not_offered")
    assert [item["latest_version"] for item in await b.offered()] == ["1.1.0"]

    # The end of trust ends the offer, and not the app.
    async def still_works() -> None:
        configuration = await b.api("GET", f"/api/v1/package-configurations/{setup}")
        assert configuration["package_version"] == "1.1.0"
        page = await b.api("GET", app)
        assert (page["got"]["version"], page["update_available"]) == ("1.1.0", False)
        assert (await b.send("GET", page["icon_url"])).status_code == 200
        assert "Take a note" in (await b.send("GET", skill)).text

    await a.manage("untrust", origin=b.origin)
    [mine] = await b.offered()
    assert (mine["installed_version"], mine["remote"]["offered"]) == ("1.1.0", False)
    assert (await ask(PACKAGE_ID))[0] == 404
    await still_works()
    await a.manage("trust", origin=b.origin)
    assert [item["remote"]["offered"] for item in await b.offered()] == [True]

    # Neither does it need A to answer.
    a.stop()

    async def silent() -> bool:
        instances = (await b.store())["instances"]
        return [item["status"] for item in instances] == ["unreachable"]

    await eventually(silent)
    await still_works()
    refused = await b.refusal("POST", f"{app}/update", json={"version": "1.2.0"})
    assert refused == (409, "instance_unavailable")
    plan = {"package_id": here, "action": "remove", "configuration_id": setup}
    removal = await b.api("POST", "/api/v1/package-plans", json=plan)
    done = await b.api(
        "POST",
        f"/api/v1/package-plans/{removal['plan_id']}/apply",
        json={"plan_hash": removal["plan_hash"]},
    )
    assert done["status"] == "applied"
    remove = {"audience": {"type": "user"}}
    assert (await b.send("POST", f"{app}/remove", json=remove)).status_code == 204
    assert await b.schedules() == []
    # Bob's own app of the same name was never touched.
    page = await b.api("GET", f"/api/v1/store/packages/{own}")
    assert (page["latest_version"], page["publisher_can_manage"]) == ("1.0.0", True)


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_an_instance_rotates_its_key_while_requests_flow(
    pair: tuple[Application, Application], clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = pair
    for application in pair:
        application.watch_events(monkeypatch)
    shared = {}
    for owner, reader in ((a, b), (b, a)):
        await owner.allow_many_requests()
        async with owner.app.state.session_factory() as session:
            row = await create_project(session, owner_email=owner.email, name="Garden")
            await session.commit()
        project = SharedResource(SharedType.PROJECT, row.project_id)
        shared[reader.person] = await owner.share_project(project, reader)

    # Which keys B gets whenever it fetches A's document, and which of them signs then.
    fetched: list[tuple[str, list[str]]] = []
    runtime = a.federation.runtime
    publish = runtime.discovery

    async def watched() -> Any:
        answer = await publish()
        keys = json.loads(answer[0])["keys"]
        fetched.append((runtime.local.key_set.active_kid, [key["kid"] for key in keys]))
        return answer

    runtime.discovery = watched

    answers: dict[str, list[int]] = {"alice": [], "bob": []}

    async def keep_using(reader: Application, owner: Application) -> None:
        while True:
            answers[reader.person].append(await reader.use(owner, shared[reader.person]))

    async def everybody_was_answered() -> None:
        # The second answer from here on is to a request that was sent after this moment,
        # so no request sees the clock move more than once.
        targets = {person: len(received) + 2 for person, received in answers.items()}
        await eventually(
            lambda: all(len(answers[person]) >= count for person, count in targets.items())
        )

    async def exchange_events() -> None:
        await a.share(b, "plan")
        await b.share(a, "budget")
        await eventually(
            lambda: (
                b.received[-1:] == [(a.origin, "plan", a.versions["plan"], b.email)]
                and a.received[-1:] == [(b.origin, "budget", b.versions["budget"], a.email)]
            )
        )

    async with asyncio.TaskGroup() as traffic:
        flows = [traffic.create_task(keep_using(*each)) for each in ((a, b), (b, a))]
        await everybody_was_answered()
        started = await a.manage("rotate_key")
        [old, new] = started["key_ids"]
        fetched.clear()
        stages = [(started["key_rotation"]["stage"], started["active_key_id"])]
        await exchange_events()
        while stages[-1][0] != "idle":
            assert clock.ahead < 2 * 3600
            # Half the time for which a request is accepted.
            clock.ahead += 45
            # What the periodic loop does every minute.
            await runtime.advance_key_rotation()
            await everybody_was_answered()
            status = await a.manage("status")
            stage = (status["key_rotation"]["stage"], status["active_key_id"])
            if stage != stages[-1]:
                stages.append(stage)
                await exchange_events()
        for flow in flows:
            flow.cancel()

    assert stages == [("published", old), ("switched", new), ("idle", new)]
    assert status["key_ids"] == [new]
    assert {status for received in answers.values() for status in received} == {200}
    # B's copy of the keys expired once meanwhile. It already had the new key when A began
    # to use it, and was not made to fetch by a key that it did not know.
    assert fetched == [(old, [old, new])]
    assert (await b.manage("instance_detail", origin=a.origin))["key_ids"] == [old, new]


async def ask_webfinger(url: str, resource: str) -> httpx.Response:
    """Ask for an address the way anybody can."""
    target = httpx.URL(url)
    async with httpx.AsyncClient(verify=False) as browser:
        return await browser.get(
            f"https://127.0.0.1:{target.port}{target.path}", params={"resource": resource}
        )


async def arrived(application: Application, grant_id: str, status: str) -> bool:
    return (await application.items()).get(grant_id) == status


async def ended(application: Application, grant_id: str, status: str) -> bool:
    return await application.grant_status(grant_id) == status


def idle(*applications: Application) -> Callable[[], Any]:
    async def nothing_waits() -> bool:
        return not any([await application.waiting() for application in applications])

    return nothing_waits


async def failed_with(application: Application, error: str) -> bool:
    return await application.last_error() == error
