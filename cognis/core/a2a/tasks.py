"""Messages of remote people to local agents: the one owner of ``a2a_tasks`` (spec 11.3).

A program with an access key (11.6) is such a caller as well. :mod:`cognis.core.a2a.callers`
knows the difference.

A message becomes a task, and the task a turn of the agent in a conversation of its owner.
The turn scheduler owns the turn. This module decides who may start one, how many, and how
the task ends:

- The row is written in the transaction that admits the turn, which also stores the message.
  So there is no task without a turn that some replica runs, also after a crash, and a
  repeated message finds the row on every replica. A message whose request died before
  that left no trace but an empty conversation, which its repetition uses.
- Automatic continuations of a turn are handed over in the transaction that completes it
  (``DirectTurnStore.handoff``), so the rows of a task's turns form one chain. The end of
  the chain decides the outcome, whichever replica looks at it and however often.
- ``begin_turn`` runs before every turn of the chain. It is where a revoke, a block or a
  cancellation reaches work that was admitted before, and it refuses every turn that
  belongs to no open task.
- A question of the agent to the person is a notification that nobody here sees
  (``cognis/core/notifications.py``). ``question_id`` names the open one, and a message for
  the task answers it. The turn waits for the notification, so its first answer counts.

State changes are compare-and-set on an open state, raise the version and tell the person's
instance in the same transaction. Lock order: conversation, turn request, agent, person,
grant, task, outbox. No database session is open while Intaris works.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from typing import Any, Final

from prometheus_client import Counter
from sqlalchemy import ColumnElement, and_, delete, func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.access_keys import KeyCaller
from cognis.core.a2a.agents import Caller, RemoteAgents
from cognis.core.a2a.answers import find_answer, read_answer
from cognis.core.a2a.attachments import attach_files, keep_files, text_of_files
from cognis.core.a2a.callers import (
    is_of,
    lock_caller,
    owned_by,
    principal_of,
    tell_caller,
)
from cognis.core.a2a.live_answers import LiveAnswers
from cognis.core.a2a.messages import ChatChoice, MessageFile, TaskQuestion, TaskState
from cognis.core.a2a.turns import OPEN_STATES, as_utc, made_for_task, open_task, task_turns
from cognis.core.a2a_policy import (
    A2A_CONTEXT_TYPE,
    A2A_CONVERSATION_PREFIX,
    A2ATurnRefusedError,
    a2a_context_data,
    read_exposure,
)
from cognis.core.artifact_access import artifact_authorized_for_conversation
from cognis.core.cluster_signals import ClusterSignalKind
from cognis.core.events import Event, EventBus, EventType
from cognis.core.federation.access import FederatedAccess
from cognis.core.federation.events import (
    ResourceMetadata,
    ResourceStatus,
    ResourceType,
)
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import FederatedHandle, InstanceOrigin, origin_authority
from cognis.core.federation.instances import affected_rows, utc_now
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import clean_line
from cognis.core.federation.workers import describe_error
from cognis.core.followups import PENDING_REQUEST_TYPES
from cognis.core.message_envelope import message_metadata
from cognis.core.notifications import NotificationService
from cognis.core.project_access import change_conversation_visibility
from cognis.core.question_sets import (
    normalize_questions,
    plain_text_reply_for_questions,
    validate_reply_for_questions,
)
from cognis.core.questions import AGENT_QUESTION, REMOTE_PERSON
from cognis.logging import get_logger
from cognis.runtime_context import scoped_runtime_context
from cognis.store.content_liveness import deliverable_row_is_readable
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.direct_turns import (
    TERMINAL_STATUSES,
    DirectTurnConflictError,
    DirectTurnStatus,
)
from cognis.store.federation_models import (
    A2ATaskRow,
    FederatedPrincipalRow,
    FederationInstanceRow,
)
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    Conversation,
    DeliverableRow,
    DirectTurnRequestRow,
    NotificationRow,
    User,
)
from cognis.store.queries import (
    create_conversation,
    get_root_session_chain,
)

logger = get_logger(__name__)

TASKS = Counter(
    "cognis_a2a_tasks_total", "Tasks of people on other instances by how they ended", ["outcome"]
)

# How long the replica that ran a turn has to settle its task before the reconciler does.
_GRACE: Final = timedelta(seconds=30)
# How often the access of people whose task works is asked again, and the pause after it. With
# the turn that has to stop this stays below the 15 seconds in which other access ends.
_GUARD_SECONDS: Final = 8.0
_GUARD_PAUSE_SECONDS: Final = 1.0
# How many of them are asked about at the same time, how long that may take for one, and how long
# one look tells turns to stop.
_GUARD_CHECKS: Final = 16
_GUARD_CHECK_SECONDS: Final = 3.0
_GUARD_STOP_SECONDS: Final = 3.0
# How long the events of a finished turn may be unreadable before the task fails.
_RESULT_WINDOW: Final = timedelta(hours=1)
_REJECTED_KEPT: Final = timedelta(days=1)
MAX_PAGE_SIZE: Final = 100
_MAX_TITLE_LENGTH: Final = 80


class Refusal(StrEnum):
    """Why a request got no task. The protocol adapter turns it into an A2A error."""

    # Also for whoever has no access: the answer must not tell the difference.
    AGENT_NOT_FOUND = "agent_not_found"
    TASK_NOT_FOUND = "task_not_found"
    CONTEXT_NOT_FOUND = "context_not_found"
    CONTEXT_BUSY = "context_busy"
    INVALID_ANSWER = "invalid_answer"
    MESSAGE_CONFLICT = "message_conflict"
    TASK_CLOSED = "task_closed"
    NOT_CANCELABLE = "not_cancelable"
    INVALID_PAGE_TOKEN = "invalid_page_token"
    TOO_MANY_STREAMS = "too_many_streams"
    PUSH_NOT_SUPPORTED = "push_not_supported"
    PUSH_ELSEWHERE = "push_elsewhere"
    TOO_MANY_PUSHES = "too_many_pushes"
    TRY_AGAIN = "try_again"


# The error codes of messages that a limit rejected.
_AGENT_BUSY: Final = "agent_busy"
_RATE_LIMITED: Final = "rate_limited"
# Also on an open task that has to stop for this reason and not because its caller wants it.
_ACCESS_ENDED: Final = "access_ended"


class _OverLimitError(Exception):
    """A limit was reached while the message was admitted."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class TaskRefusedError(Exception):
    """A request that is answered with an error instead of a task."""

    def __init__(self, reason: Refusal) -> None:
        """``reason`` is all that the caller learns."""
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class IncomingMessage:
    """What a remote person said. Everything else in their request was dropped before."""

    message_id: str
    text: str
    context_id: str | None = None
    # The task whose question this answers, and the question, if they name it.
    task_id: str | None = None
    question_id: str | None = None
    # The answers as :func:`validate_reply_for_questions` takes them. Without any, the text is
    # the answer.
    answers: list[Any] | None = None
    files: tuple[MessageFile, ...] = ()
    # Who in the project sees the conversation that this message begins. Only for an agent of a
    # project, and never guessed.
    project_chat: ChatChoice = ChatChoice()
    # Whether the caller can answer questions of the agent.
    takes_questions: bool = False

    def digest(self, agent_id: str) -> str:
        """Hash everything that the request asks for, to recognize a changed repetition."""
        files = [
            [file.filename, file.media_type, hashlib.sha256(file.content).hexdigest()]
            for file in self.files
        ]
        asked: list[Any] = [agent_id, self.context_id, self.task_id, self.text, files]
        if self.question_id is not None or self.answers is not None:
            asked.append([self.question_id, self.answers])
        return hashlib.sha256(json.dumps(asked).encode()).hexdigest()

    def reply_to(self, questions: list[dict[str, Any]]) -> dict[str, Any]:
        """Return the answers to these questions, or raise ``ValueError``."""
        if self.files:
            raise ValueError("an answer has no files")
        if self.answers is None:
            return plain_text_reply_for_questions(self.text, questions)
        return validate_reply_for_questions(
            {"mode": "structured", "answers": self.answers}, questions
        )


