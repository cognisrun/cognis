"""Documents that two applications share in tests, and people who use their own instance's API."""

from __future__ import annotations

import asyncio
import json
import re
import ssl
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from io import BytesIO
from typing import Any

import httpx
from PIL import Image
from sqlalchemy import func, select
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from cognis.core.federation.identity import FederatedHandle, InstanceOrigin
from cognis.core.federation.instances import ensure_instance, utc_now
from cognis.core.federation.people import remember_person
from cognis.providers.map_tiles import MapTileService
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.federation_models import FederationInboundItemRow
from cognis.store.models import DeliverableActionRun, DeliverableRow
from cognis.store.queries import (
    create_agent,
    create_artifact_record,
    create_conversation,
    create_deliverable,
    create_executor,
    create_user,
    update_agent,
    update_user,
)
from tests.unit.test_federation_two_instances import Application, eventually


def png(color: str = "teal") -> bytes:
    picture = BytesIO()
    Image.new("RGB", (8, 6), color).save(picture, "PNG")
    return picture.getvalue()


TILE = png("beige")
# What an owner writes for their own agent, and nobody else may read.
PROMPT = "Record the harvest in the private ledger."
# Says which replica of a person's own instance gets a request. See ``by_header``.
REPLICA_HEADER = "x-replica"


def by_header(scope: Any) -> int:
    """Let people choose the replica, and give everything else to the first one."""
    return int(dict(scope["headers"]).get(REPLICA_HEADER.encode(), b"0"))


class Window:
    """A document that is open in somebody's browser, as far as the app hears of changes."""

    def __init__(self, connection: ClientConnection, view_id: str) -> None:
        self._connection = connection
        self._view_id = view_id
        self.heard: list[dict[str, Any]] = []
        self._listening = asyncio.create_task(self._listen())

    async def _listen(self) -> None:
        try:
            async for message in self._connection:
                event = json.loads(message)
                if event.get("view_id") == self._view_id:
                    self.heard.append(event)
        except ConnectionClosed:
            pass

    async def close(self) -> None:
        await self._connection.close()

    async def hears(self, what: Callable[[dict[str, Any]], Any] = lambda _: True) -> dict[str, Any]:
        """Wait for news of this kind, and forget what came until then."""
        async with asyncio.timeout(30):
            while True:
                for index, event in enumerate(self.heard):
                    if what(event):
                        del self.heard[: index + 1]
                        return event
                assert not self._listening.done(), "the connection was closed"
                await asyncio.sleep(0.02)


