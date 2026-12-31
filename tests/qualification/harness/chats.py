"""Changes in the middle of a chat, load, and one long coding task."""

from __future__ import annotations

from typing import Any

from tests.qualification.harness.live_stack import CLAUDE_MODEL, CODEX_MODEL, PLAIN_MODEL, LiveStack
from tests.qualification.harness.scenarios import Harness, harness, new_key


def difference(model: Harness, before: Any, after: Any) -> dict[str, Any]:
    """Say which parts of a request a prompt cache can still serve."""
    if model.name == "claude":
        old, new = _plain(before.body), _plain(after.body)
        # The newest message is a plain string and becomes a text block later.
        first, second = _plain(before.messages), _plain(after.messages)
        fields = ("model", "system", "tools", "output_config", "thinking")
    else:
        old, new = before.body, after.body
        first, second = (
            [{k: v for k, v in item.items() if k != "id"} for item in body["input"]]
            for body in (old, new)
        )
        fields = ("model", "instructions", "tools", "reasoning", "prompt_cache_key")
    same = 0
    while same < min(len(first), len(second)) and first[same] == second[same]:
        same += 1
    changed = [name for name in fields if old.get(name) != new.get(name)]
    evidence: dict[str, Any] = {
        "changed": changed,
        "messages_kept": f"{same} of {len(first)}",
        "messages_new": len(second) - same,
    }
    if "tools" in changed:
        names = [{tool.get("name") for tool in body["tools"]} for body in (old, new)]
        evidence["tools"] = {"added": len(names[1] - names[0]), "gone": len(names[0] - names[1])}
    return evidence


def _plain(value: Any) -> Any:
    """Leave out the cache markers, which move with every request."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items() if key != "cache_control"}
    return [_plain(item) for item in value] if isinstance(value, list) else value


async def changes(stack: LiveStack, name: str) -> dict[str, Any]:
    """Change one thing at a time in one chat and compare the requests around it."""
    model, key = harness(stack, name), new_key()
    own = f"{name}/{CLAUDE_MODEL if name == 'claude' else CODEX_MODEL}"
    agent = f"changing-{key.lower()}"
    base = await stack.api("GET", f"/agents/{model.agent}")
    await stack.agent(
        agent,
        llm_config=base["llm_config"],
        execution={"executor_id": "tools-1", "additional_executors": [{"executor_id": "tools-2"}]},
        agent_profiles={
            "terse": {
                "profile_id": "terse",
                "description": "Short answers",
                "system_prompt_extra": "Answer in one word.",
            }
        },
    )
    skill = await stack.api(
        "POST",
        "/skills",
        {
            "name": f"Synthetic {key}",
            "description": "A synthetic skill.",
            "instructions": "SKILL-TEXT Write in lower case.",
            "agent_id": agent,
        },
    )
    if "tools-2" not in stack.processes:
        await stack.start("tools-2")
    chat = await stack.chat(agent)
    model.reply(key, ("bash", {"command": "echo first"}))
    model.reply(key, "Answer 0.")
    assert await stack.say(chat, f"{key} 0") == "Answer 0."

    async def guardrails(backend: str) -> None:
        capabilities = {"memory_backend": "none", "guardrails_backend": backend}
        await stack.api("PUT", f"/agents/{agent}", {"capabilities": capabilities})

    steps: list[tuple[str, Any]] = [
        ("nothing", None),
        ("effort", "/thinking low"),
        ("effort back", "/thinking clear"),
        ("profile", "/profile terse"),
        ("profile back", "/profile default"),
        ("skill", f"/skill {skill['skill_id']}"),
        ("executor", "/executor tools-2"),
        ("executor back", "/executor tools-1"),
        ("guardrails", lambda: guardrails("intaris")),
        ("guardrails back", lambda: guardrails("none")),
    ]
    evidence: dict[str, Any] = {}
    for number, (label, change) in enumerate(steps, 1):
        if isinstance(change, str):
            await stack.post(chat, change)
        elif change is not None:
            await change()
        before = model.requests(key)[-1]
        if "executor" in label or label == "guardrails":
            model.reply(key, ("bash", {"command": "echo $HOME"}))
        model.reply(key, f"Answer {number}.")
        answer = await stack.say(chat, f"{key} {number}")
        after = model.requests(key)[-1]
        if "executor" in label:
            # The result of this turn's echo $HOME names the executor that ran it.
            result = next(line for line in reversed(model.last(key)) if "home/" in line)
            evidence[f"{label}: home"] = [
                one for one in ("tools-1", "tools-2") if f"home/{one}" in result
            ]
        evidence[label] = {"answer": answer} | difference(model, before, after)
        evidence[label]["skill_text"] = "SKILL-TEXT" in after.dump()
    # To another provider and back.
    before = model.requests(key)[-1]
    await stack.post(chat, f"/model plain/{PLAIN_MODEL}")
    from tests.support.scripted_anthropic import text

    stack.plain.reply(text("From the other model."), key=key)
    there = await stack.say(chat, f"{key} there")
    await stack.post(chat, f"/model {own}")
    model.reply(key, "Back again.")
    back = await stack.say(chat, f"{key} back")
    evidence["other provider and back"] = {"answer": [there, back]} | difference(
        model, before, model.requests(key)[-1]
    )
    evidence["conversation"] = model.last(key)
    evidence["notices"] = [
        str(item.get("content"))[:200]
        for item in await stack.timeline(chat)
        if item.get("role") == "system"
    ]
    await stack.stop("tools-2")
    return evidence
