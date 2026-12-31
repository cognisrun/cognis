"""One long coding task, with a transcript of everything the models received."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from tests.qualification.harness.live_stack import (
    CLAUDE_MODEL,
    CODEX_MODEL,
    PLAIN_MODEL,
    LiveStack,
    wait_for,
)
from tests.qualification.harness.scenarios import Harness, harness, new_key
from tests.support import scripted_anthropic
from tests.unit import test_harness_chat as claude_view

_FILES = {
    "README.md": "# tinystats\n\nSmall statistics helpers.\n\n- `mean(values)`\n- `median(values)`\n",
    "src/tinystats/__init__.py": "from .stats import mean, median\n",
    "src/tinystats/stats.py": '''"""Statistics over a list of numbers."""


def mean(values):
    return sum(values) / len(values)


def median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2]
''',
    "src/tinystats/cli.py": '''"""Print a statistic of the numbers on the command line."""

import sys

from tinystats import stats


def main(arguments):
    name, *numbers = arguments
    print(getattr(stats, name)([float(number) for number in numbers]))


if __name__ == "__main__":
    main(sys.argv[1:])
''',
    "tests/test_stats.py": """import unittest

from tinystats.stats import mean, median


class StatsTest(unittest.TestCase):
    def test_mean(self):
        self.assertEqual(mean([1, 2, 3]), 2)

    def test_median_odd(self):
        self.assertEqual(median([3, 1, 2]), 2)

    def test_median_even(self):
        self.assertEqual(median([4, 1, 3, 2]), 2.5)


if __name__ == "__main__":
    unittest.main()
""",
}
_MEDIAN = "    return ordered[len(ordered) // 2]\n"
_MEDIAN_FIXED = """    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2
"""
_PERCENTILE = '''

def percentile(values, share):
    """Return the value below which ``share`` percent of the values lie."""
    ordered = sorted(values)
    place = (len(ordered) - 1) * share / 100
    low = int(place)
    return ordered[low]
'''
_PERCENTILE_FIXED = """    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)
"""
_PERCENTILE_TEST = """import unittest

from tinystats.stats import percentile


class PercentileTest(unittest.TestCase):
    def test_ends(self):
        self.assertEqual(percentile([10, 20, 30], 0), 10)
        self.assertEqual(percentile([10, 20, 30], 100), 30)

    def test_between(self):
        self.assertEqual(percentile([10, 20], 50), 15)
"""
_EMPTY_TEST = """import unittest

from tinystats.stats import mean


class EmptyTest(unittest.TestCase):
    def test_empty(self):
        with self.assertRaisesRegex(ValueError, "no values"):
            mean([])
