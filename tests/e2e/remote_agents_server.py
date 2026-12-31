"""Two instances for browser tests of chats with an agent of the other one.

    uv run python -m tests.e2e.remote_agents_server

Both are complete applications with their web app (build it first, ``npm run build`` in
``ui/``). Alice shares her agent "Travel" on ``a`` with bob on ``b``, who accepted it. The model,
Intaris and Mnemory are scripted (``tests/unit/a2a_env.py``), and everything is synthetic,
temporary and bound to the loopback address.

What the agent answers depends on the message: ``think`` waits until ``POST /do/answer``,
``write`` stops in the middle until then, ``choose`` asks a question first, ``plan`` comes with
a document, and ``hostile`` tries to reach a listener that counts every connection, in small
pieces so that every half of a link or tag is on the page for a moment.

The control port (COGNIS_REMOTE_AGENTS_PORT, default 8292) answers ``GET /state`` with the
addresses, ``GET /tasks`` with the states of the tasks on alice's side, ``GET /contacts`` with
what reached the listener since the last time it was asked, and
``POST /do/{name}`` for what happens on alice's side meanwhile.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from argon2 import PasswordHasher
from fastapi import FastAPI, HTTPException

from cognis.core.notifications import NotificationType
from cognis.store.federation_models import A2ATaskRow
from cognis.store.queries import update_agent, update_user
from tests.e2e.shared_documents_server import PASSWORD, Listener
from tests.unit.a2a_client_env import (
    GARDENER_PROMPT,
    HELPER_PROMPT,
    add_agent,
    rows,
    share_gardener,
)
from tests.unit.a2a_env import Chunk, Gate, ModelRequest, World, call, say
from tests.unit.test_federation_transport import Authority
from tests.unit.test_federation_two_instances import Application, trust

ANSWER = """Three calm days work well in spring:

1. **Kampa and the river**, early, before the boats start.
2. **Vyšehrad** in the afternoon, with the park behind the church.
3. **Stromovka** for a walk, and a café in Letná.

