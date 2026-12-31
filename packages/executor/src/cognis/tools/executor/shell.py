"""Executor-native shell tools."""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import re
import shutil
import signal
import sys
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from time import time
from typing import Any, cast

from cognis import json_codec as json
from cognis.guardrails_redaction import SecretStreamRedactor
from cognis.logging import get_logger
from cognis.models.tool import ToolResult
from cognis.tool_result_masking import (
    SECRET_VALUES_KEY,
    ResolvedSecrets,
    mask_tool_result,
    maskable_secrets,
)
from cognis.tools.executor.paths import resolve_path
from cognis.tools.registry import ToolExecutionContext

logger = get_logger(__name__)

_DEFAULT_TIMEOUT_MS = 120_000
_DEFAULT_BACKGROUND_TIMEOUT_MS = 5_000
_MAX_FOREGROUND_TIMEOUT_MS = 3_600_000
_FOREGROUND_TIMEOUT_CLEANUP_GRACE_SECONDS = 2
_PROCESS_KILL_WAIT_SECONDS = 5
_FOREGROUND_OUTPUT_HEAD_CHARS = 100_000
_FOREGROUND_OUTPUT_TAIL_CHARS = 300_000
_SHELL_OVERRIDE_ENV = "COGNIS_EXECUTOR_SHELL"
SHELL_MANAGER_KEY = "shell_session_manager"
_MAX_BACKGROUND_OUTPUT_CHARS = 200_000
_SHELL_READ_CHUNK = 4096
_PARTIAL_OUTPUT_MAX_WAIT_SECONDS = 0.2
_MOVED_TO_BACKGROUND_PREVIEW_CHARS = 8_000
# How long finalizing a job that holds secrets waits for its readers to reach
# end of stream, so the redactors' held-back tails are released in order.
_SECRET_STREAM_DRAIN_SECONDS = 1.0
# Hard blocks are reserved for clearly unsafe shell patterns. Source-file rewrite
# shortcuts are advisory so intentional commands can still run.
_BLOCKED_EDIT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = ()
_SOURCE_REWRITE_ADVISORY = (
    "Prefer dedicated edit tools for rewriting source files. "
    "Use shell or interpreter rewrites only when they are necessary and intentional."
)
_BACKGROUND_SHELL_OUTPUT_REMINDER = (
    "Completion reminder: the parent conversation will be notified/resumed when this "
    "background command finishes. If there is nothing else independently actionable, "
    "end this turn now instead of polling or duplicating the same work."
)
_BACKGROUND_SHELL_OUTPUT_SHORT_REMINDER = (
    "Background command is running; use bash_output only when you need new output."
)
_SOURCE_REWRITE_ADVISORY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'(^|\s)sed\s+-i(?:[\s\'"]|$)'),
    re.compile(r'(^|\s)perl\s+-pi(?:[\s\'"]|$)'),
    re.compile(r'(^|\s)ruby\s+-pi(?:[\s\'"]|$)'),
    re.compile(
        r"(^|\s)python(?:3)?\s+-c\s+.*(write_text|write_bytes|open\s*\([^\)]*,\s*['\"](?:w|a|x|w\+|a\+|x\+)['\"]).*",
        re.DOTALL,
    ),
    re.compile(
        r"(^|\s)python(?:3)?\s+.*<<[-~]?['\"]?(?:PY|EOF)['\"]?.*(write_text|write_bytes|open\s*\([^\)]*,\s*['\"](?:w|a|x|w\+|a\+|x\+)['\"]).*",
        re.DOTALL,
    ),
    re.compile(r"(?:>>|>)\s*[^\s]+\.(?:py|js|jsx|ts|tsx|json|md|ya?ml|html|css|scss|toml)\b"),
    re.compile(r"(^|\s)tee\s+[^\n]*\.(?:py|js|jsx|ts|tsx|json|md|ya?ml|html|css|scss|toml)\b"),
)
_SHELL_PARSE_ERROR_PATTERN = re.compile(
    r"syntax error near unexpected token|parse error near|unexpected EOF|unexpected end of file",
    re.IGNORECASE,
)
_BACKGROUND_COMPLETION_CALLBACK_KEY = "background_shell_completion_callback"
USER_STOPPED_BACKGROUND_SHELL_NOTICE = "[Stopped by the user from Cognis.]"
BackgroundShellCompletionCallback = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(slots=True)
class _OutputLines:
    pending: str = ""

    def take(self, text: str, *, final: bool = False) -> str:
        # A pipe read can split a line; only merge complete lines from the two
        # pipes. Cap carry-over so a producer without newlines still streams.
        text = self.pending + text
        boundary = len(text) if final else text.rfind("\n") + 1
        if len(text) - boundary >= _SHELL_READ_CHUNK:
            boundary = len(text)
        self.pending = text[boundary:]
        return text[:boundary]


class _StreamMasks:
    """One secret redactor per output stream, kept for the life of the process.

    The state belongs to the process, not to the foreground or background phase
    that reads it: a secret split across the hand-off to a background job is
    still recognized, because the job continues with the same redactors.

    A reader that stops is not proof the stream ended: it may have been
    cancelled or failed. Only :meth:`end_of_stream`, called by a reader that
    really read end of stream, marks a stream complete; :meth:`close` flushes
    every other stream as truncated. Each stream is flushed once.
    """

    def __init__(self, secrets: Iterable[str]) -> None:
        self.secrets = tuple(maskable_secrets(secrets))
        self._redactors: dict[str, SecretStreamRedactor] = {}
        self._flushed: set[str] = set()

    def _redactor(self, stream_name: str) -> SecretStreamRedactor:
        if stream_name not in self._redactors:
            self._redactors[stream_name] = SecretStreamRedactor(self.secrets)
        return self._redactors[stream_name]

    def feed(self, stream_name: str, text: str) -> str:
        """Return the text that is safe to release now; a possible secret prefix is held."""
        if not self.secrets:
            return text
        if stream_name in self._flushed:
            return ""
        return self._redactor(stream_name).feed(text)

    def end_of_stream(self, stream_name: str) -> str:
        """Release the held tail of a stream that really reached end of stream."""
        return self._flush(stream_name, truncated=False)

    def close(self, stream_names: Iterable[str]) -> str:
        """Flush the streams still open as truncated; a stream at its end releases nothing."""
        return "".join(self._flush(name, truncated=True) for name in stream_names)

    def _flush(self, stream_name: str, *, truncated: bool) -> str:
        if not self.secrets or stream_name in self._flushed:
            return ""
        self._flushed.add(stream_name)
        return self._redactor(stream_name).flush(truncated=truncated)


