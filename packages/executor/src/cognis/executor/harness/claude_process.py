"""The Claude Code process and the vendor SDK that speaks its control protocol.

The SDK's Python code comes from the same installed wheel as the binary, so both always
match and no Cognis package depends on a distribution that contains the binary.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any

from cognis.executor.harness.process import HarnessProcess

_SDK = "claude_agent_sdk"
_sdk_lock = threading.Lock()


def load_sdk(root: Path) -> Any:
    """Import ``claude_agent_sdk`` from an unpacked wheel, once per process."""

    with _sdk_lock:
        loaded = sys.modules.get(_SDK)
        if loaded is not None:
            return loaded
        package = root / _SDK
        spec = importlib.util.spec_from_file_location(
            _SDK, package / "__init__.py", submodule_search_locations=[str(package)]
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"No {_SDK} in the harness installation")
        module = importlib.util.module_from_spec(spec)
        sys.modules[_SDK] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[_SDK]
            raise
        return module


class ClaudeProcess(HarnessProcess):
    """An SDK transport.

    It is ours because the SDK's own transport inherits the executor environment and
    would hand the transcript mirror to a store on its own schedule.
    """

    def __init__(
        self,
        argv: Sequence[str],
        env: dict[str, str],
        cwd: str,
        on_transcript: Callable[[list[dict[str, Any]]], None],
    ) -> None:
        super().__init__(argv, env, cwd)
        self._on_transcript = on_transcript

    async def read_messages(self) -> AsyncIterator[dict[str, Any]]:
        """Yield protocol messages; transcript entries go to their own callback."""

        async for line in self.lines():
            message = json.loads(line)
            if message.get("type") == "transcript_mirror":
                self._on_transcript(message["entries"])
            else:
                yield message

    async def end_input(self) -> None:
        """Close stdin."""

        if self._process is not None and self._process.stdin is not None:
            self._process.stdin.close()
