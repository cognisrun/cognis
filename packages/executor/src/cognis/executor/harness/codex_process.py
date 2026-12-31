"""The Codex app-server process and its JSON-RPC protocol."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from typing import Any

from cognis.executor.harness.process import HarnessProcess
from cognis.logging import get_logger

logger = get_logger(__name__)


class CodexRequestError(RuntimeError):
    """The app-server refused a request."""


class CodexProcess(HarnessProcess):
    """One app-server on stdio.

    What the server sends by itself, notifications and its own requests, goes to
    ``messages`` in order. ``None`` is the end of the process, and ``on_exit`` reports one
    that nobody asked for.
    """

    def __init__(
        self, argv: Sequence[str], env: dict[str, str], cwd: str, on_exit: Callable[[], None]
    ) -> None:
        super().__init__(argv, env, cwd)
        self._on_exit: Callable[[], None] | None = on_exit
        self.messages: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._answers: dict[int, asyncio.Future[Any]] = {}
        self._next_id = 0
        self._reader: asyncio.Task[None] | None = None

    async def connect(self) -> None:
        """Start the process and read from it."""

        await super().connect()
        self._reader = asyncio.create_task(self._read(), name="codex-session")

    async def request(self, method: str, **params: Any) -> dict[str, Any]:
        """Call the app-server."""

        if self._reader is None or self._reader.done():
            raise ConnectionError("The app-server is gone")
        self._next_id += 1
        number = self._next_id
        answer = self._answers[number] = asyncio.get_running_loop().create_future()
        try:
            await self._send({"id": number, "method": method, "params": params})
            return dict(await answer)
        finally:
            self._answers.pop(number, None)

    async def notify(self, method: str) -> None:
        """Send a notification."""

        await self._send({"method": method})

    async def respond(self, request_id: Any, result: dict[str, Any]) -> None:
        """Answer a request of the app-server."""

        await self._send({"id": request_id, "result": result})

    async def refuse(self, request_id: Any, message: str) -> None:
        """Answer a request of the app-server with an error."""

        await self._send({"id": request_id, "error": {"code": -32000, "message": message}})

    async def close(self) -> None:
        """Kill the process group and stop reading."""

        self._on_exit = None
        await super().close()
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.wait({self._reader})

    async def _send(self, message: dict[str, Any]) -> None:
        await self.write(json.dumps(message, ensure_ascii=False) + "\n")

    async def _read(self) -> None:
        try:
            async for line in self.lines():
                message = json.loads(line)
                if "method" in message:
                    self.messages.put_nowait(message)
                    continue
                answer = self._answers.get(message["id"])
                if answer is None or answer.done():
                    continue
                if "error" in message:
                    answer.set_exception(CodexRequestError(str(message["error"].get("message"))))
                else:
                    answer.set_result(message["result"])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            # The session ends as if Codex had; the line itself may be content.
            logger.error("Codex broke its protocol: %s", type(exc).__name__)
        finally:
            for answer in self._answers.values():
                if not answer.done():
                    answer.set_exception(ConnectionError("The app-server is gone"))
            self.messages.put_nowait(None)
            if self._on_exit is not None:
                self._on_exit()