class Person:
    """Somebody who uses the API of their own instance, and nothing else."""

    def __init__(self, home: Application, name: str) -> None:
        self.home = home
        self.name = name
        self.email = f"{name}@example.com"
        self.handle = str(FederatedHandle(name, home.origin.removeprefix("https://")))
        self.agent_id = f"agent-{name}"

    async def move_in(self) -> Person:
        """Create what a person needs to publish: an account, an agent and a chat."""
        async with self.home.app.state.session_factory() as session:
            if self.name != self.home.person:
                await create_user(session, self.email, self.name, "!")
                await update_user(session, self.email, username=self.name)
            await update_user(session, self.email, name=f"{self.name.capitalize()} Example")
            await create_agent(
                session,
                agent_id=self.agent_id,
                owner_email=self.email,
                name="Helper",
                status="active",
            )
            chat = await create_conversation(session, self.email, self.agent_id, "web")
            self.conversation_id = chat.conversation_id
            await session.commit()
        return self

    @property
    def token(self) -> str:
        provider = self.home.app.state.auth_provider
        token: str = provider.sign_access_token(self.email, None, "user")
        return token

    @asynccontextmanager
    async def opens(
        self, what: str, *, replica: int = 0, project: bool = False
    ) -> AsyncIterator[Window]:
        """Open a document of this instance or, by its item, a document or project of another."""
        trusting = ssl.create_default_context()
        trusting.check_hostname, trusting.verify_mode = False, ssl.CERT_NONE
        port = self.home.origin.rpartition(":")[2]
        view_id = uuid.uuid4().hex
        watch: dict[str, Any] = (
            {"type": f"watch_shared_{'project' if project else 'document'}", "item_id": what}
            if what.startswith("fit_")
            else {"type": "watch_document", "deliverable_id": what, "mode": "follow"}
        )
        async with connect(
            f"wss://127.0.0.1:{port}/api/ws",
            ssl=trusting,
            additional_headers={REPLICA_HEADER: str(replica)},
        ) as connection:
            await connection.send(json.dumps({"type": "auth", "token": self.token}))
            while json.loads(await connection.recv())["type"] != "authenticated":
                pass
            window = Window(connection, view_id)
            await connection.send(json.dumps({**watch, "view_id": view_id}))
            yield window

    async def call(self, method: str, path: str, **options: Any) -> httpx.Response:
        async with httpx.AsyncClient(
            verify=False,
            base_url=f"https://127.0.0.1:{self.home.origin.rpartition(':')[2]}/api/v1",
            timeout=60,
        ) as browser:
            headers = {"Authorization": f"Bearer {self.token}", **options.pop("headers", {})}
            return await browser.request(method, path, headers=headers, **options)

    async def ask(self, method: str, path: str, **options: Any) -> Any:
        response = await self.call(method, path, **options)
        assert response.is_success, response.text
        return response.json()

    # --- As an owner ---

    async def publish_file(
        self,
        content: bytes,
        mime_type: str,
        filename: str,
        *,
        prefix: str = "art",
        uploaded_to: str | None = None,
    ) -> str:
        """Store a file of an agent, or one that somebody attached in the chat ``uploaded_to``.

        ``prefix`` begins its ID, and tells apart where files come from.
        """
        store = self.home.app.state.artifact_store
        artifact_id = f"{prefix}_{uuid.uuid4().hex}"
        await store.async_save("artifacts", artifact_id, filename, content, mime_type)
        async with self.home.app.state.session_factory() as session:
            await create_artifact_record(
                session,
                artifact_id=artifact_id,
                namespace="artifacts",
                object_id=artifact_id,
                filename=filename,
                owner_email=self.email,
                owner_agent_id=self.agent_id,
                conversation_id=uploaded_to or self.conversation_id,
                purpose="chat_input" if uploaded_to else "artifact_write",
                kind="file",
                mime_type=mime_type,
                size_bytes=len(content),
                status="attached",
            )
            await session.commit()
        return artifact_id

    async def publish(
        self,
        rich: dict[str, Any],
        *,
        supersedes: str | None = None,
        text: str = "Harvest report",
        project_id: str | None = None,
    ) -> str:
        """Publish a Rich document, with the text of its Markdown export, and return its ID."""
        async with self.home.app.state.session_factory() as session:
            row = await create_deliverable(
                session,
                conversation_id=self.conversation_id,
                content=text,
                format="rich",
                title=rich.get("title"),
                rich=rich,
                artifact_store=self.home.app.state.artifact_store,
                supersedes_deliverable_id=supersedes,
                project_id=project_id,
            )
            row.status = "delivered"
            await session.commit()
        return row.deliverable_id

    async def revise(self, ref: str, note: str) -> str:
        """Publish the next revision of a Rich document, which begins with a note."""
        state = self.home.app.state
        async with state.session_factory() as session:
            row = await session.get(DeliverableRow, ref)
            assert row is not None
            await hydrate_deliverable_payload(row, state.artifact_store)
        rich = dict(row.rich_payload or {})
        rich["blocks"] = [{"type": "markdown", "content": note}, *rich["blocks"]]
        return await self.publish(rich, supersedes=ref)

    async def share(self, ref: str, person: str, version: int = 0, **access: Any) -> dict[str, Any]:
        """Share a document with somebody as the share dialog does it, or change it."""
        kind = "deliverable" if ref.startswith("dlv_") else "artifact"
        page: dict[str, Any] = await self.ask(
            "PUT",
            f"/library/items/{kind}/{ref}/people",
            json={"principal_email": person, "expected_version": version, **access},
        )
        return page

    # --- As a recipient ---

    async def items(self) -> dict[str, FederationInboundItemRow]:
        """What others shared with this person, by the ID that it has at its owner's."""
        async with self.home.app.state.session_factory() as session:
            rows = await session.scalars(
                select(FederationInboundItemRow).where(
                    FederationInboundItemRow.recipient_email == self.email
                )
            )
            return {row.remote_id: row for row in rows}

    async def receive(self, grant_id: str, *, accept: bool = True) -> str:
        """Wait for something that was shared, accept it, and return its item ID."""

        async def here() -> bool:
            return grant_id in await self.items()

        await eventually(here)
        item_id = (await self.items())[grant_id].item_id
        if accept:
            await self.ask("POST", f"/federation/items/{item_id}/accept")
        return item_id

    def document(self, item_id: str, part: str) -> str:
        return f"/federation/items/{item_id}/document/{part}"