@dataclass(slots=True)
class _ForegroundOutputBuffer:
    head_limit: int = _FOREGROUND_OUTPUT_HEAD_CHARS
    tail_limit: int = _FOREGROUND_OUTPUT_TAIL_CHARS
    head: str = ""
    tail: str = ""
    total_chars: int = 0
    tail_stream: str | None = None

    @property
    def truncated(self) -> bool:
        return self.total_chars > len(self.head) + len(self.tail)

    def append(self, text: str, *, stream_name: str | None = None) -> None:
        if not text:
            return
        if (
            stream_name is not None
            and self.tail_stream not in (None, stream_name)
            and not (self.tail or self.head).endswith("\n")
        ):
            text = "\n" + text
        self.tail_stream = stream_name
        self.total_chars += len(text)
        remaining_head = self.head_limit - len(self.head)
        if remaining_head > 0:
            self.head += text[:remaining_head]
            text = text[remaining_head:]
        if text:
            self.tail = (self.tail + text)[-self.tail_limit :]

    def render(self) -> str:
        retained = len(self.head) + len(self.tail)
        if not self.truncated:
            return self.head + self.tail
        omitted = self.total_chars - retained
        marker = (
            f"\n... foreground output truncated; omitted {omitted} chars "
            f"between head {len(self.head)} chars and tail {len(self.tail)} chars ...\n"
        )
        return self.head + marker + self.tail


@dataclass(slots=True)
class _BackgroundShellSession:
    shell_id: str
    command: str
    description: str | None
    cwd: str
    # None for a tool call that runs as a task instead of a process.
    process: asyncio.subprocess.Process | None
    tool_name: str = "bash"
    executor_id: str | None = None
    executor_type: str | None = None
    user_email: str | None = None
    conversation_id: str | None = None
    session_id: str | None = None
    turn_id: str | None = None
    call_id: str | None = None
    agent_id: str | None = None
    admission_call_id: str | None = None
    admission_session_id: str | None = None
    execution_scope: str | None = None
    incarnation: str = field(default_factory=lambda: uuid.uuid4().hex)
    advisory: str | None = None
    initiator: str = "agent"
    # Redactors for the credential values the starting call resolved. The job
    # owns them, so every later read (bash_output, completion notice, status)
    # sees masked output: the buffer below only holds text that passed them.
    masks: _StreamMasks = field(default_factory=lambda: _StreamMasks(()))
    completion_callback: BackgroundShellCompletionCallback | None = None
    created_at: float = field(default_factory=time)
    last_activity_at: float = field(default_factory=time)
    output: str = ""
    tail_stream: str | None = None
    base_offset: int = 0
    exit_code: int | None = None
    completion_reason: str | None = None
    stopped_by: str | None = None
    completion_notified: bool = False
    completion_notify_in_progress: bool = False
    completion_notify_enabled: bool = True
    stop_requested: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    finalize_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    readers: list[asyncio.Task[Any]] = field(default_factory=list)
    output_lines: tuple[_OutputLines, _OutputLines] = field(
        default_factory=lambda: (_OutputLines(), _OutputLines())
    )

    async def append(self, text: str, *, stream_name: str | None = None) -> None:
        if not text:
            return
        async with self.lock:
            self._append_locked(text, stream_name=stream_name)

    def _append_locked(self, text: str, *, stream_name: str | None = None) -> None:
        if stream_name is not None:
            continued = bool(self.output and not self.output.endswith("\n"))
            if continued and self.tail_stream != stream_name:
                text = "\n" + ("STDERR:\n" if stream_name == "stderr" else "") + text
            elif not continued and stream_name == "stderr":
                text = "STDERR:\n" + text
        self.tail_stream = stream_name
        self.output += text
        self.last_activity_at = time()
        overflow = len(self.output) - _MAX_BACKGROUND_OUTPUT_CHARS
        if overflow > 0:
            self.output = self.output[overflow:]
            self.base_offset += overflow

    async def snapshot(self, cursor: int) -> tuple[str, int, bool, int | None, bool]:
        async with self.lock:
            effective_cursor = max(cursor, self.base_offset)
            start = max(0, effective_cursor - self.base_offset)
            chunk = self.output[start:]
            next_cursor = self.base_offset + len(self.output)
            truncated = cursor < self.base_offset
            return chunk, next_cursor, self.done.is_set(), self.exit_code, truncated

    async def status_snapshot(self, *, now: float | None = None) -> dict[str, Any]:
        current = now if now is not None else time()
        async with self.lock:
            output_chars = len(self.output)
            # A tool call has one result, which is understood from its start.
            tail = self.output[:1200] if self.process is None else self.output[-1200:]
            cursor = self.base_offset + output_chars
            trimmed_chars = self.base_offset
        done = self.done.is_set()
        status = "completed" if done else "running"
        if done and self.completion_reason == "killed":
            status = "killed"
        elif done and self.exit_code not in {None, 0}:
            status = "failed"
        return {
            "shell_id": self.shell_id,
            "tool_name": self.tool_name,
            "command": self.command,
            "description": self.description,
            "cwd": self.cwd,
            "pid": self.process.pid if self.process is not None else None,
            "executor_id": self.executor_id,
            "executor_type": self.executor_type,
            "user_email": self.user_email,
            "conversation_id": self.conversation_id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "call_id": self.call_id,
            "agent_id": self.agent_id,
            "admission_call_id": self.admission_call_id,
            "admission_session_id": self.admission_session_id,
            "execution_scope": self.execution_scope,
            "incarnation": self.incarnation,
            "advisory": self.advisory,
            "initiator": self.initiator,
            "created_at": self.created_at,
            "last_activity_at": self.last_activity_at,
            "runtime_seconds": max(0.0, current - self.created_at),
            "idle_seconds": max(0.0, current - self.last_activity_at),
            "output_chars": output_chars,
            "trimmed_chars": trimmed_chars,
            "cursor": cursor,
            "status": status,
            "done": done,
            "exit_code": self.exit_code,
            "completion_reason": self.completion_reason,
            "stopped_by": self.stopped_by,
            "output_tail": tail,
        }