| Day | Walk | Tram |
|---|---|---|
| 1 | 4 km | 22 |
| 2 | 5 km | 17 |
| 3 | 6 km | 8 |"""


# Long enough to be shown while the rest is written (``HOLD_CHARS``).
INTRODUCTION = """Prague is quiet in the first weeks of April, and most of the gardens are open by \
then. I would keep every day to one side of the river, so that you walk a lot and change trams \
only once or twice."""

QUESTIONS = [
    {
        "id": "pace",
        "header": "Pace",
        "question": "How much do you want to walk on one day?",
        "options": [
            {"id": "calm", "label": "Up to 4 km", "description": "Time for a café and a museum"},
            {"id": "more", "label": "6 km and more", "description": "Hills and parks as well"},
        ],
    }
]


def hostile(evil: str, owner: str) -> str:
    """Everything known that could make a browser load, run or open something."""
    act = "window.pwned=1"
    return "\n\n".join(
        [
            "The harmless part is shown.",
            f"![a]({evil}/a.png) ![b](<{evil}/b.png>) ![c][ref]\n\n[ref]: {evil}/c.png",
            f"<img src='{evil}/d.png' onerror='{act}'><svg onload='{act}'></svg>"
            f"<iframe src='{evil}/frame'></iframe><script>{act}</script>",
            f"<style>@import '{evil}/style.css'</style><link rel='preconnect' href='{evil}'>",
            f"[code](javascript:{act}) [own](/settings) [owner]({owner}/library) "
            "[An ordinary link](https://docs.example.org/page)",
            f"```mermaid\nflowchart LR\n  A[\"<img src='{evil}/m.png'>\"] --> B\n```",
            f'```mermaid\nflowchart LR\n  A --> B\n  click A href "javascript:{act}"\n```',
            "```mermaid\nflowchart LR\n  Plain --> Diagram\n```",
        ]
    )


async def serve(directory: Path, stack: AsyncExitStack[None], environment: Any) -> None:
    """Start everything and serve the control port until the process is stopped."""
    authority = Authority(directory)
    trust(environment, authority)
    world = World()
    world.intaris.now = lambda: datetime.now(UTC).isoformat()
    world.install(environment)
    environment.setenv("COGNIS_SERVE_UI", "true")
    homes = []
    for name, person in (("a", "alice"), ("b", "bob")):
        environment.setenv("COGNIS_DATA_DIR", str(directory / name))
        home = Application(name, person, authority, environment)
        await stack.enter_async_context(home.running())
        homes.append(home)
        async with home.app.state.session_factory() as session:
            await update_user(
                session,
                home.email,
                name=f"{person.capitalize()} Example",
                password_hash=PasswordHasher().hash(PASSWORD),
            )
            await session.commit()
    a, b = homes
    listener = Listener()
    await listener.start()
    evil = f"http://127.0.0.1:{listener.port}"
    thinking = [Gate()]

    async def answer(request: ModelRequest) -> AsyncIterator[Chunk]:
        assert GARDENER_PROMPT in request.text, "No model of bob takes part"
        asked = next(m for m in reversed(request.messages) if m["role"] == "user")
        text = str(asked["content"])
        if "hostile" in text:
            answer = hostile(evil, str(a.origin))
            for start in range(0, len(answer), 30):
                yield say(answer[start : start + 30])
                await asyncio.sleep(0.1)
        elif "choose" in text and request.messages[-1]["role"] != "tool":
            yield call("request_user_input", questions=QUESTIONS)
        elif "choose" in text:
            calm = '"calm"' in str(request.messages[-1]["content"])
            yield say(f"{'Short' if calm else 'Long'} walks it is, one for each day.")
        elif "write" in text:
            middle = ANSWER.index("3. **Stromovka**")
            yield say(f"{INTRODUCTION}\n\n{ANSWER[:middle]}")
            await thinking[0].wait()
            yield say(ANSWER[middle:])
        elif "plan" in text and request.messages[-1]["role"] != "tool":
            document = "# Three days in Prague\n\nKampa, Vyšehrad and Stromovka."
            yield call("write_deliverable", content=document, title="Prague in spring")
        elif "plan" in text:
            yield say("I wrote the plan down. It has a page for every day.")
        else:
            if "think" in text:
                await thinking[0].wait()
            yield say(ANSWER)

    world.model.answer = answer
    await share_gardener(a, b)
    await add_agent(b, "helper", HELPER_PROMPT, display_name="Helper")
    await add_agent(b, "researcher", HELPER_PROMPT, display_name="Researcher")
    state: dict[str, Any] = {
        "a": f"https://127.0.0.1:{a.origin.rpartition(':')[2]}",
        "b": f"https://127.0.0.1:{b.origin.rpartition(':')[2]}",
        "alice": a.handle,
        "password": PASSWORD,
    }

    async def finish() -> None:
        thinking[0].opened.set()
        thinking[0] = Gate()

    async def switch(status: str) -> None:
        async with a.app.state.session_factory() as session:
            await update_agent(session, "gardener", updates={"status": status})
            await session.commit()

    decisions: list[str] = []

    async def ask_owner() -> None:
        waiting = await a.app.state.notification_service.create(
            notification_type=NotificationType.ESCALATION,
            user_email=a.email,
            conversation_id=(await rows(a, A2ATaskRow))[-1].conversation_id,
            payload={"tool_name": "SECRET", "reasoning": "SECRET"},
        )
        decisions.append(waiting.notification_id)

    async def decide() -> None:
        while decisions:
            await a.app.state.notification_service.mark_orphaned(decisions.pop(), reason="done")

    steps: dict[str, Callable[[], Awaitable[Any]]] = {
        "answer": finish,
        "ask-owner": ask_owner,
        "decide": decide,
        "turn-off": lambda: switch("disabled"),
        "turn-on": lambda: switch("active"),
        "pause": lambda: b.manage("set_mode", mode="off"),
        "resume": lambda: b.manage("set_mode", mode="open"),
    }
    control = FastAPI()

    @control.get("/state")
    async def read_state() -> dict[str, Any]:
        return state

    @control.get("/tasks")
    async def tasks() -> list[str]:
        return [task.state for task in await rows(a, A2ATaskRow)]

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

    port = int(os.environ.get("COGNIS_REMOTE_AGENTS_PORT", "8292"))
    await uvicorn.Server(
        uvicorn.Config(control, host="127.0.0.1", port=port, log_level="warning")
    ).serve()
    for home in homes:
        await home.federation.runtime.client.aclose()


async def main() -> None:
    """Run until the process is stopped."""
    environment = pytest.MonkeyPatch()
    with tempfile.TemporaryDirectory(prefix="cognis-remote-agents-") as directory:
        async with AsyncExitStack() as stack:
            await serve(Path(directory), stack, environment)


if __name__ == "__main__":
    asyncio.run(main())