"""


async def coding(stack: LiveStack, name: str, transcript: Path) -> dict[str, Any]:
    """Four messages, about 40 tool calls, one native compaction and one fallback."""
    model, key = harness(stack, name), new_key()
    repo = _repository(stack, key)
    agent, plain = await _agent(stack, model, key)
    chat = await stack.chat(agent)
    model.api.summary = f"{key} The median is fixed and committed. Percentile is being added."
    tests = f"cd {repo} && PYTHONPATH=src python3 -m unittest discover -s tests 2>&1 | tail -20"
    stats, cli, readme = (
        f"{repo}/src/tinystats/stats.py",
        f"{repo}/src/tinystats/cli.py",
        f"{repo}/README.md",
    )

    def commit(message: str) -> tuple[str, dict[str, Any]]:
        return "bash", {"command": f"cd {repo} && git add . && git commit -qm '{message}'"}

    def read(path: str) -> tuple[str, dict[str, Any]]:
        return "read", {"file_path": path}

    def edit(
        path: str, old: str, new: str, *, patch: bool = name == "codex"
    ) -> tuple[str, dict[str, Any]]:
        if patch:
            # Models of OpenAI get this tool instead.
            removed = "".join(f"-{line}\n" for line in old.splitlines())
            added = "".join(f"+{line}\n" for line in new.splitlines())
            return _patch(f"*** Update File: {path}\n@@\n{removed}{added}")
        return "edit", {"file_path": path, "old_string": old, "new_string": new}

    def write(
        path: str, content: str, *, patch: bool = name == "codex"
    ) -> tuple[str, dict[str, Any]]:
        if patch:
            added = "".join(f"+{line}\n" for line in content.splitlines())
            return _patch(f"*** Add File: {path}\n{added}")
        return "write", {"file_path": path, "content": content}

    # 1. Fix a failing test.
    for calls in (
        [
            ("glob", {"pattern": "**/*.py", "path": str(repo)}),
            ("bash", {"command": f"cd {repo} && git log --oneline && git status --short"}),
            read(readme),
        ],
        [read(stats), read(f"{repo}/tests/test_stats.py"), read(cli)],
        [("bash", {"command": tests})],
        [("grep", {"pattern": "median", "path": str(repo)})],
        [edit(stats, _MEDIAN, _MEDIAN_FIXED)],
        [("bash", {"command": tests})],
        [commit("fix: median of an even number of values")],
    ):
        model.reply(key, *calls)
    model.reply(key, "The median of an even number of values is fixed; all tests pass.")
    answers = [await stack.say(chat, f"{key} A test in {repo} fails. Find the cause and fix it.")]

    # 2. A feature with a background run; the harness compacts in the middle of the turn.
    start = len(model.requests(key))
    hold = asyncio.Event()
    model.reply(key, read(stats), read(cli))
    model.reply(key, edit(stats, _MEDIAN_FIXED, _MEDIAN_FIXED + _PERCENTILE))
    model.reply(
        key,
        write(f"{repo}/tests/test_percentile.py", _PERCENTILE_TEST),
    )
    model.reply(key, ("bash", {"command": f"sleep 5; {tests}", "run_in_background": True}))
    model.reply(
        key,
        "While the tests run, the command gets its usage text.",
        edit(
            cli,
            "    name, *numbers",
            '    if not arguments:\n        sys.exit("usage: tinystats NAME NUMBER...")\n    name, *numbers',
        ),
        hold=hold,
    )
    question = "Add percentile(values, share) with tests. Run the tests in the background."
    turn = asyncio.create_task(stack.say(chat, f"{key} {question}", seconds=300))
    await wait_for(lambda: _count(model, key, start + 5), 120, "the background command")
    shell = re.search(r"shell_id\W+([\w-]+)", " ".join(model.last(key)[-2:]))
    assert shell is not None, model.last(key)[-2:]
    model.reply(key, ("bash", {"command": "sleep 6"}))
    model.reply(key, ("bash_output", {"shell_id": shell[1]}))
    # This answer reports a full window, so the harness compacts before it goes on.
    model.reply(key, read(f"{repo}/tests/test_percentile.py"), read(stats), input_tokens=95_000)
    model.reply(key, edit(stats, "    return ordered[low]\n", _PERCENTILE_FIXED))
    model.reply(
        key,
        ("bash", {"command": tests}),
        (
            "bash",
            {"command": f"cd {repo} && PYTHONPATH=src python3 -m tinystats.cli median 4 1 3 2"},
        ),
        ("bash", {"command": f"cd {repo} && git diff --stat"}),
    )
    model.reply(key, commit("feat: percentile"))
    model.reply(key, "percentile() interpolates between neighbours; all tests pass.")
    hold.set()
    answers.append(await turn)

    # 3. The provider is overloaded in the middle; the next target of the route finishes.
    model.reply(key, read(readme), ("grep", {"pattern": "^def ", "path": f"{repo}/src"}))
    model.reply(
        key,
        edit(readme, "- `median(values)`\n", "- `median(values)`\n- `percentile(values, share)`\n"),
    )
    for _ in range(3):
        model.api.fail(529 if name == "claude" else 503, key=key)
    for calls in (
        # The compaction began a new Cognis session, which has not read this file.
        [read(stats)],
        [
            edit(
                stats,
                "    return sum(values) / len(values)\n",
                '    if not values:\n        raise ValueError("no values")\n    return sum(values) / len(values)\n',
                patch=False,
            )
        ],
        [write(f"{repo}/tests/test_empty.py", _EMPTY_TEST, patch=False)],
        [("bash", {"command": tests})],
        [commit("feat: refuse an empty list")],
    ):
        plain.reply(key, *calls)
    plain.reply(key, "The README lists percentile, and mean() refuses an empty list.")
    question = "Document percentile and let mean() refuse an empty list."
    answers.append(await stack.say(chat, f"{key} {question}", seconds=300))
    failed = len(model.api._waiting(key))
    model.api._waiting(key).clear()

    # 4. After a break the harness serves again and goes on with its own session.
    await asyncio.sleep(40)
    for calls in (
        [
            ("bash", {"command": f"cd {repo} && git status --short"}),
            ("bash", {"command": f"cd {repo} && git log --oneline"}),
            ("glob", {"pattern": "tests/*.py", "path": str(repo)}),
        ],
        [read(readme), read(stats)],
        [
            edit(
                stats,
                "def median(values):\n",
                'def median(values):\n    """Return the middle value."""\n',
            )
        ],
        [("bash", {"command": tests})],
        [commit("docs: describe median")],
        [("bash", {"command": f"cd {repo} && git status --short && git log --oneline"})],
    ):
        model.reply(key, *calls)
    model.reply(key, "median() has a docstring, everything is committed.")
    question = "Give median() a docstring and check that everything is committed."
    answers.append(await stack.say(chat, f"{key} {question}", seconds=300))

    requests = [
        (one.name, request)
        for request in _in_order(model, plain, key)
        for one in ((model,) if request in model.api.requests else (plain,))
    ]
    calls = write_transcript(transcript, requests, model, plain)
    log = _run(repo, "git", "log", "--oneline")
    return {
        "answers": answers,
        "tool_calls": calls,
        "requests": [who for who, _ in requests],
        "unused_failures": failed,
        "breaks": model.breaks(key),
        "commits": log.splitlines(),
        "tests": subprocess.run(["sh", "-c", tests], capture_output=True, text=True).stdout,
        "sessions": [
            dict(row)
            for row in await stack.db.fetch(
                "SELECT session_id, epoch, revision, executor_id FROM harness_sessions"
                " WHERE conversation_id = $1",
                chat,
            )
        ],
        "timeline": [
            str(item.get("content"))[:200]
            for item in await stack.timeline(chat)
            if item["kind"] == "message"
        ],
        "transcript": str(transcript),
    }


def _patch(section: str) -> tuple[str, dict[str, Any]]:
    return "apply_patch", {"patchText": f"*** Begin Patch\n{section}*** End Patch\n"}


def _repository(stack: LiveStack, key: str) -> Path:
    repo = stack.directory / "home" / "tools-1" / "work" / f"tinystats-{key.lower()}"
    for path, content in _FILES.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(content)
    (repo / ".gitignore").write_text("__pycache__/\n")
    _run(repo, "git", "init", "-q", "-b", "main")
    _run(repo, "git", "config", "user.email", "alice@example.com")
    _run(repo, "git", "config", "user.name", "Alice")
    _run(repo, "git", "add", ".")
    _run(repo, "git", "commit", "-qm", "feat: mean and median")
    return repo


def _run(directory: Path, *command: str) -> str:
    done = subprocess.run(command, cwd=directory, capture_output=True, text=True, check=True)
    return done.stdout


async def _agent(stack: LiveStack, model: Harness, key: str) -> tuple[str, Harness]:
    """Create an agent on a route: the harness with a small window, then the ordinary model."""
    marker = key.lower()
    model_id = CLAUDE_MODEL if model.name == "claude" else CODEX_MODEL
    await stack.provider(
        f"small-{marker}",
        "claude_code" if model.name == "claude" else "codex_cli",
        model_id,
        model.api.url,
        context_window=100_000,
    )
    targets = [(f"small-{marker}", model_id), ("plain", PLAIN_MODEL)]
    await stack.api(
        "POST",
        "/inference-routes",
        {
            "name": f"coding-{marker}",
            "owner_scope": "global",
            "targets": [
                {"provider_id": provider, "model": one, "priority": place}
                for place, (provider, one) in enumerate(targets)
            ],
            "recovery": {"max_retries_per_target": 0},
        },
    )
    await stack.db.execute(
        "INSERT INTO settings (key, value, category, updated_at)"
        " VALUES ('session.route_failback_idle_seconds', '5', 'session', now())"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value"
    )
    agent = f"coder-{marker}"
    await stack.agent(agent, llm_config={"model": f"cognis/coding-{marker}"})
    plain = Harness("plain", agent, stack.plain, scripted_anthropic, claude_view)
    return agent, plain


async def _count(model: Harness, key: str, count: int) -> bool:
    return len(model.requests(key)) >= count


def _in_order(model: Harness, plain: Harness, key: str) -> list[Any]:
    """Return the requests of both models in the order they came."""
    own = [*model.requests(key), *(r for r in plain.requests(key) if r.body.get("tools"))]
    return sorted(own, key=lambda request: request.received)


def write_transcript(
    path: Path, requests: list[tuple[str, Any]], model: Harness, plain: Harness
) -> int:
    """Write every request: what it keeps from the one before it, and all that is new."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# What the models received",
        "",
        "Every model request of the run, in order. Each shows how much of the previous request",
        "to the same model it repeats unchanged (a prompt cache can read that part), and the full",
        "text of everything else. Nothing is shortened except the tool schemas and the base",
        "instructions, which are in the JSON files next to this one.",
        "",
    ]
    seen: dict[str, tuple[dict[str, Any], list[Any]]] = {}
    calls: set[str] = set()
    for number, (who, request) in enumerate(requests, 1):
        (path.parent / f"request-{number:02}-{who}.json").write_text(
            json.dumps(request.body, indent=1, ensure_ascii=False), "utf-8"
        )
        body = claude_view._plain(request.body)
        messages = claude_view._plain(
            request.messages if hasattr(request, "messages") else request.input
        )
        fields = {k: v for k, v in body.items() if k not in ("messages", "input")}
        old_fields, old = seen.get(who, ({}, []))
        same = 0
        while same < min(len(old), len(messages)) and old[same] == messages[same]:
            same += 1
        lines += [f"## Request {number}: {who}", ""]
        if old:
            changed = [k for k in {*fields, *old_fields} if fields.get(k) != old_fields.get(k)]
            lines.append(
                f"Repeats {same} of {len(old)} earlier messages."
                f" Other fields: {'changed ' + ', '.join(sorted(changed)) if changed else 'same'}."
            )
        else:
            system = json.dumps(fields.get("system") or fields.get("instructions") or "")
            names = [tool.get("name", tool.get("type")) for tool in fields.get("tools", [])]
            lines.append(f"First request. Instructions: {len(system)} characters.")
            lines.append(f"{len(names)} tools: {', '.join(names)}.")
        lines.append("")
        for message in messages[same:]:
            lines += _render(message, calls)
        seen[who] = (fields, messages)
    path.write_text("\n".join(lines), "utf-8")
    return len(calls)


def _render(message: dict[str, Any], calls: set[str]) -> list[str]:
    """Render one message of either wire format."""
    role = message.get("role") or message.get("type")
    parts = message.get("content")
    lines = []
    for part in parts if isinstance(parts, list) else [message]:
        kind = part.get("type")
        if kind in ("tool_use", "function_call", "custom_tool_call"):
            calls.add(str(part.get("call_id") or part.get("id")))
            arguments = part.get("input", part.get("arguments"))
            shown = arguments if isinstance(arguments, str) else json.dumps(arguments, indent=1)
            title = f"{role}: calls {part.get('name')}"
        elif kind in ("tool_result", "function_call_output", "custom_tool_call_output"):
            title, content = "tool result", part.get("content", part.get("output"))
            shown = _text(content)
        else:
            title = f"{role}: {kind}"
            shown = part.get("text") or json.dumps(part, ensure_ascii=False, indent=1)
        lines += [f"### {title}", "", "~~~~", shown.rstrip(), "~~~~", ""]
    return lines


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(
        part.get("text") or json.dumps(part, ensure_ascii=False) for part in content or []
    )
