"""Run harness exchanges for the LLM provider (spec 17).

One exchange is one model response. The service finds an executor, brings the harness
session to the state the Cognis transcript describes, streams the answer and stores the
native transcript before the answer ends. Ownership of a session lives in its row
(``HarnessSessionStore``): every exchange claims a new epoch, so no replica remembers
anything. Whatever happens before the provider request is decided here and is not a
retry; every later failure belongs to ``InferenceRecovery``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import math
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum, auto
from typing import Any

from pydantic import TypeAdapter

from cognis.core.harness_executors import HARNESS_NAMES
from cognis.models.tool import ExecutorHandle
from cognis.providers.executor.delivery import DeliveryState, ExecutorDeliveryError
from cognis.providers.executor.websocket import (
    ExecutorRPCError,
    executor_reconnect_retry_budget_seconds,
)
from cognis.providers.llm.errors import LLMStreamProviderError, MidStreamErrorCategory
from cognis.providers.llm.harness.dialect import ToolCallStream, ToolDialect
from cognis.providers.llm.harness.request import (
    RESPONSE_ID_KEY,
    after_compaction_notices,
    config_fingerprint,
    delta_start,
    harness_messages,
    history_fingerprint,
    last_answer,
)
from cognis.providers.llm.harness.sessions import (
    ApiContinuation,
    HarnessApiScope,
    HarnessSessionRecord,
    HarnessSessionStore,
    HarnessTranscriptUnavailable,
    StaleHarnessEpoch,
)
from cognis.providers.llm.harness_contracts import (
    HARNESS_CLOSE_METHOD,
    HARNESS_EVENT_KEY,
    HARNESS_RESULT_KEY,
    HARNESS_TRANSCRIPT_PART_METHOD,
    HarnessCloseRequest,
    HarnessCompactionEvent,
    HarnessConfig,
    HarnessCredential,
    HarnessErrorCode,
    HarnessEvent,
    HarnessExchangeRequest,
    HarnessExchangeResult,
    HarnessKind,
    HarnessMessage,
    HarnessRateLimitEvent,
    HarnessTranscriptEvent,
    HarnessTranscriptPart,
    HarnessTranscriptSource,
    HarnessUsageEvent,
)
from cognis.providers.llm.recovery import AttemptBudget, InferenceUnavailable, active_attempt_budget
from cognis.providers.llm.usage_binding import UsageBinding

logger = logging.getLogger(__name__)


_EVENT: TypeAdapter[HarnessEvent] = TypeAdapter(HarnessEvent)
_RPC_SECONDS = 60.0
# Below every idle limit of a stream consumer.
_LIVENESS_SECONDS = 15.0
_GONE = "gone"
_DEADLINE_MARGIN_SECONDS = 1.0
# How often a wait for a returning executor reads again which executors may host.
_RECHECK_SECONDS = 5.0
# Refusals of one executor, the most useful one to report first.
_REFUSALS = {
    HarnessErrorCode.INSTALLING: "{name} is still being installed on the executor. "
    "Try again in a few minutes.",
    HarnessErrorCode.CAPACITY: "Every {name} session on the executor is busy. Try again later.",
    HarnessErrorCode.NOT_INSTALLED: "{name} is not installed on the executor.",
    _GONE: "The executor for {name} is not connected.",
}
_NO_EXECUTOR = "No connected executor can run {name}."
# Configuration fingerprint of a transcript that holds no thinking any more.
UNBOUND = "unbound"


class HarnessUnavailable(InferenceUnavailable):
    """No executor could start the exchange; nothing was sent to the model provider."""

    def __init__(self, message: str) -> None:
        super().__init__(category=MidStreamErrorCategory.CONNECTION.value)
        self.args = (message,)
        self.payload = {**self.payload, "message": message, "code": "harness_unavailable"}


class _Refused(Exception):  # noqa: N818
    """The executor ended the exchange before any provider request."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Start(StrEnum):
    """How an exchange brings the harness session to its anchor."""

    LIVE = auto()  # the executor still holds it
    UPLOAD = auto()  # from the stored transcript
    FORK = auto()  # from the stored transcript of the source session
    NEW = auto()  # from the Cognis history