@dataclass(frozen=True, slots=True)
class ResultFile:
    """A document or file that belongs to a task's result."""

    file_id: str
    name: str
    filename: str
    media_type: str


@dataclass(frozen=True, slots=True)
class TaskView:
    """All that a remote person learns about a task."""

    task_id: str
    context_id: str
    state: TaskState
    updated_at: datetime
    # A code of this module, when the task failed or was rejected.
    error_code: str | None = None
    # The final answer, or display names of the tools at work.
    answer: str | None = None
    working_on: list[str] = field(default_factory=list)
    files: list[ResultFile] = field(default_factory=list)
    # What the agent asks, while the state is ``input_required``.
    question: TaskQuestion | None = None
    # Whether the work stands still until the owner decides something. Not what.
    waits_for_owner: bool = False


@dataclass(frozen=True, slots=True)
class TaskLook:
    """A task without its result and the tools at work, and where it runs."""

    view: TaskView
    version: int
    principal_id: str
    conversation_id: str


@dataclass(frozen=True, slots=True)
class TaskPage:
    """One page of a person's tasks with an agent, the latest change first."""

    tasks: list[TaskView]
    next_page_token: str
    total: int


class A2ATasks:
    """Accepts messages, guards their turns, and settles and shows the tasks."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        agents: RemoteAgents,
        federation: FederationService,
        scheduler: Any,
        sessions: Any,
        guardrails: Any,
        artifact_store: Any,
        event_bus: EventBus,
        notifications: NotificationService,
        live: LiveAnswers,
        progress: Callable[[str, str], Awaitable[Sequence[str]]],
    ) -> None:
        """``progress(owner_email, conversation_id)`` names the tools that work right now.

        Create it before the scheduler runs turns, or turns for remote people are refused.
        """
        self._session_factory = session_factory
        self._agents = agents
        self._federation = federation
        self._scheduler = scheduler
        self._sessions = sessions
        self._guardrails = guardrails
        self._artifact_store = artifact_store
        self._notifications = notifications
        self._live = live
        self._progress = progress
        self._changed: set[str] = set()
        self._wake = asyncio.Event()
        self._ask_access = asyncio.Event()
        scheduler.configure_a2a(self.begin_turn)
        federation.serve_resources(ResourceType.A2A_TASK, self.read_resource)
        notifications.configure_remote_people(self.ask)
        event_bus.subscribe(
            EventType.CLUSTER_SCOPE_INVALIDATED, self._on_scope_changed, resilient=True
        )
        event_bus.subscribe(
            EventType.NOTIFICATION_RESOLVED, self._on_notification_resolved, resilient=True
        )

    # ------------------------------------------------------------------ requests

    async def access(self, caller: Caller | KeyCaller, agent_id: str) -> FederatedAccess:
        """Return the caller's access to the agent, or refuse."""
        async with self._session_factory() as session:
            return await self._authorized(session, caller, agent_id)

    async def send(
        self, caller: Caller | KeyCaller, agent_id: str, message: IncomingMessage
    ) -> TaskView:
        """Start one turn for a message, or return the task that it started before.

        A message for a task answers the question that the task waits with.
        """
        digest = message.digest(agent_id)
        access = await self.access(caller, agent_id)
        task = await self._find(access, message)
        if task is None and message.task_id is not None:
            return await self._answer(caller, agent_id, access, message.task_id, message, digest)
        if task is None:
            problem: Exception = TaskRefusedError(Refusal.TRY_AGAIN)
            try:
                await self._start(caller, access, message, digest)
            except (TaskRefusedError, DirectTurnConflictError, IntegrityError) as exc:
                problem = exc
            # Also after a problem: when the same message comes twice, only one starts it.
            task = await self._find(access, message)
            if task is None:
                raise problem
            opened = _first_conversation_id(access, message, digest)
            if message.context_id is None and task.conversation_id != opened:
                # The message has its task, so nothing can start in this one any more.
                await self._sessions.purge_conversation(opened)
        if task.message_hash != digest:
            raise TaskRefusedError(Refusal.MESSAGE_CONFLICT)
        return await self._view(task, access.owner_email)

    async def get(self, caller: Caller | KeyCaller, agent_id: str, task_id: str) -> TaskView:
        """Return a task with its result."""
        async with self._session_factory() as session:
            access = await self._authorized(session, caller, agent_id)
            task = await self._own(session, access, task_id)
        return await self._view(task, access.owner_email)

    async def may_use(self, caller: Caller | KeyCaller, agent_id: str) -> bool:
        """Whether the caller has access to the agent now."""
        async with self._session_factory() as session:
            return await self._agents.authorize(session, caller, agent_id) is not None

    async def look(self, caller: Caller | KeyCaller, agent_id: str, task_id: str) -> TaskLook:
        """Return how a task is, from the database alone."""
        async with self._session_factory() as session:
            access = await self._authorized(session, caller, agent_id)
            task = await self._own(session, access, task_id)
            view = await _as_of_now(session, task, _outline(task, []))
        return TaskLook(view, task.version, principal_of(task), task.conversation_id or "")

    async def working_on(self, conversation_id: str) -> list[str]:
        """Say in fixed words which tools work in a conversation right now."""
        try:
            async with self._session_factory() as session:
                owner_email = await session.scalar(
                    select(Conversation.user_email).where(
                        Conversation.conversation_id == conversation_id
                    )
                )
            return list(await self._progress(owner_email or "", conversation_id))
        except Exception as exc:
            # It only decorates the state, which is known without the event store.
            logger.warning(
                "The progress of a task could not be read",
                extra={"extra_data": {"conversation_id": conversation_id, **describe_error(exc)}},
            )
            return []

    async def list_tasks(
        self,
        caller: Caller | KeyCaller,
        agent_id: str,
        *,
        context_id: str | None = None,
        state: TaskState | None = None,
        changed_after: datetime | None = None,
        page_size: int = 50,
        page_token: str = "",
        with_files: bool = False,
    ) -> TaskPage:
        """List the caller's tasks with this agent. The answers are only in :meth:`get`."""
        async with self._session_factory() as session:
            access = await self._authorized(session, caller, agent_id)
            wanted = [
                is_of(access.principal_id),
                A2ATaskRow.agent_id == access.resource.resource_id,
                A2ATaskRow.project_id == access.project_id,
            ]
            if context_id is not None:
                wanted.append(A2ATaskRow.context_id == context_id)
            if state in {TaskState.WORKING, TaskState.INPUT_REQUIRED}:
                asks = (
                    select(NotificationRow.notification_id)
                    .where(
                        NotificationRow.notification_id == A2ATaskRow.question_id,
                        NotificationRow.status == "pending",
                    )
                    .exists()
                )
                wanted.append(A2ATaskRow.state == TaskState.WORKING.value)
                wanted.append(asks if state is TaskState.INPUT_REQUIRED else ~asks)
            elif state is not None:
                wanted.append(A2ATaskRow.state == state.value)
            if changed_after is not None:
                wanted.append(A2ATaskRow.updated_at > changed_after)
            total = await session.scalar(
                select(func.count()).select_from(A2ATaskRow).where(*wanted)
            )
            if page_token:
                changed_at, task_id = _read_page_token(page_token)
                wanted.append(
                    or_(
                        A2ATaskRow.updated_at < changed_at,
                        and_(A2ATaskRow.updated_at == changed_at, A2ATaskRow.task_id < task_id),
                    )
                )
            rows = (
                await session.scalars(
                    select(A2ATaskRow)
                    .where(*wanted)
                    .order_by(A2ATaskRow.updated_at.desc(), A2ATaskRow.task_id.desc())
                    .limit(page_size + 1)
                )
            ).all()
            page = rows[:page_size]
            tasks = []
            for task in page:
                view = _outline(task, await self._files(session, task) if with_files else [])
                if task.state in OPEN_STATES:
                    view = await _as_of_now(session, task, view)
                if state is None or view.state is state:
                    # Otherwise it changed since the query.
                    tasks.append(view)
        more = len(rows) > page_size
        return TaskPage(tasks, _page_token(page[-1]) if more else "", total or 0)

    async def cancel(self, caller: Caller | KeyCaller, agent_id: str, task_id: str) -> TaskView:
        """Stop a task. It is canceled once its turn stopped, which can take a moment."""
        async with self._session_factory() as session:
            access = await self._authorized(session, caller, agent_id)
            task = await self._own(session, access, task_id)
        if not await self._must_stop(task):
            raise TaskRefusedError(Refusal.NOT_CANCELABLE)
        await self._stop_turns(task)
        await self.settle(task_id)
        return await self.get(caller, agent_id, task_id)

    async def _must_stop(self, task: A2ATaskRow, **why: str) -> bool:
        """Store that an open task has to end, so that no turn of it starts. False: it is over."""
        async with self._session_factory() as session:
            requested = await session.execute(
                update(A2ATaskRow)
                .where(A2ATaskRow.task_id == task.task_id, A2ATaskRow.state.in_(OPEN_STATES))
                .values(
                    cancel_requested_at=func.coalesce(A2ATaskRow.cancel_requested_at, utc_now()),
                    **why,
                )
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        return bool(affected_rows(requested))

    async def _stop_turns(self, task: A2ATaskRow) -> None:
        """Bring a recorded cancellation to the turn that runs. Safe to repeat."""
        last: str | None = None
        # A continuation that was handed over meanwhile is the turn to stop. One that starts
        # after this sees the request itself, in ``begin_turn``.
        while True:
            async with self._session_factory() as session:
                chain = await task_turns(session, task)
            if not chain or chain[-1].request_id == last:
                return
            last = chain[-1].request_id
            await self._scheduler.cancel_request(task.conversation_id, last)

    async def read_file(
        self, caller: Caller | KeyCaller, agent_id: str, task_id: str, file_id: str
    ) -> tuple[ResultFile, bytes]:
        """Return a file of a task's result with its content."""
        async with self._session_factory() as session:
            access = await self._authorized(session, caller, agent_id)
            task = await self._own(session, access, task_id)
            files = {file.file_id: file for file in await self._files(session, task)}
            if file_id not in files:
                raise TaskRefusedError(Refusal.TASK_NOT_FOUND)
            row: Any = await session.get(
                DeliverableRow if file_id.startswith("dlv_") else ArtifactRecordRow, file_id
            )
        try:
            if isinstance(row, DeliverableRow):
                # For a Rich document, the Markdown that Cognis derives from it.
                await hydrate_deliverable_payload(row, self._artifact_store)
                return files[file_id], (row.content or "").encode()
            content, _ = await self._artifact_store.async_load(
                row.namespace, row.object_id, row.filename
            )
        except FileNotFoundError:
            raise TaskRefusedError(Refusal.TASK_NOT_FOUND) from None
        return files[file_id], content

    async def read_resource(
        self, origin: InstanceOrigin, username: str, task_id: str
    ) -> ResourceMetadata | None:
        """Tell a remote person the version of a task of theirs (a ``ResourceReader``).

        How it ended stays known after their access ended, so that the other side learns that
        nothing comes. While it works, only who may use the agent learns anything.
        """
        runtime = self._federation.runtime
        if runtime is None:
            return None
        async with self._session_factory() as session:
            found = (
                await session.execute(
                    select(
                        A2ATaskRow.state,
                        A2ATaskRow.version,
                        A2ATaskRow.agent_id,
                        A2ATaskRow.project_id,
                        User.username,
                    )
                    .join(
                        FederatedPrincipalRow,
                        FederatedPrincipalRow.principal_id == A2ATaskRow.principal_id,
                    )
                    .join(
                        FederationInstanceRow,
                        FederationInstanceRow.instance_id == FederatedPrincipalRow.instance_id,
                    )
                    .join(Agent, Agent.agent_id == A2ATaskRow.agent_id)
                    .join(User, User.email == Agent.owner_email)
                    .where(
                        A2ATaskRow.task_id == task_id,
                        FederatedPrincipalRow.username == username,
                        FederationInstanceRow.origin == origin,
                    )
                )
            ).one_or_none()
            if found is None:
                return None
            state, version, agent_id, project_id, owner = found.tuple()
            if owner is None:
                return None
            caller = Caller(origin, username)
            if state in OPEN_STATES and (
                await self._agents.authorize_again(session, caller, agent_id, project_id) is None
            ):
                return None
        return ResourceMetadata(
            status=ResourceStatus.ACTIVE if state in OPEN_STATES else ResourceStatus.ENDED,
            version=version,
            kind=ResourceType.A2A_TASK.value,
            title="",
            owner_handle=str(FederatedHandle(owner, origin_authority(runtime.local.origin))),
            owner_name="",
            capabilities=[],
        )

    async def _authorized(
        self,
        session: AsyncSession,
        caller: Caller | KeyCaller,
        agent_id: str,
        *,
        lock: bool = False,
    ) -> FederatedAccess:
        access = await self._agents.authorize(session, caller, agent_id, lock=lock)
        if access is None:
            raise TaskRefusedError(Refusal.AGENT_NOT_FOUND)
        return access

    @staticmethod
    async def _own(session: AsyncSession, access: FederatedAccess, task_id: str) -> A2ATaskRow:
        task = await session.scalar(
            select(A2ATaskRow).where(
                A2ATaskRow.task_id == task_id,
                is_of(access.principal_id),
                A2ATaskRow.agent_id == access.resource.resource_id,
                A2ATaskRow.project_id == access.project_id,
            )
        )
        if task is None:
            raise TaskRefusedError(Refusal.TASK_NOT_FOUND)
        return task

    # ----------------------------------------------------------------- admission

    async def _find(self, access: FederatedAccess, message: IncomingMessage) -> A2ATaskRow | None:
        async with self._session_factory() as session:
            task: A2ATaskRow | None = await session.scalar(
                select(A2ATaskRow).where(
                    is_of(access.principal_id),
                    A2ATaskRow.message_id == message.message_id,
                )
            )
        return task

    async def _start(
        self,
        caller: Caller | KeyCaller,
        access: FederatedAccess,
        message: IncomingMessage,
        digest: str,
    ) -> None:
        """Admit a turn for a new message together with its task, or write why there is none."""
        agent_id = access.resource.resource_id
        async with self._session_factory() as session:
            context_id, conversation_id = await self._context(session, access, message)
            code = await self._over_limit(session, access)
        state = TaskState.REJECTED
        task_id = f"a2at_{uuid.uuid4().hex}"
        stored: list[str] = []

        def row(state: TaskState, **values: Any) -> A2ATaskRow:
            now = utc_now()
            return A2ATaskRow(
                task_id=task_id,
                context_id=context_id,
                **owned_by(access.principal_id),
                agent_id=agent_id,
                project_id=access.project_id,
                message_id=message.message_id,
                message_hash=digest,
                state=state.value,
                artifact_ids=[],
                version=1,
                created_at=now,
                updated_at=now,
                **values,
            )

        async def write(session: AsyncSession, turn: DirectTurnRequestRow, created: bool) -> None:
            """Take part in the admission. Whatever this raises takes the turn back."""
            if not created:
                return
            # Two messages must not pass the same limit, one of the agent and one of the
            # person.
            await self._agents.lock(session, access)
            await lock_caller(session, access.principal_id)
            if (
                await self._agents.authorize_again(
                    session, caller, agent_id, access.project_id, lock=True
                )
                is None
            ):
                raise TaskRefusedError(Refusal.AGENT_NOT_FOUND)
            if message.context_id is not None:
                await self._context(session, access, message)
            if (reached := await self._over_limit(session, access)) is not None:
                raise _OverLimitError(reached)
            if message.context_id is None and access.project_id:
                conversation = await session.get_one(Conversation, turn.conversation_id)
                if message.project_chat.shared:
                    await change_conversation_visibility(
                        session, conversation, visibility="project", by_participant=True
                    )
                message.project_chat.keep(conversation)
            await attach_files(session, stored, access.owner_email, turn)
            files_after = await session.scalar(
                select(func.max(ArtifactRecordRow.created_at)).where(
                    ArtifactRecordRow.conversation_id == turn.conversation_id
                )
            )
            session.add(
                row(
                    TaskState.SUBMITTED,
                    conversation_id=turn.conversation_id,
                    direct_turn_request_id=turn.request_id,
                    files_after=files_after,
                    takes_questions=message.takes_questions,
                )
            )
            await session.flush()

        if code is None:
            opened = conversation_id or await self._open_conversation(access, message, digest)
            stored = await keep_files(
                self._session_factory,
                self._artifact_store,
                message.files,
                owner_email=access.owner_email,
                conversation_id=opened,
            )
            texts = await foreign_work(caller.person, caller.place, text_of_files, message.files)
            try:
                error = await self._scheduler.submit_turn(
                    opened,
                    message.text,
                    user_email=access.owner_email,
                    intention_eligible=False,
                    attachments=[{"artifact_id": artifact_id} for artifact_id in stored],
                    contextual_messages=texts,
                    # Named, so that nobody looks for a slash command in the text.
                    one_shot_chat_mode="default",
                    user_message_metadata={
                        **message_metadata(
                            channel=A2A_CONTEXT_TYPE, sender=str(access.handle), untrusted=True
                        ),
                        A2A_CONTEXT_TYPE: {"task_id": task_id},
                    },
                    allow_queue=False,
                    idempotency_scope=f"{A2A_CONTEXT_TYPE}:{access.principal_id}",
                    idempotency_key=message.message_id,
                    admission_transaction_participant=write,
                )
            except _OverLimitError as exc:
                code = exc.code
            else:
                if error is None:
                    return
                logger.warning(
                    "A message of a remote person was not admitted",
                    extra={"extra_data": {"agent_id": agent_id, "code": error.code}},
                )
                if error.transient:
                    # Nothing is stored, so the repetition starts it.
                    raise TaskRefusedError(Refusal.TRY_AGAIN)
                state, code = TaskState.FAILED, "agent_unavailable"
        async with self._session_factory() as session:
            session.add(row(state, error_code=code, conversation_id=conversation_id))
            await session.commit()
        TASKS.labels(outcome=code).inc()

    async def _open_conversation(
        self, access: FederatedAccess, message: IncomingMessage, digest: str
    ) -> str:
        """Return the conversation that a message without a context begins."""
        conversation_id = _first_conversation_id(access, message, digest)
        handle = str(access.handle)
        async with self._session_factory() as session:
            if await session.get(Conversation, conversation_id) is None:
                try:
                    await create_conversation(
                        session,
                        access.owner_email,
                        access.resource.resource_id,
                        A2A_CONTEXT_TYPE,
                        # In a project the list says who wrote it. What it is about is missing.
                        title=(access.project_id and clean_line(message.text, _MAX_TITLE_LENGTH))
                        or handle,
                        context_data=a2a_context_data(access.principal_id, handle),
                        conversation_id=conversation_id,
                        project_id=access.project_id,
                        # The project sees it once the message is admitted (``_start``).
                        visibility="private",
                    )
                    await session.commit()
                except IntegrityError:
                    # A repetition on another replica was faster.
                    await session.rollback()
        return conversation_id

    @staticmethod
    async def _context(
        session: AsyncSession, access: FederatedAccess, message: IncomingMessage
    ) -> tuple[str, str | None]:
        """Find the caller's conversation that a message continues, or name a new context."""
        theirs = select(A2ATaskRow).where(
            is_of(access.principal_id),
            A2ATaskRow.agent_id == access.resource.resource_id,
            A2ATaskRow.project_id == access.project_id,
        )
        if message.context_id is None:
            return f"a2ac_{uuid.uuid4().hex}", None
        tasks = (
            await session.scalars(theirs.where(A2ATaskRow.context_id == message.context_id))
        ).all()
        conversation_id = next((task.conversation_id for task in tasks if task.conversation_id), "")
        conversation = await session.get(Conversation, conversation_id)
        if conversation is None or conversation.status != "active":
            raise TaskRefusedError(Refusal.CONTEXT_NOT_FOUND)
        if any(task.state in OPEN_STATES for task in tasks):
            raise TaskRefusedError(Refusal.CONTEXT_BUSY)
        return message.context_id, conversation_id

    async def _over_limit(self, session: AsyncSession, access: FederatedAccess) -> str | None:
        limits = await self._federation.policy.read_in(session)
        tasks = select(func.count()).select_from(A2ATaskRow)
        running = await session.scalar(
            tasks.where(
                A2ATaskRow.agent_id == access.resource.resource_id,
                A2ATaskRow.state.in_(OPEN_STATES),
                # Who does not answer the agent keeps nobody else from it.
                or_(
                    A2ATaskRow.question_id.is_(None),
                    is_of(access.principal_id),
                ),
            )
        )
        if (running or 0) >= limits.a2a_max_concurrent_tasks_per_agent:
            return _AGENT_BUSY
        started = await session.scalar(
            tasks.where(
                is_of(access.principal_id),
                A2ATaskRow.created_at > utc_now() - timedelta(hours=1),
                A2ATaskRow.state != TaskState.REJECTED.value,
            )
        )
        return _RATE_LIMITED if (started or 0) >= limits.a2a_tasks_per_principal_per_hour else None

    # ----------------------------------------------------------------- questions

    async def ask(self, conversation_id: str, question_id: str) -> None:
        """Show the person what the agent wants to know. Safe to call more than once."""
        async with self._session_factory() as session:
            task = await open_task(session, conversation_id)
            if task is None or task.question_id == question_id:
                return
            await _advance(session, task.task_id, TaskState.WORKING, question_id=question_id)
            await session.commit()

    async def _answer(
        self,
        caller: Caller | KeyCaller,
        agent_id: str,
        access: FederatedAccess,
        task_id: str,
        message: IncomingMessage,
        digest: str,
    ) -> TaskView:
        """Let the agent go on with an answer. A repeated one changes nothing."""
        async with self._session_factory() as session:
            task = await self._own(session, access, task_id)
            # Also while an answer is being taken, because it can be this one, sent twice. When
            # that ends right now, it is found as the answer, so that is read second.
            question = await _question(session, task, taken=True)
            answered = await _was_answered_by(session, task, message, digest)
        if answered:
            return await self._view(task, access.owner_email)
        if message.context_id not in {None, task.context_id}:
            raise TaskRefusedError(Refusal.CONTEXT_NOT_FOUND)
        if question is None or message.question_id not in {None, question.question_id}:
            raise TaskRefusedError(
                Refusal.CONTEXT_BUSY if task.state in OPEN_STATES else Refusal.TASK_CLOSED
            )
        try:
            reply = message.reply_to(question.questions)
        except ValueError:
            raise TaskRefusedError(Refusal.INVALID_ANSWER) from None

        taken = await self._notifications.resolve(
            question.question_id,
            "continue",
            {
                **reply,
                "answered_by": {
                    "kind": REMOTE_PERSON,
                    "message_id": message.message_id,
                    "digest": digest,
                },
                "submission_id": f"{A2A_CONTEXT_TYPE}:{message.message_id}:{digest}",
            },
            admission_guard=partial(self._still_asks, caller, access, task, question.question_id),
        )
        if not taken:
            async with self._session_factory() as session:
                # The same message may have come twice, and somebody else records the other one.
                if not await _was_answered_by(session, task, message, digest, noted=True):
                    await self._authorized(session, caller, agent_id)
                    raise TaskRefusedError(Refusal.CONTEXT_BUSY)
            return await self.get(caller, agent_id, task_id)
        await self._question_over(task.conversation_id or "", question.question_id)
        return await self.get(caller, agent_id, task_id)

    async def _still_asks(
        self,
        caller: Caller | KeyCaller,
        access: FederatedAccess,
        task: A2ATaskRow,
        question_id: str,
        session: AsyncSession,
    ) -> bool:
        """Decide in the transaction that takes an answer whether it may still be taken."""
        await self._agents.lock(session, access)
        allowed = await self._agents.authorize_again(
            session, caller, task.agent_id, task.project_id, lock=True
        )
        if allowed is None:
            return False
        waiting = await session.scalar(
            select(A2ATaskRow.task_id)
            .where(
                A2ATaskRow.task_id == task.task_id,
                A2ATaskRow.state.in_(OPEN_STATES),
                A2ATaskRow.question_id == question_id,
                A2ATaskRow.cancel_requested_at.is_(None),
            )
            .with_for_update()
        )
        return waiting is not None

    async def _question_over(self, conversation_id: str, question_id: str) -> None:
        """Note that the agent goes on, with an answer or because nobody gave one."""
        async with self._session_factory() as session:
            task = await open_task(session, conversation_id)
            if task is not None and task.question_id == question_id:
                await _advance(
                    session,
                    task.task_id,
                    TaskState.WORKING,
                    only=A2ATaskRow.question_id == question_id,
                )
                await session.commit()

    async def _on_notification_resolved(self, event: Event) -> None:
        conversation_id = event.data.get("conversation_id")
        if (
            event.data.get("notification_type") == AGENT_QUESTION
            and isinstance(conversation_id, str)
            and conversation_id.startswith(A2A_CONVERSATION_PREFIX)
        ):
            await self._question_over(conversation_id, event.data["notification_id"])

    # --------------------------------------------------------------------- turns

    async def begin_turn(self, conversation_id: str, request_id: str | None) -> None:
        """Let a turn of an A2A conversation start, or raise ``A2ATurnRefusedError``.

        The scheduler calls it before every turn, also an automatic continuation or one that
        another replica takes over, and before anything of the turn is recorded.
        """
        async with self._session_factory() as session:
            found = await _open_tasks(session, A2ATaskRow.conversation_id == conversation_id)
            if not found:
                raise A2ATurnRefusedError("no_open_task")
            [(task, caller)] = found
            chain = await task_turns(session, task)
            if not chain or chain[-1].request_id != request_id:
                raise A2ATurnRefusedError("no_open_task")
            refused: tuple[TaskState, str | None] | None = None
            if task.cancel_requested_at is not None:
                refused = _stopped(task)
            elif (
                await self._agents.authorize_again(session, caller, task.agent_id, task.project_id)
                is None
            ):
                refused = TaskState.REJECTED, _ACCESS_ENDED
            if refused is not None:
                await _advance(session, task.task_id, refused[0], error_code=refused[1])
            elif task.state == TaskState.SUBMITTED and not await _advance(
                session, task.task_id, TaskState.WORKING
            ):
                # It ended while this turn was about to start.
                raise A2ATurnRefusedError("no_open_task")
            await session.commit()
        if refused is not None:
            TASKS.labels(outcome=refused[1] or refused[0].value).inc()
            raise A2ATurnRefusedError(refused[1] or "canceled")

    def wake(self) -> None:
        """Look for access that ended. Called when something for others was committed."""
        self._ask_access.set()

    async def guard(self) -> None:
        """Stop the work for callers whose access ended, until cancelled. Run it with a lease.

        A grant or an access key that ends wakes this. Everything else that ends access, such as
        a block or an agent that left its project, is found by the regular look.
        """
        while True:
            self._ask_access.clear()
            async with self._session_factory() as session:
                working = await _open_tasks(session)
            slots = asyncio.Semaphore(_GUARD_CHECKS)
            async with asyncio.TaskGroup() as checks:
                for task, caller in working:
                    if task.cancel_requested_at is None:
                        checks.create_task(self._end_without_access(task, caller, slots))
            # Whatever was stopped before is told again, because the first time may have failed.
            # All of them together have one limit, so the next look never waits for a slow one.
            async with self._session_factory() as session:
                stopped = await _open_tasks(session, A2ATaskRow.cancel_requested_at.is_not(None))
            telling = [asyncio.create_task(self._tell_to_stop(task)) for task, _ in stopped]
            try:
                if telling:
                    await asyncio.wait(telling, timeout=_GUARD_STOP_SECONDS)
            finally:
                for told in telling:
                    told.cancel()
                await asyncio.gather(*telling, return_exceptions=True)
            # Every change of a task wakes this too, so what follows at once becomes one look.
            await asyncio.sleep(_GUARD_PAUSE_SECONDS)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_GUARD_SECONDS):
                    await self._ask_access.wait()

    async def _end_without_access(
        self, task: A2ATaskRow, caller: Caller | KeyCaller, slots: asyncio.Semaphore
    ) -> None:
        """Store that a task has to stop if its caller lost the access."""
        try:
            async with slots, asyncio.timeout(_GUARD_CHECK_SECONDS):
                async with self._session_factory() as session:
                    access = await self._agents.authorize_again(
                        session, caller, task.agent_id, task.project_id
                    )
                if access is None and await self._must_stop(task, error_code=_ACCESS_ENDED):
                    logger.info(
                        "A task has to stop because the access of its caller ended",
                        extra={"extra_data": {"task_id": task.task_id}},
                    )
        except Exception as exc:
            # The others must not wait for this one. The next look comes back to it.
            logger.warning(
                "Could not check the access to an agent that works",
                extra={"extra_data": {"task_id": task.task_id, **describe_error(exc)}},
            )

    async def _tell_to_stop(self, task: A2ATaskRow) -> None:
        try:
            await self._stop_turns(task)
        except Exception as exc:
            logger.warning(
                "A task was not stopped yet",
                extra={"extra_data": {"task_id": task.task_id, **describe_error(exc)}},
            )

    # ---------------------------------------------------------------- settlement

    async def settle(self, task_id: str) -> None:
        """End a task if its last turn ended. Safe to call at any time and from anywhere."""
        async with self._session_factory() as session:
            task = await session.get(A2ATaskRow, task_id)
            if task is None or task.state not in OPEN_STATES:
                return
            chain = await task_turns(session, task)
            conversation = await session.get(Conversation, task.conversation_id or "")
            if chain and conversation is not None:
                sessions = await _sessions(session, conversation, chain[0].session_id)
        if conversation is None or not chain:
            # The turns go with the conversation.
            await self._finish(task_id, TaskState.FAILED, error_code="conversation_deleted")
        elif chain[-1].status == DirectTurnStatus.CANCELLED:
            state, code = _stopped(task)
            await self._finish(task_id, state, error_code=code)
        elif chain[-1].status == DirectTurnStatus.COMPLETED:
            await self._complete(task, conversation.user_email, chain, sessions)
        elif chain[-1].status in TERMINAL_STATUSES:
            await self._finish(task_id, TaskState.FAILED, error_code="agent_error")

    async def _complete(
        self,
        task: A2ATaskRow,
        owner_email: str,
        chain: Sequence[DirectTurnRequestRow],
        sessions: Sequence[str],
    ) -> None:
        try:
            with self._as_owner(owner_email, task.agent_id):
                answer = await find_answer(
                    self._guardrails, sessions, [request.turn_id for request in chain]
                )
        except Exception as exc:
            ended = chain[-1].terminal_at or chain[-1].updated_at
            if as_utc(ended) > utc_now() - _RESULT_WINDOW:
                raise
            logger.error(
                "The result of a task could not be read",
                extra={"extra_data": {"task_id": task.task_id, **describe_error(exc)}},
            )
            await self._finish(task.task_id, TaskState.FAILED, error_code="result_unavailable")
            return
        async with self._session_factory() as session:
            files = [
                file.file_id
                for file in await self._files(
                    session, task, presented=answer.presented, turns=chain
                )
            ]
        if answer.incomplete:
            await self._finish(task.task_id, TaskState.FAILED, error_code="incomplete_answer")
        elif not answer.parts and not files:
            await self._finish(task.task_id, TaskState.FAILED, error_code="no_answer")
        else:
            await self._finish(
                task.task_id,
                TaskState.COMPLETED,
                # It can have ended just before it had to stop.
                error_code=None,
                final_event_ref={"parts": [list(part) for part in answer.parts]},
                artifact_ids=files,
            )

    async def _finish(self, task_id: str, state: TaskState, **values: Any) -> None:
        async with self._session_factory() as session:
            changed = await _advance(session, task_id, state, **values)
            await session.commit()
        if changed:
            TASKS.labels(outcome=values.get("error_code") or state.value).inc()

    async def _on_scope_changed(self, event: Event) -> None:
        """Note that something happened to a turn; the event comes after its commit."""
        if event.data.get("kind") != ClusterSignalKind.CHAT_SCOPE_CHANGED:
            return
        conversation_id = (event.data.get("scope") or {}).get("conversation_id")
        if isinstance(conversation_id, str) and conversation_id.startswith(A2A_CONVERSATION_PREFIX):
            self._changed.add(conversation_id)
            self._wake.set()

    async def run(self) -> None:
        """Settle tasks as soon as their turns end. Runs on every replica until cancelled."""
        while True:
            await self._wake.wait()
            self._wake.clear()
            changed, self._changed = self._changed, set()
            async with self._session_factory() as session:
                open_tasks = await session.scalars(
                    select(A2ATaskRow.task_id).where(
                        A2ATaskRow.conversation_id.in_(changed), A2ATaskRow.state.in_(OPEN_STATES)
                    )
                )
                task_ids = open_tasks.all()
            await self._settle_each(task_ids)
            if written := self._live.task_ids:
                async with self._session_factory() as session:
                    working = await session.scalars(
                        select(A2ATaskRow.task_id).where(
                            A2ATaskRow.task_id.in_(written), A2ATaskRow.state.in_(OPEN_STATES)
                        )
                    )
                    written.difference_update(working)
                for task_id in written:
                    self._live.end(task_id)

    async def reconcile(self) -> None:
        """Settle what nobody settled, because a replica stopped. Run it with a lease."""
        now = utc_now()
        async with self._session_factory() as session:
            closed = await session.execute(
                select(A2ATaskRow.conversation_id, A2ATaskRow.question_id)
                .join(NotificationRow, NotificationRow.notification_id == A2ATaskRow.question_id)
                .where(A2ATaskRow.state.in_(OPEN_STATES), NotificationRow.status == "resolved")
            )
            questions = [(row[0], row[1]) for row in closed]
            found = await session.scalars(
                select(A2ATaskRow).where(
                    A2ATaskRow.state.in_(OPEN_STATES), A2ATaskRow.cancel_requested_at.is_not(None)
                )
            )
            stopped = found.all()
        for task in stopped:
            # Its controller may have ended between the request and the turn.
            await self._stop_turns(task)
        for conversation_id, question_id in questions:
            await self._question_over(conversation_id, question_id)
        async with self._session_factory() as session:
            waiting = await session.scalars(
                select(A2ATaskRow.task_id)
                .where(A2ATaskRow.state.in_(OPEN_STATES), A2ATaskRow.updated_at < now - _GRACE)
                .order_by(A2ATaskRow.updated_at)
            )
            task_ids = waiting.all()
            # They started nothing, so nothing has to remember their messages.
            await session.execute(
                delete(A2ATaskRow).where(
                    A2ATaskRow.state == TaskState.REJECTED.value,
                    A2ATaskRow.error_code.in_((_AGENT_BUSY, _RATE_LIMITED)),
                    A2ATaskRow.created_at < now - _REJECTED_KEPT,
                )
            )
            await session.commit()
        await self._settle_each(task_ids)

    async def _settle_each(self, task_ids: Sequence[str]) -> None:
        for task_id in task_ids:
            try:
                await self.settle(task_id)
            except Exception as exc:
                # Another task must not wait for this one; the reconciler comes back to it.
                logger.warning(
                    "A task was not settled yet",
                    extra={"extra_data": {"task_id": task_id, **describe_error(exc)}},
                )

    # ------------------------------------------------------------------- results

    async def _view(self, task: A2ATaskRow, owner_email: str) -> TaskView:
        async with self._session_factory() as session:
            files = await self._files(session, task)
            kept = await _is_kept(session, task)
            now = await _as_of_now(session, task, _outline(task, files))
        answer = None
        working_on: list[str] = []
        parts = (task.final_event_ref or {}).get("parts")
        if parts and kept:
            try:
                with self._as_owner(owner_email, task.agent_id):
                    answer = await read_answer(self._guardrails, [(p[0], p[1]) for p in parts])
            except Exception as exc:
                logger.warning(
                    "The answer of a task could not be read",
                    extra={"extra_data": {"task_id": task.task_id, **describe_error(exc)}},
                )
                raise TaskRefusedError(Refusal.TRY_AGAIN) from None
        elif (
            now.state is TaskState.WORKING
            and task.conversation_id
            and not now.waits_for_owner
            # A program hears nothing of the tools (spec section 11.6).
            and task.access_key_id is None
        ):
            working_on = await self.working_on(task.conversation_id)
        return replace(now, answer=answer, working_on=working_on)

    async def _files(
        self,
        session: AsyncSession,
        task: A2ATaskRow,
        *,
        presented: Sequence[str] | None = None,
        turns: Sequence[DirectTurnRequestRow] = (),
    ) -> list[ResultFile]:
        """Describe the files of a result that the caller may have now.

        While the task is being settled, ``presented`` is all that its ``turns`` showed.
        """
        if presented is not None:
            exposure = await read_exposure(session, task.agent_id, principal_of(task))
            if exposure is None or not exposure.returns_documents:
                return []
        if not await _is_kept(session, task):
            return []
        files = []
        for file_id in task.artifact_ids if presented is None else presented:
            row: Any
            if file_id.startswith("dlv_"):
                row = await session.get(DeliverableRow, file_id)
                if (
                    row is None
                    or (presented is not None and not made_for_task(row, task, turns))
                    or not deliverable_row_is_readable(row)
                ):
                    continue
                name = row.title or "Document"
                extension, media_type = _DOCUMENT_TYPES.get(row.format, _DOCUMENT_TYPES["markdown"])
                files.append(ResultFile(file_id, name, f"{name[:100]}.{extension}", media_type))
                continue
            row = await session.get(ArtifactRecordRow, file_id)
            if (
                row is not None
                and (presented is None or made_for_task(row, task, turns))
                and await artifact_authorized_for_conversation(
                    session,
                    artifact=row,
                    owner_email=row.owner_email,
                    conversation_id=task.conversation_id,
                    agent_id=task.agent_id,
                )
            ):
                files.append(ResultFile(file_id, row.filename, row.filename, row.mime_type))
        return files

    @staticmethod
    def _as_owner(owner_email: str, agent_id: str) -> Any:
        """Read the owner's session in Intaris as the owner."""
        return scoped_runtime_context(
            user_email=owner_email, agent_id=agent_id, agent_owner_email=owner_email
        )