class _BackgroundShellManager:
    def __init__(self) -> None:
        self._sessions: dict[str, _BackgroundShellSession] = {}

    async def start(
        self,
        *,
        shell_id: str,
        command: str,
        description: str | None,
        cwd: str,
        process: asyncio.subprocess.Process | None,
        call: Callable[[], Awaitable[ToolResult]] | None = None,
        tool_name: str = "bash",
        executor_id: str | None = None,
        executor_type: str | None = None,
        user_email: str | None = None,
        conversation_id: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        call_id: str | None = None,
        agent_id: str | None = None,
        admission_call_id: str | None = None,
        admission_session_id: str | None = None,
        execution_scope: str | None = None,
        advisory: str | None = None,
        masks: _StreamMasks | None = None,
        completion_callback: BackgroundShellCompletionCallback | None = None,
        initial_output: _ForegroundOutputBuffer | None = None,
        output_lines: tuple[_OutputLines, _OutputLines] | None = None,
        created_at: float | None = None,
        initiator: str = "agent",
    ) -> _BackgroundShellSession:
        session = _BackgroundShellSession(
            shell_id=shell_id,
            command=command,
            description=description,
            cwd=cwd,
            process=process,
            tool_name=tool_name,
            executor_id=executor_id,
            executor_type=executor_type,
            user_email=user_email,
            conversation_id=conversation_id,
            session_id=session_id,
            turn_id=turn_id,
            call_id=call_id,
            agent_id=agent_id,
            admission_call_id=admission_call_id,
            admission_session_id=admission_session_id,
            execution_scope=execution_scope,
            advisory=advisory,
            initiator=initiator,
            masks=masks if masks is not None else _StreamMasks(()),
            completion_callback=completion_callback,
        )
        if created_at is not None:
            session.created_at = created_at
        # Seed output captured before a foreground-to-background handoff before
        # the background readers start appending to it. A seed the foreground
        # buffer cut is longer than this ring (its tail alone is), so the omitted
        # middle always lies before the earliest cursor and reads report it as
        # trimmed output.
        if initial_output is not None:
            # Already masked: the foreground readers fed it through ``masks``.
            await session.append(initial_output.render())
            session.tail_stream = initial_output.tail_stream
        if output_lines is not None:
            session.output_lines = output_lines
        self._sessions[shell_id] = session
        if process is None:
            assert call is not None
            session.readers = [asyncio.create_task(self._run_call(session, call))]
            return session
        stdout_lines, stderr_lines = session.output_lines
        session.readers = [
            asyncio.create_task(
                self._consume_stream(session, process.stdout, stdout_lines, stream_name="stdout")
            ),
            asyncio.create_task(
                self._consume_stream(session, process.stderr, stderr_lines, stream_name="stderr")
            ),
            asyncio.create_task(self._wait_for_exit(session, process)),
        ]
        return session

    async def read(self, shell_id: str, *, cursor: int) -> ToolResult:
        session = self._sessions.get(shell_id)
        if session is None:
            return ToolResult(output=f"Unknown shell_id: {shell_id}", is_error=True)
        chunk, next_cursor, done, exit_code, truncated = await session.snapshot(cursor)
        status = "completed" if done else "running"
        prefix = ""
        if truncated:
            prefix = f"[output before cursor {cursor} was trimmed; earliest available cursor is {session.base_offset}]\n"
        payload = prefix + (chunk if chunk else "(no new output)")
        metadata = {
            "shell_id": shell_id,
            "status": status,
            "cursor": next_cursor,
            "exit_code": exit_code,
        }
        if truncated:
            metadata["producer_truncated"] = True
        if done and exit_code not in {None, 0}:
            metadata["ok"] = False
        return ToolResult(
            output=payload, is_error=done and exit_code not in {None, 0}, metadata=metadata
        )

    async def kill(self, shell_id: str, *, expected: dict[str, Any] | None = None) -> ToolResult:
        session = self._sessions.get(shell_id)
        if session is None:
            return ToolResult(output=f"Unknown shell_id: {shell_id}", is_error=True)
        if expected is not None and (
            session.incarnation != expected.get("incarnation")
            or session.call_id != expected.get("spawn_logical_call_id")
            or session.admission_call_id != expected.get("spawn_call_id")
            or session.admission_session_id != expected.get("spawn_session_id")
            or session.execution_scope != expected.get("execution_scope")
            or session.conversation_id != expected.get("conversation_id")
        ):
            return ToolResult(
                output="Process admission no longer matches registered target.", is_error=True
            )
        # The agent asked for this stop, so it needs no completion follow-up.
        session.completion_notify_enabled = False
        await self._stop(session)
        return ToolResult(
            output=f"Stopped background shell {shell_id}.",
            metadata={"shell_id": shell_id, "status": "killed", "exit_code": session.exit_code},
        )

    async def stop_for_user(
        self, shell_id: str, *, conversation_id: str, incarnation: str
    ) -> dict[str, Any]:
        """Stop a shell on its owner's request and keep the agent's completion follow-up."""
        session = self._sessions.get(shell_id)
        if (
            session is None
            or session.conversation_id != conversation_id
            or session.incarnation != incarnation
        ):
            return {"stopped": False, "reason": "not_found"}
        if session.done.is_set():
            return {
                "stopped": False,
                "reason": "finished",
                "shell": await session.status_snapshot(),
            }
        # ``stopped_by`` attributes the stop in the completion follow-up; the
        # notice only marks the point in the output where the stop happened.
        session.stopped_by = "user"
        await session.append(f"\n{USER_STOPPED_BACKGROUND_SHELL_NOTICE}\n")
        await self._stop(session)
        return {"stopped": True, "shell": await session.status_snapshot()}

    async def _stop(self, session: _BackgroundShellSession) -> None:
        # Set before the kill: the exit watcher can finalize first and must
        # record the stop rather than a plain non-zero exit.
        session.stop_requested = True
        await self._terminate(session)
        await self._finalize_session(session, reason="killed")

    @staticmethod
    async def _terminate(session: _BackgroundShellSession) -> None:
        if session.process is not None:
            await _kill_process_tree(session.process)
        elif not session.done.is_set():
            # A finished call may still be sending its notice; leave that alone.
            for task in session.readers:
                task.cancel()
            await asyncio.wait(session.readers)

    async def cleanup(self) -> None:
        for session in list(self._sessions.values()):
            session.completion_notify_enabled = False
            await self._terminate(session)
            await self._finalize_session(session, reason="cleanup")

    def set_completion_callback(self, callback: BackgroundShellCompletionCallback | None) -> None:
        for session in self._sessions.values():
            session.completion_callback = callback

    async def notify_pending_completions(self) -> None:
        for session in list(self._sessions.values()):
            if session.done.is_set():
                await self._notify_completion(session)

    async def list_statuses(self, *, include_completed: bool = False) -> list[dict[str, Any]]:
        now = time()
        statuses: list[dict[str, Any]] = []
        for session in list(self._sessions.values()):
            if not include_completed and session.done.is_set():
                continue
            statuses.append(await session.status_snapshot(now=now))
        statuses.sort(key=lambda item: float(item.get("created_at") or 0), reverse=True)
        return statuses

    async def _consume_stream(
        self,
        session: _BackgroundShellSession,
        stream: asyncio.StreamReader | None,
        lines: _OutputLines,
        *,
        stream_name: str,
    ) -> None:
        if stream is None:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _PARTIAL_OUTPUT_MAX_WAIT_SECONDS if lines.pending else None
        try:
            while True:
                try:
                    async with asyncio.timeout_at(deadline):
                        chunk = await stream.read(_SHELL_READ_CHUNK)
                except TimeoutError:
                    text = session.masks.feed(stream_name, lines.take("", final=True))
                    if text:
                        await session.append(text, stream_name=stream_name)
                    deadline = None
                    continue
                text = session.masks.feed(
                    stream_name,
                    lines.take(chunk.decode("utf-8", errors="replace"), final=not chunk),
                )
                if not chunk:
                    text += session.masks.end_of_stream(stream_name)
                if text:
                    await session.append(text, stream_name=stream_name)
                if not chunk:
                    return
                if not lines.pending:
                    deadline = None
                elif text or deadline is None:
                    deadline = loop.time() + _PARTIAL_OUTPUT_MAX_WAIT_SECONDS
        except asyncio.CancelledError:
            raise
        except Exception:
            return

    async def _wait_for_exit(
        self, session: _BackgroundShellSession, process: asyncio.subprocess.Process
    ) -> None:
        try:
            await process.wait()
        finally:
            await self._finalize_session(session, reason="completed")

    async def _run_call(
        self, session: _BackgroundShellSession, call: Callable[[], Awaitable[ToolResult]]
    ) -> None:
        try:
            try:
                result = await call()
            except Exception as exc:
                logger.exception(
                    "Background tool call failed", extra={"shell_id": session.shell_id}
                )
                result = ToolResult(
                    output=f"Background tool call failed: {type(exc).__name__}", is_error=True
                )
            await session.append(result.output)
            session.exit_code = 1 if result.is_error else 0
            await self._finalize_session(session, reason="completed")
        except asyncio.CancelledError:
            # The request that stops this job can itself be cancelled by a disconnect.
            await self._finalize_session(session, reason="cleanup")
            raise

    async def _finalize_session(
        self, session: _BackgroundShellSession, *, reason: str = "completed"
    ) -> None:
        # One finalizer at a time: a second one (the exit watcher racing a stop)
        # must not see readers the first cancelled and flush as if they had ended.
        async with session.finalize_lock:
            if session.done.is_set():
                return
            await self._finalize_locked(session, reason=reason)
        await self._notify_completion(session)

    async def _finalize_locked(self, session: _BackgroundShellSession, *, reason: str) -> None:
        stream_readers = session.readers[:2]
        if session.masks.secrets and stream_readers:
            # Let the stream readers reach end of stream so their held-back
            # tails are released in order. A reader that does not (a descendant
            # keeps the pipe open) is stopped before the tails are flushed, so
            # no reader appends after the flush.
            _, pending = await asyncio.wait(stream_readers, timeout=_SECRET_STREAM_DRAIN_SECONDS)
            for reader in pending:
                reader.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        async with session.lock:
            for lines, stream_name in zip(session.output_lines, ("stdout", "stderr"), strict=True):
                pending_line = session.masks.feed(stream_name, lines.take("", final=True))
                tail = session.masks.close([stream_name])
                if pending_line or tail:
                    session._append_locked(pending_line + tail, stream_name=stream_name)
            if session.process is not None:
                session.exit_code = session.process.returncode
            session.completion_reason = "killed" if session.stop_requested else reason
            session.done.set()

    async def _notify_completion(self, session: _BackgroundShellSession) -> None:
        async with session.lock:
            if (
                not session.completion_notify_enabled
                or session.completion_notified
                or session.completion_notify_in_progress
                or session.completion_callback is None
            ):
                return
            callback = session.completion_callback
            session.completion_notify_in_progress = True
        failed = False
        try:
            await callback(await session.status_snapshot())
        except Exception:
            failed = True
        else:
            async with session.lock:
                session.completion_notified = True
        finally:
            async with session.lock:
                session.completion_notify_in_progress = False
        if failed:
            async with session.lock:
                should_retry = (
                    not session.completion_notified
                    and session.completion_callback is not None
                    and session.completion_callback is not callback
                )
            if should_retry:
                await self._notify_completion(session)