async def garden(owner: Person) -> tuple[str, dict[str, Any]]:
    """Publish a live app that uses everything a document can use."""
    owner.home.app.state.map_tiles = MapTileService(
        "https://tiles.example.org/{z}/{x}/{y}.png",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=TILE, headers={"content-type": "image/png"})
        ),
    )
    files = {
        "photo": await owner.publish_file(png(), "image/png", "photo.png"),
        "beds": await owner.publish_file(
            b"bed,crop,lat,lon\nNorth,Beans,50.08,14.42\nSouth,Kale,50.09,14.43\n",
            "text/csv",
            "beds.csv",
        ),
        "view": await owner.publish_file(b"<p>A view</p>", "text/html", "view.html"),
        "logo": await owner.publish_file(png("navy"), "image/png", "logo.png"),
    }
    rich = {
        "title": "Garden",
        "data_sources": {"beds": {"artifact": files["beds"]}},
        "params": {"bed": {"type": "enum", "options": ["North", "South"], "default": "North"}},
        "actions": {
            "harvest": {
                "label": "Record a harvest",
                "inputs": {
                    "grams": {"type": "number", "min": 1, "max": 9000, "default": 100},
                    "photo": {"type": "file", "accept": ["image/*"], "required": False},
                },
                "workflow": {"steps": [{"name": "record", "type": "run", "prompt": PROMPT}]},
            }
        },
        "blocks": [
            {"type": "figure", "media": {"ref": files["photo"]}, "caption": "The *garden*"},
            {
                "type": "data_table",
                "row_key": "crop",
                "columns": [{"key": "crop", "label": "Crop"}],
                "rows": {"query": "select crop from beds where bed = $bed"},
            },
            {
                "type": "map",
                "points": {"query": "select bed as id, bed as label, lat, lon from beds"},
            },
            {
                "type": "custom",
                "title": "View",
                "source_artifact": files["view"],
                "assets": {"logo": files["logo"]},
            },
            {"type": "action", "title": "Harvest", "run": "harvest"},
            {"type": "mermaid", "title": "Beds", "content": "flowchart LR\n  North --> South"},
        ],
    }
    return await owner.publish(rich), files


FAMILY = [
    {"name": "Agnes", "born": 1931, "parent": ""},
    {"name": "Bruno", "born": 1958, "parent": "Agnes"},
]
# Draws everybody below their parent.
TREE = """<style>
  body { margin: 0; font: 15px system-ui; color: var(--cognis-text, CanvasText); }
  ul { display: flex; justify-content: center; gap: 12px; margin: 0; padding: 14px 0 0; }
  li { display: flex; flex-direction: column; align-items: center; list-style: none; }
  b { padding: 8px 14px; border: 1px solid var(--cognis-line, GrayText); border-radius: 12px; }
  small { display: block; font-weight: 400; opacity: .7; }
</style><div id="tree"></div><script>
  const draw = data => {
    const people = data.people || [], names = people.map(person => person.name);
    const below = parent => {
      const list = document.createElement('ul');
      for (const person of people.filter(one => (names.includes(one.parent) ? one.parent : '') === parent)) {
        const item = document.createElement('li'), card = document.createElement('b'), born = document.createElement('small');
        born.textContent = person.born;
        card.append(person.name, born);
        item.append(card, below(person.name));
        list.append(item);
      }
      return list.children.length ? list : '';
    };
    document.getElementById('tree').replaceChildren(below(''));
  };
  draw(cognis.data);
  cognis.on('data', draw);
</script>"""
GREETING = "Ask me about the family."
# What the document tells its agent, and nobody else may read.
INSTRUCTIONS = "Never mention the inheritance."