# For Rich documents and Markdown, the content is Markdown.
_DOCUMENT_TYPES: Final = {
    "markdown": ("md", "text/markdown"),
    "plain": ("txt", "text/plain"),
    "html": ("html", "text/html"),
}


def _stopped(task: A2ATaskRow) -> tuple[TaskState, str | None]:
    """Return how a task ends that was stopped, and its code."""
    if task.error_code == _ACCESS_ENDED:
        return TaskState.REJECTED, _ACCESS_ENDED
    return TaskState.CANCELED, None


def _outline(task: A2ATaskRow, files: list[ResultFile]) -> TaskView:
    asks = task.state == TaskState.WORKING and task.question_id is not None
    return TaskView(
        task_id=task.task_id,
        context_id=task.context_id,
        state=TaskState.INPUT_REQUIRED if asks else TaskState(task.state),
        updated_at=as_utc(task.updated_at),
        error_code=task.error_code,
        files=files,
    )


async def _as_of_now(session: AsyncSession, task: A2ATaskRow, view: TaskView) -> TaskView:
    """Add what an open task waits for."""
    question = await _question(session, task)
    if question is not None:
        return replace(view, question=question)
    if view.state is TaskState.INPUT_REQUIRED:
        # It was answered or ran out a moment ago.
        view = replace(view, state=TaskState.WORKING)
    return replace(view, waits_for_owner=await _waits_for_owner(session, task))


