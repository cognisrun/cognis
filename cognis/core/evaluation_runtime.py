"""Controller-owned, bounded and killable analytics process pool."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MAX_JOB_BYTES = 32_000_000
# One evaluated page may return this much; a whole-document job returns at most
# this per page of the document (eight pages at most). The parameters a job
# resolves get the same budget again (``over_result_limit``).
MAX_RESULT_BYTES = 2_000_000
MAX_DOCUMENT_RESULT_BYTES = 8 * MAX_RESULT_BYTES
# Error categories a worker passes through by name; every other failure is
# "evaluation_failed" so engine messages never leave the worker.
INVALID_PARAMETERS = "invalid_parameters"
# A source the worker cannot rewrite without changing values a statement did not touch.
SOURCE_REWRITE_UNSUPPORTED = "source_rewrite_unsupported"
# A live export runs bindings once on the server, so they must not read parameters.
LIVE_EXPORT_BOUND_PARAMETERS = "live_export_bound_parameters"
PASSED_ERRORS = frozenset(
    {INVALID_PARAMETERS, SOURCE_REWRITE_UNSUPPORTED, LIVE_EXPORT_BOUND_PARAMETERS}
)
# The file of an evaluation catalog kept for reuse. DuckDB names a database after its
# file, so SQL sees the same catalog name ("memory") as in a catalog built in memory.
CATALOG_FILE = "memory.duckdb"


class EvaluationError(ValueError):
    """Safe analytics error category; never includes source bytes.

    ``message`` carries only a statement's own bounded error() text. ``details`` is
    a data_sql failure for its caller: DuckDB's class, the failing statement and, for
    parser, catalog and binder errors of a statement without parameters, its text.
    """

    def __init__(
        self, code: str, message: str | None = None, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(code)
        self.message = message
        self.details = details


def _start_failed(task: asyncio.Future[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        # The next job starts its worker itself and reports the failure to its caller.
        logger.warning("Rich evaluation worker start failed: %s", type(error).__name__)


def _encode_job(job: dict[str, Any]) -> bytes:
    return json.dumps(job, allow_nan=False, separators=(",", ":")).encode() + b"\n"


@dataclass
class _Worker:
    process: asyncio.subprocess.Process | None = None


class EvaluationRuntime:
    """One controller lifecycle owns workers, admission, cancellation and replacement.

    ``timeout`` is the deadline of a job a person waits for, a page above all.
    ``write_timeout`` is a data write's (see ``write_slot``).
    """

    def __init__(
        self,
        *,
        workers: int = 2,
        queue_size: int = 8,
        timeout: float = 10.0,
        write_timeout: float = 20.0,
        write_wait: float = 60.0,
    ) -> None:
        self._available: asyncio.Queue[_Worker] = asyncio.Queue(maxsize=workers)
        self._workers = [_Worker() for _ in range(workers)]
        for worker in self._workers:
            self._available.put_nowait(worker)
        self._admitted = 0
        self._capacity = workers + queue_size
        self._timeout = timeout
        self._write_timeout = write_timeout
        self._write_wait = write_wait
        self._writes_waiting = 0
        self._write_slots = asyncio.Semaphore(max(1, workers - 1))
        self._closed = False
        self._starting: asyncio.Future[None] | None = None
        self._extension_directory = os.environ.get(
            "COGNIS_DUCKDB_EXTENSION_DIRECTORY", str(Path.home() / ".duckdb" / "extensions")
        )

    @property
    def timeout(self) -> float:
        """The deadline of a job that does not name its own."""
        return self._timeout

    @asynccontextmanager
    async def write_slot(self) -> AsyncIterator[float]:
        """Wait for a turn to run one long data write; yields its deadline.

        Writes may run much longer than a page may wait, and a page's deadline includes
        its wait for a worker. So writes leave one worker free (with more than one), and
        those waiting here hold neither a worker nor a place in the admission queue.
        Take the slot before ``admit``. As many writes may wait as jobs may queue, each
        at most ``write_wait``; beyond either a write is refused as busy, so waiting
        never uses up the caller's own time (a setup's apply claim, a connection to
        this replica).
        """
        if self._writes_waiting >= self._capacity - len(self._workers):
            raise EvaluationError("evaluation_busy")
        self._writes_waiting += 1
        try:
            async with asyncio.timeout(self._write_wait):
                await self._write_slots.acquire()
        except TimeoutError as exc:
            raise EvaluationError("evaluation_busy") from exc
        finally:
            self._writes_waiting -= 1
        try:
            yield self._write_timeout
        finally:
            self._write_slots.release()

    def start(self) -> None:
        """Start idle workers in the background, so a job does not wait for one to start.

        A worker imports its analytics engine when it starts, about 1.5 s; without this
        the first jobs after a controller start and after a replaced worker pay for it.
        """
        if self._closed or (self._starting is not None and not self._starting.done()):
            return
        self._starting = asyncio.ensure_future(self._start_idle())
        self._starting.add_done_callback(_start_failed)

    async def _start_idle(self) -> None:
        for _ in self._workers:
            try:
                worker = self._available.get_nowait()
            except asyncio.QueueEmpty:
                # The other workers run jobs, which start them if they must.
                return
            try:
                if worker.process is None and not self._closed:
                    worker.process = await self._spawn()
            finally:
                self._available.put_nowait(worker)

    async def _spawn(self) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "cognis.core.evaluation_worker",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=MAX_DOCUMENT_RESULT_BYTES + MAX_RESULT_BYTES + 4096,
            env={
                "PATH": os.defpath,
                "LANG": "C.UTF-8",
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
                # SQLite's native loader otherwise exhausts the address-space cap with glibc arenas.
                "MALLOC_ARENA_MAX": "2",
                "COGNIS_DUCKDB_EXTENSION_DIRECTORY": self._extension_directory,
            },
        )

    async def _stop(self, worker: _Worker) -> None:
        process, worker.process = worker.process, None
        if process is not None:
            if process.returncode is None:
                process.kill()
            await process.wait()

    async def evaluate(self, job: dict[str, Any], *, timeout: float | None = None) -> Any:
        """Run one job without blocking the event loop; overload is a visible error."""
        async with self.admit() as execute:
            return await execute(job, timeout=timeout)

    @asynccontextmanager
    async def admit(self) -> AsyncIterator[Callable[..., Awaitable[Any]]]:
        """Bound the whole request, including source staging before worker dispatch.

        The yielded callable takes a job and an optional per-job ``timeout`` that
        replaces the runtime default for that job.
        """
        if self._closed or self._admitted >= self._capacity:
            logger.warning(
                "Rich evaluation refused: closed=%s admitted=%s capacity=%s",
                self._closed,
                self._admitted,
                self._capacity,
            )
            raise EvaluationError("evaluation_busy")
        self._admitted += 1
        try:
            yield self._execute
        finally:
            self._admitted -= 1

    async def _execute(self, job: dict[str, Any], *, timeout: float | None = None) -> Any:
        # A job and its result can each be tens of megabytes of JSON; coding them on
        # the event loop would stall every other request for that long.
        encoded = await asyncio.to_thread(_encode_job, job)
        if len(encoded) > MAX_JOB_BYTES:
            raise EvaluationError("evaluation_input_limit")
        worker = None
        try:
            async with asyncio.timeout(self._timeout if timeout is None else timeout):
                worker = await self._available.get()
                if self._closed:
                    raise EvaluationError("evaluation_unavailable")
                if worker.process is None:
                    worker.process = await self._spawn()
                process = worker.process
                assert process.stdin is not None and process.stdout is not None
                process.stdin.write(encoded)
                await process.stdin.drain()
                output = await process.stdout.readline()
                if not output:
                    code = await process.wait()
                    logger.warning(
                        "Rich evaluation worker exited: pid=%s exit_code=%s", process.pid, code
                    )
                    raise EvaluationError("evaluation_worker_lost")
            # Decoded after the deadline: the worker already answered in time.
            result = await asyncio.to_thread(json.loads, output)
            if "error" in result:
                raise EvaluationError(result["error"], result.get("message"), result.get("details"))
            return result["value"]
        except TimeoutError as exc:
            if worker:
                await self._stop(worker)
            raise EvaluationError("evaluation_timeout") from exc
        except asyncio.CancelledError:
            if worker:
                await self._stop(worker)
            raise
        except (EvaluationError, OSError, ValueError, ConnectionError) as exc:
            if worker:
                await self._stop(worker)
            if isinstance(exc, EvaluationError):
                raise
            raise EvaluationError("evaluation_worker_failed") from exc
        finally:
            if worker:
                self._available.put_nowait(worker)
                if worker.process is None:
                    # A stopped worker's replacement starts now, not in the next job.
                    self.start()

    async def close(self) -> None:
        """Kill and reap only the workers belonging to this controller runtime."""
        self._closed = True
        if self._starting is not None:
            # A start finishes once its process exists, so close reaps every worker.
            await asyncio.gather(self._starting, return_exceptions=True)
        await asyncio.gather(*(self._stop(worker) for worker in self._workers))
