"""Shared helpers for managed agent conversations."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy import select

from cognis import json_codec as json
from cognis.core.chat_modes import CHAT_MODES, ChatMode
from cognis.core.executor_rules import ExecutorAudience, with_recorded_audience
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.message_envelope import message_metadata
from cognis.core.project_access import (
    resolve_agent_use_grant,
    resolve_project_role_by_id,
    role_satisfies,
)
from cognis.core.untrusted_content import strip_tool_result_framing
from cognis.core.work_items import WorkItem, get_work_item, task_steer_target
from cognis.logging import get_logger
from cognis.models.session import ConversationContext, SessionEvent, next_event_page_after_seq
from cognis.models.task import (
    BOARD_ORIGIN_TYPES,
    WorkExternal,
    WorkOrigin,
    board_controlled,
    conversation_run_usable,
    reports_to_controller,
    work_started_by_task,
)
from cognis.models.workflow import normalize_session_policy
from cognis.store import queries
from cognis.store.direct_turns import DirectTurnAdmissionRejected, DirectTurnConflictError
from cognis.store.models import (
    MANAGED_BACKGROUND_TURN_STATE,
    Agent,
    Conversation,
    DirectTurnRequestRow,
    ManagedConversationLink,
    Task,
)

logger = get_logger(__name__)

#: ``user_message_metadata.source`` of the person's own messages to board work.
WORK_BOARD_SOURCE = "work_board"
SEND_TEXT_MAX_CHARS = 8000
# A start's brief carries the person's words (up to 4000 characters) with the item, its notes and rules.
BRIEF_MAX_CHARS = 24000


class ManagedConversationAdmissionConflict(RuntimeError):
    """Raised when a managed link already owns a different queued admission."""


def new_managed_turn_id() -> str:
    """Return a scheduler-compatible identity for a managed turn admission."""

    return f"turn_{uuid.uuid4().hex[:12]}"


def is_allowed_managed_conversation_target(agent_id: str | None) -> bool:
    """Return whether a non-blank target was supplied.

    This is syntactic validation only. Typed eligibility is resolved through
    ``OrchestrationTargetService`` immediately before work is created.
    """

    normalized = str(agent_id or "").strip()
    return bool(normalized)


def managed_turn_result_text(
    final_content: str | None,
    *,
    deliverable_id: str | None,
    deliverable_title: str | None,
    final_message: str | None,
) -> str | None:
    """Return the controller-facing result of one managed turn.

    A turn that wrote a deliverable mirrors the deliverable body in its final
    content. The controller needs the reference to attach or read it, so the
    reference leads (it survives every downstream truncation), followed by the
    child's own final message instead of the body.
    """

    if not deliverable_id:
        return final_content
    title = (deliverable_title or "").strip()
    reference = f"Deliverable: {deliverable_id}" + (f" ({title})" if title else "")
    message = (final_message or "").strip()
    if not message or message == title:
        return reference
    return f"{reference}\n\n{message}"


def managed_conversation_target_error(agent_id: str | None) -> str:
    """Return the user-facing rejection message for invalid managed targets."""

    return (
        "Managed conversations require an active, accessible primary, non-system agent. "
        "Use delegate() for secondary or system specialists."
    )


def managed_link_owned_by_controller(
    link: Any,
    *,
    controller_agent_id: str,
    controller_conversation_id: str,
) -> bool:
    """Return whether a control-plane link belongs to the invoking controller."""

    return (
        getattr(link, "controller_agent_id", None) == controller_agent_id
        and getattr(link, "controller_conversation_id", None) == controller_conversation_id
    )


def managed_target_repeats_ancestry(target_agent_id: str, ancestry: list[Any]) -> bool:
    """Return whether a nested target repeats an agent in durable link ancestry."""

    agent_ids = {str(getattr(link, "target_agent_id", "")) for link in ancestry}
    if ancestry:
        agent_ids.add(str(getattr(ancestry[-1], "controller_agent_id", "")))
    return target_agent_id in agent_ids


def inherited_managed_session_policy(
    platform_data: dict[str, Any],
    fallback: dict[str, Any],
) -> dict[str, Any]:
    """Return the explicitly inherited policy, never a broader ambient fallback."""

    inherited = platform_data.get("managed_session_policy")
    policy = normalize_session_policy(inherited if isinstance(inherited, dict) else fallback)
    # A primary target owns evaluation selection; only access clauses cross this boundary.
    policy.pop("intaris_evaluation", None)
    return policy


def managed_control_metadata(link: Any, **updates: Any) -> dict[str, Any]:
    """Return link control metadata with non-null updates merged in."""

    metadata = getattr(link, "control_metadata", None)
    base = dict(metadata) if isinstance(metadata, dict) else {}
    for key, value in updates.items():
        if value is not None:
            base[key] = value
    return base


def managed_control_metadata_for_new_turn(link: Any) -> dict[str, Any]:
    """Return control metadata with transient manual-cancel flags removed."""

    metadata = managed_control_metadata(link)
    for key in ("cancelled_by_user", "cancel_source", "cancelled_at"):
        metadata.pop(key, None)
    return metadata


async def stop_managed_turn(
    session_factory: Callable[[], Any],
    *,
    link: Any,
    turn_id: str,
    cancel_turn: Callable[[str, str], Awaitable[bool]],
    reason: str,
    cancel_source: str,
) -> bool:
    """Stop exactly one running managed turn on its owner's request.

    The cancel marker and completion notification are written before the
    cancel, conditioned on ``turn_id`` still being the link's active turn, so
    the turn's settlement tells the supervising conversation the user stopped
    it. A turn that already settled is not touched. When the cancel misses
    (the turn finished in between), the previous control state is restored
    while the turn is still active. Queued messages are never cleared.
    """

    async with session_factory() as session:
        marked = await queries.set_managed_conversation_turn_control(
            session,
            link.link_id,
            expected_active_turn_id=turn_id,
            notify_on_completion=True,
            last_error=reason,
            control_metadata=managed_control_metadata(
                link,
                cancelled_by_user=True,
                cancel_source=cancel_source,
                cancelled_at=datetime.now(UTC).isoformat(),
            ),
        )
        await session.commit()
    if not marked:
        return False

    if await cancel_turn(link.target_conversation_id, turn_id):
        return True

    previous_metadata = getattr(link, "control_metadata", None)
    async with session_factory() as session:
        await queries.set_managed_conversation_turn_control(
            session,
            link.link_id,
            expected_active_turn_id=turn_id,
            notify_on_completion=bool(link.notify_on_completion),
            last_error=link.last_error,
            control_metadata=dict(previous_metadata)
            if isinstance(previous_metadata, dict)
            else None,
        )
        await session.commit()
    return False


@dataclass(frozen=True, slots=True)
class _SessionCandidate:
    session_id: str
    intaris_session_id: str


@dataclass(frozen=True, slots=True)
class ManagedConversationRetryMessage:
    """User message data needed to retry a managed conversation turn."""

    content: str
    one_shot_chat_mode: ChatMode | None = None
    turn_id: str | None = None
    # References of the files that belonged to it. An agent here finds them in its history.
    attachments: list[dict[str, Any]] = field(default_factory=list)


class ManagedConversationTurnObserver:
    """No-op observer that keeps managed admissions turn-distinct."""

    supports_mid_turn_absorb = False

    async def on_turn_complete(self, result: Any) -> None:
        return None

    async def on_turn_error(self, conversation_id: str, error: Any) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("on_"):

            async def _noop(*args: Any, **kwargs: Any) -> None:
                return None

            return _noop
        raise AttributeError(name)


class ManagedConversationProgressObserver(ManagedConversationTurnObserver):
    """Forward bounded child-turn activity to a joined controller tool call."""

    def __init__(self, publish: Callable[..., Awaitable[None]]) -> None:
        self._publish = publish
        self._seen_tool_calls: set[str] = set()
        self._tool_call_count = 0
        self._todos: list[dict[str, Any]] = []

    async def _emit(self, *, last_tool: str | None = None) -> None:
        try:
            await self._publish(
                tool_call_count=self._tool_call_count,
                last_tool=last_tool,
                todos=self._todos,
            )
        except Exception:
            logger.exception("managed conversation progress publication failed")

    async def on_tool_call(
        self,
        _conversation_id: str,
        _session_id: str,
        call_id: str,
        tool_name: str,
        _arguments: dict[str, Any] | None,
        _turn_id: str | None,
        **_kwargs: Any,
    ) -> None:
        if call_id not in self._seen_tool_calls:
            self._seen_tool_calls.add(call_id)
            self._tool_call_count += 1
        await self._emit(last_tool=tool_name)

    async def on_tool_result(
        self,
        _conversation_id: str,
        _session_id: str,
        call_id: str,
        tool_name: str,
        result: str,
        _is_error: bool,
        _duration_ms: int | None,
        _evaluation: dict[str, Any] | None,
        **_kwargs: Any,
    ) -> None:
        if call_id not in self._seen_tool_calls:
            self._seen_tool_calls.add(call_id)
            self._tool_call_count += 1
        if tool_name in {"todo_write", "todo_list", "step_todo_write", "step_todo_list"}:
            try:
                payload = json.loads(strip_tool_result_framing(result))
            except (TypeError, ValueError):
                payload = None
            todos = payload.get("todos") if isinstance(payload, dict) else None
            if isinstance(todos, list):
                self._todos = [
                    {
                        "content": str(todo.get("content") or "")[:280],
                        "status": str(todo.get("status") or "pending"),
                    }
                    for todo in todos
                    if isinstance(todo, dict) and str(todo.get("content") or "").strip()
                ]
        await self._emit(last_tool=tool_name)

    async def on_turn_complete(self, _result: Any) -> None:
        """Refresh the controller card after the child reaches a terminal state."""
        await self._emit()

    async def on_turn_error(self, _conversation_id: str, _error: Any) -> None:
        """Refresh the controller card after the child fails or is interrupted."""
        await self._emit()


@dataclass(frozen=True, slots=True)
class ManagedConversationProjection:
    """Scheduler-aware lifecycle projection for one managed conversation link."""

    conversation_state: str
    turn_state: str
    active_turn_id: str | None
    last_result_summary: str | None
    last_result_turn_id: str | None
    last_error: str | None
    completed_at: Any | None
    consistency_warnings: tuple[str, ...]

    @property
    def last_settlement_is_current(self) -> bool:
        if not self.last_result_turn_id:
            return False
        if self.active_turn_id:
            return self.active_turn_id == self.last_result_turn_id
        return self.turn_state in {
            "completed",
            "failed",
            "interrupted",
            MANAGED_BACKGROUND_TURN_STATE,
        }


def project_managed_conversation_state(
    link: Any,
    *,
    scheduler_active_turn_id: str | None = None,
) -> ManagedConversationProjection:
    """Project durable state without presenting live scheduler work as terminal.

    A queued managed admission intentionally owns a different turn ID than the
    scheduler turn ahead of it, so queued link identity remains authoritative.
    Durable inconsistencies remain visible to invariant and warning code
    through the original ORM row.
    """

    durable_conversation_state = str(getattr(link, "conversation_state", "") or "")
    durable_turn_state = str(getattr(link, "turn_state", "") or "")
    durable_active_turn_id = getattr(link, "active_turn_id", None)
    durable_completed_at = getattr(link, "completed_at", None)
    conversation_state = durable_conversation_state
    turn_state = durable_turn_state
    active_turn_id = durable_active_turn_id
    completed_at = durable_completed_at
    warnings: list[str] = []
    if durable_turn_state in {"queued", "running"} and durable_completed_at is not None:
        warnings.append("running+completed_at")
    if scheduler_active_turn_id and turn_state != "queued":
        conversation_state = "open"
        turn_state = "running"
        active_turn_id = scheduler_active_turn_id
        completed_at = None
        if (
            durable_conversation_state != conversation_state
            or durable_turn_state != turn_state
            or durable_active_turn_id != active_turn_id
            or durable_completed_at is not None
        ):
            warnings.append("scheduler-projection-overrode-durable-state")
            logger.warning(
                "managed conversation projection overrode inconsistent durable state",
                extra={
                    "extra_data": {
                        "link_id": getattr(link, "link_id", None),
                        "target_conversation_id": getattr(link, "target_conversation_id", None),
                        "durable_conversation_state": durable_conversation_state,
                        "durable_turn_state": durable_turn_state,
                        "durable_active_turn_id": durable_active_turn_id,
                        "scheduler_active_turn_id": scheduler_active_turn_id,
                        "durable_completed_at": (
                            str(durable_completed_at) if durable_completed_at else None
                        ),
                    }
                },
            )
    return ManagedConversationProjection(
        conversation_state=conversation_state,
        turn_state=turn_state,
        active_turn_id=active_turn_id,
        last_result_summary=getattr(link, "last_result_summary", None),
        last_result_turn_id=getattr(link, "last_result_turn_id", None),
        last_error=getattr(link, "last_error", None),
        completed_at=completed_at,
        consistency_warnings=tuple(dict.fromkeys(warnings)),
    )


def _event_type(event: Any) -> str | None:
    raw_type = event.get("type") if isinstance(event, dict) else getattr(event, "type", None)
    return raw_type if isinstance(raw_type, str) else None


def _event_data(event: Any) -> dict[str, Any] | None:
    raw_data = event.get("data") if isinstance(event, dict) else getattr(event, "data", None)
    return raw_data if isinstance(raw_data, dict) else None


def _one_shot_chat_mode_from_event_data(data: dict[str, Any]) -> ChatMode | None:
    if data.get("chat_mode_source") != "one_shot":
        return None
    raw_mode = data.get("chat_mode")
    if not isinstance(raw_mode, str):
        return None
    mode = raw_mode.strip().lower()
    if mode not in CHAT_MODES:
        return None
    return cast(ChatMode, mode)


def _last_user_message_from_events(events: list[Any]) -> ManagedConversationRetryMessage | None:
    for event in reversed(events):
        if _event_type(event) != "user_message":
            continue
        data = _event_data(event)
        if data is None:
            continue
        content = str(data.get("content") or "").strip()
        if content:
            return ManagedConversationRetryMessage(
                content=content,
                one_shot_chat_mode=_one_shot_chat_mode_from_event_data(data),
                turn_id=str(data.get("turn_id") or "").strip() or None,
                attachments=list(data.get("attachments") or []),
            )
    return None


def _cached_events_for_session(session_cache: Any, session_id: str) -> list[Any]:
    getter = getattr(session_cache, "get_events_since_compaction", None)
    if not callable(getter):
        return []
    try:
        typed_events = getter(session_id, types=["user_message"])
    except TypeError:
        typed_events = getter(session_id)
    if not isinstance(typed_events, Iterable):
        return []
    return list(typed_events)


async def _candidate_sessions(
    session_factory: Callable[[], Any],
    link: Any,
) -> list[_SessionCandidate]:
    target_session_id = getattr(link, "target_session_id", None)
    target_conversation_id = getattr(link, "target_conversation_id", None)
    candidates: list[_SessionCandidate] = []
    seen: set[str] = set()

    def add(session_id: str | None, intaris_session_id: str | None = None) -> None:
        if not session_id or session_id in seen:
            return
        seen.add(session_id)
        candidates.append(
            _SessionCandidate(
                session_id=session_id,
                intaris_session_id=intaris_session_id or session_id,
            )
        )

    try:
        async with session_factory() as db_session:
            if not callable(getattr(db_session, "execute", None)):
                add(target_session_id)
                return candidates

            target_row = (
                await queries.get_session_row(db_session, target_session_id)
                if target_session_id
                else None
            )
            rows = (
                await queries.list_conversation_sessions(
                    db_session,
                    target_conversation_id,
                    root_only=True,
                    order="desc",
                    limit=50,
                )
                if target_conversation_id
                else []
            )
            if target_row is not None and target_row.session_id not in {
                row.session_id for row in rows
            }:
                rows.insert(0, target_row)
            for row in rows:
                add(row.session_id, row.intaris_session_id or row.session_id)
            if target_row is None:
                add(target_session_id)
    except Exception:
        logger.warning(
            "managed conversation: failed to list retry session candidates",
            extra={
                "extra_data": {
                    "link_id": getattr(link, "link_id", None),
                    "target_conversation_id": target_conversation_id,
                    "target_session_id": target_session_id,
                }
            },
            exc_info=True,
        )
        add(target_session_id)

    return candidates


async def last_managed_conversation_user_message_for_retry(
    *,
    session_cache: Any,
    guardrails: Any,
    session_factory: Callable[[], Any],
    link: Any,
) -> ManagedConversationRetryMessage | None:
    """Return the newest durable target user message available for retry."""

    read_events: Callable[..., Awaitable[Any]] | None = getattr(guardrails, "read_events", None)
    for candidate in await _candidate_sessions(session_factory, link):
        cached_message = _last_user_message_from_events(
            _cached_events_for_session(session_cache, candidate.session_id)
        )
        if cached_message:
            return cached_message
        if not callable(read_events):
            continue
        try:
            events: list[Any] = []
            after_seq = 0
            while True:
                result = await read_events(
                    session_id=candidate.intaris_session_id,
                    after_seq=after_seq,
                    limit=500,
                    types=["user_message"],
                    allow_missing_stream=True,
                )
                events.extend(list(getattr(result, "events", []) or []))
                next_after_seq = next_event_page_after_seq(result, after_seq)
                if next_after_seq is None:
                    break
                after_seq = next_after_seq
        except Exception:
            logger.warning(
                "managed conversation: failed to read retry user messages",
                extra={
                    "extra_data": {
                        "link_id": getattr(link, "link_id", None),
                        "session_id": candidate.session_id,
                        "intaris_session_id": candidate.intaris_session_id,
                    }
                },
                exc_info=True,
            )
            continue
        durable_message = _last_user_message_from_events(events)
        if durable_message:
            return durable_message
    return None


_BOARD_CONTEXT = "\n".join(
    [
        "Work board context:",
        "- The user started this conversation from an item on one of their documents.",
        "- User messages in this session come from the user directly.",
        "- When you need a decision, ask with request_user_input; the user answers on the "
        "item. Your results are recorded on the item when your turn ends.",
    ]
)


class ManagedWork:
    """Managed conversations a person starts and controls from a document (a work board).

    The controller of record is the owner's own chat on the document, so usage
    and the work graph place the work there. Questions and approvals become the
    owner's own notifications, never the chat's, and the owner writes through
    ``send``. Results reach the board through work items; the chat hears them
    only for work it started itself (``reports_to_controller``).
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        session_manager: Any,
        turn_scheduler: Any,
        document_chat: Any,
        guardrails: Any,
        session_cache: Any,
    ) -> None:
        self._factory = session_factory
        self._sessions = session_manager
        self._scheduler = turn_scheduler
        self._document_chat = document_chat
        self._guardrails = guardrails
        self._session_cache = session_cache

    async def start_from_board(
        self,
        *,
        owner_email: str,
        document_lineage_id: str,
        project_id: str | None,
        target_agent_id: str,
        origin: WorkOrigin,
        external: WorkExternal,
        title: str,
        brief: str,
        audience: frozenset[ExecutorAudience] = frozenset(),
        started_by: str | None = None,
    ) -> tuple[WorkItem, bool]:
        """Start one conversation with ``target_agent_id`` whose first message is ``brief``.

        Returns (item, created). While a run with the same owner, origin and
        anchor is usable, its item is returned with ``created`` false
        instead of starting another. ``started_by`` names the workflow task or
        the document chat that starts it (``STARTED_BY_CHAT``), if the person
        does not. The caller has checked the
        agent allowlist; this checks the agent's use and the document's owner.
        Raises ``FeedbackError`` (403 not the owner, 409 no document chat, 422
        agent not usable).
        """

        if origin.type not in BOARD_ORIGIN_TYPES:
            raise ValueError(f"Board work needs an app or document origin, not {origin.type}")
        (
            controller_conversation_id,
            controller_agent_id,
            document_project_id,
        ) = await self._document_chat.owner_conversation(owner_email, document_lineage_id)
        if project_id != document_project_id:
            raise FeedbackError(
                409, "project_mismatch", "The work must run in the document's project"
            )
        async with self._factory() as db:
            existing = await queries.lock_open_origin_link(
                db, user_email=owner_email, origin=origin
            )
            if existing is None:
                await self._require_target_agent(db, owner_email, target_agent_id, project_id)
        if existing is not None:
            return await self._item(owner_email, existing.link_id), False

        context = ConversationContext(
            type="agent_work",
            ref=controller_conversation_id,
            platform_data=with_recorded_audience(
                {
                    "kind": "agent_work",
                    "controller_agent_id": controller_agent_id,
                    "controller_conversation_id": controller_conversation_id,
                    "target_agent_id": target_agent_id,
                    "managed_depth": 1,
                    "managed_depth_limit": 1,
                    "work_origin": origin.model_dump(mode="json"),
                    "provenance_in_prefix": True,
                },
                audience,
            ),
            memory_labels={},
        )
        conversation, session = await self._sessions.create_conversation_with_root_session(
            user_email=owner_email,
            agent_id=target_agent_id,
            context=context,
            title=title,
            title_source="managed_agent",
            intention=title,
            project_id=project_id,
            # The agent's own startup setting, as for a new chat.
            agent_profile_mode=None,
        )
        async with self._factory() as db:
            # The same lock again: a start that raced this one wins, and this
            # conversation is discarded unused.
            existing = await queries.lock_open_origin_link(
                db, user_email=owner_email, origin=origin
            )
            link = None
            if existing is None:
                link = await queries.create_managed_conversation_link(
                    db,
                    user_email=owner_email,
                    controller_agent_id=controller_agent_id,
                    controller_conversation_id=controller_conversation_id,
                    controller_session_id=None,
                    target_agent_id=target_agent_id,
                    target_conversation_id=conversation.conversation_id,
                    target_session_id=session.session_id,
                    title=title,
                    # Idle until the brief's durable admission binds its turn.
                    turn_state="idle",
                    external=external,
                    origin=origin,
                )
                if started_by is not None:
                    link.control_metadata = {"started_by": started_by}
                await queries.update_conversation_context_data(
                    db,
                    conversation.conversation_id,
                    context_data={
                        **dict(conversation.context.platform_data),
                        "link_id": link.link_id,
                        "managed_root_link_id": link.root_link_id,
                    },
                )
            else:
                await queries.set_conversation_status(db, conversation.conversation_id, "deleted")
            await db.commit()
        if link is None:
            assert existing is not None
            await self._sessions.mark_failed(session.session_id, "Superseded by a concurrent start")
            return await self._item(owner_email, existing.link_id), False

        turn_id = new_managed_turn_id()
        try:
            await self.record_board_context(session, target_agent_id)
            await self.submit(
                link,
                user_email=owner_email,
                text=brief,
                turn_id=turn_id,
                max_chars=BRIEF_MAX_CHARS,
            )
        except Exception as exc:
            async with self._factory() as db:
                current = await queries.get_managed_conversation_link(db, link.link_id)
            if current is not None and current.active_turn_id == turn_id:
                # The brief was admitted; the turn owns the outcome from here.
                logger.warning(
                    "managed conversation start lost its admission response",
                    extra={"extra_data": {"link_id": link.link_id, "turn_id": turn_id}},
                    exc_info=True,
                )
                return await self._item(owner_email, link.link_id), True
            await self._release(link, session.session_id, reason=str(exc) or type(exc).__name__)
            raise
        logger.info(
            "managed conversation started from a document",
            extra={
                "extra_data": {
                    "link_id": link.link_id,
                    "origin_type": origin.type,
                    "origin_id": origin.id,
                    "target_agent_id": target_agent_id,
                    "target_conversation_id": conversation.conversation_id,
                }
            },
        )
        return await self._item(owner_email, link.link_id), True

    async def record_board_context(self, session: Any, target_agent_id: str) -> None:
        """Tell the target agent its user messages come from the person directly."""
        event = SessionEvent(
            type="developer_message",
            data={
                "role": "developer",
                "content": _BOARD_CONTEXT,
                "content_type": "text",
                "source": "agent_work_context",
                "target_agent_id": target_agent_id,
            },
        )
        appended = await self._guardrails.record_events(
            session.session_id,
            [event],
            source="cognis_agent_work",
            user_email=session.user_email,
            agent_id=target_agent_id,
        )
        await self._session_cache.append_recorded_events(session, [event], appended)

    async def _release(
        self, link: ManagedConversationLink, session_id: str, *, reason: str
    ) -> None:
        """Undo a start whose brief was never admitted, so the row can start again."""
        async with self._factory() as db:
            await queries.update_managed_conversation_link(
                db,
                link.link_id,
                conversation_state="closed",
                turn_state="interrupted",
                clear_active_turn_id=True,
                last_error=reason[:500],
                closed=True,
            )
            await queries.set_conversation_status(db, link.target_conversation_id, "deleted")
            await db.commit()
        await self._sessions.mark_failed(session_id, "The work could not start")

    async def send(
        self, *, user_email: str, item_id: str, text: str, idempotency_key: str | None = None
    ) -> WorkItem:
        """Start a turn with the person's message in board work they own.

        404 when the caller cannot see the item, 403 for another member of its
        project, 409 for a chat-controlled, closed or busy conversation. A task
        takes messages through ``steer_task``. Repeating an accepted message
        with its ``idempotency_key`` returns the item and starts nothing.
        """

        async with self._factory() as db:
            target = await get_work_item(db, user_email=user_email, item_id=item_id)
            if target is None:
                if await self._project_member_of_link(db, user_email, item_id):
                    raise FeedbackError(403, "not_owner", "Only the owner of this work can write")
                raise FeedbackError(404, "not_found", "Work item not found")
        link = target.link
        if link is None:
            raise FeedbackError(409, "send_not_available", "A task takes messages via steer_task")
        if not board_controlled(link):
            raise FeedbackError(
                409, "chat_controlled", "This work is controlled from the chat that started it"
            )
        await self.submit(link, user_email=user_email, text=text, idempotency_key=idempotency_key)
        return await self._item(user_email, link.link_id)

    async def steer_task(
        self, *, user_email: str, task_id: str, text: str
    ) -> Literal["step", "question"]:
        """Deliver the owner's message to the task's active step.

        ``step``: the running ``run`` step allows questions; the message is queued
        as context for that step (intent ``context_only``), which its conversation
        takes at the next turn boundary. ``question``: the step waits on its own
        question; nothing is written and the caller answers it with the message
        through the step-question route. 403 for anyone but the owner, 409
        ``not_steerable`` for a task in any other state (gate, watch, deterministic
        step, not running).
        """

        message = text.strip()
        if not message:
            raise FeedbackError(422, "invalid_message", "Write a message first")
        if len(message) > SEND_TEXT_MAX_CHARS:
            raise FeedbackError(422, "message_too_long", "The message is too long")
        async with self._factory() as db:
            task = await db.get(Task, task_id, with_for_update=True)
            if task is None:
                raise FeedbackError(404, "not_found", "Work item not found")
            if task.created_by != user_email:
                raise FeedbackError(403, "not_owner", "Only the owner of this work can write")
            target = task_steer_target(task)
            if target is None:
                raise FeedbackError(409, "not_steerable", "This work takes no message now")
            if target == "question":
                return target
            state = task.workflow_state or {}
            step = state["effective_workflow_definition"]["steps"][state["current_step_index"]]
            step_agent = await db.get(Agent, str(step.get("agent_override") or task.agent_id))
            if step_agent is None or step_agent.agent_type == "secondary":
                # Secondary agents' steps never take context comments (workflow engine).
                raise FeedbackError(409, "not_steerable", "This work takes no message now")
            comment = await queries.create_task_comment(
                db,
                task_id=task_id,
                author_email=user_email,
                body=message,
                intent="context_only",
                noop=False,
                target_step=str(step["name"]),
                attempt_number=task.attempt_number,
                metadata={"source": WORK_BOARD_SOURCE},
            )
            await db.commit()
        logger.info(
            "work item message queued for a running task step",
            extra={"extra_data": {"task_id": task_id, "comment_id": comment.comment_id}},
        )
        return target

    async def retry(self, link: ManagedConversationLink, *, user_email: str) -> None:
        """Run the last user message of failed board work again (the caller owns the link)."""
        if link.turn_state not in {"failed", "interrupted"}:
            raise FeedbackError(409, "not_retryable", "Only a failed turn can be retried")
        message = await last_managed_conversation_user_message_for_retry(
            session_cache=self._session_cache,
            guardrails=self._guardrails,
            session_factory=self._factory,
            link=link,
        )
        if message is None:
            raise FeedbackError(409, "not_retryable", "No earlier message to run again")
        await self.submit(
            link,
            user_email=user_email,
            text=message.content,
            one_shot_chat_mode=message.one_shot_chat_mode,
        )

    async def submit(
        self,
        link: ManagedConversationLink,
        *,
        user_email: str,
        text: str,
        turn_id: str | None = None,
        one_shot_chat_mode: ChatMode | None = None,
        max_chars: int = SEND_TEXT_MAX_CHARS,
        idempotency_key: str | None = None,
    ) -> None:
        """Admit one turn of the person's message in usable, idle board work.

        The durable request and the link's turn commit in one transaction that
        rechecks the link is usable and idle, so concurrent sends, a send racing
        a close, and replicas admit at most one turn. Nothing is queued. A
        message already admitted with the same ``idempotency_key`` and text
        succeeds without a new turn, whatever happened to the work since.
        """

        message = text.strip()
        if not message:
            raise FeedbackError(422, "invalid_message", "Write a message first")
        if len(message) > max_chars:
            raise FeedbackError(422, "message_too_long", "The message is too long")
        scope = f"board:{link.link_id}:{user_email}"
        # The text is part of the identity: a reused key never swallows another message.
        submission = (
            hashlib.sha256(f"{idempotency_key}\0{message}".encode()).hexdigest()
            if idempotency_key
            else None
        )
        if submission and await self._already_sent(scope, submission):
            return
        if not conversation_run_usable(link):
            raise FeedbackError(409, "closed", "This work is closed")
        if (
            self._scheduler.has_active_turn(link.target_conversation_id)
            or link.active_turn_id
            or link.turn_state in {"queued", "running"}
        ):
            raise FeedbackError(409, "active_turn_running", "The agent is still working")
        admitted = False

        def _control(current: ManagedConversationLink, admitted_turn_id: str) -> dict[str, Any]:
            metadata = managed_control_metadata_for_new_turn(current)
            if turn_id is None and work_started_by_task(metadata.get("started_by")):
                # Not the brief: from this turn on a workflow's work is also the person's.
                metadata.setdefault("person_turn_id", admitted_turn_id)
            return metadata

        async def _admit(db: Any, request: Any, created: bool) -> None:
            nonlocal admitted
            current = await queries.get_managed_conversation_link(db, link.link_id, for_update=True)
            if current is None or not conversation_run_usable(current):
                raise DirectTurnAdmissionRejected("board work is closed")
            if created and (current.active_turn_id or current.turn_state in {"queued", "running"}):
                raise DirectTurnAdmissionRejected("board work already has a turn")
            await queries.admit_managed_conversation_direct_turn(
                db,
                link.link_id,
                request=request,
                created=created,
                turn_state="running",
                notify_on_completion=reports_to_controller(current),
                control_metadata=_control(current, request.turn_id),
            )
            admitted = True

        async def _on_admitted(admitted_turn_id: str, queued: bool) -> None:
            # Without a durable turn store there is no admission transaction.
            if admitted:
                return
            async with self._factory() as db:
                row = await queries.admit_managed_conversation_turn(
                    db,
                    link.link_id,
                    turn_id=admitted_turn_id,
                    turn_state="queued" if queued else "running",
                    notify_on_completion=reports_to_controller(link),
                    control_metadata=_control(link, admitted_turn_id),
                )
                await db.commit()
            if row is None:
                raise ManagedConversationAdmissionConflict("Board work already has a turn")

        try:
            error = await self._scheduler.submit_turn(
                link.target_conversation_id,
                message,
                user_email=user_email,
                turn_id=turn_id or new_managed_turn_id(),
                one_shot_chat_mode=one_shot_chat_mode,
                user_message_metadata={
                    **message_metadata(channel="web"),
                    "source": WORK_BOARD_SOURCE,
                },
                turn_observers=(ManagedConversationTurnObserver(),),
                admission_transaction_participant=_admit,
                admission_observer=_on_admitted,
                allow_queue=False,
                idempotency_scope=scope,
                idempotency_key=submission,
            )
        except DirectTurnConflictError:
            # Another request with this key was admitted first; its envelope differs in time.
            if submission and await self._already_sent(scope, submission):
                return
            raise
        if error is not None:
            # The same message may have been admitted since the first check.
            if submission and await self._already_sent(scope, submission):
                return
            status = 429 if error.code == "rate_limited" else 409
            raise FeedbackError(status, error.code, error.message)

    async def _already_sent(self, scope: str, submission: str) -> bool:
        async with self._factory() as db:
            sent = await db.scalar(
                select(DirectTurnRequestRow.turn_id).where(
                    DirectTurnRequestRow.idempotency_scope == scope,
                    DirectTurnRequestRow.idempotency_key == submission,
                )
            )
        return sent is not None

    async def _item(self, user_email: str, link_id: str) -> WorkItem:
        async with self._factory() as db:
            target = await get_work_item(db, user_email=user_email, item_id=f"conv:{link_id}")
        if target is None:
            raise FeedbackError(404, "not_found", "Work item not found")
        return target.item

    @staticmethod
    async def _require_target_agent(
        db: Any, owner_email: str, agent_id: str, project_id: str | None
    ) -> None:
        agent = await db.get(Agent, agent_id)
        usable = agent is not None and agent.status == "active" and not agent.is_system
        if usable and agent is not None and agent.owner_email != owner_email:
            usable = (
                await resolve_agent_use_grant(
                    db, agent_id=agent_id, user_email=owner_email, project_id=project_id
                )
                is not None
            )
        if not usable:
            raise FeedbackError(422, "agent_unavailable", "This agent cannot take the work")

    @staticmethod
    async def _project_member_of_link(db: Any, user_email: str, item_id: str) -> bool:
        """Whether another person's conversation item is in a project the caller can view."""
        kind, _, link_id = item_id.partition(":")
        link = (
            await db.get(ManagedConversationLink, link_id) if kind == "conv" and link_id else None
        )
        if link is None or link.user_email == user_email or not board_controlled(link):
            return False
        conversation = await db.get(Conversation, link.target_conversation_id)
        if conversation is None or not conversation.project_id or conversation.status == "deleted":
            return False
        _project, resolution = await resolve_project_role_by_id(
            db, conversation.project_id, user_email
        )
        return role_satisfies(resolution.role, "view")
