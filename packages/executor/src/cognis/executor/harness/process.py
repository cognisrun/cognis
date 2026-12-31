"""A harness process that never outlives its session."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import AsyncIterator, Sequence

_READ_BYTES = 256 * 1024

# The only variables a harness takes from the executor: how to reach the network, and the
# clock.
_INHERITED_ENV = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "TZ",
)


def network_environment(*more: str) -> dict[str, str]:
    """Return the start of a harness environment; ``more`` names further variables."""

    return {key: os.environ[key] for key in (*_INHERITED_ENV, *more) if key in os.environ}


class HarnessProcess:
    """A process group that speaks lines on stdin and stdout.

    It gets exactly the environment passed here, never the executor's own.
    """

    def __init__(self, argv: Sequence[str], env: dict[str, str], cwd: str) -> None:
        self._argv = argv
        self._env = env
        self._cwd = cwd
        self._process: asyncio.subprocess.Process | None = None
        self._guard: asyncio.subprocess.Process | None = None

    async def connect(self) -> None:
        """Start the process, and a guard that ends it if this executor dies."""

        self._process = await asyncio.create_subprocess_exec(
            *self._argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self._cwd,
            env=self._env,
            start_new_session=True,
        )
        # A harness exits when stdin closes, but only after a running response. The
        # guard's stdin closes with this process, whatever kills it.
        self._guard = await asyncio.create_subprocess_exec(
            "/bin/sh",
            "-c",
            'read -r _; kill -KILL "-$1"',
            "sh",
            str(self._process.pid),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin"},
            start_new_session=True,
        )

    async def write(self, data: str) -> None:
        """Send one line."""

        assert self._process is not None and self._process.stdin is not None
        self._process.stdin.write(data.encode())
        await self._process.stdin.drain()

    async def lines(self) -> AsyncIterator[bytes]:
        """Yield the lines of stdout, of any length, without empty ones."""

        assert self._process is not None and self._process.stdout is not None
        pending = bytearray()
        while chunk := await self._process.stdout.read(_READ_BYTES):
            pending += chunk
            if b"\n" not in chunk:
                continue
            *lines, rest = bytes(pending).split(b"\n")
            pending = bytearray(rest)
            for line in lines:
                if line.strip():
                    yield line

    async def close(self) -> None:
        """Kill the whole process group and reap it."""

        # Both at once, since the harness may be about to send another request. The guard
        # first: once the group is reaped, its ID could belong to somebody else.
        if self._guard is not None and self._guard.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._guard.kill()
        if self._process is not None and self._process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self._process.pid, signal.SIGKILL)
        for process in (self._guard, self._process):
            if process is not None:
                await process.wait()

    def is_ready(self) -> bool:
        """Whether the process can take input."""

        return self._process is not None and self._process.returncode is None
