"""A program outside Cognis that uses one agent: the client of the official ``a2a-sdk`` and a key.

``A2A_CARD`` is the address of the agent's card and ``A2A_KEY`` the access key, as Cognis shows them.

    program.py card                 what the agent says about itself
    program.py send TEXT [FILE]     send a message, maybe with a text file, and wait for the answer
    program.py stream TEXT          the same, with every event while the agent works
    program.py push TEXT            do not wait, and ask for pushes instead
    program.py task ID              ask how a task is
    program.py listen               take pushes on port 443, and write them to /tmp/pushes.jsonl

Each event is one line of JSON. An error is one too, with the class that the SDK gives it.
"""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.client.errors import A2AClientError
from a2a.types import a2a_pb2
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import Message
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

PUSHES = Path("/tmp/pushes.jsonl")


def show(message: Message) -> None:
    print(json.dumps(MessageToDict(message)), flush=True)


def message(text: str, file: str | None = None) -> a2a_pb2.SendMessageRequest:
    parts = [a2a_pb2.Part(text=text)]
    if file is not None:
        parts.append(a2a_pb2.Part(raw=file.encode(), filename="notes.txt", media_type="text/plain"))
    return a2a_pb2.SendMessageRequest(
        message=a2a_pb2.Message(message_id=uuid.uuid4().hex, role=a2a_pb2.ROLE_USER, parts=parts)
    )


async def run(what: str, *words: str) -> AsyncIterator[Message]:
    trust = ssl.create_default_context(cafile="/run/tls/ca.pem")
    headers = {"Authorization": f"Bearer {os.environ['A2A_KEY']}"}
    async with httpx.AsyncClient(verify=trust, headers=headers, timeout=120) as http:
        address, _, path = os.environ["A2A_CARD"].rpartition("/")
        card = await A2ACardResolver(http, address, f"/{path}").get_agent_card()
        # Without a list the SDK speaks JSON-RPC only, and Cognis speaks HTTP+JSON.
        config = ClientConfig(
            httpx_client=http,
            supported_protocol_bindings=["HTTP+JSON"],
            streaming=what == "stream",
        )
        client = await create_client(card, config)
        if what == "card":
            yield card
        elif what == "task":
            yield await client.get_task(a2a_pb2.GetTaskRequest(id=words[0]))
        else:
            request = message(*words)
            if what == "push":
                request.configuration.return_immediately = True
                request.configuration.task_push_notification_config.CopyFrom(
                    a2a_pb2.TaskPushNotificationConfig(
                        url="https://program.example.test/pushes", token="synthetic-push-token"
                    )
                )
            async for event in client.send_message(request):
                yield event


async def take(request: Request) -> Response:
    token = request.headers.get("x-a2a-notification-token")
    with PUSHES.open("a") as file:
        file.write(json.dumps({"token": token, "body": await request.json()}) + "\n")
    return Response(status_code=204)


async def main(what: str, *words: str) -> None:
    try:
        async for event in run(what, *words):
            show(event)
    except (A2AClientError, httpx.HTTPError) as exc:
        cause: Any = exc.__cause__ or exc
        status = getattr(exc, "status_code", None)
        if isinstance(cause, httpx.HTTPStatusError):
            status = cause.response.status_code
        print(json.dumps({"error": type(exc).__name__, "status": status}), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "listen":
        PUSHES.touch()
        tls = {"ssl_certfile": "/run/tls/server.pem", "ssl_keyfile": "/run/tls/server.key"}
        app = Starlette(routes=[Route("/pushes", take, methods=["POST"])])
        uvicorn.run(app, host="0.0.0.0", port=443, **tls)
    else:
        asyncio.run(main(*sys.argv[1:]))
