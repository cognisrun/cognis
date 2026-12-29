"""Record each result of board work through the item list's ``on_finish`` action.

Work a person starts from a row (``core/rich_work.py``) is a task or a board
conversation. Each of its results runs the action that the document's current
head declares as ``item.work.on_finish`` once, as the document owner
(docs/specs/work-items.md, "Finish hook"). A result is a terminal task status,
a terminal turn of the conversation, or the conversation's close.

Exactly once: the action run's ID derives from the owner, the document, the
action and the idempotency key ``finish:<work_id>:<result>``, and admission
creates the run, its task and its audit in one transaction
(``RichActions.run``). A second pass, another trigger or another replica
therefore finds or loses to the same run.

A result of work the person started also gets one inbox entry (and its push),
with or without ``on_finish``. The entry's ID derives from the result's key, so
the pass that inserts it is the only one that announces it; a crash in between
can lose the push, never the entry.

Triggers: an in-process waker after every local commit that changes an owner's
work (``store/work_live_invalidation.py``), and the reconciler in
``core/invariants/work_finish.py`` for anything a crash or another replica
left behind within ``FINISH_WINDOW``. Every pass reads the current database
state, so both run the same scan.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote, urlencode

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cognis import json_codec as json
from cognis.core.document_chat_policy import DOCUMENT_CHAT_KIND
from cognis.core.events import EventBus
from cognis.core.feedback.primitives import Actor, FeedbackError
from cognis.core.inbox import publish_notification, stage_notification
from cognis.core.rich_actions import RichActions, action_run_id, work_finish_actions
from cognis.core.work_cost import conversation_costs, task_costs
from cognis.models.rich_actions import ActionRunRequest
from cognis.models.task import (
    BOARD_ORIGIN_TYPES,
    conversation_run_usable,
    work_authorization_of,
    work_started_by_task,
)
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import (
    Agent,
    Conversation,
    DeliverableActionRun,
    DirectTurnRequestRow,
    InboxNotificationRow,
    ManagedConversationLink,
    Task,
)
from cognis.store.queries import get_deliverable_lineage_head

logger = logging.getLogger(__name__)

FINISH_WINDOW = timedelta(days=7)
# News: an older result is not announced any more.
NOTICE_WINDOW = timedelta(days=1)
RESULT_SUMMARY_LIMIT = 4000
WORK_ANCHOR_PREFIX = "work:"
# The task source a board start creates (core/rich_work.py).
BOARD_TASK_SOURCE = "deliverable_work"
_TASK_STATES = {"completed": "done", "failed": "failed", "cancelled": "cancelled"}
_TURN_STATES = {"completed": "done", "failed": "failed", "cancelled": "cancelled"}
# A turn's outcome when it handed over to its continuation (store/direct_turns.py).
CONTINUATION_HANDOFF_PHASE = "automatic_continuation_handoff"
_IDEMPOTENCY_KEY_LIMIT = 128
_WAKE_DEBOUNCE_SECONDS = 1.0
_HEAD_CACHE_LIMIT = 256


@dataclass(frozen=True, slots=True)
class WorkResult:
    """One result of one piece of board work and the inputs its finish action gets."""

    owner: str
    lineage_id: str
    work_id: str
    kind: Literal["task", "conversation"]
    verb: str
    key: str
    agent_id: str | None
    # ``<task status>:<attempt>``, turn ID or "closed": the result's identity within
    # its work. A retried task keeps its ID, so its attempt tells its results apart.
    result: str
    state: str
    summary: str | None
    deliverable_id: str | None
    finished_at: datetime
    title: str | None
    # The work's own title: for a person's request, the start of their words.
    work_title: str | None = None
    # Whose Usage attempts are the work's cost (core/work_cost.py): the task ID, or
    # the board conversation's conversation ID.
    usage_id: str = ""
    # False for a workflow's own results, before the person's first message to the work.
    by_person: bool = True

    @property
    def idempotency_key(self) -> str:
        """``finish:<work_id>:<result>``, hashed only when it exceeds the key limit."""
        key = f"finish:{self.work_id}:{self.result}"
        if len(key) <= _IDEMPOTENCY_KEY_LIMIT:
            return key
        return "finish:" + hashlib.sha256(key.encode()).hexdigest()

    def inputs(self) -> dict[str, Any]:
        """The finish action's inputs (shared contract)."""
        inputs: dict[str, Any] = {
            "work_id": self.work_id,
            "kind": self.kind,
            "key": self.key,
            "verb": self.verb,
            "state": self.state,
            "finished_at": self.finished_at.isoformat(),
        }
        if self.agent_id:
            inputs["agent_id"] = self.agent_id
        if self.work_title:
            inputs["work_title"] = self.work_title
        if self.summary:
            inputs["result_summary"] = self.summary[:RESULT_SUMMARY_LIMIT]
        if self.deliverable_id:
            inputs["deliverable_id"] = self.deliverable_id
        return inputs


