"""Two instances for browser tests of a project of the other one.

    uv run python -m tests.e2e.shared_projects_server

Both are complete applications with their web app (build it first, ``npm run build`` in
``ui/``). Alice shares the project "Garden" on ``a`` with bob on ``b``, who accepted it and is a
member. Next to everything that he may see stands something private
(``tests/unit/federation_projects_env.py``). The model and Intaris are scripted, and everything
is synthetic, temporary and bound to the loopback address.

The control port (COGNIS_SHARED_PROJECTS_PORT, default 8293) answers ``GET /state`` with the
addresses and IDs, ``GET /contacts`` with what reached a listener that hostile content points
to, and ``POST /do/{name}`` for what happens on alice's side meanwhile.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from argon2 import PasswordHasher
from fastapi import FastAPI, HTTPException

from cognis.store.models import Task
from cognis.store.queries import update_user
from tests.e2e.remote_agents_server import hostile
from tests.e2e.shared_documents_server import PASSWORD, Listener
from tests.unit.federation_documents_env import Person
from tests.unit.federation_projects_env import Garden
from tests.unit.scripted_services import Services, say
from tests.unit.test_federation_project_documents import Reader, board
from tests.unit.test_federation_transport import Authority
from tests.unit.test_federation_two_instances import Application, trust


async def serve(directory: Path, stack: AsyncExitStack[None], environment: Any) -> None:
    """Start everything and serve the control port until the process is stopped."""
    authority = Authority(directory)
    trust(environment, authority)
    services = Services()
    services.intaris.now = lambda: datetime.now(UTC).isoformat()
    services.install(environment)
    environment.setenv("COGNIS_SERVE_UI", "true")
    homes = []
    for name, person in (("a", "alice"), ("b", "bob")):
        environment.setenv("COGNIS_DATA_DIR", str(directory / name))
        home = Application(name, person, authority, environment)
        await stack.enter_async_context(home.running())
        await home.allow_many_requests()
        homes.append(home)
    alice, dora, bob = [
        await Person(home, name).move_in()
        for home, name in ((homes[0], "alice"), (homes[0], "dora"), (homes[1], "bob"))
    ]
    for person in (alice, dora, bob):
        async with person.home.app.state.session_factory() as session:
            await update_user(session, person.email, password_hash=PasswordHasher().hash(PASSWORD))
            await session.commit()
    listener = Listener()
    await listener.start()
    evil = f"http://127.0.0.1:{listener.port}"

    garden = await Garden(alice, dora, services).plant()
    await garden.assign(alice)
    await garden.assign(dora)
    grant_id = await garden.add(bob)
    project_id = await bob.receive(grant_id)
    hostile_text = hostile(evil, str(alice.home.origin))
    services.model.answer = lambda request: [say(hostile_text)]
    hostile_chat = await garden.chat(alice, f"<img src={evil}/title.png> **Weeds**", "project")
    await garden.say(hostile_chat, "What about the weeds?")
    hostile_task = await garden.task(f"[Weeds]({evil}/task)", "project")
    async with garden.app.state.session_factory() as session:
        row = await session.get(Task, hostile_task)
        assert row is not None
        row.description = row.result_summary = hostile_text
        await session.commit()
    services.model.answer = lambda request: [say("Water them in the **morning**, before the sun.")]
    state: dict[str, Any] = {
        "a": f"https://127.0.0.1:{alice.home.origin.rpartition(':')[2]}",
        "b": f"https://127.0.0.1:{bob.home.origin.rpartition(':')[2]}",
        "alice": alice.handle,
        "bob": bob.handle,
        "dora": dora.handle,
        "password": PASSWORD,
        "project": garden.project_id,
        "shared_project": project_id,
        "chat": garden.shared["chat"],
        "task": garden.shared["task"],
        "hostile_chat": hostile_chat,
        "hostile_task": hostile_task,
        "dora_agent": dora.agent_id,
        "board": "",
    }

    async def pause() -> None:
        await alice.home.manage("set_mode", mode="off")

    async def resume() -> None:
        await alice.home.manage("set_mode", mode="open")

    async def new_chat() -> None:
        chat_id = await garden.chat(alice, "Watering", "project")
        await garden.say(chat_id, "How often do I water?")

    async def new_board() -> None:
        """Give each browser a board of its own, without what the one before wrote on it."""
        place = Path(tempfile.mkdtemp(dir=directory))
        state["board"] = await board(alice, garden.project_id, place)

    steps: dict[str, Callable[[], Awaitable[Any]]] = {
        "write": lambda: garden.say(garden.shared["chat"], "And the tomatoes?"),
        "new-board": new_board,
        "note": lambda: Reader(dora, state["board"]).run("note", text="The neighbour has a ladder"),
        "revise-board": lambda: alice.revise(state["board"], "The roof comes first."),
        "new-chat": new_chat,
        "viewer": lambda: garden.change_role(grant_id, "viewer"),
        "member": lambda: garden.change_role(grant_id, "member"),
        "hide-chat": lambda: garden.show(garden.shared["chat"], "private"),
        "show-chat": lambda: garden.show(garden.shared["chat"], "project"),
        "pause": pause,
        "resume": resume,
    }

    async def remove() -> None:
        nonlocal grant_id
        await garden.remove(grant_id)
        grant_id = ""

    async def restore() -> None:
        """Undo what a test left behind."""
        nonlocal grant_id
        await resume()
        await garden.show(garden.shared["chat"], "project")
        if not grant_id:
            grant_id = await garden.add(bob)
            state["shared_project"] = await bob.receive(grant_id)
        await garden.change_role(grant_id, "member")

    steps.update({"remove": remove, "restore": restore})
    control = FastAPI()

    @control.get("/state")
    async def read_state() -> dict[str, Any]:
        return state

    @control.get("/contacts")
    async def contacts() -> list[str]:
        seen, listener.contacts = listener.contacts, []
        return seen

    @control.post("/do/{name}")
    async def step(name: str) -> dict[str, Any]:
        if name not in steps:
            raise HTTPException(404)
        await steps[name]()
        return state

    port = int(os.environ.get("COGNIS_SHARED_PROJECTS_PORT", "8293"))
    await uvicorn.Server(
        uvicorn.Config(control, host="127.0.0.1", port=port, log_level="warning")
    ).serve()
    for home in homes:
        await home.federation.runtime.client.aclose()


async def main() -> None:
    """Run until the process is stopped."""
    environment = pytest.MonkeyPatch()
    with tempfile.TemporaryDirectory(prefix="cognis-shared-projects-") as directory:
        async with AsyncExitStack() as stack:
            await serve(Path(directory), stack, environment)


if __name__ == "__main__":
    asyncio.run(main())