def _first_conversation_id(access: FederatedAccess, message: IncomingMessage, digest: str) -> str:
    """Name the conversation of a first message, the same for everybody who repeats it.

    Another text under the same ID gets another one: a session starts with what is said.
    """
    origin = json.dumps([access.principal_id, message.message_id, digest])
    return f"{A2A_CONVERSATION_PREFIX}{hashlib.sha256(origin.encode()).hexdigest()[:32]}"


async def _is_kept(session: AsyncSession, task: A2ATaskRow) -> bool:
    """Whether the owner still has the conversation. Its results go with it."""
    status = await session.scalar(
        select(Conversation.status).where(Conversation.conversation_id == task.conversation_id)
    )
    return status not in {None, "deleted"}


async def _question(
    session: AsyncSession, task: A2ATaskRow, *, taken: bool = False
) -> TaskQuestion | None:
    """Return what the agent asks the person now, or None while it does not wait.

    ``taken`` includes a question whose answer is being recorded.
    """
    if task.question_id is None or task.state not in OPEN_STATES:
        return None
    row = await session.get(NotificationRow, task.question_id, populate_existing=True)
    if row is None or row.status not in ({"pending", "resolving"} if taken else {"pending"}):
        return None
    payload = row.payload or {}
    return TaskQuestion(
        question_id=row.notification_id,
        questions=normalize_questions(payload["questions"]),
        context=payload.get("context"),
        expires_at=as_utc(row.expires_at) if row.expires_at is not None else None,
    )


