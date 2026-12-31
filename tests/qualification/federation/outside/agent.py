"""An agent outside Cognis: a server made with the official ``a2a-sdk``, which knows only A2A.

It wants a bearer token (``AGENT_TOKEN``) for everything but its cards. There are two, for the two
bindings of the protocol: ``/.well-known/agent-card.json`` says HTTP+JSON, and
``/jsonrpc/agent-card.json`` says JSON-RPC, as most agents made with the SDK do.

What it does depends on the words of a message. ``write`` answers in two parts, ``ticket`` asks
something first, ``notes`` reads the file that came with the message, ``list`` returns a file, and
``never`` works until somebody stops it. With ``gate <name>`` in a message it waits, after what it
wrote so far, until the file ``/tmp/<name>`` exists. ``/tmp/seen.jsonl`` has everything that it got.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

import uvicorn
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes, create_rest_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import a2a_pb2
from google.protobuf.json_format import ParseDict
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

ORIGIN = "https://agent.example.test"
TOKEN = os.environ["AGENT_TOKEN"]
SEEN = Path("/tmp/seen.jsonl")


def note(event: str, **what: Any) -> None:
    with SEEN.open("a") as file:
        file.write(json.dumps({"event": event, **what}) + "\n")


def card(binding: str, path: str) -> a2a_pb2.AgentCard:
    described = {
        "name": "Timetable",
        "description": "Knows when trains go, and books seats.",
        "version": "3.1",
        "provider": {"organization": "Synthetic Railways", "url": ORIGIN},
        "supportedInterfaces": [
            {"url": f"{ORIGIN}{path}", "protocolBinding": binding, "protocolVersion": "1.0"}
        ],
        "capabilities": {"streaming": True},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": "trains",
                "name": "Trains",
                "description": "Finds connections and seats.",
                "tags": ["trains"],
            }
        ],
        "securitySchemes": {"token": {"httpAuthSecurityScheme": {"scheme": "Bearer"}}},
        "securityRequirements": [{"schemes": {"token": {"list": []}}}],
    }
    return ParseDict(described, a2a_pb2.AgentCard())


def part(text: str) -> a2a_pb2.Part:
    return a2a_pb2.Part(text=text)


class Timetable(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        assert context.message is not None
        text = "\n".join(piece.text for piece in context.message.parts if piece.text)
        files = {piece.filename: piece.raw for piece in context.message.parts if piece.filename}
        note("message", text=text, files=sorted(files), task=context.task_id)
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        answers_a_question = context.current_task is not None
        if not answers_a_question:
            submitted = a2a_pb2.TaskStatus(state=a2a_pb2.TASK_STATE_SUBMITTED)
            await event_queue.enqueue_event(
                a2a_pb2.Task(id=context.task_id, context_id=context.context_id, status=submitted)
            )
        await updater.start_work()
        if answers_a_question:
            await updater.add_artifact([part(f"Your seat is booked: **{text}**, car 4.")])
        elif "ticket" in text:
            asks = [part("Which class do you want, and a seat by the window?")]
            await updater.requires_input(updater.new_agent_message(asks))
            return
        elif "notes" in text:
            read = "; ".join(f"{name}: {raw.decode()}" for name, raw in files.items())
            await updater.add_artifact([part(f"I read {read}")])
        elif "list" in text:
            file = a2a_pb2.Part(
                raw=b"leaves,arrives\n08:12,11:40\n", filename="trains.csv", media_type="text/csv"
            )
            await updater.add_artifact([part("Here is the list."), file])
        elif "write" in text or "never" in text:
            await updater.add_artifact([part("Trains leave every two hours.")], artifact_id="a")
            await self._wait(text)
            more = [part(" I would take the 08:12.")]
            await updater.add_artifact(more, artifact_id="a", append=True)
        else:
            await updater.add_artifact([part("The first train to the coast leaves at 08:12.")])
        await updater.complete()

    async def _wait(self, text: str) -> None:
        gate = re.search(r"gate (\w+)", text)
        while "never" in text or (gate and not Path(f"/tmp/{gate[1]}").exists()):
            await asyncio.sleep(0.2)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        note("cancel", task=context.task_id)
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


class Door:
    """Lets nobody in who does not know the token."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and not scope["path"].endswith("agent-card.json"):
            given = Request(scope).headers.get("authorization")
            if given != f"Bearer {TOKEN}":
                note("refused", path=scope["path"], with_token=given is not None)
                refusal = JSONResponse({"error": {"message": "Who are you?"}}, status_code=401)
                await refusal(scope, receive, send)
                return
        await self.app(scope, receive, send)


def main() -> None:
    SEEN.touch()
    rest, rpc = card("HTTP+JSON", "/a2a"), card("JSONRPC", "/rpc")
    handler = DefaultRequestHandler(Timetable(), InMemoryTaskStore(), rest)
    routes = [
        *create_agent_card_routes(rest),
        *create_agent_card_routes(rpc, card_url="/jsonrpc/agent-card.json"),
        *create_rest_routes(handler, path_prefix="/a2a"),
        *create_jsonrpc_routes(handler, "/rpc"),
    ]
    tls = {"ssl_certfile": "/run/tls/server.pem", "ssl_keyfile": "/run/tls/server.key"}
    uvicorn.run(Door(Starlette(routes=routes)), host="0.0.0.0", port=443, **tls)


if __name__ == "__main__":
    main()
