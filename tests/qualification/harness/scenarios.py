"""Scenarios of harness providers on the live cluster.

Each scenario asserts what a person, the model and the tools see, and returns its evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from tests.qualification.harness.live_stack import AGENT, LiveStack, wait_for
from tests.support import scripted_anthropic, scripted_responses
from tests.unit import test_harness_chat as claude_view
from tests.unit import test_harness_codex_chat as codex_view


@dataclass
class Harness:
    """One harness with the scripted model behind it."""

    name: str
    agent: str
    api: Any
    make: Any
    view: Any

    def requests(self, key: str) -> list[Any]:
        """Return the model requests of the conversation that contains ``key``."""
        return [
            r for r in self.api.requests if any(key in line for line in self.view.conversation(r))
        ]

    def breaks(self, key: str) -> list[int]:
        """Return the positions of requests that extend neither of the two before them.

        A request that failed is not in the transcript, so the next one can extend the one
        before it.
        """
        requests = self.requests(key)
        return [
            place
            for place in range(1, len(requests))
            if not any(
                self.view.continues(earlier, requests[place])
                for earlier in requests[max(place - 2, 0) : place]
            )
        ]

    def last(self, key: str) -> list[str]:
        """Return the newest conversation the model got, one line for each part."""
        return list(self.view.conversation(self.requests(key)[-1]))

    def call(self, name: str, arguments: dict[str, Any], *more: Any) -> Any:
        """Build a tool call under the name that the harness gives the tool."""
        native = {"bash", "read", "edit", "write", "glob", "grep"}
        if self.name == "claude" and name in native:
            name = name.title()
        return self.make.call(name, arguments, *more)

    def reply(self, key: str, *parts: Any, **options: Any) -> None:
        """Script one answer: strings are text, pairs are tool calls."""
        blocks = [
            self.make.text(part) if isinstance(part, str) else self.call(*part) for part in parts
        ]
        self.api.reply(*blocks, key=key, **options)


def harness(stack: LiveStack, name: str) -> Harness:
    """Return a harness by its provider ID."""
    if name == "claude":
        return Harness(name, AGENT, stack.claude, scripted_anthropic, claude_view)
    return Harness(name, f"{AGENT}-codex", stack.codex, scripted_responses, codex_view)


def new_key() -> str:
    """Return a marker that tells one conversation from all others."""
    return f"KEY{uuid4().hex[:8]}"


def shape(lines: list[str]) -> list[str]:
    """Reduce a conversation to who spoke, so that lost and repeated parts show."""
    return [" ".join(line.split()[:1]).rstrip(":") for line in lines]


async def host_of(stack: LiveStack, conversation_id: str) -> str:
    """Return the executor of the live harness session."""
    row = await stack.row(conversation_id)
    assert row is not None
    return str(row["executor_id"])


async def interruption(
    stack: LiveStack,
    name: str,
    victim: str,
    moment: str,
    *,
    kill: bool = True,
    host: str = "host-1",
) -> dict[str, Any]:
    """End one process ``between`` turns, while the model answers or while a tool runs.

    The turn runs on ``c2``, the session on ``host``. The process comes back only after the
    conversation went on without it, unless nothing can go on.
    """
    model, key = harness(stack, name), new_key()
    marks = stack.directory / "home" / "tools-1" / "work" / f"{key}.txt"
    other = "host-2" if host == "host-1" else "host-1"
    await stack.stop(other)
    chat = await stack.chat(model.agent)
    model.reply(key, ("bash", {"command": f"echo one >> {marks}"}))
    model.reply(key, "First answer.")
    assert await stack.say(chat, f"{key} one") == "First answer."
    assert await host_of(stack, chat) == host
    await stack.start(other)

    before = len(model.requests(key))
    via = "c1" if victim == "c2" else "c2"
    hold = asyncio.Event()
    if moment == "answer":
        model.api.streaming.clear()
        model.reply(key, "Interrupted", hold=hold)
    model.reply(key, ("bash", {"command": f"sleep 4; echo two >> {marks}"}))
    model.reply(key, "Second answer.")
    if moment == "between":
        await stack.stop(victim, kill=kill)
    started = time.monotonic()
    await stack.post(chat, f"{key} two", via=via if moment == "between" else "c2")
    if moment == "answer":
        await asyncio.wait_for(model.api.streaming.wait(), 60)
    elif moment == "tool":
        await wait_for(lambda: _count(model, key, before + 1), 60, "the tool call")
        await asyncio.sleep(2)
    if moment != "between":
        await stack.stop(victim, kill=kill)
    problem = None
    try:
        await stack.settled(chat, more_than=1, seconds=300)
    except TimeoutError as exc:
        problem = str(exc)
    hold.set()
    evidence = {
        "seconds": round(time.monotonic() - started, 1),
        "problem": problem,
        "answer": await stack.answer(chat, via=via),
        "marks": marks.read_text().split() if marks.exists() else [],
        "requests": len(model.requests(key)) - before,
        "breaks": model.breaks(key),
        "host": (await host_of(stack, chat)),
        "conversation": model.last(key),
        "turns": [
            dict(r)
            for r in await stack.db.fetch(
                "SELECT status, attempt_count, owner_controller_id FROM direct_turn_requests"
                " WHERE conversation_id = $1 ORDER BY admission_order",
                chat,
            )
        ],
    }
    await stack.start(victim)
    if victim in {"c1", "c2"}:
        await stack.return_home(victim)
    model.reply(key, "Third answer.")
    evidence["third"] = await stack.say(chat, f"{key} three")
    evidence["breaks_after"] = model.breaks(key)
    evidence["shape"] = shape(model.last(key))
    return evidence


async def _count(model: Harness, key: str, count: int) -> bool:
    return len(model.requests(key)) >= count


async def balanced(stack: LiveStack, name: str, turns: int = 8) -> dict[str, Any]:
    """Send each message of one chat through the other controller."""
    model, key = harness(stack, name), new_key()
    chat = await stack.chat(model.agent)
    for number in range(turns):
        model.reply(key, ("bash", {"command": f"echo {number}"}))
        model.reply(key, f"Answer {number}.")
        via = ("c1", "c2")[number % 2]
        assert await stack.say(chat, f"{key} {number}", via=via) == f"Answer {number}."
    owners = await stack.db.fetch(
        "SELECT owner_controller_id FROM direct_turn_requests WHERE conversation_id = $1"
        " ORDER BY admission_order",
        chat,
    )
    return {
        "owners": [r[0] for r in owners],
        "host": await host_of(stack, chat),
        "requests": len(model.requests(key)),
        "breaks": model.breaks(key),
    }


async def rolling_restart(stack: LiveStack, name: str) -> dict[str, Any]:
    """Restart every process in turn, as a deployment does, while three chats keep working."""
    model = harness(stack, name)
    keys = [new_key() for _ in range(3)]
    done = asyncio.Event()
    problems: list[str] = []
    turns = dict.fromkeys(keys, 0)

    async def talk(key: str) -> None:
        chat = await stack.chat(model.agent)
        while not done.is_set():
            number = turns[key]
            model.reply(key, ("bash", {"command": f"sleep 1; echo {number}"}))
            model.reply(key, f"Answer {number}.")
            for via in ("c1", "c2"):
                if via not in stack.processes:
                    continue
                try:
                    answer = await stack.say(chat, f"{key} {number}", via=via, seconds=240)
                except httpx.HTTPError:
                    # The balancer sends the request to the other controller.
                    continue
                if answer != f"Answer {number}.":
                    await asyncio.sleep(2)
                    later = await stack.answer(chat, via=via)
                    problems.append(f"{chat} turn {number} on {via}: {answer!r}, then {later!r}")
                break
            turns[key] += 1

    talks = [asyncio.create_task(talk(key)) for key in keys]
    await asyncio.sleep(10)
    for victim in ("host-1", "host-2", "c1", "c2"):
        await stack.stop(victim)
        await stack.start(victim)
        await asyncio.sleep(5)
    done.set()
    failures = await asyncio.gather(*talks, return_exceptions=True)
    for controller in ("c1", "c2"):
        await stack.return_home(controller)
    return {
        "turns": list(turns.values()),
        "problems": problems,
        "failures": [repr(f) for f in failures if f],
        "breaks": [model.breaks(key) for key in keys],
        "processes": len(stack.harness_processes()),
    }


async def full_slots(stack: LiveStack, name: str) -> dict[str, Any]:
    """Start one exchange more than both hosts have slots, then let the others go idle."""
    model = harness(stack, name)
    hold = asyncio.Event()
    chats = []
    for number in range(2 * stack.slots):
        key = new_key()
        model.reply(key, f"Held {number}.", hold=hold)
        chat = await stack.chat(model.agent)
        chats.append((key, chat))
        await stack.post(chat, f"{key} one")
    for key, _ in chats:
        await wait_for(lambda key=key: _count(model, key, 1), 120, "the held answers")
    key = new_key()
    model.reply(key, "Extra.")
    extra = await stack.chat(model.agent)
    before = len(stack.plain.requests)
    started = time.monotonic()
    await stack.say(extra, f"{key} extra", seconds=240)
    shown = [
        str(i.get("content") or i.get("message") or "")[:300] for i in await stack.timeline(extra)
    ]
    evidence: dict[str, Any] = {
        # Each host lets it wait for a free slot before it is refused.
        "seconds_while_full": round(time.monotonic() - started, 1),
        "while_full": shown,
        "requests_while_full": len(model.requests(key)),
        "other_model": len(stack.plain.requests) - before,
        "processes": len(stack.harness_processes()),
    }
    # A slot that frees within the wait serves the next request.
    waiting = new_key()
    model.reply(waiting, "Waited.")
    late = await stack.chat(model.agent)
    started = time.monotonic()
    asyncio.get_running_loop().call_later(10, hold.set)
    evidence["freed_while_waiting"] = await stack.say(late, f"{waiting} late", seconds=240)
    evidence["seconds_waited"] = round(time.monotonic() - started, 1)
    await asyncio.gather(*(stack.settled(chat) for _, chat in chats))
    evidence["with_idle_sessions"] = await stack.say(extra, f"{key} again", seconds=240)
    # Everybody goes on, so sessions are closed and opened again.
    for key, chat in chats:
        model.reply(key, "Second.")
        assert await stack.say(chat, f"{key} two") == "Second."
    evidence["breaks"] = [model.breaks(key) for key, _ in chats]
    evidence["processes_after"] = len(stack.harness_processes())
    return evidence


_LAUNCHER = """
import dataclasses, json, sys
from cognis.executor.harness import install