def _anchor_verb_key(anchor: str | None) -> tuple[str, str] | None:
    """The verb and row key of a ``work:<verb>:<key>`` anchor."""
    if not anchor or not anchor.startswith(WORK_ANCHOR_PREFIX):
        return None
    verb, separator, key = anchor.removeprefix(WORK_ANCHOR_PREFIX).partition(":")
    return (verb, key) if separator and verb and key else None


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def task_result(task: Task) -> WorkResult | None:
    """A terminal board task's result; none while it runs."""
    parsed = _anchor_verb_key(task.origin_anchor)
    if (
        parsed is None
        or task.source_type != BOARD_TASK_SOURCE
        or task.origin_type not in BOARD_ORIGIN_TYPES
        or task.status not in _TASK_STATES
        or not task.source_ref
    ):
        return None
    verb, row_key = parsed
    data = task.result_data or {}
    state = _TASK_STATES[task.status]
    # The same reading as the work item's result and failure (core/work_items.py).
    summary = (
        _text(data.get("failure_reason")) or _text(data.get("error")) or _text(task.result_summary)
        if state == "failed"
        else _text(task.result_summary)
    )
    return WorkResult(
        owner=task.created_by,
        lineage_id=task.source_ref,
        work_id=f"task:{task.task_id}",
        kind="task",
        verb=verb,
        key=task.external_key or row_key,
        agent_id=task.agent_id,
        result=f"{task.status}:{task.attempt_number}",
        state=state,
        summary=summary,
        deliverable_id=_text(data.get("final_deliverable_id")),
        finished_at=_utc(task.completed_at) or _utc(task.updated_at) or datetime.now(UTC),
        title=task.external_title,
        work_title=_text(task.title),
        usage_id=task.task_id,
        by_person=not work_started_by_task(getattr(work_authorization_of(task), "by", None)),
    )


def link_results(
    link: ManagedConversationLink, lineage_id: str, turns: list[DirectTurnRequestRow]
) -> list[WorkResult]:
    """A board conversation's terminal turns and, once closed, its close.

    ``turns`` are the conversation's direct turn requests in admission order. A
    terminal turn is a result once the link settled it (``last_result_turn_id``)
    or a later turn was admitted, which happens only after settlement; the latest
    terminal turn before settlement waits so its summary is not lost. A turn that
    handed over to its automatic continuation is not a result: the continuation's
    end is.
    """
    parsed = _anchor_verb_key(link.origin_anchor)
    if parsed is None or link.origin_type not in BOARD_ORIGIN_TYPES:
        return []
    verb, row_key = parsed

    control = link.control_metadata or {}
    person_turn = control.get("person_turn_id")
    # ``turns`` are only recent ones: a person's first message no longer among them is older.
    by_person = not work_started_by_task(control.get("started_by")) or (
        person_turn is not None and all(turn.turn_id != person_turn for turn in turns)
    )

    def result(result: str, state: str, summary: str | None, at: datetime | None) -> WorkResult:
        return WorkResult(
            owner=link.user_email,
            lineage_id=lineage_id,
            work_id=f"conv:{link.link_id}",
            kind="conversation",
            verb=verb,
            key=link.external_key or row_key,
            agent_id=link.target_agent_id,
            result=result,
            state=state,
            summary=summary,
            deliverable_id=None,
            finished_at=_utc(at) or datetime.now(UTC),
            title=link.external_title,
            work_title=_text(link.title),
            usage_id=link.target_conversation_id,
            by_person=by_person,
        )

    found: list[WorkResult] = []
    for index, turn in enumerate(turns):
        by_person = by_person or turn.turn_id == person_turn
        if (
            turn.status not in _TURN_STATES
            or (turn.outcome or {}).get("phase") == CONTINUATION_HANDOFF_PHASE
        ):
            continue
        settled = link.last_result_turn_id == turn.turn_id and link.active_turn_id != turn.turn_id
        if not settled and index == len(turns) - 1 and conversation_run_usable(link):
            continue
        state = _TURN_STATES[turn.status]
        outcome = turn.outcome or {}
        if settled:
            summary = (
                _text(link.last_error) if state == "failed" else _text(link.last_result_summary)
            )
        else:
            summary = _text(outcome.get("error")) or _text(outcome.get("reason"))
        found.append(result(turn.turn_id, state, summary, turn.terminal_at or turn.updated_at))
    if link.conversation_state == "closed":
        # The same reading as the work item's state (core/work_items.py).
        cancelled = link.turn_state == "interrupted" or bool(control.get("cancelled_by_user"))
        state = "cancelled" if cancelled else "done"
        found.append(result("closed", state, None, link.closed_at or link.updated_at))
    return found