async def family_tree(owner: Person, **chat: Any) -> tuple[str, str]:
    """Publish an app with an action that changes its data, and a chat.

    Returns the document and the file with its data.
    """
    async with owner.home.app.state.session_factory() as session:
        executor = await create_executor(
            session,
            name="executor",
            owner_email=owner.email,
            enabled_tools=[],
            enabled_tool_groups=[],
            config={},
        )
        await update_agent(
            session,
            owner.agent_id,
            updates={
                "execution": {"executor_id": executor.executor_id},
                "llm_config": {"provider_id": "test", "model": "test-model"},
                "capabilities": {"memory_backend": "mnemory", "guardrails_backend": "none"},
            },
        )
        await session.commit()
    people = await owner.publish_file(
        json.dumps(FAMILY).encode(), "application/json", "people.json"
    )
    add = {
        "tool": "artifact_write",
        "allow_side_effects": True,
        "args": {
            "supersedes": "{{ sources.people }}",
            "patch": [
                {
                    "op": "add",
                    "path": "/-",
                    "value": {
                        "name": "{{ inputs.name }}",
                        "born": "{{ inputs.born }}",
                        "parent": "{{ inputs.parent }}",
                    },
                }
            ],
        },
    }
    rich = {
        "title": "Family tree",
        "data_sources": {"people": {"artifact": people}},
        "actions": {
            "add_person": {
                "label": "Add a person",
                "inputs": {
                    "name": {"type": "text", "max_length": 80},
                    "born": {
                        "type": "number",
                        "min": 1800,
                        "max": 2100,
                        "default": 2000,
                        "integer": True,
                    },
                    "parent": {"type": "text", "max_length": 80, "default": "Bruno"},
                },
                "workflow": {"steps": [{"name": "add", "type": "tool_call", "tool_call": add}]},
            }
        },
        "blocks": [
            {
                "type": "custom",
                "title": "The tree",
                "source": TREE,
                "height": 260,
                "data": {
                    "people": {"query": "select name, born, parent from people order by born"}
                },
                "fallback": "The tree of the family.",
            },
            {
                "type": "data_table",
                "title": "People",
                "row_key": "name",
                "columns": [{"key": "name", "label": "Name"}, {"key": "born", "label": "Born"}],
                "rows": {"query": "select name, born from people order by born"},
            },
            {"type": "action", "title": "A new person", "run": "add_person"},
        ],
        "chat": {
            "greeting": GREETING,
            "suggestions": ["Who is the oldest?"],
            "instructions": INSTRUCTIONS,
            **chat,
        },
    }
    return await owner.publish(rich), people


async def runs_of(owner: Person) -> int:
    async with owner.home.app.state.session_factory() as session:
        return await session.scalar(select(func.count()).select_from(DeliverableActionRun)) or 0


# --- An owner who is out to harm the reader ---

DOCUMENT = f"dlv_{'0' * 32}"
Script = Callable[[str, asyncio.StreamWriter], Any]


def respond(body: bytes | dict[str, Any], *headers: str, status: str = "200 OK") -> bytes:
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    length = len(body)
    lines = [f"HTTP/1.1 {status}", f"Content-Length: {length}", f"Cognis-File-Length: {length}"]
    lines += headers
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


class HostileOwner:
    """A bare TLS server in the place of another instance.

    It answers by the last parts of the path, and with 404 when there is no such answer.
    """

    def __init__(self) -> None:
        self.answers: dict[str, bytes | Script] = {}
        self.asked: list[str] = []
        self.sent = 0
        self.origin: InstanceOrigin

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                length = re.search(r"(?i)content-length: (\d+)", head)
                await reader.readexactly(int(length[1]) if length else 0)
                target = head.split(" ")[1]
                self.asked.append(target)
                path = target.partition("?")[0]
                answer = next(
                    (item for end, item in self.answers.items() if path.endswith(f"/{end}")),
                    respond(b"{}", status="404 Not Found"),
                )
                if isinstance(answer, bytes):
                    writer.write(answer)
                    await writer.drain()
                else:
                    await answer(target, writer)
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    def endless(self, head: bytes, *headers: str) -> Script:
        """Never stop sending, or at least much longer than anybody should listen."""

        async def send(target: str, writer: asyncio.StreamWriter) -> None:
            writer.write("\r\n".join(["HTTP/1.1 200 OK", *headers]).encode() + b"\r\n\r\n" + head)
            for _ in range(4000):
                writer.write(bytes(64 * 1024))
                await writer.drain()
                self.sent += 64 * 1024

        return send

    async def share_with(
        self, person: Person, remote_id: str, title: str, *, chat: bool = False
    ) -> str:
        """Let a person have accepted a document or chat from here. Returns their item ID."""
        async with person.home.app.state.session_factory() as session:
            instance_id = await ensure_instance(session, self.origin)
            mallory = await remember_person(session, instance_id, "mallory")
            item = FederationInboundItemRow(
                item_id=f"fit_{uuid.uuid4().hex}",
                recipient_email=person.email,
                instance_id=instance_id,
                kind="channel" if chat else "document",
                resource_type="channel" if chat else "grant",
                remote_id=remote_id,
                title=title,
                owner_principal_id=mallory.principal_id,
                capabilities=["reply"] if chat else ["act", "comment"],
                version=1,
                status="accepted",
                answered_at=utc_now(),
                created_at=utc_now(),
                updated_at=utc_now(),
            )
            session.add(item)
            await session.commit()
        return item.item_id
