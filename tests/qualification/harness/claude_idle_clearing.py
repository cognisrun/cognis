"""Claude Code keeps old tool results after the prompt cache expired.

Claude Code has code that clears old tool results after an idle period. Cognis wants the
whole history kept until the harness compacts. This runs the real binary against the
scripted endpoint with a pause longer than the 5-minute cache lifetime between two turns,
so it takes about six minutes and is not a unit test:

    COGNIS_TEST_CLAUDE_CODE_PATH=<site-packages with claude_agent_sdk> \
        uv run --no-sync pytest -p no:cacheprovider -q -n 0 \
        tests/qualification/harness/claude_idle_clearing.py

``COGNIS_QUALIFY_IDLE_SECONDS`` changes the pause (default 330).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from cognis.executor.config import get_config_paths
from cognis.executor.harness.claude import ClaudeAdapter
from cognis.executor.harness.host import HarnessHost
from cognis.executor.harness.install import CLAUDE_CODE_RELEASE
from cognis.providers.llm.harness_contracts import HarnessConfig, HarnessRuntimeConfig
from tests.support.harness import TOOLS, Session, result, user
from tests.support.scripted_anthropic import ScriptedAnthropic, call, history_rewrites, text

_ROOT = Path(
    os.environ.get("COGNIS_TEST_CLAUDE_CODE_PATH")
    or get_config_paths().data_dir / "harness" / "claude_code" / CLAUDE_CODE_RELEASE.version
)
_IDLE_SECONDS = float(os.environ.get("COGNIS_QUALIFY_IDLE_SECONDS", "330"))

pytestmark = pytest.mark.skipif(
    not (_ROOT / CLAUDE_CODE_RELEASE.binary).is_file(),
    reason="Claude Code is not installed; set COGNIS_TEST_CLAUDE_CODE_PATH",
)


@pytest.fixture
async def api() -> AsyncIterator[ScriptedAnthropic]:
    async with ScriptedAnthropic() as endpoint:
        yield endpoint


@pytest.fixture
async def session(tmp_path: Path, api: ScriptedAnthropic) -> AsyncIterator[Session]:
    host = HarnessHost([ClaudeAdapter()], tmp_path)
    await host.configure(HarnessRuntimeConfig(claude_code_path=str(_ROOT)))
    config = HarnessConfig(
        model="claude-opus-5-5",
        system_prompt="You are synthetic.",
        tools=TOOLS,
        base_url=api.url,
        context_window=200_000,
    )
    yield Session(host, config)
    await host.close()


async def _turn(api: ScriptedAnthropic, session: Session, first: int) -> None:
    calls = range(first, first + 4)
    for number in calls:
        api.reply(call("Bash", {"command": str(number)}, f"toolu_{number}"))
    api.reply(text("Turn done."))
    await session.send(user(f"turn from {first}"))
    for number in calls:
        answer = await session.send(result(f"toolu_{number}", f"output {number}\n" * 2_000))
    assert answer.text == "Turn done."


async def test_results_stay_after_an_idle_period(api: ScriptedAnthropic, session: Session) -> None:
    # A warm cache of 60,000 tokens, far from the 167,000 where the window compacts.
    api.input_tokens, api.cache_read_tokens = 500, 60_000
    await _turn(api, session, 1)
    await asyncio.sleep(_IDLE_SECONDS)
    await _turn(api, session, 5)

    assert api.requests[5].received - api.requests[4].received >= _IDLE_SECONDS
    assert history_rewrites(api.requests) == []
