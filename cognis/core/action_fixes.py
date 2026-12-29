"""Asking a document's agent to fix an action run that failed.

The request is a comment at the action's block (one thread per failed run, creation key
``action-fix:<run_id>``). The document owner's request is sent as a feedback submission to a
conversation of the document's agent, with the run reference in the message; the agent answers
in the thread with ``comment_reply``. Anyone else only comments, and the owner decides.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cognis.core.feedback.primitives import Actor, FeedbackError
from cognis.core.feedback.rich_tables import authored_block_paths
from cognis.core.feedback.submissions import DispatchCommand
from cognis.core.rich_actions import RichActions
from cognis.models import feedback as dto
from cognis.models.rich_actions import ActionFix, ActionRunResponse
from cognis.store import feedback_models as rows
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import Agent
from cognis.store.queries import get_agent_direct_conversation

_STANDALONE = dto.StandaloneFeedbackContext(kind="standalone")


def fix_key(run_id: str) -> str:
    """The creation key of the failed run's thread and of its submission."""

    return f"action-fix:{run_id}"


def action_locator(payload: dict[str, Any], action: str) -> dto.FeedbackLocator:
    """The block that shows the action's button, or the whole document when none does."""

    def runs(value: Any) -> bool:
        return isinstance(value, dict) and value.get("run") == action

    paths = sorted(authored_block_paths(payload), key=lambda path: (len(path), path))
    ids: dict[str, int] = {}
    for path in paths:
        block_id = _at(payload, path).get("id")
        if isinstance(block_id, str) and block_id:
            ids[block_id] = ids.get(block_id, 0) + 1
    for path in paths:
        block = _at(payload, path)
        items = block.get("items") if isinstance(block.get("items"), list) else []
        row_actions = block.get("row_actions") if isinstance(block.get("row_actions"), list) else []
        if (
            runs(block)
            or runs(block.get("row_action"))
            or any(runs(item) for item in [*items, *row_actions])
        ):
            semantic = isinstance(block.get("id"), str) and ids.get(block["id"]) == 1
            return dto.RichLocator(
                kind="rich",
                block_id=block["id"] if semantic else path,
                identity="semantic" if semantic else "revision_local",
                field_path=[],
            )
    return dto.WholeLocator(kind="whole")


def _at(payload: dict[str, Any], path: str) -> Any:
    value: Any = payload
    for key in path.split("/")[1:]:
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