def _shell_name(path: str) -> str:
    return os.path.basename(path).lower()


def _resolve_shell_path() -> str:
    override = os.environ.get(_SHELL_OVERRIDE_ENV)
    if override:
        return override

    if sys.platform == "win32":
        return os.environ.get("COMSPEC") or "cmd.exe"

    env_shell = os.environ.get("SHELL")
    env_shell_name = _shell_name(env_shell) if env_shell else ""
    preferred_bash = shutil.which("bash")

    if env_shell:
        if env_shell_name != "sh":
            return env_shell
        if preferred_bash is None:
            return env_shell

    if sys.platform == "darwin":
        return "/bin/zsh"
    if preferred_bash is not None:
        return preferred_bash
    return "/bin/sh"


def _shell_command_args(shell_path: str, command: str) -> list[str]:
    if sys.platform == "win32":
        return [shell_path, "/c", command]
    return [shell_path, "-c", command]


def _blocked_shell_edit_message(command: str) -> str | None:
    normalized = command.strip()
    for pattern, message in _BLOCKED_EDIT_PATTERNS:
        if pattern.search(normalized):
            return message
    return None


def _shell_source_rewrite_advisory(command: str) -> str | None:
    normalized = command.strip()
    if any(pattern.search(normalized) for pattern in _SOURCE_REWRITE_ADVISORY_PATTERNS):
        return _SOURCE_REWRITE_ADVISORY
    return None


