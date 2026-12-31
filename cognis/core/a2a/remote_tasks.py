"""Messages from here to agents elsewhere: the one owner of ``a2a_remote_tasks`` (11.4, 11.5).

A message of a person or an agent here is an ordinary turn of the turn scheduler, which calls
:meth:`RemoteTasks.run_turn` instead of the agent loop. Two parties share the work, so that a
crash of any controller, a lost answer and a lost event all lead to the same end:

- **The turn** writes the row with the ID of the message before it sends anything, sends it,
  and waits until the row ends. A turn that runs again finds the row and sends the same
  message again, which the other instance recognizes.
- **The worker**, which one replica runs, asks about every message that was accepted: at once
  when an event says that something changed, and otherwise from time to time. Only it writes
  a result into the conversation, asks a question of the other agent here, and passes the
  answer on.

While a turn waits, it also listens to the other instance and shows what the agent writes
(:mod:`cognis.core.a2a.remote_streams`). Nothing here depends on that.

A result and a Stop can cross. The order in the database decides: the worker claims the
result in a transaction that holds the turn's request, on which every Stop is recorded. So a
turn ends with its result or as stopped, and a result that nobody wants any more is dropped.

Changes are compare-and-set on ``version``. They wake the turns and the worker of every
replica. No database session is open while another instance, Intaris or the file store works.
Lock order: remote task, turn request.

What comes back is hostile. It passes :class:`ForeignText` before anything of it is stored,
and never becomes part of a text that this instance writes: every reason that a person or an
agent reads here is one of :mod:`cognis.core.a2a.reasons`.

An external agent (:mod:`cognis.core.a2a.external_agents`) differs in who gives the access, how a
request is sent, and how an answer is read. Two more things are different:

- It can answer at once, without a task. Nobody can ask for that answer again, so whoever gets it
  writes it, after the same claim as the worker's.
- It does not have to recognize a message that arrives twice. So a message that may have arrived
  is never sent again by itself, also not after a crash. If its task is known, the worker asks
  about that; otherwise the turn ends and says that nobody knows. Only a person repeats it.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from time import monotonic
from typing import Any, Final, Protocol

from prometheus_client import Counter
from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as NoConnectionError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.attachments import (
    attach_answer_files,
    keep_answer_files,
    read_answer_file,
)
from cognis.core.a2a.external_agents import ExternalAccess
from cognis.core.a2a.external_requests import ExternalRequests
from cognis.core.a2a.messages import (
    MAX_ANSWER_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TEXT_LENGTH,
    ChatChoice,
    MessageFile,
    Operation,
    RemoteFile,
    RemoteTask,
    TaskState,
    agent_path,
)
from cognis.core.a2a.reasons import (
    OUTCOME_UNKNOWN,
    ExternalReason,
    ExternalTaskError,
    Reason,
    RemoteTaskError,
    turn_error,
)
from cognis.core.a2a.remote_questions import RemoteQuestions, local_question_id
from cognis.core.a2a.remote_streams import FollowedTask, RemoteStreams, clean_answer
from cognis.core.a2a.turns import as_utc
from cognis.core.a2a_remote import (
    REMOTE_AGENT_ID,
    REMOTE_ANSWER_KEY,
    RemoteAnswer,
    RemoteTurn,
    is_external_agent,
    remote_agent_alias,
    remote_agent_of,
)
from cognis.core.agent_registry import SYSTEM_AGENTS
from cognis.core.cancellation import join_owned_task
from cognis.core.events import Event, EventBus, EventType
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.events import ResourceType
from cognis.core.federation.foreign_content import ForeignContentError, ForeignText
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import origin_authority
from cognis.core.federation.incoming import OPEN_STATUSES, IncomingItems, ItemReference
from cognis.core.federation.instances import utc_now
from cognis.core.federation.intake import RemoteChange
from cognis.core.federation.project_api import MAX_AGENTS
from cognis.core.federation.service import FederationService
from cognis.core.federation.shared_documents import ANSWER_FILE_PREFIX, AnswerFile
from cognis.core.federation.shared_projects import SharedProjects
from cognis.core.federation.text import clean_line
from cognis.core.federation.transport import FederationResponse, FederationUnreachableError
from cognis.core.federation.workers import describe_error, wake_after_commit
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.notifications import NotificationService, NotificationType
from cognis.core.questions import AGENT_QUESTION
from cognis.logging import get_logger
from cognis.models.artifact import ArtifactKind
from cognis.models.session import SessionEvent
from cognis.providers.a2a import client as protocol
from cognis.providers.a2a import external as external_protocol
from cognis.providers.guardrails.event_keys import event_idempotency_key
from cognis.runtime_context import RuntimeAccessContext, scoped_runtime_context
from cognis.store.direct_turns import TERMINAL_STATUSES
from cognis.store.federation_models import (
    A2ARemoteTaskRow,
    ExternalAgentRow,
    FederationInboundItemRow,
)
from cognis.store.models import (
    ArtifactRecordRow,
    Conversation,
    DirectTurnRequestRow,
    Session,
)

logger = get_logger(__name__)

REMOTE_TASKS = Counter(
    "cognis_a2a_remote_tasks_total",
    "Messages to agents of other instances by how they ended",
    ["outcome"],
)

# How long a turn repeats a message that the other instance did not answer.
_SEND_PATIENCE: Final = timedelta(minutes=2)
# How long an answer that refuses everything may be a passing one, such as a new key there.
_REFUSED_PATIENCE: Final = timedelta(seconds=10)
# How long nobody there may answer about a message that was accepted.
_SILENCE: Final = timedelta(hours=1)
# How long the work on one message may take at all.
_LIFETIME: Final = timedelta(days=1)
# How long a claimed result may be missing from the conversation.
_SETTLING: Final = timedelta(hours=1)
_FIRST_CHECK: Final = timedelta(seconds=5)
_LONGEST_CHECK: Final = timedelta(minutes=5)
# An external agent sends no event when something changed.
_LONGEST_EXTERNAL_CHECK: Final = timedelta(seconds=30)
# After a lost signal, and to notice that access ended.
_LOOK_SECONDS: Final = 5.0
_REQUEST_SECONDS: Final = 20.0
# A message with files.
_UPLOAD_SECONDS: Final = 120.0
# An external agent without tasks answers a message only when its work is done.
_EXTERNAL_SEND_SECONDS: Final = 600.0
# How long whoever has such an answer tries to write it.
_KEEP_SECONDS: Final = 60.0
_APPEND_SECONDS: Final = 10.0
# Longer than an append, so that a Stop which finds a claimed result sees how it ended.
_STOP_SECONDS: Final = 20.0
_CANCEL_ATTEMPTS: Final = 20
# How often an external agent may repeat a question whose answer may be lost. That is about ten
# minutes, as long as it may take to answer a message: one that works without a word does it too.
_ANSWER_LOOKS: Final = 22
_CONCURRENCY: Final = 16
_INTERVAL_SECONDS: Final = 30.0


class RemoteState(StrEnum):
    """Where a message is."""

    # Not known to be accepted. It may have arrived.
    SENDING = "sending"
    # The other instance works on it.
    WAITING = "waiting"
    # Its result was claimed and is being written into the conversation.
    SETTLING = "settling"
    COMPLETED = "completed"
    FAILED = "failed"
    # Nobody here waits any more.
    CANCELED = "canceled"


_OPEN: Final = (RemoteState.SENDING, RemoteState.WAITING, RemoteState.SETTLING)


# The codes of the other side (``cognis.core.a2a.tasks``) that say more than that it failed.
_THEIR_CODES: Final = {
    "agent_busy": Reason.BUSY,
    "rate_limited": Reason.LIMITED,
    "access_ended": Reason.ACCESS_ENDED,
    "no_answer": Reason.NO_ANSWER,
    "incomplete_answer": Reason.INCOMPLETE,
}


# What ends the wait for an external agent, and not its work.
_LEAVES_WORK_OPEN: Final[frozenset[str]] = frozenset(
    {
        Reason.UNAVAILABLE,
        Reason.NOT_OFFERED,
        Reason.REFUSED,
        Reason.LIMITED,
        Reason.NOT_ACCEPTED,
        ExternalReason.REVIEW,
        ExternalReason.CREDENTIAL,
    }
)
# After these, trying again is about the same message, and about its task if that is known.
_STAYS_THE_SAME: Final[frozenset[str]] = frozenset({Reason.UNAVAILABLE})
_STAYS_THE_SAME_OUTSIDE: Final[frozenset[str]] = _STAYS_THE_SAME | {
    ExternalReason.OUTCOME_UNKNOWN,
    Reason.INACTIVE,
    Reason.UNUSABLE,
    Reason.LOST,
}

# Longer than any message is on its way, from its last change to its answer.
_ON_ITS_WAY: Final = timedelta(hours=1)

# What a database raises that does not answer. It says nothing about a message or its chat.
_NO_DATABASE: Final = (DBAPIError, NoConnectionError, OSError)

type _Access = ItemReference | ExternalAccess
type _Reason = Reason | ExternalReason


class _Reads(Protocol):
    """Reads the answers of one kind of agent."""

    def parse_sent(self, body: bytes) -> RemoteTask: ...

    def parse_task(self, body: bytes) -> RemoteTask: ...


@dataclass(frozen=True, slots=True)
class _Problem:
    """Why a request got no usable answer, and how long to repeat it."""

    reason: _Reason
    patience: timedelta = timedelta(0)
    # What the other side asks to wait.
    pause: float = 0.0
    # The conversation is gone there, so the message has to begin a new one.
    lost_context: bool = False


class RemoteTasks:
    """Sends messages, asks about them, and writes their results."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        federation: FederationService,
        incoming: IncomingItems,
        external: ExternalRequests,
        projects: SharedProjects,
        guardrails: Any,
        artifact_store: Any,
        notifications: NotificationService,
        event_bus: EventBus,
    ) -> None:
        """Registers for the events about tasks, so create it before the loops start."""
        self._session_factory = session_factory
        self._federation = federation
        self._incoming = incoming
        self._external = external
        self._projects = projects
        self._guardrails = guardrails
        self._artifact_store = artifact_store
        self._questions = RemoteQuestions(notifications)
        self._streams = RemoteStreams(federation, external)
        # Replaced by every change, so whoever took it before a look misses none after it.
        self._changed = asyncio.Event()
        self._sends: set[asyncio.Task[_Problem | None]] = set()
        federation.handle_changes(ResourceType.A2A_TASK, self.apply)
        federation.wakeup.add(self)
        event_bus.subscribe(
            EventType.NOTIFICATION_RESOLVED, self._on_notification_resolved, resilient=True
        )

    def wake(self) -> None:
        """Let the turns and the worker of this process look at their rows."""
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    async def aclose(self) -> None:
        """Give up the messages that are on their way. Their turns send them again."""
        for send in self._sends:
            send.cancel()
        await asyncio.gather(*self._sends, return_exceptions=True)

    # ------------------------------------------------------------------- the turn

    async def run_turn(self, turn: RemoteTurn) -> RemoteAnswer:
        """Send the turn's message, or go on with it, and return the answer.

        Raises :class:`RemoteTurnError` when there is none. A cancellation ends the message
        when a person stopped the turn, unless its result is there already: then that is
        returned. A controller that stops only leaves, and the turn goes on elsewhere.
        A turn whose Stop was recorded, but did not get here yet, is cancelled as well.
        """
        row = await self._reserve(turn)
        try:
            if row.state == RemoteState.SENDING:
                row = await self._send(turn, row)
            async with self._shown(turn, row):
                row = await self._ended(turn, row)
        except asyncio.CancelledError:
            stopped = asyncio.create_task(self._stop(row), name=f"a2a-stop:{row.task_id}")
            finished = await join_owned_task(stopped)
            if finished is None:
                raise
            row = finished
        if row.state == RemoteState.CANCELED:
            # The worker saw the Stop before this turn heard of it, or the person ended the
            # work instead of answering a question. Only a task that counts as cancelled is left
            # alone by whoever tells it later, while it reports the Stop.
            turn.stopped.set()
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
            await asyncio.sleep(0)
        if row.state != RemoteState.COMPLETED:
            raise turn_error(row.error_code, external=row.external_agent_id is not None)
        assert row.result_ref is not None
        return await self._read_answer(turn.user_email, row.result_ref)

    @asynccontextmanager
    async def _shown(self, turn: RemoteTurn, row: A2ARemoteTaskRow) -> AsyncIterator[None]:
        """Show what the agent writes meanwhile. What goes wrong with that harms nobody."""
        if turn.show is None or row.state != RemoteState.WAITING or row.remote_task_id is None:
            yield
            return
        followed = FollowedTask(
            email=turn.user_email,
            agent_id=row.remote_agent_id,
            task_id=row.remote_task_id,
            access=partial(self._access, turn.user_email, _access_id(row)),
            look_now=partial(self._look_now, A2ARemoteTaskRow.task_id == row.task_id),
        )
        following = asyncio.create_task(
            self._streams.follow(followed, turn.show), name=f"a2a-follow:{row.task_id}"
        )
        try:
            yield
        finally:
            following.cancel()
            [error] = await asyncio.gather(following, return_exceptions=True)
            if isinstance(error, Exception):
                logger.warning(
                    "An agent of another instance could not be followed",
                    extra={"extra_data": {"task_id": row.task_id, **describe_error(error)}},
                )

    async def _reserve(self, turn: RemoteTurn) -> A2ARemoteTaskRow:
        """Write down which message this turn sends, or find it."""
        async with self._session_factory() as session:
            row: A2ARemoteTaskRow | None = await session.scalar(
                select(A2ARemoteTaskRow).where(
                    A2ARemoteTaskRow.direct_turn_request_id == turn.request_id
                )
            )
            if row is not None:
                return row
            before = (
                await session.scalars(
                    select(A2ARemoteTaskRow)
                    .where(A2ARemoteTaskRow.local_conversation_id == turn.conversation_id)
                    .order_by(A2ARemoteTaskRow.created_at.desc(), A2ARemoteTaskRow.task_id.desc())
                    .limit(50)
                )
            ).all()
            context_id = next(
                (earlier.context_id for earlier in before if earlier.context_id), None
            )
            message_id = f"msg_{hashlib.sha256(turn.request_id.encode()).hexdigest()[:40]}"
            first = next((earlier for earlier in before if earlier.turn_id == turn.retry_of), None)
            # A retry can name the turn that sent it first, although others tried it since.
            retried = first and next(
                earlier for earlier in before if earlier.message_id == first.message_id
            )
            remote_task_id = arrived_at = None
            the_same = _STAYS_THE_SAME_OUTSIDE if turn.agent.is_external else _STAYS_THE_SAME
            if retried is not None and retried.error_code in the_same:
                # It may have arrived, so it stays the same message and is not done twice.
                message_id, context_id = retried.message_id, retried.context_id
                remote_task_id = retried.remote_task_id
                # Without a task it is sent again, because a person decided that.
                arrived_at = retried.may_have_arrived_at if remote_task_id else None
            now = utc_now()
            row = A2ARemoteTaskRow(
                task_id=f"{ANSWER_FILE_PREFIX}{uuid.uuid4().hex}",
                local_conversation_id=turn.conversation_id,
                item_id=None if turn.agent.is_external else turn.agent.item_id,
                external_agent_id=turn.agent.item_id if turn.agent.is_external else None,
                remote_agent_id=turn.agent.agent_id,
                direct_turn_request_id=turn.request_id,
                turn_id=turn.turn_id,
                message_id=message_id,
                context_id=context_id,
                remote_task_id=remote_task_id,
                may_have_arrived_at=arrived_at,
                state=(RemoteState.WAITING if remote_task_id else RemoteState.SENDING).value,
                cancel_pending=False,
                next_check_at=now if remote_task_id else None,
                checks=0,
                version=1,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await wake_after_commit(session)
            await session.commit()
            return row

    async def _send(self, turn: RemoteTurn, row: A2ARemoteTaskRow) -> A2ARemoteTaskRow:
        """Send the message until the other instance answers something that decides it."""
        if row.may_have_arrived_at is not None:
            # Whoever sent it is gone, together with the answer.
            return await self._end(row, ExternalReason.OUTCOME_UNKNOWN)
        try:
            files = await self._load_files(turn)
        except RemoteTaskError as exc:
            return await self._end(row, exc.reason)
        started = utc_now()
        pause = 1.0
        while row.state == RemoteState.SENDING:
            if not await _patiently(row, partial(self._is_wanted, row)):
                return await self._drop(row) or await self._read(row.task_id)
            # A Stop does not interrupt it: what the other side answers names the task that
            # has to be stopped there.
            sending = asyncio.create_task(
                self._deliver(turn.user_email, row, turn.text, files),
                name=f"a2a-send:{row.task_id}",
            )
            self._sends.add(sending)
            sending.add_done_callback(self._sends.discard)
            problem = await self._sent(turn, row, sending)
            row = await self._read(row.task_id)
            if problem is None or row.state != RemoteState.SENDING:
                break
            if problem.lost_context and row.context_id is not None:
                row = await self._change(row, context_id=None) or await self._read(row.task_id)
                continue
            if utc_now() - started >= problem.patience:
                return await self._end(row, problem.reason)
            await asyncio.sleep(max(pause, min(problem.pause, 30.0)))
            pause = min(pause * 2, 15.0)
        return row

    async def _sent(
        self,
        turn: RemoteTurn,
        row: A2ARemoteTaskRow,
        sending: asyncio.Task[_Problem | None],
    ) -> _Problem | None:
        """Wait for the answer to a message, without stopping it when the turn is stopped."""
        # An external agent can take minutes, in which the chat or the access can go.
        while not (await asyncio.wait({sending}, timeout=_LOOK_SECONDS))[0]:
            try:
                if not await self._is_wanted(row):
                    now = await self._read(row.task_id)
                    if now.state != RemoteState.SENDING or await self._drop(now) is not None:
                        # Whoever gets the answer has the task stopped that it names.
                        return None
                elif row.external_agent_id is not None:
                    await self._access(turn.user_email, _access_id(row))
            except ExternalTaskError as exc:
                sending.cancel()
                await asyncio.wait({sending})
                return _Problem(exc.reason)
            except _NO_DATABASE as exc:
                _could_not_look(row, exc)
        return sending.result()

    async def _deliver(
        self,
        email: str,
        row: A2ARemoteTaskRow,
        text: str,
        files: Sequence[MessageFile],
    ) -> _Problem | None:
        """Send the message once and store its task. Returns why there is none."""
        external = row.external_agent_id is not None
        message = (row.message_id, text, files, row.context_id)
        if external:
            body = await asyncio.to_thread(external_protocol.render_message, *message)
        else:
            project_chat = await self._project_chat(row)
            body = await asyncio.to_thread(protocol.render_message, *message, project_chat)
        # The preparation takes a while with files. What was stopped meanwhile is not sent.
        if (await self._read(row.task_id)).state != RemoteState.SENDING:
            return None
        try:
            item = await self._access(email, _access_id(row))
        except (RemoteTaskError, ExternalTaskError) as exc:
            return _Problem(exc.reason)
        seconds = _UPLOAD_SECONDS if files else _REQUEST_SECONDS
        if isinstance(item, ExternalAccess):
            seconds = _EXTERNAL_SEND_SECONDS
            try:
                item = await self._external.agents.current(item)
            except ExternalTaskError as exc:
                return _Problem(exc.reason)
            except FederationUnreachableError:
                return _Problem(Reason.UNAVAILABLE, _SEND_PATIENCE)
            if not all(
                external_protocol.takes_type(item.input_modes, file.media_type) for file in files
            ):
                return _Problem(ExternalReason.NO_SUCH_FILES)
            if await self._change(row, may_have_arrived_at=utc_now()) is None:
                return None
        answer, problem = await self._request(
            email, item, Operation.SEND, agent_id=row.remote_agent_id, body=body, seconds=seconds
        )
        if answer is None:
            assert problem is not None
            if external and problem.reason not in OUTCOME_UNKNOWN:
                await self._did_not_arrive(row)
            return problem
        try:
            task = await foreign_work(email, item.origin, _reads(item).parse_sent, answer.body)
        except protocol.InvalidAnswerError:
            return _Problem(Reason.UNUSABLE)
        if not task.task_id:
            await self._keep(email, item, row, task)
        else:
            # Without its ID, nobody here can ask about the work or stop it.
            await _patiently(row, partial(self._note_task, row.task_id, task))
        return None

    async def _note_task(self, task_id: str, task: RemoteTask) -> None:
        """Store which task a message got. Repeating it changes nothing."""
        while True:
            row = await self._read(task_id)
            if row.remote_task_id is not None or row.state in {
                RemoteState.COMPLETED,
                RemoteState.FAILED,
            }:
                return
            now = utc_now()
            stopped = row.state == RemoteState.CANCELED
            stored = await self._change(
                row,
                remote_task_id=task.task_id,
                context_id=task.context_id,
                state=row.state if stopped else RemoteState.WAITING.value,
                cancel_pending=stopped,
                contacted_at=now,
                checks=0,
                # An answer that is there already, because the message had arrived before,
                # is the worker's as well.
                next_check_at=now if stopped or task.is_over else now + _FIRST_CHECK,
            )
            if stored is not None:
                return

    async def _did_not_arrive(self, row: A2ARemoteTaskRow) -> None:
        """Take back that a message may have arrived, whatever else happened to it."""
        async with self._session_factory() as session:
            await session.execute(
                update(A2ARemoteTaskRow)
                .where(A2ARemoteTaskRow.task_id == row.task_id)
                .values(may_have_arrived_at=None, version=A2ARemoteTaskRow.version + 1)
                .execution_options(synchronize_session=False)
            )
            await session.commit()

    async def _keep(
        self, email: str, item: _Access, row: A2ARemoteTaskRow, task: RemoteTask
    ) -> None:
        """Write an answer that came without a task. Only whoever got it can do that."""
        latest = monotonic() + _KEEP_SECONDS
        read = partial(self._read, row.task_id)
        while (row := await _patiently(row, read)).state in {
            RemoteState.SENDING,
            RemoteState.SETTLING,
        }:
            try:
                await self._settle(email, item, row, task)
            except Exception as exc:
                # The same answer is written once, however often this is repeated.
                logger.warning(
                    "The answer of an external agent was not written yet",
                    extra={"extra_data": {"task_id": row.task_id, **describe_error(exc)}},
                )
                if monotonic() > latest:
                    await self._end(await self._read(row.task_id), Reason.LOST)
                    return
                await asyncio.sleep(1)

    async def _ended(self, turn: RemoteTurn, row: A2ARemoteTaskRow) -> A2ARemoteTaskRow:
        """Wait until the message ended. Nothing here can wait forever."""
        while True:
            changed = self._changed
            try:
                row = await self._end_if_over(turn, await self._read(row.task_id))
            except _NO_DATABASE as exc:
                _could_not_look(row, exc)
            else:
                if row.state not in _OPEN:
                    return row
            await _wait(changed, _LOOK_SECONDS)

    async def _end_if_over(self, turn: RemoteTurn, row: A2ARemoteTaskRow) -> A2ARemoteTaskRow:
        """End a message that nobody waits for, or that waited long enough. Returns its row."""
        if row.state not in _OPEN:
            return row
        if row.state == RemoteState.SETTLING:
            claimed_at = datetime.fromisoformat((row.result_ref or {})["claimed_at"])
            lost = utc_now() - claimed_at > _SETTLING
            return await self._end(row, Reason.LOST) if lost else row
        if not await self._is_wanted(row):
            # The chat is gone, or a Stop did not get here yet.
            return await self._drop(row) or await self._read(row.task_id)
        over = await self._why_give_up(turn.user_email, row)
        if over is None:
            return row
        return await self._end(row, over, stop_there=over is Reason.TIMEOUT)

    async def _why_give_up(self, email: str, row: A2ARemoteTaskRow) -> _Reason | None:
        try:
            await self._access(email, _access_id(row))
        except (RemoteTaskError, ExternalTaskError) as exc:
            return exc.reason
        now = utc_now()
        if now - as_utc(row.created_at) > _LIFETIME:
            return Reason.TIMEOUT
        # Also when no controller runs the worker.
        silent = now - as_utc(row.contacted_at or row.created_at) > _SILENCE + _LONGEST_CHECK
        return Reason.UNAVAILABLE if silent else None

    async def _stop(self, row: A2ARemoteTaskRow) -> A2ARemoteTaskRow | None:
        """Decide what a cancelled turn leaves. Returns the row if its result was faster."""
        latest = monotonic() + _STOP_SECONDS
        while monotonic() < latest:
            changed = self._changed
            row = await self._read(row.task_id)
            if await self._is_wanted(row):
                # Nobody stopped the turn. This controller ends, or lost the turn.
                return None
            if row.state == RemoteState.COMPLETED:
                return row
            if row.state not in _OPEN:
                return None
            if row.state != RemoteState.SETTLING:
                await self._drop(row)
                continue
            await _wait(changed, 1.0)
        return None

    async def _drop(self, row: A2ARemoteTaskRow) -> A2ARemoteTaskRow | None:
        """End a message that nobody waits for, and let the worker stop it there."""
        accepted = row.remote_task_id is not None
        dropped = await self._change(
            row,
            state=RemoteState.CANCELED.value,
            cancel_pending=accepted,
            checks=0,
            next_check_at=utc_now() if accepted else None,
        )
        if dropped is not None:
            REMOTE_TASKS.labels(outcome="canceled").inc()
            await self._close_question(dropped)
        return dropped

    async def _end(
        self, row: A2ARemoteTaskRow, reason: _Reason, *, stop_there: bool = False
    ) -> A2ARemoteTaskRow:
        """End a message without an answer, unless something else happened meanwhile.

        Whoever finds a claimed result may give it up. A result that was claimed since then
        is on its way into the conversation, so the turn ends with it.
        """
        claimed = row.state == RemoteState.SETTLING
        while row.state in _OPEN and (claimed or row.state != RemoteState.SETTLING):
            if row.may_have_arrived_at is not None and reason in _LEAVES_WORK_OPEN:
                reason = ExternalReason.OUTCOME_UNKNOWN
            stop_there = stop_there and row.remote_task_id is not None
            ended = await self._change(
                row,
                state=RemoteState.FAILED.value,
                error_code=reason.value,
                cancel_pending=stop_there,
                checks=0,
                next_check_at=utc_now() if stop_there or row.question_id else None,
            )
            if ended is not None:
                REMOTE_TASKS.labels(outcome=reason.value).inc()
                await self._close_question(ended)
                return ended
            row = await self._read(row.task_id)
        return row

    async def _load_files(self, turn: RemoteTurn) -> list[MessageFile]:
        """Read the files that the person or agent chose. The scheduler checked their owner."""
        chosen = turn.attachments
        if (
            len(turn.text) > MAX_TEXT_LENGTH
            or len(chosen) > MAX_FILES
            or sum(file.size_bytes for file in chosen) > MAX_FILE_BYTES
            or any(file.kind is ArtifactKind.RECORDING for file in chosen)
        ):
            raise RemoteTaskError(Reason.TOO_LARGE)
        async with self._session_factory() as session:
            rows = [await session.get(ArtifactRecordRow, file.artifact_id) for file in chosen]
        files = []
        for stored in rows:
            if stored is None or stored.owner_email != turn.user_email:
                raise RemoteTaskError(Reason.FILE_GONE)
            content, _ = await self._artifact_store.async_load(
                stored.namespace, stored.object_id, stored.filename
            )
            files.append(MessageFile(stored.filename, stored.mime_type, content))
        if sum(len(file.content) for file in files) > MAX_FILE_BYTES:
            raise RemoteTaskError(Reason.TOO_LARGE)
        return files

    async def _read_answer(self, email: str, result_ref: Mapping[str, Any]) -> RemoteAnswer:
        """Read an answer from the conversation, where only the worker writes it."""
        with _as_person(email):
            page = await self._guardrails.read_events(
                session_id=result_ref["session_id"], seqs=[result_ref["seq"]]
            )
        [event] = page.events
        data = _data(event)
        return RemoteAnswer(
            text=str(data.get("content") or ""),
            files=list((data.get(REMOTE_ANSWER_KEY) or {}).get("files") or []),
        )

    async def last_answer(
        self, email: str, conversation_id: str, *, turn_id: str | None = None
    ) -> RemoteAnswer | None:
        """Return the latest answer in a conversation of this person, or that of one turn."""
        async with self._session_factory() as session:
            result_ref = await session.scalar(
                select(A2ARemoteTaskRow.result_ref)
                .join(
                    Conversation,
                    Conversation.conversation_id == A2ARemoteTaskRow.local_conversation_id,
                )
                .where(
                    A2ARemoteTaskRow.local_conversation_id == conversation_id,
                    A2ARemoteTaskRow.state == RemoteState.COMPLETED.value,
                    Conversation.user_email == email,
                    *([A2ARemoteTaskRow.turn_id == turn_id] if turn_id is not None else []),
                )
                .order_by(A2ARemoteTaskRow.created_at.desc())
                .limit(1)
            )
        return None if result_ref is None else await self._read_answer(email, result_ref)

    async def find_file(self, email: str, reference: str) -> AnswerFile | None:
        """Find a file of an answer that this person or their agent got (``FindAnswerFile``)."""
        task_id, _, file_id = reference.partition(".")
        async with self._session_factory() as session:
            row = await session.scalar(
                select(A2ARemoteTaskRow).where(
                    A2ARemoteTaskRow.task_id == task_id,
                    A2ARemoteTaskRow.state == RemoteState.COMPLETED.value,
                    A2ARemoteTaskRow.local_conversation_id.is_not(None),
                )
            )
        if row is None or row.result_ref is None or await self._person(row) != email:
            return None
        for file in (await self._read_answer(email, row.result_ref)).files:
            if file["file_id"] == file_id and row.external_agent_id is not None:
                kept = None
                if row.remote_task_id is None:
                    # The answer came without a task, and its files are here.
                    kept = partial(
                        read_answer_file,
                        self._session_factory,
                        self._artifact_store,
                        answer_id=task_id,
                        file_id=file_id,
                        owner_email=email,
                    )
                return await self._external.file(
                    email,
                    row.external_agent_id,
                    row.remote_task_id or "",
                    file_id,
                    name=file["name"],
                    kept=kept,
                )
            if file["file_id"] == file_id:
                assert row.item_id is not None
                task = f"{agent_path(row.remote_agent_id)}/tasks/{row.remote_task_id}"
                return AnswerFile(
                    item_id=row.item_id,
                    file_id=file_id,
                    path=f"{task}/files/{file_id}",
                    name=file["name"],
                )
        return None

    # ----------------------------------------------------------------- the worker

    async def apply(self, change: RemoteChange) -> None:
        """Look at a task again, because its instance says so (a ``RemoteChangeHandler``).

        An event that is faster than the answer to the message finds nothing. The first look
        comes soon after that answer anyway.
        """
        item = FederationInboundItemRow
        theirs = select(item.item_id).where(
            item.instance_id == change.instance_id, item.recipient_email == change.recipient_email
        )
        await self._look_now(
            A2ARemoteTaskRow.item_id.in_(theirs),
            A2ARemoteTaskRow.remote_task_id == change.resource_id,
        )

    async def _on_notification_resolved(self, event: Event) -> None:
        """Pass an answer on at once, wherever the worker runs."""
        questions = {AGENT_QUESTION, NotificationType.STEP_QUESTION}
        if (
            self._federation.runtime is not None
            and event.data.get("notification_type") in questions
        ):
            await self._look_now(A2ARemoteTaskRow.question_id == event.data["notification_id"])

    async def _look_now(self, *which: ColumnElement[bool]) -> None:
        """Let the worker look at messages that were accepted."""
        async with self._session_factory() as session:
            await session.execute(
                update(A2ARemoteTaskRow)
                .where(*which, A2ARemoteTaskRow.state == RemoteState.WAITING.value)
                # With the version, or a look that began before could put it off again.
                .values(next_check_at=utc_now(), checks=0, version=A2ARemoteTaskRow.version + 1)
                .execution_options(synchronize_session=False)
            )
            await wake_after_commit(session)
            await session.commit()

    async def run(self) -> None:
        """Ask about messages until cancelled. Run it with a lease."""
        jobs: dict[str, asyncio.Task[None]] = {}
        tidied = 0.0
        try:
            while True:
                changed = self._changed
                jobs = {task_id: job for task_id, job in jobs.items() if not job.done()}
                due, following = await self._due()
                if due and (not tidied or monotonic() - tidied > 3600):
                    await self._tidy()
                    tidied = monotonic()
                for task_id in due:
                    if task_id not in jobs and len(jobs) < _CONCURRENCY:
                        jobs[task_id] = asyncio.create_task(
                            self._check(task_id), name=f"a2a-check:{task_id}"
                        )
                        # A place got free, and the row may be due again.
                        jobs[task_id].add_done_callback(lambda _: self.wake())
                wait = _INTERVAL_SECONDS
                if following is not None:
                    wait = min(wait, max(0.05, (following - utc_now()).total_seconds()))
                await _wait(changed, wait)
        finally:
            for job in jobs.values():
                job.cancel()
            await asyncio.gather(*jobs.values(), return_exceptions=True)

    async def _due(self) -> tuple[Sequence[str], datetime | None]:
        """Return what has to be looked at now, and when the next look is."""
        now = utc_now()
        async with self._session_factory() as session:
            if not (await self._federation.policy.read_in(session)).active:
                return [], None
            due = (
                await session.scalars(
                    select(A2ARemoteTaskRow.task_id)
                    .where(A2ARemoteTaskRow.next_check_at <= now)
                    .order_by(A2ARemoteTaskRow.next_check_at)
                    .limit(_CONCURRENCY * 2)
                )
            ).all()
            following = await session.scalar(
                select(func.min(A2ARemoteTaskRow.next_check_at)).where(
                    A2ARemoteTaskRow.next_check_at > now
                )
            )
        return due, None if following is None else as_utc(following)

    async def _tidy(self) -> None:
        """Forget messages whose conversation is gone, once nothing has to be stopped there."""
        async with self._session_factory() as session:
            await session.execute(
                delete(A2ARemoteTaskRow).where(
                    A2ARemoteTaskRow.local_conversation_id.is_(None),
                    A2ARemoteTaskRow.next_check_at.is_(None),
                    # Its message can still be on its way, and the answer names what to stop.
                    A2ARemoteTaskRow.updated_at < utc_now() - _ON_ITS_WAY,
                )
            )
            await self._external.agents.tidy(session)
            await session.commit()

    async def _check(self, task_id: str) -> None:
        """Bring one message forward. What fails here is repeated after a while."""
        try:
            row = await self._read(task_id)
            if row.state not in _OPEN:
                await self._stop_there(row)
            elif not await self._is_wanted(row) and row.state == RemoteState.WAITING:
                # The turn ended without this process: stopped, or given up after crashes. Or its
                # chat was deleted.
                await self._drop(row)
            elif row.state in {RemoteState.WAITING, RemoteState.SETTLING}:
                await self._look(row)
        except Exception as exc:
            logger.warning(
                "A message to an agent of another instance was not brought forward",
                extra={"extra_data": {"task_id": task_id, **describe_error(exc)}},
            )
            row = await self._read(task_id)
            await self._later(row)

    async def _look(self, row: A2ARemoteTaskRow) -> None:
        """Ask how a message goes, and settle what ended."""
        email = await self._person(row)
        if row.state == RemoteState.SETTLING:
            # Whoever claimed the result did not finish. It may be in the conversation.
            if (written := await self._find_result(email, row)) is not None:
                await self._complete(email, row, *written)
                return
            if not await self._is_wanted(row):
                await self._drop(row)
                return
            if row.remote_task_id is None:
                # Whoever got this answer still writes it, or is gone together with it.
                assert row.result_ref is not None
                claimed_at = datetime.fromisoformat(row.result_ref["claimed_at"])
                if utc_now() - claimed_at < timedelta(seconds=2 * _KEEP_SECONDS):
                    await self._later(row)
                else:
                    await self._end(row, Reason.LOST)
                return
        try:
            item = await self._access(email, _access_id(row))
        except (RemoteTaskError, ExternalTaskError) as exc:
            await self._end(row, exc.reason)
            return
        answer, problem = await self._request(
            email,
            item,
            Operation.GET,
            task_id=row.remote_task_id or "",
            agent_id=row.remote_agent_id,
        )
        if answer is None:
            assert problem is not None
            match problem.reason:
                case Reason.ACCESS_ENDED | Reason.INACTIVE | ExternalReason.REVIEW:
                    patience = timedelta(0)
                case Reason.UNAVAILABLE:
                    patience = _SILENCE
                case _:
                    # Whatever stands in front of the other instance can say this while the
                    # instance restarts, so at least one more look comes to the same.
                    external = row.external_agent_id is not None
                    patience = 2 * (_LONGEST_EXTERNAL_CHECK if external else _LONGEST_CHECK)
            if utc_now() - as_utc(row.contacted_at or row.created_at) <= patience:
                await self._later(row)
            else:
                await self._end(row, problem.reason)
            return
        try:
            task = await foreign_work(email, item.origin, _reads(item).parse_task, answer.body)
        except protocol.InvalidAnswerError:
            await self._end(row, Reason.UNUSABLE)
            return
        if not task.is_over:
            going = await self._question(email, item, row, task)
            if going is not None:
                await self._later(going, contacted=True)
        elif task.state is TaskState.COMPLETED:
            await self._settle(email, item, row, task)
        elif task.state is TaskState.CANCELED:
            await self._end(row, Reason.CANCELED)
        else:
            rejected = task.state is TaskState.REJECTED
            otherwise = Reason.REJECTED if rejected else Reason.FAILED
            await self._end(row, _THEIR_CODES.get(task.code or "", otherwise))

    async def _question(
        self, email: str, item: _Access, row: A2ARemoteTaskRow, task: RemoteTask
    ) -> A2ARemoteTaskRow | None:
        """Ask here what the other agent asks, or pass the answer on.

        Every step can be repeated: a question has the same ID here every time, and an answer
        the same ID there. Returns the row as it is then, or None when nothing is left to do.
        """
        if task.state is not TaskState.INPUT_REQUIRED:
            if row.question_id is None:
                return row
            # It was answered, or the agent went on without an answer.
            await self._questions.close(row.question_id, reason="timeout")
            return await self._change(row, question_id=None)
        external = isinstance(item, ExternalAccess)
        if task.question is None:
            needs_login = external and task.code == external_protocol.NEEDS_LOGIN
            if row.answered_question_id is not None and not needs_login:
                # The SDK takes the words of a question away once the agent does something about
                # its answer, and not every agent says that it works again.
                return await self._change(row, question_id=None) if row.question_id else row
            why = ExternalReason.NEEDS_LOGIN if needs_login else Reason.UNUSABLE
            await self._end(row, why, stop_there=True)
            return None
        question_id = local_question_id(row.task_id, task.question.question_id)
        if row.answered_question_id == question_id:
            # Nothing says that an external agent recognizes an answer that arrives twice.
            if row.question_id is None or row.checks < _ANSWER_LOOKS:
                return row
            await self._end(row, ExternalReason.OUTCOME_UNKNOWN)
            return None
        if row.question_id != question_id:
            if row.question_id is not None:
                await self._questions.close(row.question_id, reason="timeout")
            # First the row, so that whoever ends the work finds the question.
            asking = await self._change(row, question_id=question_id)
            if asking is None:
                return None
            row = asking
        answer = await self._questions.answer(question_id)
        if answer is None:
            async with self._session_factory() as session:
                here = await _session_here(session, row)
            if here is None:
                await self._drop(row)
                return None
            try:
                await self._questions.ask(
                    question_id,
                    task.question,
                    email=email,
                    origin=item.origin,
                    here=item.here,
                    conversation_id=here.conversation_id,
                    session_id=here.session_id,
                )
            except ForeignContentError:
                await self._end(row, Reason.UNUSABLE, stop_there=True)
                return None
            # The work can have ended meanwhile, and whoever ended it found no question.
            if (now := await self._read(row.task_id)).state not in _OPEN:
                await self._close_question(now)
                return None
        elif answer.stops:
            await self._drop(row)
            return None
        elif answer.answers is not None or answer.text:
            message_id = f"msg_{hashlib.sha256(question_id.encode()).hexdigest()[:40]}"
            if external:
                leaving = await self._let_answer_leave(row, question_id)
                if leaving is None:
                    return None
                row = leaving
                body = external_protocol.render_answer(
                    message_id,
                    task.task_id,
                    row.context_id,
                    answers=answer.answers,
                    text=answer.text,
                )
            elif not await self._is_wanted(row):
                # Stopped, or its chat was deleted, since this look began.
                return None
            else:
                body = protocol.render_answer(
                    message_id,
                    task.task_id,
                    task.question.question_id,
                    answers=answer.answers,
                    text=answer.text,
                )
            sent, problem = await self._request(
                email, item, Operation.SEND, agent_id=row.remote_agent_id, body=body
            )
            # Refused or lost, the next look finds out whether it is still wanted.
            if sent is not None:
                self._questions.forget(question_id)
                return await self._change(row, question_id=None, checks=0)
            assert problem is not None
            if external and problem.reason not in OUTCOME_UNKNOWN:
                if problem.patience:
                    return await self._change(row, answered_question_id=None)
                # It was refused. One more look finds out whether the agent went on without it.
                return await self._change(row, checks=_ANSWER_LOOKS)
        return row

    async def _let_answer_leave(
        self, row: A2ARemoteTaskRow, question_id: str
    ) -> A2ARemoteTaskRow | None:
        """Note that an answer may arrive, unless the turn was stopped meanwhile.

        Before it leaves, so that a crash does not send it again either.
        """
        async with self._session_factory() as session:
            leaving = await _changed(session, row, answered_question_id=question_id, checks=0)
            if leaving is None or not await _wanted(session, leaving, lock=True):
                return None
            await session.commit()
        return leaving

    async def _close_question(self, row: A2ARemoteTaskRow) -> None:
        """Take back the question of a message that is over."""
        if row.question_id is not None:
            await self._questions.close(row.question_id, reason="origin_execution_terminal")

    async def _later(self, row: A2ARemoteTaskRow, *, contacted: bool = False) -> None:
        """Look again after 5 seconds, doubling to 5 minutes."""
        now = utc_now()
        external = row.external_agent_id is not None
        longest = min(_LONGEST_CHECK, _LONGEST_EXTERNAL_CHECK) if external else _LONGEST_CHECK
        await self._change(
            row,
            checks=row.checks + 1,
            next_check_at=now + min(_FIRST_CHECK * 2 ** min(row.checks, 10), longest),
            contacted_at=now if contacted else row.contacted_at,
        )

    async def _stop_there(self, row: A2ARemoteTaskRow) -> None:
        """Stop work that nobody here waits for. It costs the owner of the agent."""
        await self._close_question(row)
        if row.cancel_pending and row.checks < _CANCEL_ATTEMPTS:
            email = await self._person(row)
            try:
                item = await self._access(email, _access_id(row))
            except (RemoteTaskError, ExternalTaskError):
                # This instance must not ask there any more, and access ended for the agent
                # as well.
                pass
            else:
                _, problem = await self._request(
                    email,
                    item,
                    Operation.CANCEL,
                    task_id=row.remote_task_id or "",
                    agent_id=row.remote_agent_id,
                )
                if problem is not None and problem.patience:
                    await self._later(row)
                    return
        await self._change(row, cancel_pending=False, next_check_at=None, question_id=None)

    async def _settle(
        self, email: str, item: _Access, row: A2ARemoteTaskRow, task: RemoteTask
    ) -> None:
        """Write a result into the conversation, once and only if it is still wanted."""
        if row.state != RemoteState.SETTLING:
            try:
                # Access can have ended while the other instance answered.
                await self._access(email, _access_id(row))
            except (RemoteTaskError, ExternalTaskError) as exc:
                await self._end(row, exc.reason)
                return
            claimed = await self._claim(row, task.context_id)
            if claimed is None:
                return
            row = claimed
        assert row.result_ref is not None
        session_id = row.result_ref["session_id"]
        text = ForeignText(item.origin, here=item.here)
        answer = await foreign_work(email, item.origin, _clean, text, task)
        await keep_answer_files(
            self._session_factory,
            self._artifact_store,
            task.files,
            answer_id=row.task_id,
            owner_email=email,
            conversation_id=row.local_conversation_id,
        )
        data: dict[str, Any] = {
            "content": answer.text,
            "turn_id": row.turn_id,
            "message_id": row.turn_id,
            "assistant_phase_index": 0,
            REMOTE_ANSWER_KEY: {
                "task_id": row.task_id,
                "instance": origin_authority(item.origin),
                "files": [
                    {**file, "ref": f"{row.task_id}.{file['file_id']}"} for file in answer.files
                ],
            },
        }
        # After a timeout nobody knows whether it was written, so the next look finds out.
        with _as_person(email):
            async with asyncio.timeout(_APPEND_SECONDS):
                result = await self._guardrails.record_events(
                    session_id=session_id,
                    events=[SessionEvent(type="assistant_message", data=data)],
                    source="cognis",
                    idempotency_key=event_idempotency_key(
                        session_id, REMOTE_ANSWER_KEY, row.task_id, "result"
                    ),
                )
        if not result.ok:
            raise RuntimeError("Intaris did not store the result")
        await self._complete(email, row, result.first_seq, answer.files)

    async def _claim(
        self, row: A2ARemoteTaskRow, context_id: str | None
    ) -> A2ARemoteTaskRow | None:
        """Decide that the turn ends with a result, or that nobody wants it any more.

        A Stop is recorded on the turn's request. Under its lock, the result is claimed
        before the Stop or not at all.
        """
        async with self._session_factory() as session:
            here = await _session_here(session, row)
            # The Intaris session of the conversation, which holds the message too.
            session_id = here and (here.intaris_session_id or here.session_id)
            claimed = await _changed(
                session,
                row,
                state=RemoteState.SETTLING.value,
                context_id=row.context_id or context_id,
                result_ref={"session_id": session_id, "claimed_at": utc_now().isoformat()},
                checks=0,
                next_check_at=utc_now() + _FIRST_CHECK * 3,
            )
            if claimed is None:
                return None
            wanted = here is not None and await _wanted(session, claimed, lock=True)
            if not wanted:
                await _changed(
                    session,
                    claimed,
                    state=RemoteState.CANCELED.value,
                    result_ref=None,
                    # Whoever looks next takes a question back that is still open here.
                    next_check_at=utc_now() if claimed.question_id is not None else None,
                )
            await wake_after_commit(session)
            await session.commit()
        if not wanted:
            REMOTE_TASKS.labels(outcome="canceled").inc()
            return None
        return claimed

    async def _complete(
        self, email: str, row: A2ARemoteTaskRow, seq: int, files: Sequence[Mapping[str, Any]]
    ) -> None:
        """Note that the answer is in the conversation, with these files."""
        assert row.result_ref is not None
        await self._close_question(row)
        async with self._session_factory() as session:
            done = await _changed(
                session,
                row,
                state=RemoteState.COMPLETED.value,
                result_ref={"session_id": row.result_ref["session_id"], "seq": seq},
                next_check_at=None,
                question_id=None,
            )
            if done is not None:
                if row.remote_task_id is None and row.local_conversation_id is not None:
                    # Files of an answer without a task are here and nowhere else.
                    await attach_answer_files(
                        session,
                        [file["file_id"] for file in files],
                        answer_id=row.task_id,
                        owner_email=email,
                        conversation_id=row.local_conversation_id,
                    )
                await wake_after_commit(session)
            await session.commit()
        if done is not None:
            REMOTE_TASKS.labels(outcome="completed").inc()

    async def _find_result(
        self, email: str, row: A2ARemoteTaskRow
    ) -> tuple[int, list[dict[str, Any]]] | None:
        """Look for a result that was written before somebody could note it, and its files."""
        assert row.result_ref is not None
        session_id = row.result_ref["session_id"]
        with _as_person(email):
            # Its turn has not ended, so it is among the last events.
            page = await self._guardrails.read_events(session_id=session_id, last_n=100)
        for event in page.events:
            written = _data(event).get(REMOTE_ANSWER_KEY) or {}
            if written.get("task_id") == row.task_id:
                seq = int(event["seq"] if isinstance(event, dict) else event.seq)
                return seq, written.get("files") or []
        return None

    # ------------------------------------------------------------------- requests

    async def _access(self, email: str, item_id: str) -> _Access:
        """Return what gives access now. Asked before every request."""
        if is_external_agent(item_id):
            return await self._external.agents.access(email, item_id)
        item = await self._incoming.resolve(email, item_id)
        if item is not None:
            return item
        try:
            status = (await self._incoming.get(email, item_id)).status
        except FederationSharingError:
            raise RemoteTaskError(Reason.ACCESS_ENDED) from None
        raise RemoteTaskError(Reason.INACTIVE if status == "accepted" else Reason.ACCESS_ENDED)

    async def _request(
        self,
        email: str,
        item: _Access,
        operation: Operation,
        *,
        agent_id: str,
        task_id: str = "",
        body: bytes = b"",
        seconds: float = _REQUEST_SECONDS,
    ) -> tuple[FederationResponse | None, _Problem | None]:
        """Ask the other instance as the person. Returns the answer or why there is none."""
        if isinstance(item, ExternalAccess):
            return await self._ask_external(item, operation, task_id, body, seconds)
        method, path = operation.http(task_id)
        runtime = self._federation.runtime
        if runtime is None:
            return None, _Problem(Reason.INACTIVE)
        try:
            answer = await runtime.client.request(
                item.origin,
                method,
                f"{agent_path(agent_id)}{path}",
                subject=item.reader,
                body=body,
                headers=protocol.HEADERS,
                max_response_bytes=MAX_ANSWER_BYTES,
                timeout=seconds,
                read_timeout=seconds,
            )
        except FederationUnreachableError:
            return None, _Problem(Reason.UNAVAILABLE, _SEND_PATIENCE)
        if answer.status == 200:
            return answer, None
        return None, await self._refusal(email, item, agent_id, answer)

    async def _left_project(self, email: str, item: ItemReference, agent_id: str) -> bool:
        """Whether a project is there and the person may not use this agent in it any more.

        Their role changed, or the agent is not in the project now. A 404 alone does not say
        that, because something else can answer while the other instance restarts. So the
        project says it, which names the agents that the person may use.
        """
        if item.kind != "project":
            return False
        try:
            project = await self._projects.detail(email, item.item_id)
        except FeedbackError as exc:
            return exc.status == 410
        alias = remote_agent_alias(item.item_id, agent_id.partition("-")[2])
        # A full list can be cut off, so there a missing agent says nothing.
        complete = len(project.agents) < MAX_AGENTS
        return complete and all(agent.agent_id != alias for agent in project.agents)

    async def _ask_external(
        self,
        access: ExternalAccess,
        operation: Operation,
        task_id: str,
        body: bytes,
        seconds: float,
    ) -> tuple[FederationResponse | None, _Problem | None]:
        try:
            answer = await self._external.request(
                access, operation, task_id=task_id, body=body, seconds=seconds
            )
        except ExternalTaskError as exc:
            return None, _Problem(exc.reason)
        except FederationUnreachableError as exc:
            unsent = _Problem(Reason.UNAVAILABLE, _SEND_PATIENCE)
            return None, unsent if exc.unsent else _lost_answer(operation)
        except protocol.InvalidAnswerError:
            return None, _Problem(Reason.UNUSABLE)
        pause = _pause(answer)
        match answer.status:
            case 200:
                return answer, None
            case 404:
                # What it means is not said, so nothing is sent again without its conversation.
                return None, _Problem(Reason.NOT_OFFERED)
            case 401 | 403:
                return None, _Problem(Reason.REFUSED)
            case 429:
                return None, _Problem(Reason.LIMITED, _SEND_PATIENCE, pause)
            case 503 if "Retry-After" in answer.headers:
                # It asks for the same request again.
                return None, _Problem(Reason.UNAVAILABLE, _SEND_PATIENCE, pause)
            case status if status >= 500 or 200 < status < 300:
                # It broke, or it took the request without the answer that the protocol wants.
                return None, _lost_answer(operation)
            case _:
                return None, _Problem(Reason.NOT_ACCEPTED)

    async def _refusal(
        self, email: str, item: ItemReference, agent_id: str, answer: FederationResponse
    ) -> _Problem:
        reason = protocol.parse_refusal(answer.body)
        pause = _pause(answer)
        match answer.status:
            case 404 if reason == "CONTEXT_NOT_FOUND":
                return _Problem(Reason.NOT_OFFERED, lost_context=True)
            case 404:
                # Access can have ended a moment ago. Only the share itself tells, and asking
                # about it brings it up to date.
                try:
                    ended = (
                        await self._incoming.open(email, item.item_id)
                    ).status not in OPEN_STATUSES or await self._left_project(email, item, agent_id)
                except FederationSharingError:
                    ended = True
                return _Problem(Reason.ACCESS_ENDED if ended else Reason.NOT_OFFERED)
            case 401 | 403:
                return _Problem(Reason.REFUSED, _REFUSED_PATIENCE)
            case 409 if reason == "CONTEXT_BUSY":
                return _Problem(Reason.BUSY, _SEND_PATIENCE, pause)
            case 429:
                return _Problem(Reason.LIMITED, _SEND_PATIENCE, pause)
            case status if status >= 500:
                return _Problem(Reason.UNAVAILABLE, _SEND_PATIENCE, pause)
            case _:
                return _Problem(Reason.NOT_ACCEPTED)

    # ----------------------------------------------------------------------- rows

    async def _read(self, task_id: str) -> A2ARemoteTaskRow:
        async with self._session_factory() as session:
            return await session.get_one(A2ARemoteTaskRow, task_id)

    async def _change(self, row: A2ARemoteTaskRow, **values: Any) -> A2ARemoteTaskRow | None:
        """Change a row and tell everybody who waits for it. None if it changed meanwhile."""
        async with self._session_factory() as session:
            changed = await _changed(session, row, **values)
            if changed is not None:
                await wake_after_commit(session)
            await session.commit()
        return changed

    async def _is_wanted(self, row: A2ARemoteTaskRow) -> bool:
        async with self._session_factory() as session:
            return await _wanted(session, row)

    async def _person(self, row: A2ARemoteTaskRow) -> str:
        async with self._session_factory() as session:
            if row.external_agent_id is not None:
                agent = await session.get_one(ExternalAgentRow, row.external_agent_id)
                return agent.owner_email
            item = await session.get_one(FederationInboundItemRow, row.item_id)
            return item.recipient_email

    async def _project_chat(self, row: A2ARemoteTaskRow) -> ChatChoice | None:
        """Return who in the agent's project sees the conversation that the message begins.

        None when it begins none, or the agent was shared alone.
        """
        if row.context_id is not None:
            return None
        async with self._session_factory() as session:
            conversation = await session.get_one(Conversation, row.local_conversation_id)
        if remote_agent_of(conversation).project_name is None:
            return None
        # The last choice, also while the other instance did not confirm it yet.
        return ChatChoice.of(conversation)


# ------------------------------------------------------------------------------- helpers


async def _patiently[T](row: A2ARemoteTaskRow, step: Callable[[], Awaitable[T]]) -> T:
    """Do something with the database, again for a while when it does not answer."""
    latest = monotonic() + _KEEP_SECONDS
    while True:
        try:
            return await step()
        except _NO_DATABASE as exc:
            if monotonic() > latest:
                raise
            _could_not_look(row, exc)
            await asyncio.sleep(1)


def _could_not_look(row: A2ARemoteTaskRow, error: Exception) -> None:
    """Report that the database did not answer. Whoever asked it tries again."""
    logger.warning(
        "A message to an agent of another instance could not be read or changed",
        extra={"extra_data": {"task_id": row.task_id, **describe_error(error)}},
    )


def _access_id(row: A2ARemoteTaskRow) -> str:
    """Return what gives access to the agent of a message: a share or an external agent."""
    access_id = row.external_agent_id or row.item_id
    assert access_id is not None
    return access_id


def _reads(item: _Access) -> _Reads:
    return item.endpoint if isinstance(item, ExternalAccess) else protocol


def _lost_answer(operation: Operation) -> _Problem:
    """Say what a missing answer means. Every request but a message can be repeated."""
    if operation is Operation.SEND:
        return _Problem(ExternalReason.OUTCOME_UNKNOWN)
    return _Problem(Reason.UNAVAILABLE, _SEND_PATIENCE)


def _pause(answer: FederationResponse) -> float:
    waits = answer.headers.get("Retry-After", "")
    return float(waits) if waits.isascii() and waits.isdigit() and len(waits) < 5 else 0.0


def _clean(text: ForeignText, task: RemoteTask) -> RemoteAnswer:
    """Make an answer safe to show here, as Markdown of the person's own page."""
    answer = clean_answer(text, task.text)
    if task.unreachable_files:
        missing = "One file" if task.unreachable_files == 1 else f"{task.unreachable_files} files"
        answer = f"{answer}\n\n_{missing} of this answer cannot be opened in Cognis._".lstrip()
    return RemoteAnswer(text=answer, files=[_described(text, file) for file in task.files])


def _described(text: ForeignText, file: RemoteFile) -> dict[str, str]:
    name = text.text(clean_line(file.filename, 200)) or "File"
    return {"file_id": file.file_id, "name": name}


def _as_person(email: str) -> AbstractContextManager[None]:
    """Use the person's own Intaris session, as their turn does."""
    owner = SYSTEM_AGENTS[REMOTE_AGENT_ID].owner_email
    return scoped_runtime_context(
        user_email=email,
        agent_id=REMOTE_AGENT_ID,
        agent_owner_email=owner,
        access_context=RuntimeAccessContext(user_email=email, agent_owner_email=owner),
    )


def _data(event: Any) -> dict[str, Any]:
    data = event.get("data") if isinstance(event, dict) else event.data
    return data or {}


async def _wait(changed: asyncio.Event, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            await changed.wait()
    except TimeoutError:
        pass


async def _changed(
    session: AsyncSession, row: A2ARemoteTaskRow, **values: Any
) -> A2ARemoteTaskRow | None:
    """Change a row unless somebody else did since it was read. Never commits."""
    result: A2ARemoteTaskRow | None = await session.scalar(
        update(A2ARemoteTaskRow)
        .where(A2ARemoteTaskRow.task_id == row.task_id, A2ARemoteTaskRow.version == row.version)
        .values(version=row.version + 1, updated_at=utc_now(), **values)
        .returning(A2ARemoteTaskRow)
        .execution_options(populate_existing=True)
    )
    return result


async def _session_here(session: AsyncSession, row: A2ARemoteTaskRow) -> Session | None:
    """Return the session in which the conversation goes on.

    None once the person deleted or archived the conversation, which ends its session. A new
    session takes the place of an old one in one step, so nothing else looks like that.
    """
    found: Session | None = await session.scalar(
        select(Session)
        .join(Conversation, Conversation.active_session_id == Session.session_id)
        .where(Conversation.conversation_id == row.local_conversation_id)
    )
    return found


async def _wanted(session: AsyncSession, row: A2ARemoteTaskRow, *, lock: bool = False) -> bool:
    """Whether the turn still waits: it neither ended nor was it stopped, and its chat is there."""
    turn = select(DirectTurnRequestRow.status, DirectTurnRequestRow.cancel_requested_at).where(
        DirectTurnRequestRow.request_id == row.direct_turn_request_id
    )
    found = (await session.execute(turn.with_for_update() if lock else turn)).one_or_none()
    if found is None or found[0] in TERMINAL_STATUSES or found[1] is not None:
        return False
    return await _session_here(session, row) is not None
