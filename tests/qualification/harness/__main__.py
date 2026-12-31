"""Run scenarios of harness providers on a throwaway cluster and save their evidence.

See "Harness providers on a live cluster" in ``docs/specs/33-e2e-test-harness.md``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from tests.qualification.harness import chats, children, coding, load, scenarios, versions, work
from tests.qualification.harness.live_stack import LiveStack, dump

_INTERRUPTIONS = {
    f"kill:{victim}:{moment}": (victim, moment)
    for victim in ("host-1", "c1", "c2")
    for moment in ("between", "answer", "tool")
}
_SIMPLE: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    function.__name__: function
    for function in (
        scenarios.balanced,
        scenarios.rolling_restart,
        scenarios.full_slots,
        work.workflow,
        work.model_limit,
        work.model_wait_limit,
        work.executor_wait,
        work.recovery,
        children.side_thread,
        children.delegate,
        children.managed,
        children.loop_and_goal,
        children.forked_hook,
        chats.changes,
        load.load,
    )
}
# These need a tree of the release before harness providers.
_MIXED = {
    function.__name__: function
    for function in (
        versions.old_serves_a_turn,
        versions.old_takes_over,
        versions.tasks,
        versions.old_owns_the_executor,
    )
}
_NAMES = [*_SIMPLE, *_INTERRUPTIONS, "coding", *_MIXED, "old_executor", "installer"]


async def _run(options: argparse.Namespace) -> int:
    failed = 0
    async with LiveStack(options.output, old=options.old_tree, slots=options.slots) as stack:
        for name in options.scenario:
            for harness in options.harness:
                try:
                    evidence: Any = await _scenario(stack, name, harness, options)
                except Exception:
                    failed += 1
                    evidence = traceback.format_exc()
                    print(evidence, file=sys.stderr)
                path = options.output / f"{name.replace(':', '-')}-{harness}.json"
                dump(path, evidence)
                print(f"{name} {harness}: {path}")
    return failed


async def _scenario(
    stack: LiveStack, name: str, harness: str, options: argparse.Namespace
) -> dict[str, Any]:
    if name in _INTERRUPTIONS:
        return await scenarios.interruption(stack, harness, *_INTERRUPTIONS[name])
    if name == "coding":
        return await coding.coding(
            stack, harness, options.output / f"coding-{harness}/transcript.md"
        )
    if name == "old_executor":
        return await versions.old_executor(stack, harness, options.old_tree)
    if name == "installer":
        return await scenarios.installer(stack, harness, options.codex_archive)
    return await {**_SIMPLE, **_MIXED}[name](stack, harness)


def main() -> None:
    """Parse the command line and run."""
    parser = argparse.ArgumentParser(prog="python -m tests.qualification.harness")
    parser.add_argument("scenario", nargs="+", choices=_NAMES)
    parser.add_argument("--output", type=Path, required=True, help="new or empty directory")
    parser.add_argument("--harness", nargs="+", choices=("claude", "codex"), default=["claude"])
    parser.add_argument("--slots", type=int, default=8, help="harness sessions for each executor")
    parser.add_argument("--old-tree", type=Path, help="synced checkout that c1 runs")
    parser.add_argument("--codex-archive", type=Path, help="published archive, for the installer")
    options = parser.parse_args()
    if options.old_tree is None and {*_MIXED, "old_executor"} & {*options.scenario}:
        parser.error("this scenario needs --old-tree")
    if options.codex_archive is None and "installer" in options.scenario:
        parser.error("the installer needs --codex-archive")
    options.output = options.output.resolve()
    if options.output.exists() and any(options.output.iterdir()):
        # The cluster removes what it finds there.
        parser.error("--output must be a new or an empty directory")
    sys.exit(1 if asyncio.run(_run(options)) else 0)


if __name__ == "__main__":
    main()