class ActionFixes:
    """The owner of fix requests for failed document action runs."""

    def __init__(self, actions: RichActions) -> None:
        self.actions = actions
        self.feedback = actions.feedback
        self.factory = actions.factory

    async def _failed(
        self, actor: Actor, subject_id: str, run_id: str
    ) -> tuple[Any, Any, ActionRunResponse, bool]:
        subject, head, _, _ = await self.actions.read(actor, subject_id)
        await hydrate_deliverable_payload(head, self.actions.store)
        run = await self.actions.get(actor, subject_id, run_id)
        if run.status not in {"failed", "cancelled"} or run.error_source == "document":
            raise FeedbackError(409, "not_a_failure", "Only a failed run can go to the agent")
        owner = actor.share_id is None and actor.user_email == subject.owner_email
        return subject, head, run, owner

    async def state(self, actor: Actor, subject_id: str, run_id: str) -> ActionFix:
        """Where the request about this failed run stands, for this person."""

        subject, head, _, owner = await self._failed(actor, subject_id, run_id)
        return await self._state(actor, subject, head, run_id, owner)

    async def request(self, actor: Actor, subject_id: str, run_id: str, body: str) -> ActionFix:
        """Comment at the action and, for the owner, send it to the agent; repeats reuse both."""

        subject, head, run, owner = await self._failed(actor, subject_id, run_id)
        key = fix_key(run_id)
        thread = await self._thread(actor, key)
        if thread is None:
            resolved = await self.feedback.sources.resolve(
                actor,
                dto.ResolveSourceRequest(
                    source=dto.DocumentSourceRef(kind="document", content_ref=head.deliverable_id),
                    context=_STANDALONE,
                ),
            )
            created = await self.feedback.threads.create(
                actor,
                dto.ThreadCreateRequest(
                    creation_key=key,
                    context=_STANDALONE,
                    body=body,
                    anchor=dto.AnchorInput(
                        source_token=resolved.source_token,
                        content_digest=resolved.content_digest,
                        locator=action_locator(head.rich_payload or {}, run.action),
                    ),
                ),
            )
            thread_id = created.thread_id
        else:
            thread_id = thread.thread_id
        if owner and await self._receipt(actor, key) is None:
            detail = await self.feedback.threads.thread(actor, thread_id)
            first = detail.entries[0]
            destination = await self._destination(actor, subject, head)
            preflight = await self.feedback.submissions.preflight(
                actor,
                dto.FeedbackPreflightRequest(
                    context=_STANDALONE,
                    selection=[
                        dto.SelectedVersion(
                            entry_version_id=first.entry_version_id,
                            expected_entry_version=first.version,
                        )
                    ],
                    overall_message=self._reference(head, run),
                    destination=destination,
                ),
            )
            try:
                row = await self.feedback.submissions.prepare(
                    actor,
                    dto.IncludedFeedback(
                        creation_key=key,
                        preflight_id=preflight.preflight_id,
                        manifest_hash=preflight.manifest_hash,
                    ),
                    DispatchCommand(),
                    standalone=True,
                )
                await self.feedback.submissions.dispatch(actor, row.submission_id)
            except (FeedbackError, IntegrityError):
                # A concurrent tap prepared the same creation key first: its submission is ours.
                if await self._receipt(actor, key) is None:
                    raise
        return await self._state(actor, subject, head, run_id, owner)

    @staticmethod
    def _reference(head: Any, run: ActionRunResponse) -> str:
        label = (head.rich_payload or {}).get("actions", {}).get(run.action, {}).get("label")
        parts = [
            f"The document action “{label or run.action}” did not go through and the person "
            f"asks you to fix it. Action run {run.run_id} in document {head.deliverable_id}"
        ]
        if run.task_id:
            parts.append(f", task {run.task_id}")
        return "".join(parts) + "."

    async def _thread(self, actor: Actor, key: str) -> rows.FeedbackThreadRow | None:
        async with self.factory() as db:
            thread: rows.FeedbackThreadRow | None = await db.scalar(
                select(rows.FeedbackThreadRow).where(
                    rows.FeedbackThreadRow.author_id == actor.identity,
                    rows.FeedbackThreadRow.creation_key == key,
                )
            )
        return thread

    async def _receipt(self, actor: Actor, key: str) -> dto.SubmissionReceipt | None:
        try:
            return await self.feedback.submissions.by_creation_key(actor, key)
        except FeedbackError as error:
            if error.status != 404:
                raise
            return None

    async def _destination(
        self, actor: Actor, subject: Any, head: Any
    ) -> dto.ConversationDestination | dto.NewFollowupDestination:
        """The conversation that made the document or already discussed it, else the agent's
        main chat; a new conversation only when the agent has neither."""

        response = await self.feedback.submissions.destinations(
            actor, dto.DestinationRequest(context=_STANDALONE, subject_ids=[subject.subject_id])
        )
        options = sorted(response.options, key=lambda option: not option.recommended)
        for option in options:
            if option.available and isinstance(option.destination, dto.ConversationDestination):
                return option.destination
        if head.owner_agent_id is None:
            raise FeedbackError(409, "no_agent", "This document has no agent to ask")
        async with self.factory() as db:
            main = await get_agent_direct_conversation(db, actor.identity, head.owner_agent_id)
        if main is not None:
            return dto.ConversationDestination(
                kind="existing_followup", conversation_id=main.conversation_id
            )
        return dto.NewFollowupDestination(
            kind="new_followup",
            agent_id=head.owner_agent_id,
            project_id=head.project_id,
            title=(head.title or "Document")[:200],
        )

    async def _state(
        self, actor: Actor, subject: Any, head: Any, run_id: str, owner: bool
    ) -> ActionFix:
        key = fix_key(run_id)
        thread = await self._thread(actor, key)
        receipt = await self._receipt(actor, key) if owner else None
        if receipt is not None:
            admission = receipt.admission
            conversation_id = (
                admission.conversation_id
                if isinstance(admission, dto.ConversationAdmissionLink)
                else None
            )
            turn_id = (
                admission.turn_id if isinstance(admission, dto.ConversationAdmissionLink) else None
            )
        else:
            turn_id = None
            conversation_id = None
            if owner:
                destination = await self._destination(actor, subject, head)
                if isinstance(destination, dto.ConversationDestination):
                    conversation_id = destination.conversation_id
        async with self.factory() as db:
            agent = await db.get(Agent, head.owner_agent_id) if head.owner_agent_id else None
        fix = ActionFix(
            state="none",
            agent_name=(agent.display_name or agent.name) if agent else None,
            can_send=owner,
            conversation_id=conversation_id,
            turn_id=turn_id,
            thread_id=thread.thread_id if thread else None,
        )
        if thread is None:
            return fix
        if not owner:
            return fix.model_copy(update={"state": "awaiting_owner"})
        if receipt is None:
            return fix
        async with self.factory() as db:
            last = await db.scalar(
                select(rows.FeedbackEntryRow.author_kind)
                .where(rows.FeedbackEntryRow.thread_id == thread.thread_id)
                .order_by(rows.FeedbackEntryRow.created_at.desc())
                .limit(1)
            )
            current = await db.get(rows.FeedbackThreadRow, thread.thread_id)
        if last == "agent":
            state = "waiting" if current is not None and current.state == "open" else "replied"
        elif receipt.work == "waiting_for_input":
            state = "waiting"
        elif receipt.delivery == "rejected" or receipt.work in {"failed", "cancelled"}:
            state = "failed"
        elif receipt.work == "completed":
            state = "replied"
        else:
            state = "working"
        return fix.model_copy(update={"state": state})
