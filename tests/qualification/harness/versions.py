"""A rolling update: ``c1`` still runs the release before harness providers, ``c2`` the new one."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from tests.qualification.harness.live_stack import LiveStack
from tests.qualification.harness.scenarios import Harness, harness, host_of, new_key
from tests.qualification.harness.work import DONE, reach, runs, step, task

_IDENTITY = "SELECT harness_session_id, epoch, revision, anchor, executor_id FROM harness_sessions"


async def _shown(stack: LiveStack, chat: str, via: str, last: int = 4) -> list[str]:
    items = await stack.timeline(chat, via=via)
    return [
        f"{item['kind']} {item.get('role')}: {str(item.get('content') or item.get('message'))[:400]}"
        for item in items
    ][-last:]


async def _rows(stack: LiveStack, chat: str) -> list[dict[str, Any]]:
    return [
        dict(row) for row in await stack.db.fetch(f"{_IDENTITY} WHERE conversation_id = $1", chat)
    ]


async def _begin(stack: LiveStack, model: Harness, key: str) -> str:
    chat = await stack.chat(model.agent)
    model.reply(key, ("bash", {"command": "echo first"}))
    model.reply(key, "First answer.")
    assert await stack.say(chat, f"{key} one") == "First answer."
    return chat


async def old_serves_a_turn(stack: LiveStack, name: str) -> dict[str, Any]:
    """The new controller answers, then the old one, then the new one again."""
    model, key = harness(stack, name), new_key()
    chat = await _begin(stack, model, key)
    before, count, plain = (
        await _rows(stack, chat),
        len(model.requests(key)),
        len(stack.plain.requests),
    )
    started = time.monotonic()
    # The scripts stay queued if no request comes.
    model.reply(key, "Next answer.")
    await stack.say(chat, f"{key} two", via="c1", seconds=300)
    evidence: dict[str, Any] = {
        "old_seconds": round(time.monotonic() - started, 1),
        "old_shows": {via: await _shown(stack, chat, via) for via in ("c1", "c2")},
        "old_requests": len(model.requests(key)) - count,
        "old_other_model": len(stack.plain.requests) - plain,
        "row_before": before,
        "row_after": await _rows(stack, chat),
    }
    evidence["new_answer"] = await stack.say(chat, f"{key} three")
    return evidence | {
        "breaks": model.breaks(key),
        "conversation": model.last(key),
        "row_end": await _rows(stack, chat),
    }


async def old_takes_over(stack: LiveStack, name: str) -> dict[str, Any]:
    """The new controller dies while its harness answers; only the old one is left."""
    model, key = harness(stack, name), new_key()
    chat = await _begin(stack, model, key)
    hold = asyncio.Event()
    model.api.streaming.clear()
    model.reply(key, "Interrupted", hold=hold)
    await stack.post(chat, f"{key} two")
    await asyncio.wait_for(model.api.streaming.wait(), 60)
    await stack.stop("c2", kill=True)
    problem = None
    try:
        await stack.settled(chat, more_than=1, seconds=240)
    except TimeoutError as exc:
        problem = str(exc)
    hold.set()
    shown = await _shown(stack, chat, "c1")
    await stack.start("c2")
    await stack.return_home("c2")
    model.reply(key, "Third answer.")
    return {
        "problem": problem,
        "shown": shown,
        "new_answer": await stack.say(chat, f"{key} three"),
        "breaks": model.breaks(key),
        "conversation": model.last(key),
        "rows": await _rows(stack, chat),
    }


async def tasks(stack: LiveStack, name: str) -> dict[str, Any]:
    """Tasks that both controllers may take."""
    model = harness(stack, name)
    evidence = []
    for _ in range(4):
        key = new_key()
        model.reply(key, ("bash", {"command": "echo work"}))
        model.reply(key, ("step_complete", {"summary": "Done."}))
        task_id = await task(stack, model, key, [step("only")])
        end: str
        try:
            end = await reach(stack, task_id, *DONE, "awaiting_input", "paused", seconds=60)
        except TimeoutError:
            end = "waits"
        row = await stack.db.fetchrow(
            "SELECT status, result_summary, scheduled_for FROM tasks WHERE task_id = $1", task_id
        )
        evidence.append(
            {
                "end": end,
                "task": dict(row),
                "requests": len(model.requests(key)),
                "runs": await runs(stack, task_id),
            }
        )
    return {"tasks": evidence}


async def old_owns_the_executor(stack: LiveStack, name: str) -> dict[str, Any]:
    """The only session executor is connected to the old controller."""
    await stack.stop("host-2")
    model, key = harness(stack, name), new_key()
    try:
        chat = await stack.chat(model.agent)
        model.reply(key, "Answer.")
        answer = await stack.say(chat, f"{key} one", seconds=300)
        return {
            "answer": answer,
            "shown": await _shown(stack, chat, "c2"),
            "rows": await _rows(stack, chat),
        }
    finally:
        await stack.start("host-2")


async def old_executor(stack: LiveStack, name: str, tree: Path) -> dict[str, Any]:
    """An executor of the old release beside a new one, then alone."""
    model, key = harness(stack, name), new_key()
    await stack.stop("host-1")
    await stack.start("host-1", controller="c2", program=[str(tree / ".venv/bin/cognis-executor")])
    try:
        hosts = []
        for number in range(4):
            chat = await _begin(stack, model, one := f"{key}{number}")
            hosts.append((await host_of(stack, chat), len(model.requests(one))))
        await stack.stop("host-2")
        chat = await stack.chat(model.agent)
        model.reply(key, "Later.")
        started = time.monotonic()
        await stack.say(chat, f"{key} alone", seconds=300)
        shown = await _shown(stack, chat, "c2")
        seconds = round(time.monotonic() - started, 1)
        await stack.start("host-2")
        return {
            "hosts": hosts,
            "alone": shown,
            "alone_seconds": seconds,
            "later": await stack.say(chat, f"{key} again"),
        }
    finally:
        await stack.stop("host-1")
        await stack.start("host-1", controller="c1")
        if "host-2" not in stack.processes:
            await stack.start("host-2")