def _background_shell_manager(context: ToolExecutionContext) -> _BackgroundShellManager:
    metadata = (
        context.shared_runtime_metadata
        if context.shared_runtime_metadata is not None
        else context.runtime_metadata
    )
    return ensure_shell_manager(metadata)


def ensure_shell_manager(metadata: dict[str, Any]) -> _BackgroundShellManager:
    """Return the owner of all background commands of this executor."""

    manager = metadata.get(SHELL_MANAGER_KEY)
    if not isinstance(manager, _BackgroundShellManager):
        manager = metadata[SHELL_MANAGER_KEY] = _BackgroundShellManager()
    return manager


def _shell_parse_error_hint(stderr_text: str) -> str | None:
    if not _SHELL_PARSE_ERROR_PATTERN.search(stderr_text):
        return None
    return (
        "Hint: This command is parsed by the shell. Quote literal paths or arguments "
        "containing parentheses, spaces, globs, $, or other shell metacharacters."
    )


async def cleanup_shell_manager(runtime_metadata: dict[str, Any]) -> None:
    """Stop any background shell sessions stored in runtime metadata."""

    manager = runtime_metadata.get(SHELL_MANAGER_KEY)
    if isinstance(manager, _BackgroundShellManager):
        await manager.cleanup()


async def list_background_shell_statuses(
    runtime_metadata: dict[str, Any], *, include_completed: bool = False
) -> list[dict[str, Any]]:
    """Return background shell statuses stored in runtime metadata."""

    manager = runtime_metadata.get(SHELL_MANAGER_KEY)
    if not isinstance(manager, _BackgroundShellManager):
        return []
    return await manager.list_statuses(include_completed=include_completed)


async def stop_background_shell_for_user(
    runtime_metadata: dict[str, Any],
    *,
    shell_id: str,
    conversation_id: str,
    incarnation: str,
) -> dict[str, Any]:
    """Stop one background shell on its owner's request.

    The conversation and incarnation must match the registered shell so a
    stale request never stops a different process.
    """

    manager = runtime_metadata.get(SHELL_MANAGER_KEY)
    if not isinstance(manager, _BackgroundShellManager):
        return {"stopped": False, "reason": "not_found"}
    return await manager.stop_for_user(
        shell_id, conversation_id=conversation_id, incarnation=incarnation
    )


def set_background_shell_completion_callback(
    runtime_metadata: dict[str, Any],
    callback: BackgroundShellCompletionCallback | None,
) -> None:
    """Install or clear the background shell completion callback."""

    if callback is None:
        runtime_metadata.pop(_BACKGROUND_COMPLETION_CALLBACK_KEY, None)
    else:
        runtime_metadata[_BACKGROUND_COMPLETION_CALLBACK_KEY] = callback
    manager = runtime_metadata.get(SHELL_MANAGER_KEY)
    if isinstance(manager, _BackgroundShellManager):
        manager.set_completion_callback(callback)


async def notify_pending_background_shell_completions(runtime_metadata: dict[str, Any]) -> None:
    """Retry completion notifications that could not be sent while disconnected."""

    manager = runtime_metadata.get(SHELL_MANAGER_KEY)
    if isinstance(manager, _BackgroundShellManager):
        await manager.notify_pending_completions()


async def _create_process(
    *,
    shell_path: str,
    command: str,
    cwd: str,
    env: dict[str, str] | None,
) -> asyncio.subprocess.Process:
    kwargs: dict[str, Any] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "cwd": cwd,
        "env": env,
    }
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    return await asyncio.create_subprocess_exec(*_shell_command_args(shell_path, command), **kwargs)


