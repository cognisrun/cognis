"""What the instances of this stack need besides themselves. Free, local, and only for tests.

*A scripted model* (port 8090, OpenAI's API). ``POST /script`` says how it answers::

    {"when": "plan it", "replies": [[{"call": "bash", "args": {...}}], [{"text": "Done."}]]}

The newest message of a person that contains ``when`` counts, and the replies are used one after
the other, one for each question to the model. A reply is a list of steps: ``text`` (with
``pace``, milliseconds for each word), ``call`` with ``args``, and ``hold`` with the name of a gate
that waits for ``POST /release/{gate}``. ``{{result:<n>:<key>}}`` in ``args`` is the first value of
a key in the n-th tool result after that message, and ``{{result:<n>:<key>:<text>}}`` the last one
before a text. ``GET /requests`` returns what the model was asked.

*Memories.* Mnemory asks the same model what to remember. It gets every sentence of a person with
the word "remember". Embeddings count words, so that similar sentences are similar.

*Exits for browsers* (HTTP proxies). Port 9000 leads to every instance. Ports 9001 to 9004 lead to
one instance each, as if the browser could reach nothing else in the world. ``GET /refused`` returns
the addresses that a browser wanted besides.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import re
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from PIL import Image
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

SCRIPTS: list[dict[str, Any]] = []
REQUESTS: list[dict[str, Any]] = []
GATES: dict[str, asyncio.Event] = defaultdict(asyncio.Event)
REFUSED: list[dict[str, str]] = []
DIMENSIONS = 256
HOSTS = [f"{name}.example.test" for name in ("a", "k", "c", "n")]


def text_of(message: dict[str, Any]) -> str:
    content = message.get("content") or ""
    if isinstance(content, str):
        return content
    return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))


# --- The model ---


def find_script(messages: list[dict[str, Any]]) -> tuple[dict[str, Any], int] | None:
    """Return the script of the newest message that has one, and the position of the message."""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            text = text_of(messages[index])
            for script in reversed(SCRIPTS):
                if script["when"] in text:
                    return script, index
    return None


def fill(value: Any, results: list[str]) -> Any:
    """Replace references to earlier tool results."""
    if isinstance(value, dict):
        return {key: fill(item, results) for key, item in value.items()}
    if isinstance(value, list):
        return [fill(item, results) for item in value]
    if not isinstance(value, str):
        return value

    def found(match: re.Match[str]) -> str:
        text = results[int(match[1])]
        if match[3]:
            text = text.partition(match[3])[0]
        hits = re.findall(rf'\\*"{match[2]}\\*"\s*:\s*\\*"([^"\\]+)', text)
        return hits[-1 if match[3] else 0] if hits else match[0]

    return re.sub(r"\{\{result:(\d+):(\w+)(?::([^}]+))?\}\}", found, value)


def reply_to(body: dict[str, Any]) -> list[dict[str, Any]]:
    messages = body["messages"]
    schema = ((body.get("response_format") or {}).get("json_schema") or {}).get("name", "")
    if schema.startswith(("remember_", "memory_")):
        return [{"text": json.dumps(answer_mnemory(schema, text_of(messages[-1])))}]
    if text_of(messages[0]).startswith("Answer the typed questions"):
        # Unanswered, they count as failures of the model, which chats then cannot use either.
        questions = json.loads(text_of(messages[-1]))["questions"]
        answers = {key: answer_question(question) for key, question in questions.items()}
        return [{"text": json.dumps({"answers": answers})}]
    if not body.get("tools"):
        # Titles and other small questions of Cognis itself.
        return [{"text": " ".join(text_of(messages[-1]).split()[-6:]) or "Talk"}]
    script = find_script(messages)
    if script is None:
        return [{"text": "I have nothing to add."}]
    since = messages[script[1] + 1 :]
    replies = script[0]["replies"]
    turn = sum(1 for message in since if message.get("role") == "assistant")
    if turn >= len(replies):
        return [{"text": "That was all."}]
    results = [text_of(message) for message in since if message.get("role") == "tool"]
    return [fill(step, results) for step in replies[turn]]


def answer_question(question: dict[str, Any]) -> dict[str, Any]:
    """Answer a typed question of Cognis itself: the first choice, and no statement is true."""
    kind = question["type"]
    if kind == "noul":
        return {"type": kind, "noul": 0.0}
    names = [
        str(index) if kind == "score" else name for index, name in enumerate(question["criteria"])
    ]
    odds = {name: float(index == 0) for index, name in enumerate(names)}
    first = 0 if kind == "score" else names[0]
    return {"type": kind, kind: first, "confidence": 1.0, "probabilities": odds}


def answer_mnemory(schema: str, prompt: str) -> dict[str, Any]:
    """Extract memories without a model: an identity as it is, and of a talk what somebody
    asked to remember, in their own words."""
    kind = {"memory_type": "fact", "categories": ["personal"], "importance": "high"}
    kind |= {"pinned": True, "event_date": None}
    if schema == "memory_classification":
        return kind
    if schema == "memory_dedup":
        facts = re.findall(r"^Fact (\d+): (\".*\")$", prompt, re.MULTILINE)
        add = {"action": "ADD", "target_id": None}
        return {
            "decisions": [{"fact_index": int(n), "text": json.loads(t), **add} for n, t in facts]
        }
    talk = prompt.rpartition("## Content to Process")[2].strip()
    lines = [line.strip().partition(":") for line in talk.splitlines()]
    said = [(who.lower(), text.strip()) for who, _, text in lines if text.strip()]
    if schema == "memory_extraction":
        new = {**kind, "action": "ADD", "target_id": None, "old_memory": None}
        return {"memories": [{"text": text, **new} for _, text in said], "store_artifact": False}
    kept = [
        {"text": sentence, "role": who, **kind}
        for who, text in said
        if who in {"user", "assistant"}
        for sentence in re.split(r"(?<=[.!?])\s+", text)
        if "remember" in sentence.lower()
    ]
    return {"memories": kept, "summary": "They talked.", "store_artifact": False}


async def chat(request: Request) -> Response:
    body = await request.json()
    key = request.headers.get("authorization", "").removeprefix("Bearer ")
    REQUESTS.append({"key": key, "at": time.time(), **body})
    steps = reply_to(body)
    base = {"id": f"c-{uuid.uuid4().hex[:8]}", "created": int(time.time()), "model": body["model"]}
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    async def pieces() -> AsyncIterator[dict[str, Any]]:
        calls = 0
        for step in steps:
            if "hold" in step:
                await GATES[step["hold"]].wait()
            elif "call" in step:
                call = {
                    "index": calls,
                    "id": f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {"name": step["call"], "arguments": json.dumps(step["args"])},
                }
                calls += 1
                yield {"tool_calls": [call]}
            elif step.get("pace"):
                for word in re.findall(r"\S+\s*|\s+", step["text"]):
                    yield {"content": word}
                    await asyncio.sleep(step["pace"] / 1000)
            else:
                yield {"content": step["text"]}

    finish = "tool_calls" if any("call" in step for step in steps) else "stop"
    if not body.get("stream"):
        message: dict[str, Any] = {"role": "assistant", "content": ""}
        async for piece in pieces():
            message["content"] += piece.get("content", "")
            message.setdefault("tool_calls", []).extend(piece.get("tool_calls", []))
        if not message["tool_calls"]:
            del message["tool_calls"]
        choice = {"index": 0, "message": message, "finish_reason": finish}
        return JSONResponse(
            {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
        )

    async def stream() -> AsyncIterator[str]:
        def chunk(**fields: Any) -> str:
            return f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', **fields})}\n\n"

        async for piece in pieces():
            delta = {"role": "assistant", **piece}
            yield chunk(choices=[{"index": 0, "delta": delta, "finish_reason": None}])
        yield chunk(choices=[{"index": 0, "delta": {}, "finish_reason": finish}])
        yield chunk(choices=[], usage=usage)
        yield "data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


def embed(text: str) -> list[float]:
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"\w+", text.lower()) or ["nothing"]:
        vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % DIMENSIONS] += 1.0
    length = sum(value * value for value in vector) ** 0.5
    return [value / length for value in vector]


async def embeddings(request: Request) -> Response:
    body = await request.json()
    texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
    data = [
        {"object": "embedding", "index": index, "embedding": embed(str(text))}
        for index, text in enumerate(texts)
    ]
    usage = {"prompt_tokens": 1, "total_tokens": 1}
    return JSONResponse({"object": "list", "data": data, "model": body["model"], "usage": usage})


async def models(_: Request) -> Response:
    names = ("scripted", "scripted-embedding")
    return JSONResponse({"object": "list", "data": [{"id": n, "object": "model"} for n in names]})


async def tile(_: Request) -> Response:
    picture = io.BytesIO()
    Image.new("RGB", (256, 256), "beige").save(picture, "PNG")
    return Response(picture.getvalue(), media_type="image/png")


# --- What a test controls ---


async def script(request: Request) -> Response:
    new = await request.json()
    SCRIPTS[:] = [old for old in SCRIPTS if old["when"] != new["when"]]
    SCRIPTS.append(new)
    return JSONResponse({"scripts": len(SCRIPTS)})


async def release(request: Request) -> Response:
    gate = request.path_params["gate"]
    GATES[gate].set()
    return JSONResponse({"released": gate})


async def asked(request: Request) -> Response:
    """Requests to the model, newest last, of one instance or service and with some text."""
    key, text = request.query_params.get("key"), request.query_params.get("contains", "")
    found = [
        entry
        for entry in REQUESTS
        if (key is None or entry["key"] == key) and text in json.dumps(entry, ensure_ascii=False)
    ]
    return JSONResponse(found)


async def refused(_: Request) -> Response:
    return JSONResponse(REFUSED)


async def health(_: Request) -> Response:
    return JSONResponse({"ok": True})


# --- Exits for browsers ---


async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(ConnectionError):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    with contextlib.suppress(ConnectionError):
        writer.close()


async def serve_exit(port: int, allowed: list[str]) -> None:
    async def connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            method, target, _ = head.split(" ", 2)
            host, _, number = target.rpartition(":")
            if method == "CONNECT" and host in allowed:
                answers, requests = await asyncio.open_connection(host, int(number))
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await asyncio.gather(copy(reader, requests), copy(answers, writer))
                return
            REFUSED.append({"exit": str(port), "method": method, "to": target})
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
        writer.close()

    await asyncio.start_server(connect, "0.0.0.0", port)


async def main() -> None:
    await serve_exit(9000, HOSTS)
    for index, host in enumerate(HOSTS, start=1):
        await serve_exit(9000 + index, [host])
    app = Starlette(
        routes=[
            Route("/v1/chat/completions", chat, methods=["POST"]),
            Route("/v1/embeddings", embeddings, methods=["POST"]),
            Route("/v1/models", models),
            Route("/tiles/{z}/{x}/{y}", tile),
            Route("/script", script, methods=["POST"]),
            Route("/release/{gate}", release, methods=["POST"]),
            Route("/requests", asked),
            Route("/refused", refused),
            Route("/health", health),
        ]
    )
    config = uvicorn.Config(app, host="0.0.0.0", port=8090, log_level="warning")
    await uvicorn.Server(config).serve()


if __name__ == "__main__":
    asyncio.run(main())