for name, (url, digest) in json.loads(sys.argv.pop(1)).items():
    release = getattr(install, name)
    wheel = release.wheels["linux-x86_64"]
    wheel = dataclasses.replace(wheel, url=url, sha256=digest or wheel.sha256)
    release = dataclasses.replace(release, wheels={"linux-x86_64": wheel})
    setattr(install, name, release)
from cognis.executor.__main__ import main
main()
"""


async def installer(stack: LiveStack, name: str, codex_archive: Path) -> dict[str, Any]:
    """Install both harnesses on an executor that has none, from a local web server.

    The Codex archive is the published one with its pinned checksum. The Claude Code wheel is
    packed again from an installation, so its checksum is replaced.
    """
    files = stack.directory / "files"
    files.mkdir(exist_ok=True)
    source = Path(os.environ["COGNIS_TEST_CLAUDE_CODE_PATH"])
    wheel = files / "claude.whl"
    if not wheel.exists():
        with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for path in sorted((source / "claude_agent_sdk").rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(source))
        shutil.copy(codex_archive, files / "codex.tar.gz")
    server = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "http.server", "19074", "--bind", "127.0.0.1", cwd=files
    )
    launcher = stack.directory / "launcher.py"
    launcher.write_text(_LAUNCHER)
    digest = await asyncio.to_thread(lambda: hashlib.sha256(wheel.read_bytes()).hexdigest())
    releases = {
        "CLAUDE_CODE_RELEASE": ("http://127.0.0.1:19074/claude.whl", digest),
        "CODEX_RELEASE": ("http://127.0.0.1:19074/codex.tar.gz", None),
    }
    config = (await stack.api("GET", "/executors/host-1"))["config"]
    fresh = {**config, "harness_runtime": {"max_sessions": stack.slots}}
    await stack.stop("host-2")
    await stack.stop("host-1")
    await stack.api("PUT", "/executors/host-1", {"config": fresh})
    model, key = harness(stack, name), new_key()
    started = time.monotonic()
    program = [sys.executable, str(launcher), json.dumps(releases)]
    try:
        await stack.start("host-1", program=program)
        chat = await stack.chat(model.agent)
        first = []
        while not first or first[-1] != "Installed.":
            if time.monotonic() - started > 180:
                break
            model.reply(key, "Installed.") if not first else None
            first.append(await stack.say(chat, f"{key} hello"))
            await asyncio.sleep(1)
        root = stack.directory / "home" / "host-1"
        return {
            "answers": first,
            "seconds": round(time.monotonic() - started, 1),
            "timeline": [
                str(i.get("content") or i.get("message") or "")[:300]
                for i in await stack.timeline(chat)
            ],
            "installed": sorted(str(p.relative_to(root)) for p in root.glob("data/**/harness/*/*")),
            "state": [
                r[0]
                for r in await stack.db.fetch(
                    "SELECT runtime_metadata FROM executors WHERE executor_id = 'host-1'"
                )
            ],
        }
    finally:
        server.terminate()
        await server.wait()
        await stack.stop("host-1")
        await stack.api("PUT", "/executors/host-1", {"config": config})
        await stack.start("host-1")
        await stack.start("host-2")
