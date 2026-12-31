"""Work that a chat starts beside itself: delegates, managed chats, hooks, side threads, loops."""

from __future__ import annotations

from typing import Any

from tests.qualification.harness.live_stack import (
    CLAUDE_MODEL,
    CODEX_MODEL,
    PLAIN_MODEL,
    LiveStack,
    wait_for,
)
from tests.qualification.harness.scenarios import Harness, harness, new_key
from tests.qualification.harness.work import verdict

_IDENTITY = ("harness_session_id", "native_session_id", "anchor", "epoch", "revision")


async def sessions(stack: LiveStack, conversation_id: str) -> dict[str, dict[str, Any]]:
    """Return the harness sessions of a conversation by Cognis session."""
    rows = await stack.db.fetch(
        "SELECT * FROM harness_sessions WHERE conversation_id = $1", conversation_id
    )
    return {row["session_id"]: {name: row[name] for name in _IDENTITY} for row in rows}


def between(model: Harness, key: str, other: str) -> tuple[list[Any], list[Any]]:
    """Return the requests of a chat without those of its child, and those of the child."""
    mine, theirs = [], []
    for request in model.requests(key):
        (theirs if other in request.dump() else mine).append(request)
    return mine, theirs


async def _begin(stack: LiveStack, model: Harness, key: str) -> str:
    chat = await stack.chat(model.agent)
    model.reply(key, ("bash", {"command": "echo source"}))
    model.reply(key, "Source answer.")
    assert await stack.say(chat, f"{key} one") == "Source answer."
    return chat


async def _go_on(stack: LiveStack, model: Harness, key: str, chat: str) -> str:
    model.reply(key, "Source goes on.")
    return await stack.say(chat, f"{key} two")


async def forked_hook(stack: LiveStack, name: str) -> dict[str, Any]:
    """A hook that forks the chat after its first turn."""
    model, key, child = harness(stack, name), new_key(), new_key()
    hook = await stack.api(
        "POST",
        "/hooks",
        {
            "name": f"Synthetic {child}",
            "trigger": "turn_completed",
            "mode": "fork",
            "prompt": f"{child} Look back.",
        },
    )
    agent = f"hooked-{child.lower()}"
    await stack.agent(
        agent, llm_config=(await stack.api("GET", f"/agents/{model.agent}"))["llm_config"]
    )
    chat = await stack.chat(agent)
    await stack.api("PUT", f"/agents/{agent}/hooks", {"hook_id": hook["hook_id"]})
    model.reply(child, ("bash", {"command": "echo hook"}))
    model.reply(child, "Hook answer.")
    model.reply(key, ("bash", {"command": "echo source"}))
    model.reply(key, "Source answer.")
    await stack.say(chat, f"{key} one")
    before = await sessions(stack, chat)
    await wait_for(lambda: _count(between(model, key, child)[1], 2), 120, "the hook")
    after = await sessions(stack, chat)
    source = await stack.db.fetchval(
        "SELECT active_session_id FROM conversations WHERE conversation_id = $1", chat
    )
    answer = await _go_on(stack, model, key, chat)
    mine, theirs = between(model, key, child)
    return {
        "source_before": before.get(source),
        "source_after": after.get(source),
        "sessions": len(after),
        "answer": answer,
        "child_reads_source_cache": model.view.continues(mine[1], theirs[0]),
        "child_steps_extend": model.view.continues(theirs[0], theirs[1]),
        "source_extends": [
            model.view.continues(a, b) for a, b in zip(mine, mine[1:], strict=False)
        ],
        "child": model.view.conversation(theirs[1]),
    }


async def side_thread(stack: LiveStack, name: str) -> dict[str, Any]:
    """``/btw`` beside a chat."""
    model, key, child = harness(stack, name), new_key(), new_key()
    chat = await _begin(stack, model, key)
    before = await sessions(stack, chat)
    model.reply(child, "Side answer.")
    await stack.post(chat, f"/btw {child} what was that?")
    await wait_for(lambda: _count(between(model, key, child)[1], 1), 120, "the side thread")
    after = await sessions(stack, chat)
    answer = await _go_on(stack, model, key, chat)
    mine, theirs = between(model, key, child)
    return {
        "source_kept": all(after[session] == value for session, value in before.items()),
        "sessions": len(after),
        "answer": answer,
        "child_reads_source_cache": model.view.continues(mine[1], theirs[0]),
        "source_extends": [
            model.view.continues(a, b) for a, b in zip(mine, mine[1:], strict=False)
        ],
        "child": model.view.conversation(theirs[0]),
    }