async def _was_answered_by(
    session: AsyncSession,
    task: A2ATaskRow,
    message: IncomingMessage,
    digest: str,
    *,
    noted: bool = False,
) -> bool:
    """Whether this message answered a question of the task's conversation before.

    ``noted`` also counts an answer that is still being recorded.
    """
    resolutions = await session.scalars(
        select(NotificationRow.resolution).where(
            NotificationRow.conversation_id == task.conversation_id,
            NotificationRow.notification_type == AGENT_QUESTION,
            NotificationRow.status.in_(("resolved", "resolving") if noted else ("resolved",)),
        )
    )
    for resolution in resolutions:
        answered_by = (resolution or {}).get("answered_by") or {}
        if answered_by.get("message_id") == message.message_id:
            if answered_by.get("digest") != digest:
                raise TaskRefusedError(Refusal.MESSAGE_CONFLICT)
            return True
    return False


async def _waits_for_owner(session: AsyncSession, task: A2ATaskRow) -> bool:
    """Whether the owner has to approve a tool, give a credential or sign in somewhere.

    A program with an access key does not hear of it (spec section 11.6).
    """
    if task.state != TaskState.WORKING or task.access_key_id is not None:
        return False
    waiting = await session.scalar(
        select(NotificationRow.notification_id)
        .where(
            NotificationRow.conversation_id == task.conversation_id,
            NotificationRow.status.in_(("pending", "resolving")),
            NotificationRow.notification_type.in_(PENDING_REQUEST_TYPES),
            or_(NotificationRow.expires_at.is_(None), NotificationRow.expires_at > utc_now()),
        )
        .limit(1)
    )
    return waiting is not None