async def board_work_results(
    db: AsyncSession, *, since: datetime, owner: str | None = None
) -> list[WorkResult]:
    """Every result of board work changed since ``since`` (one owner's, or everyone's)."""
    tasks = select(Task).where(
        Task.source_type == BOARD_TASK_SOURCE,
        Task.origin_type.in_(BOARD_ORIGIN_TYPES),
        Task.origin_anchor.like(f"{WORK_ANCHOR_PREFIX}%"),
        Task.status.in_(tuple(_TASK_STATES)),
        Task.updated_at >= since,
    )
    links = select(ManagedConversationLink).where(
        ManagedConversationLink.origin_type.in_(BOARD_ORIGIN_TYPES),
        ManagedConversationLink.origin_anchor.like(f"{WORK_ANCHOR_PREFIX}%"),
        ManagedConversationLink.updated_at >= since,
    )
    if owner is not None:
        tasks = tasks.where(Task.created_by == owner)
        links = links.where(ManagedConversationLink.user_email == owner)
    found = [result for task in await db.scalars(tasks) if (result := task_result(task))]
    board_links = list(await db.scalars(links))
    if not board_links:
        return found
    # A board conversation's controller is the owner's chat on the document
    # (ManagedWork.start_from_board); its binding names the lineage.
    controllers = await db.scalars(
        select(Conversation).where(
            Conversation.conversation_id.in_(
                {link.controller_conversation_id for link in board_links}
            )
        )
    )
    lineages: dict[str, str] = {}
    for conversation in controllers:
        binding = (conversation.context_data or {}).get(DOCUMENT_CHAT_KIND)
        lineage = binding.get("lineage_id") if isinstance(binding, dict) else None
        if isinstance(lineage, str):
            lineages[conversation.conversation_id] = lineage
    turn_rows = await db.scalars(
        select(DirectTurnRequestRow)
        .where(
            DirectTurnRequestRow.conversation_id.in_(
                [link.target_conversation_id for link in board_links]
            ),
            DirectTurnRequestRow.status != "absorbed",
            DirectTurnRequestRow.updated_at >= since,
        )
        .order_by(DirectTurnRequestRow.admission_order)
    )
    turns: dict[str, list[DirectTurnRequestRow]] = {}
    for row in turn_rows:
        turns.setdefault(row.conversation_id, []).append(row)
    for link in board_links:
        lineage = lineages.get(link.controller_conversation_id)
        if lineage:
            found.extend(link_results(link, lineage, turns.get(link.target_conversation_id, [])))
    return found


@dataclass(frozen=True, slots=True)
class _Head:
    deliverable_id: str
    finish_by_verb: dict[str, set[str | None]]
    # Each finish action's declared inputs and their text length limit.
    inputs: dict[str, dict[str, int | None]]
    # What each verb is called in a notice.
    verb_names: dict[str, str]
    # Where the document lists finished work: the page, and the param that opens one.
    runs_page: str | None
    runs_param: str | None

    def work_href(self, lineage_id: str, work_id: str) -> str:
        """The document on its list of finished work, with this work open if it can."""
        params = {"params": json.dumps({self.runs_param: work_id})} if self.runs_param else {}
        return (
            f"/d/{quote(lineage_id, safe='')}"
            + (f"?{urlencode(params)}" if params else "")
            + (f"#{quote(self.runs_page, safe='')}" if self.runs_page else "")
        )


def _item_lists(payload: dict[str, Any]) -> Iterator[tuple[str | None, dict[str, Any]]]:
    """Every item list's declaration, with the ID of its page."""

    def visit(blocks: Any) -> Iterator[dict[str, Any]]:
        for block in blocks if isinstance(blocks, list) else []:
            if isinstance(block, dict):
                if block.get("type") == "data_table" and isinstance(block.get("item"), dict):
                    yield block["item"]
                for key in ("blocks", "children", "items"):
                    yield from visit(block.get(key))

    for page in payload.get("pages") or [payload]:
        for item in visit(page.get("blocks")):
            yield (page.get("id") if "pages" in payload else None), item


