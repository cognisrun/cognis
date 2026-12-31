"""Many chats at once on few session slots."""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import time
from typing import Any

import httpx
import psutil

from tests.qualification.harness.live_stack import PLAIN_MODEL, LiveStack
from tests.qualification.harness.scenarios import Harness, harness, new_key
from tests.support import scripted_anthropic
from tests.unit import test_harness_chat as claude_view

_METRIC = re.compile(r"^(cognis_event_loop_\w+)(?:\{le=\"([^\"]+)\"\})? (\S+)$", re.MULTILINE)
_BUSY = "session on the executor is busy"


class _Pause(asyncio.Event):
    """A held answer that goes on by itself."""

    def __init__(self, seconds: float) -> None:
        super().__init__()
        self.seconds = seconds

    async def wait(self) -> bool:  # type: ignore[override]
        await asyncio.sleep(self.seconds)
        return True


async def load(stack: LiveStack, name: str, chats: int = 20, turns: int = 4) -> dict[str, Any]:
    """Let every chat work without a break; a person whose message was refused sends it again.

    ``plain`` runs the same load on a model whose requests Cognis builds, for comparison.
    """
    model = await _plain(stack) if name == "plain" else harness(stack, name)
    keys = [new_key() for _ in range(chats)]
    refused = dict.fromkeys(keys, 0)
    other: list[str] = []
    seconds: list[float] = []
    samples: list[dict[str, float]] = []
    done = asyncio.Event()

    async def talk(key: str, via: str) -> None:
        chat = await stack.chat(model.agent)
        for number in range(turns):
            while True:
                model.api._waiting(key).clear()
                model.reply(
                    key,
                    ("bash", {"command": f"echo {number}"}),
                    hold=_Pause(random.uniform(1, 3)),
                )
                model.reply(key, f"Answer {number}.", hold=_Pause(random.uniform(1, 3)))
                started = time.monotonic()
                answer = await stack.say(chat, f"{key} {number}", via=via, seconds=300)
                seconds.append(time.monotonic() - started)
                if answer == f"Answer {number}.":
                    break
                shown = str((await stack.timeline(chat))[-2:])
                if _BUSY not in shown:
                    other.append(f"{key} turn {number}: {answer!r} {shown[:600]}")
                    if len(other) > 2 * chats:
                        return
                refused[key] += 1
                await asyncio.sleep(random.uniform(1, 4))

    async def watch() -> None:
        while not done.is_set():
            samples.append(_sample(stack))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(done.wait(), 2)

    before, start = await _loop_metrics(stack), _sample(stack)
    begun = time.monotonic()
    watching = asyncio.create_task(watch())
    failures = await asyncio.gather(
        *(talk(key, ("c1", "c2")[place % 2]) for place, key in enumerate(keys)),
        return_exceptions=True,
    )
    elapsed = time.monotonic() - begun
    done.set()
    await watching
    after, end = await _loop_metrics(stack), _sample(stack)
    seconds.sort()
    return {
        "seconds": round(elapsed, 1),
        "requests": sum(len(model.requests(key)) for key in keys),
        "turns": chats * turns,
        "refused": sum(refused.values()),
        "chats_refused": sum(1 for count in refused.values() if count),
        "other_failures": other,
        "exceptions": [repr(failure) for failure in failures if failure],
        "turn_seconds": {
            "median": round(seconds[len(seconds) // 2], 1) if seconds else None,
            "longest": round(seconds[-1], 1) if seconds else None,
        },
        "breaks": sum(len(model.breaks(key)) for key in keys),
        "loop": {
            controller: {
                label: after[controller][label] - before[controller].get(label, 0)
                for label in after[controller]
            }
            for controller in after
        },
        "memory_mb": {
            process: {
                "start": start.get(process, 0),
                "peak": max(sample.get(process, 0) for sample in samples),
                "end": end.get(process, 0),
            }
            for process in end
        },
        "files": {executor: _files(stack, executor) for executor in ("host-1", "host-2")},
    }


async def _plain(stack: LiveStack) -> Harness:
    agent = f"plain-{new_key().lower()}"
    await stack.agent(agent, llm_config={"provider_id": "plain", "model": PLAIN_MODEL})
    return Harness("plain", agent, stack.plain, scripted_anthropic, claude_view)


async def _loop_metrics(stack: LiveStack) -> dict[str, dict[str, float]]:
    """Return how often each controller's event loop was at most so late."""
    found: dict[str, dict[str, float]] = {}
    for controller in ("c1", "c2"):
        with contextlib.suppress(httpx.HTTPError):
            shown = (await stack.http.get(f"{stack.url(controller)}/api/metrics")).text
            found[controller] = {
                f"<= {limit} s" if limit else metric.removeprefix("cognis_event_loop_"): float(
                    value
                )
                for metric, limit, value in _METRIC.findall(shown)
                if limit or metric.endswith(("_count", "stalls_total"))
            }
    return found


def _sample(stack: LiveStack) -> dict[str, float]:
    """Return resident memory in MB for each process, and of all harness processes."""
    sample: dict[str, float] = {}
    for name in ("c1", "c2", "host-1", "host-2"):
        with contextlib.suppress(psutil.Error, KeyError):
            size = psutil.Process(stack.processes[name].pid).memory_info().rss
            sample[name] = round(size / 2**20)
    harnesses = stack.harness_processes()
    sample["harness_count"] = len(harnesses)
    total = 0
    for process in harnesses:
        with contextlib.suppress(psutil.Error):
            total += process.memory_full_info().pss
    sample["harness_shared_out"] = round(total / 2**20)
    return sample


def _files(stack: LiveStack, executor: str) -> dict[str, int]:
    """Count what a host keeps on disk for its sessions."""
    home = stack.directory / "home" / executor
    places = {"tmp": home / "tmp", "run": home / "data/cognis-executor/harness/run"}
    return {
        name: sum(1 for _ in path.iterdir()) if path.exists() else 0
        for name, path in places.items()
    }
