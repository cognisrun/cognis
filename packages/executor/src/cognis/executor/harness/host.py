"""Session host: live harness sessions of this executor, independent of the harness.

The host owns epochs, session slots, idle closing, private directories, transcript
uploads and the choice between live delivery and reopening. An exchange runs in its own
task, which is the only owner of its session until it settles; whoever ends the exchange
(the caller, a newer epoch, shutdown) cancels that task and waits for it.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import hashlib
import json
import shutil
import time
import traceback
import uuid
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from cognis.executor.harness.adapter import (
    HarnessAdapter,
    HarnessProviderError,
    HarnessSession,
    Outcome,
    SessionSpec,
    Turn,
)
from cognis.executor.harness.install import HarnessError, HarnessInstaller, Installation, hold_lock
from cognis.executor.harness.tasks import in_thread, settle
from cognis.executor.inference_types import CognisInferenceRequest
from cognis.logging import get_logger
from cognis.providers.llm.errors import (
    LLMStreamProviderError,
    MidStreamErrorCategory,
    build_mid_stream_error_chunk,
)
from cognis.providers.llm.harness_contracts import (
    HARNESS_EVENT_KEY,
    HARNESS_REQUEST_KEY,
    HARNESS_RESULT_KEY,
    HARNESS_TRANSCRIPT_PART_BYTES,
    HarnessCloseRequest,
    HarnessErrorCode,
    HarnessEvent,
    HarnessExchangeRequest,
    HarnessExchangeResult,
    HarnessKind,
    HarnessPrepareRequest,
    HarnessRuntimeConfig,
    HarnessRuntimeStatus,
    HarnessTranscriptEvent,
    HarnessTranscriptPart,
    HarnessUsageEvent,
)
from cognis.providers.llm.usage_binding import UsageBinding
from cognis.providers.llm.usage_capture import UsageAttempt

logger = get_logger(__name__)

_MAX_TRANSFER_BYTES = 512 * 1024 * 1024
_MAX_TRANSFERS = 16
_TRANSFER_SECONDS = 600.0
# Epochs of closed sessions are remembered too; the oldest are forgotten first.
_REMEMBERED_EPOCHS = 10_000
# Exchanges whose usage events are kept for a late ``llm.cancel``.
_REMEMBERED_USAGE = 256
# How long a new session waits for a slot when every session is answering. Then the
# controller tries the next executor.
SLOT_WAIT_SECONDS = 30.0


@dataclass(slots=True)
class _Transfer:
    directory: Path
    files: dict[str | None, Path] = field(default_factory=dict)
    next_index: int = 0
    size: int = 0
    complete: bool = False
    expiry: asyncio.TimerHandle | None = None


@dataclass(slots=True)
class _Live:
    """One session slot. It exists from the reservation until the process is gone."""

    request: HarnessExchangeRequest
    directory: Path
    resources: contextlib.ExitStack = field(default_factory=contextlib.ExitStack)
    installation: Installation | None = None
    session: HarnessSession | None = None
    # Private to the current process; it can hold a copy of the transcript.
    process_directory: Path | None = None
    transcript: dict[str | None, Path] = field(default_factory=dict)
    anchor: str | None = None
    used: float = field(default_factory=time.monotonic)
    # Set while an exchange owns the slot.
    task: asyncio.Task[None] | None = None
    idle: asyncio.TimerHandle | None = None


class _Sink:
    """Turns what an adapter reports into executor chunks."""

    def __init__(
        self,
        live: _Live,
        emit: Callable[[dict[str, Any]], None],
        begin: Callable[[], UsageAttempt | None],
        spent: Callable[[HarnessUsageEvent], None],
    ) -> None:
        self._live = live
        self._spent = spent
        self._emit = emit
        self._begin = begin
        self._started = False
        self.attempt: UsageAttempt | None = None

    def text(self, value: str) -> None:
        self._emit({"content": value})

    def reasoning(self, value: str) -> None:
        self._emit({"reasoning_content": value})

    def tool_call(
        self, index: int, *, call_id: str | None = None, name: str | None = None, arguments: str
    ) -> None:
        call: dict[str, Any] = {"index": index, "function": {"arguments": arguments}}
        if call_id is not None:
            call |= {"id": call_id, "type": "function"}
            call["function"]["name"] = name
        self._emit({"tool_calls": [call]})

    def event(self, event: HarnessEvent) -> None:
        if isinstance(event, HarnessTranscriptEvent):
            if self._live.request.ephemeral:
                return
            # The host's own copy is what the controller stores, so a session can be
            # reopened here without an upload.
            path = _transcript_file(self._live.transcript, self._live.directory, event.subpath)
            with path.open("a", encoding="utf-8") as output:
                for lines, entries in _batches(event.entries):
                    output.writelines(lines)
                    self._emit_event(event.model_copy(update={"entries": entries}))
            return
        if isinstance(event, HarnessUsageEvent):
            self._spent(event)
        self._emit_event(event)

    def _emit_event(self, event: HarnessEvent) -> None:
        self._emit({HARNESS_EVENT_KEY: event.model_dump(mode="json")})

    def request_sent(self) -> None:
        if not self._started:
            self._started = True
            self.attempt = self._begin()

    def observe(self, native_event: dict[str, Any]) -> None:
        if self.attempt is not None:
            self.attempt.observe(native_event)


class HarnessHost:
    """Serves harness exchanges; registered as the ``harness`` inference backend."""

    name = "harness"

    def __init__(
        self,
        adapters: Iterable[HarnessAdapter],
        data_dir: Path,
        *,
        on_change: Callable[[], None] = lambda: None,
    ) -> None:
        self._adapters = {adapter.release.kind: adapter for adapter in adapters}
        self._installers = {
            kind: HarnessInstaller(adapter.release, data_dir, on_change=on_change)
            for kind, adapter in self._adapters.items()
        }
        self._run_root = data_dir / "harness" / "run"
        self._run_dir: Path | None = None
        self._run_lock = contextlib.ExitStack()
        self._on_change = on_change
        self._config = HarnessRuntimeConfig()
        self._live: dict[str, _Live] = {}
        self._epochs: OrderedDict[str, int] = OrderedDict()
        self._transfers: dict[str, _Transfer] = {}
        # By inference request: what an exchange reported as spent, delivered or not.
        self._usage: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        # Parts are written in the order in which they arrived.
        self._transfer_lock = asyncio.Lock()
        self._exchanges: set[asyncio.Task[None]] = set()
        self._closings: set[asyncio.Task[None]] = set()
        # Requests that wait for a slot, first come first served.
        self._slot_waiters: deque[asyncio.Future[None]] = deque()
        self._closed = False

    # Control

    @property
    def config(self) -> HarnessRuntimeConfig:
        """Return the applied ``harness_runtime`` setting."""

        return self._config

    async def configure(self, config: HarnessRuntimeConfig) -> None:
        """Apply the ``harness_runtime`` setting."""

        self._config = config
        paths = {
            HarnessKind.CLAUDE_CODE: config.claude_code_path,
            HarnessKind.CODEX: config.codex_path,
        }
        for kind, installer in self._installers.items():
            await installer.configure(auto_install=config.auto_install, path=paths[kind])

    def status(self) -> dict[str, dict[str, Any]]:
        """Return the content-free runtime status per harness."""

        return {
            kind.value: HarnessRuntimeStatus(
                state=installer.state,
                version=installer.release.version,
                error_code=installer.error_code,
                live_sessions=sum(live.request.harness is kind for live in self._live.values()),
                max_sessions=self._config.max_sessions,
            ).model_dump(mode="json")
            for kind, installer in self._installers.items()
        }

    def prepare(self, params: dict[str, Any]) -> dict[str, Any]:
        """Serve ``harness.prepare``."""

        kind = HarnessPrepareRequest.model_validate(params).harness
        self._installer(kind).prepare()
        return self.status()[kind.value]

    async def wait_prepared(self) -> None:
        """Wait until running installations have settled."""

        for installer in self._installers.values():
            await installer.wait()

    async def close_session(self, params: dict[str, Any]) -> dict[str, Any]:
        """Serve ``harness.close``."""

        request = HarnessCloseRequest.model_validate(params)
        self._admit_epoch(request.harness_session_id, request.epoch)
        live = self._live.get(request.harness_session_id)
        if live is not None:
            await self._end(live)
        return {"closed": live is not None}

    async def close(self) -> None:
        """End every session, download and upload of this executor."""

        self._closed = True
        await self._discard_all()
        for installer in self._installers.values():
            await installer.close()
        for transfer_id in list(self._transfers):
            await self._drop_transfer(transfer_id)
        if self._closings:
            await asyncio.wait(self._closings)
        if self._run_dir is not None:
            await asyncio.to_thread(shutil.rmtree, self._run_dir, True)
        self._run_lock.close()

    def reported_usage(self, request_id: str) -> list[dict[str, Any]]:
        """Return the usage events of one exchange, also after it ended.

        Not removed: a controller that relays for another one cancels too.
        """

        return list(self._usage.get(request_id, ()))

    def _remember_usage(self, request_id: str, event: HarnessUsageEvent) -> None:
        self._usage.setdefault(request_id, []).append(event.model_dump(mode="json"))
        if len(self._usage) > _REMEMBERED_USAGE:
            self._usage.popitem(last=False)

    # Transcript uploads

    async def transcript_part(self, params: dict[str, Any]) -> dict[str, Any]:
        """Serve ``harness.transcript_part``."""

        async with self._transfer_lock:
            return await self._store_part(HarnessTranscriptPart.model_validate(params))

    async def _store_part(self, part: HarnessTranscriptPart) -> dict[str, Any]:
        data = base64.b64decode(part.data_base64, validate=True)
        transfer = self._transfers.get(part.transfer_id)
        if transfer is None:
            if part.index != 0:
                raise ValueError("Unknown or expired transcript transfer")
            if len(self._transfers) >= _MAX_TRANSFERS:
                raise ValueError("Too many transcript transfers")
            transfer = _Transfer(self._new_directory())
            self._transfers[part.transfer_id] = transfer
        if transfer.expiry is not None:
            transfer.expiry.cancel()
        try:
            if part.index != transfer.next_index or transfer.complete:
                raise ValueError("Transcript part out of order")
            if len(data) > HARNESS_TRANSCRIPT_PART_BYTES:
                raise ValueError("Transcript part too large")
            if hashlib.sha256(data).hexdigest() != part.sha256:
                raise ValueError("Transcript part checksum mismatch")
            if transfer.size + len(data) > _MAX_TRANSFER_BYTES:
                raise ValueError("Transcript too large")
            path = _transcript_file(transfer.files, transfer.directory, part.subpath)
            await in_thread(_append, path, data)
        except BaseException:
            await self._drop_transfer(part.transfer_id)
            raise
        transfer.next_index += 1
        transfer.size += len(data)
        transfer.complete = part.last
        transfer.expiry = asyncio.get_running_loop().call_later(
            _TRANSFER_SECONDS,
            lambda: self._spawn(self._expire(part.transfer_id, transfer, part.index)),
        )
        return {"received": transfer.next_index}

    async def _expire(self, transfer_id: str, transfer: _Transfer, index: int) -> None:
        async with self._transfer_lock:
            # Another part or an exchange may have come first.
            if self._transfers.get(transfer_id) is transfer and transfer.next_index == index + 1:
                await self._drop_transfer(transfer_id)

    async def _drop_transfer(self, transfer_id: str) -> None:
        transfer = self._transfers.pop(transfer_id, None)
        if transfer is not None:
            if transfer.expiry is not None:
                transfer.expiry.cancel()
            await asyncio.to_thread(shutil.rmtree, transfer.directory, True)

    # Exchanges

    async def generate(self, request: CognisInferenceRequest) -> dict[str, Any]:
        """Harness exchanges are always streamed."""

        raise ValueError("Harness exchanges must be streamed")

    async def stream_complete(
        self, request: CognisInferenceRequest
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Run one exchange. Leaving the iterator early interrupts it."""

        try:
            exchange = HarnessExchangeRequest.model_validate(
                request.request_kwargs[HARNESS_REQUEST_KEY]
            )
        except ValidationError:
            # Its text would quote the request, which contains the credential.
            raise ValueError("Invalid harness exchange request") from None
        chunks: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        task = asyncio.create_task(
            self._run(exchange, chunks.put_nowait, request.usage_binding, str(request.request_id)),
            name="harness-exchange",
        )
        self._exchanges.add(task)

        def ended(done: asyncio.Task[None]) -> None:
            # The last word for a caller that still reads although somebody else ended
            # its exchange. After a normal end nobody reads this chunk.
            self._exchanges.discard(done)
            chunks.put_nowait(_error_chunk(self._ended_error(exchange)))

        task.add_done_callback(ended)
        try:
            while True:
                chunk = await chunks.get()
                yield chunk
                if chunk.get("done"):
                    return
        finally:
            await _cancel(task)

    def _ended_error(self, request: HarnessExchangeRequest) -> Exception:
        if self._epochs.get(request.harness_session_id, 0) > request.epoch:
            return HarnessError(HarnessErrorCode.STALE_EPOCH, "A newer owner took over")
        return HarnessProviderError(
            "The executor ended the harness session", category=MidStreamErrorCategory.CONNECTION
        )

    async def _run(
        self,
        request: HarnessExchangeRequest,
        emit: Callable[[dict[str, Any]], None],
        usage_binding: UsageBinding | None,
        request_id: str,
    ) -> None:
        """Own one exchange; every way out leaves the slot either idle or gone."""

        session_id = request.harness_session_id
        live: _Live | None = None
        sink: _Sink | None = None

        def begin() -> UsageAttempt | None:
            if usage_binding is None:
                return None
            return usage_binding.begin(
                operation="native",
                streaming=True,
                parameters={"model": request.config.model, "effort": request.config.effort},
                semantic_profile=self._adapters[request.harness].usage_profile,
            )

        try:
            live = await self._acquire(request)
            assert live.session is not None
            sink = _Sink(live, emit, begin, functools.partial(self._remember_usage, request_id))
            outcome = await live.session.exchange(
                Turn(
                    delta=request.delta,
                    anchor=request.anchor,
                    compact=request.compact,
                    after_compaction=request.after_compaction,
                ),
                sink,
            )
        except BaseException as exc:
            if sink is not None and sink.attempt is not None:
                sink.attempt.finish(error=exc)
            slot = live or self._live.get(session_id)
            if slot is not None and slot.task is asyncio.current_task():
                # Shielded: a second cancellation must not leave the process behind.
                await _finish(self._discard(session_id, slot))
            if not isinstance(exc, Exception):
                raise
            if not isinstance(exc, HarnessError | LLMStreamProviderError):
                # Without the message, which can quote the conversation.
                logger.error(
                    "Harness exchange failed: %s\n%s",
                    type(exc).__name__,
                    "".join(traceback.format_tb(exc.__traceback__)),
                    extra=_log_fields(request),
                )
            emit(_error_chunk(exc))
            return
        if sink.attempt is not None:
            sink.attempt.finish()
        native = live.session
        result = HarnessExchangeResult(
            anchor=outcome.response_id,
            native_session_id=native.native_session_id,
            native_version=self._adapters[request.harness].release.version,
            transcript_complete=outcome.transcript_complete,
            open_tool_calls=outcome.open_tool_calls,
        )
        # Before the terminal chunk: the controller may answer it with the next exchange.
        if request.ephemeral or not native.alive or not outcome.transcript_complete:
            await _finish(self._discard(session_id, live))
        else:
            live.anchor = outcome.response_id
            self._release(session_id, live)
        emit(_terminal_chunk(outcome, result))

    async def _acquire(self, request: HarnessExchangeRequest) -> _Live:
        """Return a slot, owned by the current task, whose session can take the delta."""

        session_id = request.harness_session_id
        if self._closed:
            raise HarnessError(HarnessErrorCode.CAPACITY, "The executor is shutting down")
        installer = self._installer(request.harness)
        self._admit_epoch(session_id, request.epoch)
        previous = self._live.get(session_id)
        while previous is not None and (
            previous.task is not None or not self._continues(previous, request)
        ):
            running = previous.task
            if (
                running is not None
                and running not in self._closings
                and not running.cancelling()
                and previous.request.epoch == request.epoch
            ):
                raise HarnessError(HarnessErrorCode.STALE_EPOCH, "An exchange is running already")
            await self._end(previous)
            self._admit_epoch(session_id, request.epoch)
            previous = self._live.get(session_id)
        turn = Turn(delta=request.delta, anchor=request.anchor, compact=request.compact)
        if previous is not None:
            self._claim(previous)
            assert previous.session is not None
            # A refreshed token has the fingerprint of its account, but the process has the
            # old one.
            unchanged = (previous.request.config, previous.request.credential) == (
                request.config,
                request.credential,
            )
            previous.request = request
            if unchanged and previous.session.accepts(turn):
                return previous
            # Same transcript, new process: another effort, limit or token, or messages
            # that only a restart can add. Another model, system prompt or tools never
            # come here: the controller starts a new session for them, because the
            # transcript's thinking is bound to what it was produced with.
            native_session_id = previous.session.native_session_id
            await previous.session.close()
            await in_thread(shutil.rmtree, previous.process_directory, True)
            self._open(previous, native_session_id, fork=False)
            return previous
        source = request.transcript if request.anchor is not None else None
        transfer = self._transfers.get(source.transfer_id) if source is not None else None
        if request.anchor is not None and (transfer is None or not transfer.complete):
            raise HarnessError(HarnessErrorCode.SESSION_MISSING, "No live session at this anchor")
        if source is not None and _major(source.native_version) != _major(
            installer.release.version
        ):
            raise HarnessError(
                HarnessErrorCode.VERSION_MISMATCH, "The transcript has another major version"
            )
        await self._make_room()
        refusal = None
        if self._epochs[session_id] != request.epoch or session_id in self._live or self._closed:
            refusal = HarnessError(
                HarnessErrorCode.STALE_EPOCH, "Another exchange took the session"
            )
        elif source is not None and self._transfers.get(source.transfer_id) is not transfer:
            refusal = HarnessError(HarnessErrorCode.SESSION_MISSING, "The upload expired")
        if refusal is not None:
            # This request may have been woken for the free slot it leaves.
            if len(self._live) < self._config.max_sessions:
                self._slot_freed()
            raise refusal
        live = _Live(request, self._new_directory())
        self._claim(live)
        self._live[session_id] = live
        live.installation = live.resources.enter_context(installer.lease())
        if source is not None and transfer is not None:
            # The files stay in the upload directory, which now belongs to the session.
            self._transfers.pop(source.transfer_id)
            if transfer.expiry is not None:
                transfer.expiry.cancel()
            live.resources.callback(shutil.rmtree, transfer.directory, True)
            live.transcript = transfer.files
        self._open(
            live,
            source.native_session_id if source is not None else None,
            fork=source is not None and source.fork,
        )
        self._on_change()
        return live

    def _continues(self, live: _Live, request: HarnessExchangeRequest) -> bool:
        """Whether the idle session is exactly where the request wants to continue.

        A newer epoch may adopt it: the transcript up to the anchor is the committed one.
        """

        return (
            live.session is not None
            and live.session.alive
            and live.request.harness is request.harness
            and live.request.credential_fingerprint == request.credential_fingerprint
            and request.anchor is not None
            and live.anchor == request.anchor
            and not (request.transcript is not None and request.transcript.fork)
        )

    def _open(
        self,
        live: _Live,
        native_session_id: str | None,
        *,
        fork: bool,
    ) -> None:
        directory = live.process_directory = live.directory / uuid.uuid4().hex
        directory.mkdir(mode=0o700)
        transcript = live.transcript
        if fork:
            # The adapter reports the complete transcript under the new session.
            live.transcript = {}

        def exited() -> None:
            # A process that died idle holds a slot for nothing.
            if self._live.get(live.request.harness_session_id) is live:
                self._close_idle(live)

        assert live.installation is not None
        live.session = self._adapters[live.request.harness].open(
            SessionSpec(
                installation=live.installation,
                directory=directory,
                config=live.request.config,
                credential=live.request.credential,
                transcript=transcript,
                native_session_id=native_session_id,
                fork=fork,
                on_exit=exited,
            )
        )

    async def _make_room(self) -> None:
        """Close the least recently used idle session when every slot is taken.

        When every session is answering, wait up to ``SLOT_WAIT_SECONDS`` for one to
        end its exchange.
        """

        deadline = asyncio.get_running_loop().time() + SLOT_WAIT_SECONDS
        while len(self._live) >= self._config.max_sessions:
            idle = [
                live
                for live in self._live.values()
                if live.task is None or live.task in self._closings
            ]
            if idle:
                await self._end(min(idle, key=lambda live: live.used))
                continue
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0 or self._closed:
                raise HarnessError(HarnessErrorCode.CAPACITY, "Every harness session is busy")
            await self._wait_for_slot(remaining)

    async def _wait_for_slot(self, seconds: float) -> None:
        """Wait until a slot is freed for this request, or the time is up."""

        waiter = asyncio.get_running_loop().create_future()
        self._slot_waiters.append(waiter)
        try:
            async with asyncio.timeout(seconds):
                await waiter
        except BaseException as exc:
            if waiter.done() and not waiter.cancelled():
                # Woken but leaving: the freed slot goes to the next in the queue.
                self._slot_freed()
            if not isinstance(exc, TimeoutError):
                raise
        finally:
            with contextlib.suppress(ValueError):
                self._slot_waiters.remove(waiter)

    def _slot_freed(self) -> None:
        """Wake the first request that waits for a slot."""

        while self._slot_waiters:
            waiter = self._slot_waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                return

    def _claim(self, live: _Live) -> None:
        live.task = asyncio.current_task()
        if live.idle is not None:
            live.idle.cancel()
            live.idle = None

    def _release(self, session_id: str, live: _Live) -> None:
        live.task = None
        live.used = time.monotonic()
        live.idle = asyncio.get_running_loop().call_later(
            self._config.idle_seconds, self._close_idle, live
        )
        self._slot_freed()

    def _close_idle(self, live: _Live) -> None:
        """Close a session nobody owns, in a task of its own that is never cancelled.

        The task that asks for it must not own the slot: whoever wants this session
        next would cancel that task and the unrelated work it does.
        """

        if live.task is None:
            live.task = self._spawn(self._discard(live.request.harness_session_id, live))

    async def _end(self, live: _Live) -> None:
        """End a session whoever owns it, and wait until its process is gone."""

        self._close_idle(live)
        assert live.task is not None
        if live.task in self._closings:
            await settle(live.task)
        else:
            await _cancel(live.task)

    async def _discard(self, session_id: str, live: _Live) -> None:
        if live.idle is not None:
            live.idle.cancel()
        try:
            if live.session is not None:
                await live.session.close()
        finally:
            if self._live.get(session_id) is live:
                del self._live[session_id]
                self._slot_freed()
            await asyncio.to_thread(live.resources.close)
            await asyncio.to_thread(shutil.rmtree, live.directory, True)
            self._on_change()

    async def _discard_all(self) -> None:
        await asyncio.gather(
            *(_cancel(task) for task in list(self._exchanges)),
            *(self._end(live) for live in list(self._live.values())),
        )

    def _admit_epoch(self, session_id: str, epoch: int) -> None:
        if epoch < self._epochs.get(session_id, 0):
            raise HarnessError(HarnessErrorCode.STALE_EPOCH, "A newer owner took over")
        self._epochs[session_id] = epoch
        self._epochs.move_to_end(session_id)
        if len(self._epochs) > _REMEMBERED_EPOCHS:
            del self._epochs[next(key for key in self._epochs if key not in self._live)]

    def _installer(self, kind: HarnessKind) -> HarnessInstaller:
        installer = self._installers.get(kind)
        if installer is None:
            raise HarnessError(HarnessErrorCode.NOT_INSTALLED, f"{kind} is not supported here")
        return installer

    def _new_directory(self) -> Path:
        """Create a private directory below this process's locked run directory."""

        if self._run_dir is None:
            self._run_root.mkdir(parents=True, exist_ok=True)
            for lock in self._run_root.glob("*.lock"):
                # Left by a crashed executor: nobody holds its lock any more.
                with hold_lock(lock, shared=False) as abandoned:
                    if abandoned:
                        shutil.rmtree(lock.with_suffix(""), ignore_errors=True)
                        lock.unlink(missing_ok=True)
            name = uuid.uuid4().hex
            lock = self._run_root / f"{name}.lock"
            self._run_lock.callback(lock.unlink, missing_ok=True)
            self._run_lock.enter_context(hold_lock(lock, shared=False))
            self._run_dir = self._run_root / name
            self._run_dir.mkdir(mode=0o700)
        directory = self._run_dir / uuid.uuid4().hex
        directory.mkdir(mode=0o700)
        return directory

    def _spawn(self, coroutine: Any) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.create_task(coroutine)
        self._closings.add(task)
        task.add_done_callback(self._closings.discard)
        return task