def _notice_id(result: WorkResult) -> str:
    identity = result.idempotency_key
    if result.kind == "task":
        # A retried task keeps its attempt number; ending again is news again.
        identity += f":{result.finished_at.isoformat()}"
    return "inbox_work_" + hashlib.sha256(identity.encode()).hexdigest()[:32]


class WorkFinishHooks:
    """Runs each board work result's ``on_finish`` action once and tells the person."""

    def __init__(self, *, actions: RichActions, event_bus: EventBus | None = None) -> None:
        self.actions = actions
        self.event_bus = event_bus
        self._heads: dict[str, _Head] = {}
        self._pending: set[str] = set()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        # Kept here: the live-work registry holds its callbacks weakly.
        self._waker: Callable[[dict[str, int]], None] = self._on_work_changed
        self._unregister: Callable[[], None] | None = None

    def start(self) -> None:
        """Handle every local commit that changes an owner's work."""
        from cognis.store.work_live_invalidation import register_live_work_waker

        if self._task is None:
            self._unregister = register_live_work_waker(self._waker)
            self._task = asyncio.create_task(self._drain(), name="work-finish-hooks")

    async def stop(self) -> None:
        """Stop the in-process trigger; the reconciler picks up what it left."""
        if self._unregister is not None:
            self._unregister()
            self._unregister = None
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def _on_work_changed(self, revisions: dict[str, int]) -> None:
        self._pending.update(revisions)
        self._wake.set()

    async def _drain(self) -> None:
        while True:
            await self._wake.wait()
            # Coalesce the commits of one settlement into one pass per owner.
            await asyncio.sleep(_WAKE_DEBOUNCE_SECONDS)
            self._wake.clear()
            owners, self._pending = sorted(self._pending), set()
            for owner in owners:
                try:
                    await self.finish(owner=owner)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("work finish pass failed", exc_info=True)

    async def finish(self, *, owner: str | None = None, since: datetime | None = None) -> int:
        """Run the finish action of every result that has none yet; returns the count."""
        cutoff = since or datetime.now(UTC) - FINISH_WINDOW
        async with self.actions.factory() as db:
            results = await board_work_results(db, since=cutoff, owner=owner)
        planned: list[tuple[WorkResult, str, _Head]] = []
        news: list[tuple[WorkResult, _Head]] = []
        news_since = datetime.now(UTC) - NOTICE_WINDOW
        for result in results:
            head = await self._head(result.lineage_id)
            # The anchor names the verb, not the list: run only when every list that
            # declares the verb finishes it with the same action.
            actions = head.finish_by_verb.get(result.verb, set()) if head else set()
            action = next(iter(actions)) if len(actions) == 1 else None
            # The person cancelled or closed the work: that is no news to them.
            if (
                head is not None
                and result.by_person
                and result.state in {"done", "failed"}
                and result.result != "closed"
                and result.finished_at >= news_since
            ):
                news.append((result, head))
            if head is None or action is None:
                if len(actions) > 1:
                    logger.warning(
                        "work finish skipped: lists declaring the verb finish differently",
                        extra={"extra_data": {"lineage_id": result.lineage_id}},
                    )
                continue
            planned.append((result, action, head))
        run_ids = [
            action_run_id(
                Actor.user(result.owner), result.lineage_id, action, result.idempotency_key
            )
            for result, action, _ in planned
        ]
        async with self.actions.factory() as db:
            done = {
                run_id: _utc(created_at)
                for run_id, created_at in await db.execute(
                    select(DeliverableActionRun.run_id, DeliverableActionRun.created_at).where(
                        DeliverableActionRun.run_id.in_(run_ids)
                    )
                )
            }
        # Announced before it is recorded: a result recorded already was announced, or
        # finished before results were announced at all. A retried task that ended again
        # shares its run with the earlier end.
        recorded = {
            result.idempotency_key
            for run_id, (result, _, _) in zip(run_ids, planned, strict=True)
            if (at := done.get(run_id)) and (result.kind != "task" or at >= result.finished_at)
        }
        await self._announce(
            [(result, head) for result, head in news if result.idempotency_key not in recorded]
        )
        submitted = 0
        for run_id, (result, action, head) in zip(run_ids, planned, strict=True):
            if run_id not in done and await self._submit(result, action, head):
                submitted += 1
        return submitted

    async def _announce(self, news: list[tuple[WorkResult, _Head]]) -> None:
        """One inbox entry per result: what was done, on which item, by whom; no content."""
        if not news:
            return
        async with self.actions.factory() as db:
            known = set(
                await db.scalars(
                    select(InboxNotificationRow.notification_id).where(
                        InboxNotificationRow.notification_id.in_(
                            [_notice_id(result) for result, _ in news]
                        )
                    )
                )
            )
            agents = {
                agent_id: display_name or name
                for agent_id, display_name, name in await db.execute(
                    select(Agent.agent_id, Agent.display_name, Agent.name).where(
                        Agent.agent_id.in_({result.agent_id for result, _ in news})
                    )
                )
            }
        for result, head in news:
            if _notice_id(result) in known:
                continue
            outcome = "failed" if result.state == "failed" else "finished"
            async with self.actions.factory() as db:
                row = stage_notification(
                    db,
                    user_email=result.owner,
                    kind=f"work.{result.state}",
                    title=f"{head.verb_names.get(result.verb, 'Work')} {outcome}",
                    body=" · ".join(
                        part for part in (result.title, agents.get(result.agent_id)) if part
                    ),
                    href=head.work_href(result.lineage_id, result.work_id),
                )
                row.notification_id = _notice_id(result)
                try:
                    await db.commit()
                except IntegrityError:
                    # Another replica announced it.
                    continue
            await publish_notification(self.event_bus, row)

    async def _head(self, lineage_id: str) -> _Head | None:
        """The lineage head and its finish actions; cached per immutable revision."""
        async with self.actions.factory() as db:
            head = await get_deliverable_lineage_head(db, lineage_id)
        if head is None:
            return None
        cached = self._heads.get(lineage_id)
        if cached is not None and cached.deliverable_id == head.deliverable_id:
            return cached
        await hydrate_deliverable_payload(head, self.actions.store)
        payload = head.rich_payload or {}
        finish = work_finish_actions(payload)
        declared = payload.get("actions")
        inputs: dict[str, dict[str, int | None]] = {}
        for name in {action for actions in finish.values() for action in actions if action}:
            definition = declared.get(name) if isinstance(declared, dict) else None
            fields = definition.get("inputs") if isinstance(definition, dict) else None
            inputs[name] = {
                field: spec.get("max_length") if isinstance(spec, dict) else None
                for field, spec in (fields if isinstance(fields, dict) else {}).items()
            }
        verb_names: dict[str, str] = {}
        runs_page = runs_param = None
        for page, item in _item_lists(payload):
            for verb in (item.get("work") or {}).get("verbs") or []:
                verb_names.setdefault(
                    verb["id"], "Request" if verb.get("request") else verb["label"]
                )
            if item.get("run"):
                # The last such list: an earlier page may show only what is unread.
                runs_page, runs_param = page, (item.get("detail") or {}).get("param")
        if len(self._heads) >= _HEAD_CACHE_LIMIT:
            self._heads.clear()
        found = _Head(head.deliverable_id, finish, inputs, verb_names, runs_page, runs_param)
        self._heads[lineage_id] = found
        return found

    async def _submit(self, result: WorkResult, action: str, head: _Head) -> bool:
        declared = head.inputs.get(action, {})
        # The action gets the inputs it declares, each within its declared length.
        inputs = {
            name: value[: declared[name] or len(value)] if isinstance(value, str) else value
            for name, value in result.inputs().items()
            if name in declared
        }
        if "cost_usd" in declared:
            # Optional (work-board-v2 §9): the estimate so far; null, never 0, when any
            # usage is unpriced or not valued yet (an empty optional number is null).
            async with self.actions.factory() as db:
                costs = await (task_costs if result.kind == "task" else conversation_costs)(
                    db, [result.usage_id]
                )
            inputs["cost_usd"] = costs.get(result.usage_id)
        log = {
            "work_id": result.work_id,
            "result": result.result,
            "lineage_id": result.lineage_id,
            "action": action,
        }
        owner = Actor.user(result.owner)
        try:
            subject_id = await self.actions.subject(owner, result.lineage_id)
            await self.actions.run(
                owner,
                subject_id,
                head.deliverable_id,
                action,
                ActionRunRequest(
                    inputs=inputs,
                    idempotency_key=result.idempotency_key,
                    item_label=(result.title or result.key)[:200],
                ),
                work_finish=True,
            )
        except FeedbackError as exc:
            # The document moved on, the owner lost access, or the action is rate
            # limited: a later pass tries again from the state then.
            logger.info(
                "work finish not run",
                extra={"extra_data": {**log, "status": exc.status, "code": exc.code}},
            )
            return False
        logger.info("work finish run", extra={"extra_data": log})
        return True