async def _open_tasks(
    session: AsyncSession, *which: ColumnElement[bool]
) -> list[tuple[A2ATaskRow, Caller | KeyCaller]]:
    """Return tasks that did not end, each with the person or program that it is for."""
    rows = await session.execute(
        select(A2ATaskRow, FederatedPrincipalRow.username, FederationInstanceRow.origin)
        # A task of a program has no person.
        .outerjoin(
            FederatedPrincipalRow, FederatedPrincipalRow.principal_id == A2ATaskRow.principal_id
        )
        .outerjoin(
            FederationInstanceRow,
            FederationInstanceRow.instance_id == FederatedPrincipalRow.instance_id,
        )
        .where(A2ATaskRow.state.in_(OPEN_STATES), *which)
    )
    return [
        (
            task,
            Caller(InstanceOrigin(origin), username)
            if task.access_key_id is None
            else KeyCaller(task.access_key_id),
        )
        for task, username, origin in rows.tuples()
    ]


async def _sessions(
    session: AsyncSession, conversation: Conversation, first: str | None
) -> list[str]:
    """Return the Intaris sessions since the one that a task's first turn started in."""
    rows, _ = await get_root_session_chain(
        session, conversation.conversation_id, conversation.active_session_id or ""
    )
    ids = [row.session_id for row in rows]
    rows = rows[ids.index(first) if first in ids else 0 :]
    return [row.intaris_session_id or row.session_id for row in rows]