async def delegate(stack: LiveStack, name: str) -> dict[str, Any]:
    """Two joined specialists at once, then the chat goes on."""
    model, key = harness(stack, name), new_key()
    children = [new_key(), new_key()]
    provider, target = ("claude", CLAUDE_MODEL) if name == "claude" else ("codex", CODEX_MODEL)
    # Specialists follow the default route.
    route = "UPDATE model_routing SET provider_id = $1, model = $2 WHERE task_type = 'default'"
    await stack.db.execute(route, provider, target)
    chat = await _begin(stack, model, key)
    calls = [
        ("delegate", {"task": f"{one} Look around.", "agent_id": "system:explore"})
        for one in children
    ]
    model.reply(key, *calls)
    for one in children:
        for side in (model, _plain(stack)):
            side.reply(one, "Specialist answer.")
    await stack.say(chat, f"{key} delegate")
    rows = await sessions(stack, chat)
    served = {
        one: [
            side.name
            for side in (model, _plain(stack))
            for r in side.requests(one)
            if not any(key in line for line in side.view.conversation(r))
        ]
        for one in children
    }
    own = model.requests(key)
    await stack.db.execute(route, "plain", PLAIN_MODEL)
    return {
        "served_by": served,
        "sessions": len(rows),
        "native_sessions": len({row["native_session_id"] for row in rows.values()}),
        "answer": await _go_on(stack, model, key, chat),
        "breaks": model.breaks(key),
        "source": model.view.conversation(own[-1]),
    }


async def managed(stack: LiveStack, name: str) -> dict[str, Any]:
    """A chat that starts another chat, sends a second message to it and goes on."""
    model, key, child = harness(stack, name), new_key(), new_key()
    chat = await _begin(stack, model, key)
    start = {
        "agent_id": model.agent,
        "title": "Synthetic child",
        "initial_message": f"{child} Start.",
        "wait": True,
    }
    model.reply(key, ("agent_conversation_create", start))
    model.reply(child, ("bash", {"command": "echo managed"}))
    model.reply(child, "Child answer.")
    model.reply(child, "Source saw the child.")
    answer = await stack.say(chat, f"{key} manage")
    target = await stack.db.fetchval(
        "SELECT conversation_id FROM conversations WHERE title = 'Synthetic child'"
        " ORDER BY created_at DESC LIMIT 1"
    )
    again = {"conversation_id": target, "message": f"{child} More.", "wait": True}
    model.reply(key, ("agent_conversation_send", again))
    model.reply(child, "Second child answer.")
    model.reply(child, "Source saw it again.")
    second = await stack.say(chat, f"{key} send")
    theirs = [r for r in model.requests(child) if key not in r.dump()]
    return {
        "answers": [answer, second],
        "source_sessions": await sessions(stack, chat),
        "child_sessions": await sessions(stack, target),
        "child_requests": len(theirs),
        "child_extends": [
            model.view.continues(a, b) for a, b in zip(theirs, theirs[1:], strict=False)
        ],
        "source_breaks": model.breaks(key),
        "child": model.view.conversation(theirs[-1]),
    }


async def loop_and_goal(stack: LiveStack, name: str) -> dict[str, Any]:
    """``/loop`` with two iterations, then ``/goal`` with one rejected answer."""
    model, key = harness(stack, name), new_key()
    chat = await _begin(stack, model, key)
    model.reply(key, ("loop_next", {"delay_seconds": 60, "reason": "Once more."}), "Iteration.")
    model.reply(key, "Iteration one done.")
    model.reply(key, ("loop_stop", {"reason": "Enough."}))
    model.reply(key, "Iteration two done.")
    before = len(model.requests(key))
    await stack.post(chat, f"/loop {key} check")
    await wait_for(lambda: _count(model.requests(key), before + 4), 240, "two iterations")
    await stack.settled(chat)
    loop = {"requests": len(model.requests(key)) - before, "breaks": model.breaks(key)}
    goal = new_key()
    verdict(stack, goal, "revise", "GOAL-FEEDBACK try again.")
    verdict(stack, goal, "approved")
    model.reply(goal, "Not yet.")
    model.reply(goal, "Now it is.")
    before = len(model.requests(key))
    await stack.post(chat, f"/goal {goal} say it")
    await wait_for(lambda: _count(model.requests(key), before + 2), 240, "the goal")
    await stack.settled(chat)
    return {
        "loop": loop,
        "goal": {"requests": len(model.requests(key)) - before, "breaks": model.breaks(key)},
        "sessions": await sessions(stack, chat),
        "conversation": model.last(key),
    }


def _plain(stack: LiveStack) -> Harness:
    """The ordinary model, seen like a harness."""
    base = harness(stack, "claude")
    return Harness("plain", base.agent, stack.plain, base.make, base.view)


async def _count(requests: list[Any], count: int) -> bool:
    return len(requests) >= count