def _transcript_file(files: dict[str | None, Path], directory: Path, subpath: str | None) -> Path:
    # The subpath comes over the wire, so it never becomes part of a file name.
    return files.setdefault(subpath, directory / f"transcript-{len(files)}.jsonl")


def _batches(
    entries: list[dict[str, Any]],
) -> Iterator[tuple[list[str], list[dict[str, Any]]]]:
    """Split entries, so that one event stays well below the executor's message limit."""

    lines: list[str] = []
    size = start = 0
    for index, entry in enumerate(entries):
        line = json.dumps(entry) + "\n"
        if lines and size + len(line) > HARNESS_TRANSCRIPT_PART_BYTES:
            yield lines, entries[start:index]
            lines, size, start = [], 0, index
        lines.append(line)
        size += len(line)
    if lines:
        yield lines, entries[start:]


def _append(path: Path, data: bytes) -> None:
    with path.open("ab") as output:
        output.write(data)


def _major(version: str) -> str:
    return version.partition(".")[0]


def _log_fields(request: HarnessExchangeRequest) -> dict[str, Any]:
    return {
        "extra_data": {
            "harness": request.harness.value,
            "harness_session_id": request.harness_session_id,
            "epoch": request.epoch,
        }
    }


def _error_chunk(exc: Exception) -> dict[str, Any]:
    chunk = build_mid_stream_error_chunk(exc)
    if isinstance(exc, HarnessError):
        chunk["response_error"] = {
            "category": MidStreamErrorCategory.OTHER.value,
            "code": exc.code.value,
            "message": str(exc),
        }
    return {
        "done": True,
        "error": chunk["error"],
        "response_error": chunk["response_error"],
        "response_status": "failed",
        "finish_reason": "error",
    }


def _terminal_chunk(outcome: Outcome, result: HarnessExchangeResult) -> dict[str, Any]:
    return {
        "done": True,
        "usage": outcome.usage,
        "finish_reason": outcome.finish_reason,
        "backend_metadata": {HARNESS_RESULT_KEY: result.model_dump(mode="json")},
    }


async def _cancel(task: asyncio.Task[None]) -> None:
    """Cancel ``task`` and wait for its cleanup, whatever happens to the caller."""

    task.cancel()
    await settle(task)


async def _finish(coroutine: Any) -> None:
    """Run cleanup to its end although the caller is cancelled, then re-raise."""

    task: asyncio.Task[None] = asyncio.create_task(coroutine)
    await settle(task)
    task.result()