@dataclass(frozen=True, slots=True)
class HarnessCall:
    """One resolved inference request to a harness."""

    provider_id: str
    # Who owns the provider decides which executors may hold its credential.
    provider_owner: str | None
    harness: HarnessKind
    config: HarnessConfig
    credential: HarnessCredential
    credential_fingerprint: str
    messages: Sequence[Mapping[str, Any]]
    # Resolves attachments of the messages that are really sent.
    inline: Callable[[list[dict[str, Any]]], Awaitable[list[dict[str, Any]]]]
    # Names of the offered tools as the caller gave them; calls come back with these.
    offered_tools: frozenset[str]
    owner_email: str | None = None
    executor_id: str | None = None
    executor_labels: dict[str, str] | None = None
    preferred_executor_id: str | None = None
    # Set only for a request that belongs to the live session of a Cognis session.
    session_id: str | None = None
    # Set only for a ``/v1`` request: it belongs to an API session of this caller.
    api: HarnessApiScope | None = None
    fork_source_id: str | None = None
    after_compaction: Sequence[Mapping[str, Any]] = ()
    compact: bool = False
    usage_binding: UsageBinding | None = None
    on_rate_limit: Callable[[HarnessRateLimitEvent], Awaitable[None]] | None = None
    # Tells the person that the exchange waits for an executor to come back:
    # ``(executor_id, unavailable_since, recovered)``.
    on_executor_wait: Callable[[str, datetime, bool], Awaitable[None]] | None = None


@dataclass(slots=True)
class _Exchange:
    """What the exchanges of one call share."""

    call: HarnessCall
    dialect: ToolDialect
    deltas: dict[int, list[HarnessMessage]] = field(default_factory=dict)
    # The row as this call claimed it last; every later claim starts from it.
    held: HarnessSessionRecord | None = None
    binding: str = ""

    def __post_init__(self) -> None:
        self.binding = config_fingerprint(self.call.config)

    async def delta(self, start: int) -> list[HarnessMessage]:
        if start not in self.deltas:
            messages = await self.call.inline([dict(item) for item in self.call.messages[start:]])
            self.deltas[start] = harness_messages(messages, self.dialect)
        return self.deltas[start]