async def _advance(
    session: AsyncSession,
    task_id: str,
    state: TaskState,
    *,
    only: ColumnElement[bool] | None = None,
    question_id: str | None = None,
    **values: Any,
) -> bool:
    """Change the state of an open task and tell the person's instance. Never commits.

    Every step ends the question before it, unless it brings one.
    """
    task = await session.scalar(
        update(A2ATaskRow)
        .where(
            A2ATaskRow.task_id == task_id,
            A2ATaskRow.state.in_(OPEN_STATES),
            only if only is not None else true(),
        )
        .values(
            state=state.value,
            question_id=question_id,
            version=A2ATaskRow.version + 1,
            updated_at=utc_now(),
            **values,
        )
        .returning(A2ATaskRow)
        .execution_options(populate_existing=True)
    )
    if task is None:
        return False
    await tell_caller(session, task)
    return True


def _page_token(task: A2ATaskRow) -> str:
    place = f"{as_utc(task.updated_at).isoformat()} {task.task_id}"
    return base64.urlsafe_b64encode(place.encode()).decode()


def _read_page_token(token: str) -> tuple[datetime, str]:
    try:
        changed_at, task_id = base64.urlsafe_b64decode(token.encode()).decode().split(" ")
        return as_utc(datetime.fromisoformat(changed_at)), task_id
    except (ValueError, binascii.Error):
        raise TaskRefusedError(Refusal.INVALID_PAGE_TOKEN) from None