async def _kill_process_tree(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        if sys.platform != "win32":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        return
    with contextlib.suppress(ProcessLookupError, TimeoutError):
        await asyncio.wait_for(process.wait(), timeout=_PROCESS_KILL_WAIT_SECONDS)


async def _terminate_process_tree(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        if sys.platform != "win32" and hasattr(process, "pid"):
            os.killpg(process.pid, signal.SIGTERM)
        elif hasattr(process, "terminate"):
            process.terminate()
        else:
            await _kill_process_tree(process)
            return
    except ProcessLookupError:
        return
    with contextlib.suppress(ProcessLookupError, TimeoutError):
        await asyncio.wait_for(process.wait(), timeout=_FOREGROUND_TIMEOUT_CLEANUP_GRACE_SECONDS)
        return
    await _kill_process_tree(process)


async def _cleanup_process_tree(process: asyncio.subprocess.Process) -> None:
    await _terminate_process_tree(process)


def _parse_timeout(timeout_ms: Any, *, run_in_background: bool) -> tuple[int | None, str | None]:
    try:
        if isinstance(timeout_ms, bool):
            raise TypeError
        parsed_timeout_ms = int(timeout_ms)
    except (TypeError, ValueError):
        return None, "Timeout must be an integer number of milliseconds."

    if not run_in_background and parsed_timeout_ms > _MAX_FOREGROUND_TIMEOUT_MS:
        return (
            None,
            f"Foreground bash timeout may not exceed {_MAX_FOREGROUND_TIMEOUT_MS} ms. "
            "Use run_in_background=true for longer-running commands.",
        )

    return max(1, math.ceil(parsed_timeout_ms / 1000)), None


def _command_metadata(command: str, cwd: str, *, ok: bool, exit_code: int | None) -> dict[str, Any]:
    return {
        "program": command.split(maxsplit=1)[0] if command.strip() else "",
        "cwd": cwd,
        "ok": ok,
        "exit_code": exit_code,
    }


async def _read_process_stream(
    stream: asyncio.StreamReader | None,
    *,
    stream_name: str,
    chunks: _ForegroundOutputBuffer,
    lines: _OutputLines,
    context: ToolExecutionContext,
    masks: _StreamMasks,
    live_masks: _StreamMasks,
    mirror_chunks: _ForegroundOutputBuffer | None = None,
) -> None:
    """Read one stream into the foreground buffer and the live progress callback.

    ``masks`` guards the buffer, which a background hand-off carries over, so it
    outlives this reader. ``live_masks`` guards only the progress callback.
    """
    if stream is None:
        return
    callback = context.output_chunk_callback
    while True:
        data = await stream.read(_SHELL_READ_CHUNK)
        text = data.decode("utf-8", errors="replace")
        released = masks.feed(stream_name, lines.take(text, final=not data))
        if not data:
            released += masks.end_of_stream(stream_name)
        chunks.append(released, stream_name=stream_name)
        if not data:
            tail = live_masks.end_of_stream(stream_name)
            if tail and callback is not None:
                await callback(tail, stream_name)
            return
        if mirror_chunks is not None:
            mirror_chunks.append(text)
        if callback is not None:
            live = live_masks.feed(stream_name, text)
            if live:
                await callback(live, stream_name)


async def _wait_foreground_or_background_request(
    process: asyncio.subprocess.Process,
    *,
    context: ToolExecutionContext,
    output_chunks: _ForegroundOutputBuffer,
    stderr_chunks: _ForegroundOutputBuffer,
    output_lines: tuple[_OutputLines, _OutputLines],
    masks: _StreamMasks,
    live_masks: _StreamMasks,
    timeout_seconds: int,
) -> bool:
    """Wait for a foreground command or a user request to move it to the background.

    Returns ``True`` when the process must be handed off to a background shell
    session. The stream readers are stopped first; a pending ``StreamReader.read``
    does not consume buffered data when cancelled, so the background readers
    continue from exactly where the foreground readers stopped. Completion wins
    a race with a late request. Raises ``TimeoutError`` like ``asyncio.wait_for``.
    """

    foreground = asyncio.ensure_future(
        asyncio.gather(
            _read_process_stream(
                process.stdout,
                stream_name="stdout",
                chunks=output_chunks,
                lines=output_lines[0],
                context=context,
                masks=masks,
                live_masks=live_masks,
            ),
            _read_process_stream(
                process.stderr,
                stream_name="stderr",
                chunks=output_chunks,
                lines=output_lines[1],
                context=context,
                masks=masks,
                live_masks=live_masks,
                mirror_chunks=stderr_chunks,
            ),
            process.wait(),
        )
    )
    control = context.background_control
    background_requested: asyncio.Task[Any] | None = None
    waiters: set[asyncio.Future[Any]] = {foreground}
    if control is not None:
        background_requested = asyncio.create_task(control.requested.wait())
        waiters.add(background_requested)
        control.supported = True
    try:
        await asyncio.wait(waiters, timeout=timeout_seconds, return_when=asyncio.FIRST_COMPLETED)
        if control is not None:
            control.supported = False
        if foreground.done():
            foreground.result()
            return False
        foreground.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await foreground
        if background_requested is not None and background_requested.done():
            return True
        raise TimeoutError
    except BaseException:
        if not foreground.done():
            foreground.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await foreground
        raise
    finally:
        if control is not None:
            control.supported = False
        if background_requested is not None and not background_requested.done():
            background_requested.cancel()


def _call_secrets(context: ToolExecutionContext) -> list[str]:
    raw = context.runtime_metadata.get(SECRET_VALUES_KEY)
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []


def _runtime_access_str(runtime_access: dict[str, Any], key: str) -> str | None:
    value = runtime_access.get(key)
    return value if isinstance(value, str) else None


async def _start_background_session(
    context: ToolExecutionContext,
    *,
    command: str,
    description: str | None,
    cwd: str,
    process: asyncio.subprocess.Process | None,
    advisory: str | None = None,
    call: Callable[[], Awaitable[ToolResult]] | None = None,
    tool_name: str = "bash",
    initial_output: _ForegroundOutputBuffer | None = None,
    output_lines: tuple[_OutputLines, _OutputLines] | None = None,
    masks: _StreamMasks | None = None,
    created_at: float | None = None,
    initiator: str = "agent",
) -> _BackgroundShellSession:
    """Track a running process, or a tool call without one, as a background session."""

    manager = _background_shell_manager(context)
    runtime_access = context.runtime_metadata.get("runtime_access")
    runtime_access = runtime_access if isinstance(runtime_access, dict) else {}
    raw_callback = context.runtime_metadata.get(_BACKGROUND_COMPLETION_CALLBACK_KEY)
    shared_metadata = context.shared_runtime_metadata
    if raw_callback is None and shared_metadata is not None:
        raw_callback = shared_metadata.get(_BACKGROUND_COMPLETION_CALLBACK_KEY)
    callback = (
        cast(BackgroundShellCompletionCallback, raw_callback) if callable(raw_callback) else None
    )
    turn_id = context.runtime_metadata.get("turn_id")
    call_id = context.runtime_metadata.get("tool_call_id")
    admission = context.runtime_metadata.get("executor_admission")
    admission = admission if isinstance(admission, dict) else {}
    return await manager.start(
        shell_id=f"shell_{os.urandom(6).hex()}",
        command=command,
        description=description,
        cwd=cwd,
        process=process,
        call=call,
        tool_name=tool_name,
        executor_id=context.executor_handle.executor_id,
        executor_type=context.executor_handle.executor_type,
        user_email=_runtime_access_str(runtime_access, "user_email"),
        conversation_id=_runtime_access_str(runtime_access, "conversation_id"),
        session_id=_runtime_access_str(runtime_access, "session_id"),
        turn_id=turn_id if isinstance(turn_id, str) else None,
        call_id=call_id if isinstance(call_id, str) else None,
        agent_id=_runtime_access_str(runtime_access, "agent_id"),
        admission_call_id=_runtime_access_str(admission, "call_id"),
        admission_session_id=_runtime_access_str(admission, "session_id"),
        execution_scope=_runtime_access_str(admission, "execution_scope"),
        advisory=advisory,
        masks=masks if masks is not None else _StreamMasks(_call_secrets(context)),
        completion_callback=callback,
        initial_output=initial_output,
        output_lines=output_lines,
        created_at=created_at,
        initiator=initiator,
    )


async def _background_started_result(
    context: ToolExecutionContext, session: _BackgroundShellSession
) -> ToolResult:
    """Build the tool result returned when a command runs as a background shell."""

    shell_id = session.shell_id
    moved_by_user = session.initiator == "user"
    output_so_far, cursor, done, exit_code, trimmed = await session.snapshot(0)
    status = "completed" if done else "running"
    description_line = f"Description: {session.description}\n" if session.description else ""
    advisory_line = f"Advisory: {session.advisory}\n" if session.advisory else ""
    reminder = _background_shell_reminder(context)
    preview_clipped = False
    if moved_by_user:
        headline = (
            f"The user moved this running command to the background as shell {shell_id}. "
            "It keeps running; do not rerun it.\n"
        )
        preview_text = output_so_far.strip()
        preview_clipped = len(preview_text) > _MOVED_TO_BACKGROUND_PREVIEW_CHARS
        if preview_clipped:
            preview_text = (
                f"[earlier output omitted; use bash_output with shell_id='{shell_id}' "
                "and cursor=0 to read it]\n" + preview_text[-_MOVED_TO_BACKGROUND_PREVIEW_CHARS:]
            )
        preview_label = "Output so far"
        preview = preview_text or "(no output yet)"
    else:
        headline = f"Started background shell {shell_id}.\n"
        preview_label = "Initial output"
        preview = output_so_far.strip() or "(no initial output yet)"
    metadata: dict[str, Any] = {
        "shell_id": shell_id,
        "status": status,
        "cursor": cursor,
        "description": session.description,
        "pid": session.process.pid if session.process is not None else None,
        "executor_id": context.executor_handle.executor_id,
        "executor_type": context.executor_handle.executor_type,
        "advisory": session.advisory,
        "commands": [
            _command_metadata(
                session.command, session.cwd, ok=not done or exit_code == 0, exit_code=exit_code
            )
        ],
    }
    if moved_by_user:
        metadata["moved_to_background"] = True
        metadata["background_initiator"] = "user"
    if trimmed or preview_clipped:
        metadata["producer_truncated"] = True
    return ToolResult(
        output=(
            advisory_line + headline + f"Status: {status}\n"
            f"{description_line}"
            f"Use bash_output with shell_id='{shell_id}' to read output and bash_kill to stop it.\n\n"
            f"{reminder}\n\n"
            f"{preview_label}:\n{preview}"
        ),
        is_error=done and exit_code not in {None, 0},
        metadata=metadata,
    )


async def start_background_tool_call(
    context: ToolExecutionContext,
    *,
    tool_name: str,
    description: str,
    arguments: dict[str, Any],
    call: Callable[[], Awaitable[ToolResult]],
) -> ToolResult:
    """Run a tool call as a background job that resumes the conversation when it ends.

    The job shares the registry of background shells, so its status, stop and completion
    notice work the same way and survive a reconnect to the controller.
    """

    secrets = ResolvedSecrets.from_dispatch(context.runtime_metadata)
    summary = json.dumps(arguments, ensure_ascii=False)

    async def masked_call() -> ToolResult:
        result = mask_tool_result(await call(), secrets)
        if not result.attachments:
            return result
        # A job keeps text only.
        note = f"[{len(result.attachments)} attachment(s) of this result were not kept.]"
        return result.model_copy(update={"output": f"{note}\n{result.output}"})

    session = await _start_background_session(
        context,
        command=f"{tool_name} {mask_tool_result(ToolResult(output=summary), secrets).output}",
        description=description,
        cwd="",
        process=None,
        call=masked_call,
        tool_name=tool_name,
        masks=_StreamMasks(()),
    )
    return ToolResult(
        output=(
            f"Started in the background as {session.shell_id}. This conversation is resumed with "
            "the result. If nothing else is independently actionable, end this turn now; do not "
            f"call {tool_name} again meanwhile. bash_kill with this shell_id stops it."
        ),
        metadata={
            "shell_id": session.shell_id,
            "status": "running",
            "description": description,
            "executor_id": context.executor_handle.executor_id,
            "executor_type": context.executor_handle.executor_type,
        },
    )


async def handle_bash(arguments: dict[str, Any], context: ToolExecutionContext) -> ToolResult:
    """Execute a shell command and return its output."""
    command = str(arguments.get("command", ""))
    raw_description = arguments.get("description")
    description = (
        str(raw_description).strip()
        if isinstance(raw_description, str) and raw_description.strip()
        else None
    )
    timeout_ms = arguments.get("timeout", _DEFAULT_TIMEOUT_MS)
    workdir = arguments.get("workdir")
    env = arguments.get("env")
    run_in_background = bool(arguments.get("run_in_background", False))

    if not command.strip():
        return ToolResult(output="No command provided.", is_error=True)

    blocked_message = _blocked_shell_edit_message(command)
    if blocked_message is not None:
        return ToolResult(output=blocked_message, is_error=True)
    advisory = _shell_source_rewrite_advisory(command)

    timeout_seconds, timeout_error = _parse_timeout(timeout_ms, run_in_background=run_in_background)
    if timeout_error is not None:
        return ToolResult(output=timeout_error, is_error=True)
    assert timeout_seconds is not None

    try:
        resolved_cwd = str(resolve_path(workdir, context=context, default_to_home=True))
    except ValueError as exc:
        return ToolResult(output=str(exc), is_error=True)
    if not os.path.isdir(resolved_cwd):
        return ToolResult(output=f"Working directory not found: {workdir}", is_error=True)

    shell_path = _resolve_shell_path()
    merged_env = (
        {**os.environ, **{str(key): str(value) for key, value in env.items()}}
        if isinstance(env, dict)
        else None
    )

    try:
        process = await _create_process(
            shell_path=shell_path,
            command=command,
            cwd=resolved_cwd,
            env=merged_env,
        )
    except FileNotFoundError:
        return ToolResult(output=f"Shell executable not found: {shell_path}", is_error=True)
    except OSError as exc:
        return ToolResult(output=f"Command execution failed: {exc}", is_error=True)

    if run_in_background:
        session = await _start_background_session(
            context,
            command=command,
            description=description,
            cwd=resolved_cwd,
            process=process,
            advisory=advisory,
        )
        await asyncio.sleep(min(timeout_seconds, _DEFAULT_BACKGROUND_TIMEOUT_MS // 1000))
        return await _background_started_result(context, session)

    started_at = time()
    output_chunks = _ForegroundOutputBuffer()
    stderr_chunks = _ForegroundOutputBuffer()
    masks = _StreamMasks(_call_secrets(context))
    live_masks = _StreamMasks(_call_secrets(context))
    try:
        if (
            not hasattr(process, "stdout")
            or not hasattr(process, "stderr")
            or not hasattr(process, "wait")
        ):
            stdout_data, stderr_data = await asyncio.wait_for(
                process.communicate(), timeout=timeout_seconds
            )
            for name, data in (("stdout", stdout_data), ("stderr", stderr_data)):
                output_chunks.append(
                    masks.feed(name, data.decode("utf-8", errors="replace"))
                    + masks.end_of_stream(name)
                )
            stderr_text = stderr_data.decode("utf-8", errors="replace")
            stderr_chunks.append(stderr_text)
        else:
            output_lines = (_OutputLines(), _OutputLines())
            moved = await _wait_foreground_or_background_request(
                process,
                context=context,
                output_chunks=output_chunks,
                stderr_chunks=stderr_chunks,
                output_lines=output_lines,
                masks=masks,
                live_masks=live_masks,
                timeout_seconds=timeout_seconds,
            )
            if moved:
                session = await _start_background_session(
                    context,
                    command=command,
                    description=description,
                    cwd=resolved_cwd,
                    process=process,
                    advisory=advisory,
                    initial_output=output_chunks,
                    output_lines=output_lines,
                    masks=masks,
                    created_at=started_at,
                    initiator="user",
                )
                return await _background_started_result(context, session)
    except TimeoutError:
        await _cleanup_process_tree(process)
        return ToolResult(
            output=f"Command timed out after {timeout_seconds}s; sent SIGTERM, then SIGKILL if still running.",
            is_error=True,
            metadata={
                "status": "timed_out",
                "timeout_seconds": timeout_seconds,
                "process_cleanup": "terminated_then_killed",
                "commands": [
                    _command_metadata(command, resolved_cwd, ok=False, exit_code=process.returncode)
                ],
            },
        )
    except asyncio.CancelledError:
        await _cleanup_process_tree(process)
        raise

    terminal_text = output_chunks.render()
    stderr_text = stderr_chunks.render()
    exit_code = process.returncode or 0
    shell_hint = _shell_parse_error_hint(stderr_text)

    parts: list[str] = []
    if advisory:
        parts.append(f"Advisory: {advisory}")
    if terminal_text:
        parts.append(terminal_text)
    if shell_hint:
        parts.append(shell_hint)
    if exit_code != 0:
        parts.append(f"\nExit code: {exit_code}")

    output = "\n".join(parts) if parts else "(no output)"
    metadata: dict[str, Any] = {
        "commands": [
            _command_metadata(command, resolved_cwd, ok=exit_code == 0, exit_code=exit_code)
        ],
        "advisory": advisory,
    }
    # stderr is mirrored into output_chunks, so a cut stderr also cuts it.
    if output_chunks.truncated:
        metadata["producer_truncated"] = True
    return ToolResult(output=output, is_error=exit_code != 0, metadata=metadata)


def _background_shell_reminder(context: ToolExecutionContext) -> str:
    if context.runtime_metadata.get("_background_shell_full_reminder_sent"):
        return _BACKGROUND_SHELL_OUTPUT_SHORT_REMINDER
    context.runtime_metadata["_background_shell_full_reminder_sent"] = True
    return _BACKGROUND_SHELL_OUTPUT_REMINDER


async def handle_bash_output(
    arguments: dict[str, Any], context: ToolExecutionContext
) -> ToolResult:
    """Return new output for a background shell session."""
    shell_id = str(arguments.get("shell_id", "")).strip()
    cursor = int(arguments.get("cursor", 0) or 0)
    filter_regex = arguments.get("filter_regex")
    if not shell_id:
        return ToolResult(output="shell_id is required.", is_error=True)
    manager = _background_shell_manager(context)
    result = await manager.read(shell_id, cursor=cursor)
    if filter_regex is None or result.is_error:
        return result
    try:
        regex = re.compile(str(filter_regex), flags=re.IGNORECASE)
    except re.error as exc:
        return ToolResult(output=f"Invalid filter_regex: {exc}", is_error=True)
    filtered_lines = [line for line in result.output.splitlines() if regex.search(line)]
    metadata = dict(result.metadata or {})
    metadata["filter_regex"] = str(filter_regex)
    return result.model_copy(
        update={
            "output": "\n".join(filtered_lines) if filtered_lines else "(no matching output)",
            "metadata": metadata,
        }
    )


async def handle_bash_kill(arguments: dict[str, Any], context: ToolExecutionContext) -> ToolResult:
    """Stop a background shell session."""
    shell_id = str(arguments.get("shell_id", "")).strip()
    if not shell_id:
        return ToolResult(output="shell_id is required.", is_error=True)
    manager = _background_shell_manager(context)
    expected = context.runtime_metadata.get("expected_process")
    return await manager.kill(shell_id, expected=expected if isinstance(expected, dict) else None)