class HarnessService:
    """Exchange with harness sessions on executors."""

    def __init__(self, router: Any, store: HarnessSessionStore) -> None:
        self._router = router
        self._store = store

    async def rebind(self, old_session_id: str, new_session_id: str) -> None:
        """Move the harness session to the Cognis session that replaced its own."""

        record = await self._store.load(old_session_id)
        if record is not None:
            await self._store.rebind(record, new_session_id)

    async def close(self, session_id: str, epoch: int) -> None:
        """End the live harness session that the caller's last exchange left at ``epoch``.

        The row and its stored transcript stay: a later exchange finds the session gone
        and resumes from the transcript. A session claimed since by another exchange
        belongs to that one: the row shows its newer epoch here, and the executor
        refuses the older close once that exchange has reached it.
        """

        record = await self._store.load(session_id)
        if record is None or record.epoch != epoch:
            return
        target = await self._router.harness_host(record.executor_id)
        if target is not None:
            await self._close(target, record)

    async def stream(self, call: HarnessCall) -> AsyncGenerator[dict[str, Any], None]:
        """Stream one model response in the shape of the other providers."""

        budget = active_attempt_budget.get()
        if budget is not None:
            await budget.before_dispatch()
            budget.before_transport()
        async with aclosing(_with_liveness(self._stream(call, budget))) as chunks:
            async for chunk in chunks:
                yield chunk

    async def _stream(
        self, call: HarnessCall, budget: AttemptBudget | None
    ) -> AsyncGenerator[dict[str, Any], None]:
        if call.api is not None:
            call, prior = await self._take_api(call)
        else:
            prior = await self._store.load(call.session_id) if call.session_id else None
        preferred = prior.executor_id if prior else call.preferred_executor_id
        targets = await self._targets(call, preferred)
        waited = False
        if not targets:
            waited = True
            targets = await self._wait_for_host(call, preferred, budget)
        if call.api is not None and prior is None and targets:
            prior = await self._store.create_api(
                call.api,
                provider_id=call.provider_id,
                harness=call.harness,
                model=call.config.model,
                executor_id=targets[0][1].executor_id,
                credential_fingerprint=call.credential_fingerprint,
            )
            call = replace(call, session_id=prior.session_id)
        exchange = _Exchange(call, ToolDialect.of(call.harness))
        if call.api is not None:
            # The first claim starts from the row this request took or created.
            exchange.held = prior
        refusals: list[str] = []
        while True:
            for target in targets:
                answer = (
                    self._ephemeral(exchange, target)
                    if call.session_id is None
                    else self._session(exchange, target, prior.executor_id if prior else None)
                )
                try:
                    async with aclosing(answer) as chunks:
                        async for chunk in chunks:
                            yield chunk
                    return
                except _Refused as refused:
                    refusals.append(refused.code)
                    logger.info(
                        "harness executor refused an exchange",
                        extra={
                            "extra_data": {
                                "executor_id": target[1].executor_id,
                                "session_id": call.session_id,
                                "code": refused.code,
                            }
                        },
                    )
                except StaleHarnessEpoch as stale:
                    raise _taken_over() from stale
            # Every executor went away before the exchange reached it: nothing was sent.
            if waited or not refusals or any(code != _GONE for code in refusals):
                break
            waited = True
            targets = await self._wait_for_host(call, preferred, budget)
            if not targets:
                break
            refusals = []
        template = next(
            (text for code, text in _REFUSALS.items() if code in refusals), _NO_EXECUTOR
        )
        raise HarnessUnavailable(template.format(name=HARNESS_NAMES[call.harness]))

    async def _targets(
        self, call: HarnessCall, preferred: str | None
    ) -> list[tuple[Any, ExecutorHandle]]:
        return list(
            await self._router.harness_targets(
                call.harness,
                executor_id=call.executor_id,
                executor_labels=call.executor_labels,
                provider_owner=call.provider_owner,
                preferred_executor_id=preferred,
            )
        )

    async def _returning(self, call: HarnessCall, preferred: str | None) -> list[str]:
        return list(
            await self._router.harness_hosts_returning(
                call.harness,
                executor_id=call.executor_id,
                executor_labels=call.executor_labels,
                provider_owner=call.provider_owner,
                preferred_executor_id=preferred,
            )
        )

    async def _wait_for_host(
        self, call: HarnessCall, preferred: str | None, budget: AttemptBudget | None
    ) -> list[tuple[Any, ExecutorHandle]]:
        """Wait for an executor that may host the harness and is only away, as in a restart.

        The same-executor reconnect budget of tool calls bounds the wait, and the route's
        recovery settings bound it further: the request deadline, and while another
        route target could serve, the target recovery window, so failover still comes.
        Returns no targets when no such executor exists, so a refusal stays final;
        raises when none came back in time.
        """

        loop = asyncio.get_running_loop()
        window = executor_reconnect_retry_budget_seconds()
        if budget is not None:
            # Give up a moment before the request deadline, which would end the
            # request with a bare timeout instead of the reason.
            window = min(window, budget.remaining - _DEADLINE_MARGIN_SECONDS)
            if budget.others_remain:
                window = min(window, budget.target_recovery_window_seconds)
                if budget.recovery_until is not None:
                    # A recovery of this target already runs; its window stays.
                    window = min(window, budget.recovery_until - time.monotonic())
        if window <= 0:
            return []
        # One cutoff for every step of the wait, lookups and the notice included.
        deadline = loop.time() + window
        announced: str | None = None
        since = datetime.now(UTC)
        returning: list[str] = []
        try:
            async with asyncio.timeout_at(deadline) as cutoff:
                while True:
                    # Read again each round: a host whose settings now refuse it for
                    # good ends its part of the wait.
                    returning = await self._returning(call, preferred)
                    if not returning:
                        # No executor can host any more: the refusal is final.
                        if announced is not None and call.on_executor_wait is not None:
                            await call.on_executor_wait(announced, since, True)
                        return []
                    if announced is None:
                        announced = returning[0]
                        logger.info(
                            "harness exchange waits for an executor",
                            extra={
                                "extra_data": {
                                    "executor_ids": returning,
                                    "session_id": call.session_id,
                                    "window_seconds": window,
                                }
                            },
                        )
                        if call.on_executor_wait is not None:
                            await call.on_executor_wait(announced, since, False)
                    if await self._router.wait_for_harness_host(
                        returning, timeout=_RECHECK_SECONDS
                    ):
                        targets = await self._targets(call, preferred)
                        if targets:
                            if call.on_executor_wait is not None:
                                # Ends the wait the chat was told about.
                                await call.on_executor_wait(announced, since, True)
                            return targets
                        # Connected, still applying its settings.
                        await asyncio.sleep(0.5)
        except TimeoutError:
            if not cutoff.expired():
                raise
        logger.warning(
            "harness executor did not come back",
            extra={
                "extra_data": {
                    "executor_ids": returning,
                    "session_id": call.session_id,
                    "window_seconds": window,
                }
            },
        )
        raise HarnessUnavailable(
            f"The executor for {HARNESS_NAMES[call.harness]} did not come back within "
            f"{math.ceil(window)} seconds."
        )

    async def _take_api(self, call: HarnessCall) -> tuple[HarnessCall, HarnessSessionRecord | None]:
        """Take the caller's API session that the request continues, if one does.

        A request continues a session when the history before its last assistant
        message is what the session has seen and that message is the session's last
        answer. The answer then carries the session's anchor, so the delta is what
        follows it. Anything else gets a new session from the whole history.
        """

        assert call.api is not None
        messages = call.messages
        index = last_answer(messages)
        if index is None or index == len(messages) - 1:
            return call, None
        record = await self._store.take_api(
            call.api,
            ApiContinuation(
                history_fingerprint=history_fingerprint(messages[:index]),
                answer_fingerprint=history_fingerprint(messages[index : index + 1]),
            ),
            provider_id=call.provider_id,
            harness=call.harness,
            credential_fingerprint=call.credential_fingerprint,
            config_fingerprint=config_fingerprint(call.config),
        )
        if record is None or record.anchor is None:
            return call, None
        anchored = [*messages[:index], {**messages[index], RESPONSE_ID_KEY: record.anchor}]
        anchored += messages[index + 1 :]
        return replace(call, messages=anchored, session_id=record.session_id), record

    async def _ephemeral(
        self, exchange: _Exchange, target: Any
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Answer a complete history in a session that nobody continues."""

        call = exchange.call
        request = self._request(
            call,
            harness_session_id=str(uuid.uuid4()),
            epoch=1,
            delta=await exchange.delta(delta_start(call.messages, None) or 0),
            ephemeral=True,
        )
        async with aclosing(self._run(exchange, target, request, None)) as chunks:
            async for chunk in chunks:
                yield chunk

    async def _session(
        self, exchange: _Exchange, target: Any, last_executor_id: str | None
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Continue the harness session of a Cognis session on one executor."""

        call, executor_id = exchange.call, target[1].executor_id
        assert call.session_id is not None
        record = await self._claim(exchange, executor_id)
        source: HarnessSessionRecord | None = None
        if record.anchor is None:
            source = await self._fork_source(exchange, record)
            start = _Start.NEW if source is None else _Start.FORK
        elif delta_start(call.messages, record.anchor) is None or not _bound_alike(
            record.config_fingerprint, exchange.binding
        ):
            record, start = await self._claim(exchange, executor_id, reset=True), _Start.NEW
        elif last_executor_id == executor_id:
            start = _Start.LIVE
        else:
            # The executor may hold this session at the same anchor from an earlier
            # stay, with a transcript that is not the stored one any more.
            await self._close(target, record)
            start = _Start.UPLOAD
        while True:
            try:
                request = await self._prepare(exchange, target, record, start, source)
                async with aclosing(self._run(exchange, target, request, record)) as chunks:
                    async for chunk in chunks:
                        yield chunk
                return
            except HarnessTranscriptUnavailable:
                logger.warning(
                    "harness transcript is unavailable; the session is rebuilt",
                    extra={"extra_data": {"harness_session_id": record.harness_session_id}},
                )
            except _Refused as refused:
                if refused.code == HarnessErrorCode.SESSION_MISSING and start is _Start.LIVE:
                    start = _Start.UPLOAD
                    continue
                if start is _Start.NEW or refused.code not in {
                    HarnessErrorCode.SESSION_MISSING,
                    HarnessErrorCode.VERSION_MISMATCH,
                }:
                    raise
            if start is not _Start.FORK:
                record = await self._claim(exchange, executor_id, reset=True)
            start = _Start.NEW

    async def _claim(
        self, exchange: _Exchange, executor_id: str, *, reset: bool = False
    ) -> HarnessSessionRecord:
        """Claim the session, after the first claim of this call from the record it holds.

        So a call that another owner replaced while it tried an executor fails as stale
        on the next one instead of taking the session back.
        """
        call = exchange.call
        assert call.session_id is not None
        exchange.held = await self._store.claim(
            call.session_id,
            provider_id=call.provider_id,
            harness=call.harness,
            model=call.config.model,
            executor_id=executor_id,
            credential_fingerprint=call.credential_fingerprint,
            reset=reset,
            held=exchange.held,
        )
        return exchange.held

    async def _fork_source(
        self, exchange: _Exchange, record: HarnessSessionRecord
    ) -> HarnessSessionRecord | None:
        """Return the source session a new forked child can start from.

        Only a child that never had a transcript: later its own history decides.
        """

        call = exchange.call
        if record.revision or call.fork_source_id in (None, call.session_id):
            return None
        assert call.fork_source_id is not None
        source = await self._store.load(call.fork_source_id)
        if (
            source is None
            or source.anchor is None
            or (source.provider_id, source.harness, source.credential_fingerprint)
            != (record.provider_id, record.harness, record.credential_fingerprint)
            or not _bound_alike(source.config_fingerprint, exchange.binding)
            or delta_start(call.messages, source.anchor) is None
        ):
            return None
        return source

    async def _prepare(
        self,
        exchange: _Exchange,
        target: Any,
        record: HarnessSessionRecord,
        start: _Start,
        source: HarnessSessionRecord | None,
    ) -> HarnessExchangeRequest:
        """Return the request, with the stored transcript uploaded when it needs one."""

        stored = source if start is _Start.FORK and source is not None else record
        anchor = None if start is _Start.NEW else stored.anchor
        position = delta_start(exchange.call.messages, anchor)
        assert position is not None
        delta = await exchange.delta(position)
        transcript = None
        if start in {_Start.UPLOAD, _Start.FORK}:
            transcript = await self._upload(target, stored, fork=start is _Start.FORK)
        return self._request(
            exchange.call,
            harness_session_id=record.harness_session_id,
            epoch=record.epoch,
            delta=delta,
            anchor=anchor,
            transcript=transcript,
            compact=exchange.call.compact,
            after_compaction=after_compaction_notices(exchange.call.after_compaction),
        )

    @staticmethod
    def _request(call: HarnessCall, **values: Any) -> HarnessExchangeRequest:
        return HarnessExchangeRequest(
            harness=call.harness,
            config=call.config,
            credential=call.credential,
            credential_fingerprint=call.credential_fingerprint,
            **values,
        )

    async def _close(self, target: Any, record: HarnessSessionRecord) -> None:
        request = HarnessCloseRequest(
            harness_session_id=record.harness_session_id, epoch=record.epoch
        )
        await self._rpc(target, HARNESS_CLOSE_METHOD, request.model_dump(mode="json"))

    async def _upload(
        self, target: Any, record: HarnessSessionRecord, *, fork: bool
    ) -> HarnessTranscriptSource:
        """Send the stored transcript to the executor, one part ahead to mark the last."""

        if record.native_session_id is None or record.native_version is None:
            raise HarnessTranscriptUnavailable("the session has no stored transcript")
        transfer_id = uuid.uuid4().hex
        index, pending = 0, None
        async for part in self._store.read_parts(record):
            if pending is not None:
                await self._send_part(target, transfer_id, index, pending, last=False)
                index += 1
            pending = part
        if pending is None:
            raise HarnessTranscriptUnavailable("the session has no stored transcript")
        await self._send_part(target, transfer_id, index, pending, last=True)
        return HarnessTranscriptSource(
            transfer_id=transfer_id,
            native_session_id=record.native_session_id,
            native_version=record.native_version,
            fork=fork,
        )

    async def _send_part(
        self,
        target: Any,
        transfer_id: str,
        index: int,
        part: tuple[str | None, bytes],
        *,
        last: bool,
    ) -> None:
        subpath, data = part
        request = HarnessTranscriptPart(
            transfer_id=transfer_id,
            index=index,
            subpath=subpath,
            data_base64=base64.b64encode(data).decode(),
            sha256=hashlib.sha256(data).hexdigest(),
            last=last,
        )
        if not await self._rpc(
            target, HARNESS_TRANSCRIPT_PART_METHOD, request.model_dump(mode="json")
        ):
            raise HarnessTranscriptUnavailable("the executor rejected the transcript")

    @staticmethod
    async def _rpc(target: Any, method: str, params: dict[str, Any]) -> bool:
        """Return whether the executor accepted the call."""

        try:
            await target[0].rpc_call(method, params, timeout=_RPC_SECONDS)
        except ExecutorRPCError:
            return False
        except ExecutorDeliveryError as exc:
            # Another replica relays the executor's own error as a terminal delivery.
            if exc.delivery_state is DeliveryState.TERMINAL:
                return False
            raise _Refused(_GONE) from exc
        except TimeoutError as exc:
            raise _Refused(_GONE) from exc
        return True

    async def _run(
        self,
        exchange: _Exchange,
        target: Any,
        request: HarnessExchangeRequest,
        record: HarnessSessionRecord | None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Stream one exchange; the answer ends only after its transcript is stored."""

        call = exchange.call
        tools = ToolCallStream(exchange.dialect, call.offered_tools)
        answer = _Answer()
        entries: list[HarnessTranscriptEvent] = []
        compactions: list[dict[str, Any]] = []
        booked: set[str] = set()

        def book(event: HarnessUsageEvent) -> None:
            if event.id not in booked:
                booked.add(event.id)
                _book_additional_usage(call, event.usage)

        def book_cancelled(events: list[dict[str, Any]]) -> None:
            for event in events:
                book(HarnessUsageEvent.model_validate(event))

        async with aclosing(
            self._router.route_harness(
                target,
                request,
                provider_id=call.provider_id,
                owner_email=call.owner_email,
                usage_binding=call.usage_binding,
                on_cancelled_usage=book_cancelled,
            )
        ) as chunks:
            async for chunk in chunks:
                if chunk.get("error"):
                    failure = _failure(chunk)
                    if (
                        record is not None
                        and isinstance(failure, LLMStreamProviderError)
                        and failure.payload["category"] == MidStreamErrorCategory.CONTEXT_OVERFLOW
                    ):
                        # The transcript is what does not fit; the next request rebuilds.
                        await self._invalidate(record)
                    raise failure
                if (raw := chunk.get(HARNESS_EVENT_KEY)) is not None:
                    event = _EVENT.validate_python(raw)
                    if isinstance(event, HarnessTranscriptEvent):
                        entries.append(event)
                    elif isinstance(event, HarnessCompactionEvent):
                        compactions.append(event.model_dump(exclude={"type"}))
                    elif isinstance(event, HarnessUsageEvent):
                        book(event)
                    elif call.on_rate_limit is not None:
                        await call.on_rate_limit(event)
                    continue
                if not chunk.get("done"):
                    delta = {
                        key: value
                        for key in ("content", "reasoning_content")
                        if (value := chunk.get(key)) is not None
                    }
                    if calls := tools.feed(chunk.get("tool_calls") or ()):
                        delta["tool_calls"] = calls
                    if delta:
                        answer.add(delta)
                        yield {"choices": [{"index": 0, "delta": delta}]}
                    continue
                result = HarnessExchangeResult.model_validate(
                    chunk["backend_metadata"][HARNESS_RESULT_KEY]
                )
                held = tools.finish()
                answer.add({"tool_calls": held})
                if record is not None:
                    # A compaction leaves a summary without thinking behind.
                    binding = UNBOUND if request.compact else exchange.binding
                    continuation = None
                    if call.api is not None:
                        # The next request continues this one when it sends back
                        # this history and this answer.
                        continuation = ApiContinuation(
                            history_fingerprint=history_fingerprint(call.messages),
                            answer_fingerprint=history_fingerprint([answer.message()]),
                        )
                    await self._commit(record, result, entries, binding, continuation)
                if held:
                    yield {"choices": [{"index": 0, "delta": {"tool_calls": held}}]}
                yield {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {},
                            "finish_reason": chunk.get("finish_reason") or "stop",
                        }
                    ],
                    "usage": chunk.get("usage") or {},
                    "response_status": chunk.get("response_status") or "completed",
                    **(
                        {
                            "harness": {
                                "response_id": result.anchor,
                                "compactions": compactions,
                                "epoch": request.epoch,
                            }
                        }
                        if record is not None and call.api is None
                        else {}
                    ),
                }
                return
        raise LLMStreamProviderError(
            "The executor ended the answer early",
            payload={
                "category": MidStreamErrorCategory.CONNECTION.value,
                "message": "The executor ended the answer early",
            },
        )

    async def _commit(
        self,
        record: HarnessSessionRecord,
        result: HarnessExchangeResult,
        entries: list[HarnessTranscriptEvent],
        binding: str,
        continuation: ApiContinuation | None,
    ) -> None:
        """Store the transcript, or give it up and keep the answer.

        Only a stale epoch fails the exchange: another owner has the session. An API
        session that is not stored is not continued: its next request starts a new one.
        """

        fields = {
            "harness_session_id": record.harness_session_id,
            "session_id": record.session_id,
        }
        if result.transcript_complete:
            try:
                await self._store.commit(
                    record,
                    result.anchor,
                    entries,
                    native_session_id=result.native_session_id,
                    native_version=result.native_version,
                    config_fingerprint=binding,
                    continuation=continuation,
                )
                return
            except StaleHarnessEpoch:
                raise
            except Exception:
                logger.warning(
                    "harness transcript was not stored; the next exchange rebuilds the session",
                    extra={"extra_data": fields},
                    exc_info=True,
                )
        else:
            logger.warning(
                "harness transcript is incomplete; the next exchange rebuilds the session",
                extra={"extra_data": fields},
            )
        await self._invalidate(record)

    async def _invalidate(self, record: HarnessSessionRecord) -> None:
        """Drop the stored transcript; only a stale epoch fails the exchange.

        After any other failure the row stays valid at the previous answer, so the next
        exchange uploads that transcript and what came later enters its delta.
        """

        try:
            await self._store.invalidate(record)
        except StaleHarnessEpoch:
            raise
        except Exception:
            logger.warning(
                "harness session was not invalidated",
                extra={
                    "extra_data": {
                        "harness_session_id": record.harness_session_id,
                        "session_id": record.session_id,
                    }
                },
                exc_info=True,
            )


@dataclass(slots=True)
class _Answer:
    """The answer as the caller receives it, for the fingerprint of an API session."""

    content: list[str] = field(default_factory=list)
    calls: dict[int, dict[str, Any]] = field(default_factory=dict)

    def add(self, delta: Mapping[str, Any]) -> None:
        self.content.append(delta.get("content") or "")
        for part in delta.get("tool_calls") or ():
            known = self.calls.setdefault(
                int(part.get("index") or 0), {"id": None, "name": None, "arguments": []}
            )
            known["id"] = known["id"] or part.get("id")
            function = part.get("function") or {}
            known["name"] = known["name"] or function.get("name")
            known["arguments"].append(function.get("arguments") or "")

    def message(self) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": "".join(self.content)}
        if self.calls:
            message["tool_calls"] = [
                {
                    "id": call["id"],
                    "function": {"name": call["name"], "arguments": "".join(call["arguments"])},
                }
                for _index, call in sorted(self.calls.items())
            ]
        return message


def _bound_alike(stored: str | None, binding: str) -> bool:
    """Whether a transcript can go on under ``binding``.

    Thinking in a transcript is bound to the model, system prompt and tools it was
    produced with; the provider rejects it under others. A transcript from before the
    fingerprint (``None``) is rebuilt once.
    """

    return stored in {binding, UNBOUND}


def _failure(chunk: Mapping[str, Any]) -> Exception:
    """Return the failure of an error chunk; a refusal precedes the provider request."""

    details = chunk.get("response_error")
    if not isinstance(details, Mapping):
        if chunk.get("delivery_state") == DeliveryState.NOT_SENT:
            return _Refused(_GONE)
        message = str(chunk["error"])
        return LLMStreamProviderError(
            message,
            payload={"category": MidStreamErrorCategory.CONNECTION.value, "message": message},
        )
    code = details.get("code")
    if code == HarnessErrorCode.STALE_EPOCH:
        return _taken_over()
    if code in {*HarnessErrorCode} - {HarnessErrorCode.PROVIDER}:
        return _Refused(str(code))
    return LLMStreamProviderError(str(chunk["error"]), payload=dict(details))  # type: ignore[arg-type]


def _taken_over() -> LLMStreamProviderError:
    """Not recoverable: a retry would take the session back from its new owner."""

    message = "Another request took over this conversation's harness session"
    return LLMStreamProviderError(
        message,
        payload={
            "category": MidStreamErrorCategory.PROTOCOL.value,
            "code": HarnessErrorCode.STALE_EPOCH.value,
            "message": message,
        },
    )


def _book_additional_usage(call: HarnessCall, usage: dict[str, Any]) -> None:
    """Record what the harness spent beside the answer, such as its own compaction."""

    if not usage or call.usage_binding is None:
        return
    attempt = call.usage_binding.begin(
        operation="native",
        streaming=False,
        parameters={"model": call.config.model, "effort": call.config.effort},
        semantic_profile="anthropic" if call.harness is HarnessKind.CLAUDE_CODE else "openai",
        beside=True,
    )
    if attempt is not None:
        attempt.observe({"usage": usage}, generated=False)
        attempt.finish()


async def _with_liveness(
    stream: AsyncGenerator[dict[str, Any], None],
) -> AsyncGenerator[dict[str, Any], None]:
    """Report liveness while the first output is prepared.

    An upload or a native compaction streams nothing for minutes. The transport to the
    executor has its own limit for a stalled exchange.
    """

    first = asyncio.ensure_future(anext(stream))
    try:
        while not (await asyncio.wait({first}, timeout=_LIVENESS_SECONDS))[0]:
            yield {"choices": [{"index": 0, "delta": {"reasoning_content": None}}]}
        try:
            yield first.result()
        except StopAsyncIteration:
            return
        async for chunk in stream:
            yield chunk
    finally:
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        await stream.aclose()
