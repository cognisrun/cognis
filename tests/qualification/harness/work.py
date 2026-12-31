"""Tasks on harness providers: steps, revisions, gates, waits and recovery."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from tests.qualification.harness.live_stack import LiveStack, wait_for
from tests.qualification.harness.scenarios import Harness, harness, new_key, shape
from tests.support import scripted_anthropic

DONE = {"completed", "failed", "cancelled"}


def verdict(stack: LiveStack, key: str, decision: str, feedback: str = "") -> None:
    """Script the answer of the evaluator, which runs on the ordinary model."""
    answer = json.dumps({"decision": decision, "reasoning": "Synthetic.", "feedback": feedback})
    stack.plain.reply(scripted_anthropic.text(answer), key=key)


async def task(
    stack: LiveStack, model: Harness, key: str, steps: list[dict[str, Any]], **options: Any
) -> str:
    """Store a workflow, start a task on it and return the task ID."""
    workflow = await stack.api(
        "POST", "/workflows", {"name": f"Synthetic {key}", "steps": steps, **options}
    )
    created = await stack.api(
        "POST",
        "/tasks",
        {
            "agent_id": model.agent,
            "title": "Synthetic",
            "description": f"{key} Write one line.",
            "workflow_id": workflow["workflow_id"],
            "status": "ready",
            "start_immediately": True,
        },
    )
    return str(created["task_id"])


def step(name: str, *, evaluate: bool = False, deliverable: bool = False, **more: Any) -> Any:
    """Describe a run step."""
    completion = {"evaluate": evaluate} | more.pop("completion", {})
    return {
        "name": name,
        "type": "run",
        "prompt": f"Do the {name}.",
        "completion": completion,
        "require_deliverable": deliverable,
        **more,
    }


async def status(stack: LiveStack, task_id: str) -> str:
    """Return the status of a task."""
    return str(await stack.db.fetchval("SELECT status FROM tasks WHERE task_id = $1", task_id))


async def reach(stack: LiveStack, task_id: str, *states: str, seconds: float = 180) -> str:
    """Wait until a task has one of the states."""

    async def there() -> bool:
        return await status(stack, task_id) in states

    await wait_for(there, seconds, f"{task_id} to be {states}")
    return await status(stack, task_id)


async def runs(stack: LiveStack, task_id: str) -> list[dict[str, Any]]:
    """Return the step runs of a task with the harness session each one used."""
    rows = await stack.db.fetch(
        "SELECT r.step_name, r.status, r.attempt, r.session_id, r.deliverable_id,"
        " h.harness_session_id, h.epoch, h.executor_id FROM step_runs r LEFT JOIN"
        " harness_sessions h ON h.session_id = r.session_id WHERE r.task_id = $1"
        " ORDER BY r.started_at",
        task_id,
    )
    return [dict(row) for row in rows]


async def workflow(stack: LiveStack, name: str) -> dict[str, Any]:
    """Silence, a rejected deliverable, a revision, a gate and a second step."""
    model, key = harness(stack, name), new_key()
    model.reply(key, "I think that is all.")
    model.reply(key, ("bash", {"command": "echo looked"}))
    model.reply(key, ("write_deliverable", {"title": "Line", "content": "Version one."}))
    model.reply(key, ("step_complete", {"summary": "Wrote version one."}))
    verdict(stack, key, "revise", "FEEDBACK-1 add a number.")
    model.reply(key, ("write_deliverable", {"title": "Line", "content": "Version two: 2."}))
    model.reply(key, ("step_complete", {"summary": "Wrote version two."}))
    verdict(stack, key, "approved")
    gate = {
        "message": "Go on?",
        "input": ["draft"],
        "options": [{"label": "Yes", "action": "continue"}],
    }
    task_id = await task(
        stack,
        model,
        key,
        [
            step("draft", evaluate=True, deliverable=True),
            {"name": "approve", "type": "gate", "gate": gate, "require_deliverable": False},
            step("finish"),
        ],
        interaction={"mode": "explicit_gates"},
    )
    at_gate = await reach(stack, task_id, "awaiting_input", "paused", *DONE)
    first = await runs(stack, task_id)
    draft_requests = len(model.requests(key))
    draft = model.last(key)
    draft_breaks = model.breaks(key)
    model.reply(key, ("step_complete", {"summary": "Finished."}))
    await stack.api(
        "POST", f"/tasks/{task_id}/gate-response", {"step_name": "approve", "action": "continue"}
    )
    end = await reach(stack, task_id, *DONE)
    last = await runs(stack, task_id)
    deliverables = await stack.db.fetch(
        "SELECT d.deliverable_id, d.version, d.status FROM deliverables d JOIN step_runs r"
        " USING (step_run_id) WHERE r.task_id = $1 ORDER BY d.created_at",
        task_id,
    )
    return {
        "at_gate": at_gate,
        "end": end,
        "runs_at_gate": first,
        "runs": last,
        "draft_requests": draft_requests,
        "draft_breaks": draft_breaks,
        "draft": draft,
        "requests": len(model.requests(key)),
        "deliverables": [tuple(row) for row in deliverables],
    }


async def model_limit(stack: LiveStack, name: str) -> dict[str, Any]:
    """A step that waits for an account limit and goes on in the same harness session.

    The wait is five hours for Cognis; the scenario moves the scheduled time forward and
    restarts the session hosts, because no session is open for that long.
    """
    model, key = harness(stack, name), new_key()
    model.reply(key, ("bash", {"command": "echo before"}))
    limit(model, key)
    task_id = await task(stack, model, key, [step("only")])

    async def deferred() -> bool:
        row = await stack.db.fetchrow(
            "SELECT status, scheduled_for FROM tasks WHERE task_id = $1", task_id
        )
        return row["status"] == "ready" and row["scheduled_for"] is not None

    await wait_for(deferred, 180, "the task to wait")
    row = dict(
        await stack.db.fetchrow(
            "SELECT status, result_summary, scheduled_for - now() AS wait FROM tasks"
            " WHERE task_id = $1",
            task_id,
        )
    )
    before = len(model.requests(key))
    for host in ("host-1", "host-2"):
        await stack.stop(host)
        await stack.start(host)
    await clear_limits(stack)
    model.reply(key, ("step_complete", {"summary": "After the limit."}))
    await stack.db.execute("UPDATE tasks SET scheduled_for = now() WHERE task_id = $1", task_id)
    end = await reach(stack, task_id, *DONE)
    return {
        "waiting": {**row, "wait": str(row["wait"])},
        "end": end,
        "requests": [before, len(model.requests(key))],
        "breaks": model.breaks(key),
        "conversation": model.last(key),
        "runs": await runs(stack, task_id),
    }


async def clear_limits(stack: LiveStack) -> None:
    """Forget account limits, as if their time had passed."""
    process = await asyncio.create_subprocess_exec(
        "docker",
        "exec",
        "harness-live-redis",
        "redis-cli",
        "flushall",
        stdout=asyncio.subprocess.DEVNULL,
    )
    await process.wait()


async def model_wait_limit(stack: LiveStack, name: str) -> dict[str, Any]:
    """``max_model_wait_seconds`` ends the wait at once and the workflow goes on."""
    model, key = harness(stack, name), new_key()
    limit(model, key)
    started = time.monotonic()
    limited = {"max_model_wait_seconds": 60, "on_exhausted": "continue"}
    task_id = await task(stack, model, key, [step("only", completion=limited)])
    end = await reach(stack, task_id, *DONE)
    await clear_limits(stack)
    return {
        "end": end,
        "seconds": round(time.monotonic() - started, 1),
        "requests": len(model.requests(key)),
        "runs": await runs(stack, task_id),
    }


async def executor_wait(stack: LiveStack, name: str) -> dict[str, Any]:
    """A step whose tool executor goes away, and one without any session executor."""
    model = harness(stack, name)
    evidence: dict[str, Any] = {}
    for away in (["tools-1"], ["host-1", "host-2"]):
        key = new_key()
        model.reply(key, ("bash", {"command": "sleep 6; echo first"}))
        model.reply(key, ("bash", {"command": "echo second"}))
        model.reply(key, ("step_complete", {"summary": "Done."}))
        task_id = await task(stack, model, key, [step("only")])
        await wait_for(lambda key=key: _seen(model, key, 1), 90, "the first call")
        await asyncio.sleep(2)
        for one in away:
            await stack.stop(one)
        await asyncio.sleep(30)
        row = await stack.db.fetchrow(
            "SELECT status, result_summary FROM tasks WHERE task_id = $1", task_id
        )
        for one in away:
            await stack.start(one)
        await stack.db.execute(
            "UPDATE tasks SET scheduled_for = now() WHERE task_id = $1 AND status = 'ready'",
            task_id,
        )
        evidence[away[0]] = {
            "while_away": dict(row),
            "end": await reach(stack, task_id, *DONE, "awaiting_input", "paused"),
            "breaks": model.breaks(key),
            "conversation": model.last(key),
            "runs": await runs(stack, task_id),
        }
    return evidence


async def recovery(stack: LiveStack, name: str) -> dict[str, Any]:
    """Kill the controller of a task while its tool runs; the other one recovers it."""
    model, key = harness(stack, name), new_key()
    marks = stack.directory / "home" / "tools-1" / "work" / f"{key}.txt"
    model.reply(key, ("bash", {"command": "echo ready"}))
    model.reply(key, ("bash", {"command": f"echo run >> {marks}; sleep 15; echo slept"}))
    model.reply(key, ("step_complete", {"summary": "Recovered."}))
    task_id = await task(stack, model, key, [step("only")])
    await wait_for(lambda: _exists(marks), 90, "the tool")
    owner = await stack.db.fetchval(
        "SELECT owner_id FROM coordination_leases WHERE resource_key LIKE '%' || $1", task_id
    )
    victim = "c1" if str(owner).startswith("c1") else "c2"
    before = await runs(stack, task_id)
    started = time.monotonic()
    await stack.stop(victim, kill=True)
    end = await reach(stack, task_id, *DONE, "awaiting_input", "paused", seconds=400)
    evidence = {
        "owner": owner,
        "end": end,
        "seconds": round(time.monotonic() - started, 1),
        "marks": marks.read_text().split(),
        "breaks": model.breaks(key),
        "conversation": model.last(key),
        "shape": shape(model.last(key)),
        "before": before,
        "runs": await runs(stack, task_id),
    }
    await stack.start(victim)
    await stack.return_home(victim)
    return evidence


def limit(model: Harness, key: str) -> None:
    """Script an account limit that ends in five hours."""
    ends = int(time.time()) + 18_000
    if model.name == "claude":
        name = "anthropic-ratelimit-unified"
        headers = {
            f"{name}-status": "rejected",
            f"{name}-reset": str(ends),
            f"{name}-representative-claim": "five_hour",
        }
        model.api.fail(429, headers=headers, message="Synthetic limit.", key=key)
    else:
        headers = {
            "x-codex-primary-used-percent": "100",
            "x-codex-primary-window-minutes": "300",
            "x-codex-primary-reset-at": str(ends),
        }
        error = {"type": "usage_limit_reached", "resets_at": ends, "plan_type": "pro"}
        model.api.fail(429, headers=headers, message="Synthetic limit.", key=key, **error)


async def _seen(model: Harness, key: str, count: int) -> bool:
    return len(model.requests(key)) >= count


async def _exists(path: Any) -> bool:
    return bool(path.exists())
