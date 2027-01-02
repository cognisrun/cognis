"""Resolve exact content and independently enforce feedback/content capabilities."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.artifacts.store import ArtifactStore
from cognis.core.document_producer import own_document_producer
from cognis.core.federation.access import FederatedAccess, GrantAccess
from cognis.core.feedback.diff_anchors import validate_diff_lines
from cognis.core.feedback.primitives import (
    Actor,
    FeedbackError,
    Tokens,
    aware,
    digest,
    encode,
    identifier,
    source_actor,
)
from cognis.core.project_access import (
    can_read_conversation,
    resolve_project_role_by_id,
    role_satisfies,
)
from cognis.models import feedback as dto
from cognis.models.rich_quiz import outside_reader_payload
from cognis.store import feedback_models as rows
from cognis.store.content_liveness import artifact_row_is_live, deliverable_row_is_readable
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.document_locks import hold_content
from cognis.store.document_people import direct_grant, person_may_read_document
from cognis.store.models import ArtifactRecordRow, Conversation, DeliverableRow, Session, StepRun
from cognis.store.queries import (
    get_artifact_lineage_head,
    get_deliverable_lineage_head,
    list_artifact_lineage,
    list_deliverable_lineage,
)

SOURCE_ADAPTER: TypeAdapter[dto.FeedbackSourceRef] = TypeAdapter(dto.FeedbackSourceRef)
CONTEXT_ADAPTER: TypeAdapter[dto.FeedbackContext] = TypeAdapter(dto.FeedbackContext)


def canonical_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def utf16_slice(text: str, start: int, end: int) -> str:
    try:
        return text.encode("utf-16-le")[start * 2 : end * 2].decode("utf-16-le")
    except UnicodeDecodeError as exc:
        raise FeedbackError(422, "invalid_anchor", "Selection splits a Unicode character") from exc


def describe_text(text: str) -> dto.CanonicalText:
    length = utf16_length(text)
    return dto.CanonicalText(
        text_digest=digest(text.encode()), length=length, available_ranges=[(0, length)]
    )


def rich_text(value: Any) -> str:
    """Version-one deterministic traversal; offsets never refer to pretty-printed JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(rich_text(item) for item in value)
    if isinstance(value, dict):
        # Quiz solutions are not reader text or comment anchors.
        if value.get("type") == "quiz" and isinstance(value.get("questions"), list):
            value = {
                **value,
                "questions": [
                    {k: v for k, v in q.items() if k not in ("solution", "solution64")}
                    for q in value["questions"]
                    if isinstance(q, dict)
                ],
            }
        return "\n".join(rich_text(value[key]) for key in sorted(value))
    return ""


@dataclass
class SourceEvidence:
    """Authorized bytes and metadata from the canonical source owner."""

    source: dto.FeedbackSourceRef
    owner_email: str
    project_id: str | None
    data: bytes
    format: str
    title: str | None
    text: str | None = None
    lineage_id: str | None = None
    revision: int | None = None
    latest_content_ref: str | None = None
    availability: str = "available"
    locator_kinds: list[str] = field(default_factory=lambda: ["whole"])
    rich_payload: dict[str, Any] | None = None
    producer_conversation_id: str | None = None
    producer_agent_id: str | None = None
    task_id: str | None = None
    step_name: str | None = None
    mime_type: str | None = None

    @property
    def content_digest(self) -> str:
        return digest(self.data)

    def for_outside_reader(self) -> SourceEvidence:
        """The same revision as somebody outside its project may read it.

        ``data`` stays as it is stored, because its digest identifies the revision. It must
        not be sent. Text that the page shows is unchanged, and so are digests of it.
        """
        if not self.rich_payload:
            return self
        shown = outside_reader_payload(self.rich_payload)
        return replace(self, rich_payload=shown, text=canonical_text(rich_text(shown)))


SharedRow = DeliverableRow | ArtifactRecordRow


def document_ref(row: SharedRow) -> str:
    """Return the ID that names this one revision."""
    return row.deliverable_id if isinstance(row, DeliverableRow) else row.artifact_id


EventLoader = Callable[[str, dto.FeedbackSourceRef], Awaitable[SourceEvidence]]


class Sources:
    """Content access is checked separately from every feedback permission."""

    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        store: ArtifactStore,
        tokens: Tokens,
        event_loader: EventLoader,
        grants: GrantAccess | None = None,
    ) -> None:
        """Without ``grants``, people on other instances are refused."""
        self.factory = factory
        self.store = store
        self.tokens = tokens
        self.event_loader = event_loader
        self.grants = grants

    async def context(self, db: AsyncSession, actor: Actor, context: dto.FeedbackContext) -> None:
        if context.kind == "chat":
            conversation = await db.get(Conversation, context.conversation_id)
            if (
                actor.user_email is None
                or conversation is None
                or conversation.user_email != actor.user_email
                or conversation.status in {"deleted", "archived"}
            ):
                raise FeedbackError(404, "not_found", "Originating conversation is unavailable")

    async def content_access(
        self, db: AsyncSession, subject: rows.FeedbackSubjectRow, email: str
    ) -> bool:
        source = SOURCE_ADAPTER.validate_python(subject.source)
        if source.kind == "document":
            return await self.document_access(db, email, source.content_ref)
        session = await db.get(Session, source.source_event.session_id)
        if session is None:
            return False
        conversation = await db.get(Conversation, session.conversation_id)
        return bool(
            conversation
            and conversation.status != "deleted"
            and await can_read_conversation(db, conversation, email)
        )

    async def current_project_id(
        self, db: AsyncSession, subject: rows.FeedbackSubjectRow
    ) -> str | None:
        """Return the project that holds the content now.

        ``subject.project_id`` is only what it was when the subject was created.
        """
        source = SOURCE_ADAPTER.validate_python(subject.source)
        if source.kind == "document":
            lineage = subject.lineage_id or source.content_ref
            head: SharedRow | None = (
                await get_deliverable_lineage_head(db, lineage)
                if source.content_ref.startswith("dlv_")
                else await get_artifact_lineage_head(db, lineage)
            )
            return head.project_id if head else None
        session = await db.get(Session, source.source_event.session_id)
        conversation = await db.get(Conversation, session.conversation_id) if session else None
        return conversation.project_id if conversation else None

    async def authorize(
        self,
        db: AsyncSession,
        actor: Actor,
        subject_id: str,
        capability: str = "read",
    ) -> tuple[rows.FeedbackSubjectRow, dto.FeedbackCapabilities]:
        subject = await db.get(rows.FeedbackSubjectRow, subject_id)
        if subject is None:
            raise FeedbackError(404, "not_found", "Feedback source is unavailable")
        if actor.share_id:
            from cognis.core.packages.privacy import public_ref_allowed

            share = await db.get(rows.FeedbackShareRow, actor.share_id)
            if (
                share is None
                or share.subject_id != subject_id
                or share.revoked
                or share.source != subject.source
                or share.content_digest != subject.content_digest
                or aware(share.expires_at) <= datetime.now(UTC)
                or not await public_ref_allowed(db, subject.source["content_ref"])
                or not await self.content_access(db, subject, share.owner_email)
            ):
                raise FeedbackError(404, "not_found", "Comment share is unavailable")
            # A guest acts only while its session is live, including for work admitted
            # earlier on its behalf (a document chat turn) that no longer presents a token.
            guest = (
                await db.get(rows.FeedbackGuestSessionRow, actor.guest_session_id)
                if actor.guest_session_id
                else None
            )
            joined = (
                guest is not None
                and guest.share_id == share.share_id
                and not guest.revoked
                and aware(guest.expires_at) > datetime.now(UTC)
            )
            caps = dto.FeedbackCapabilities(
                read=True,
                comment=share.allow_comments and joined,
                act=share.allow_actions and joined,
            )
        elif actor.federated_principal_id:
            if subject.source.get("kind") != "document":
                raise FeedbackError(404, "not_found", "Document is unavailable")
            federated, row = await self._shared(db, actor, subject.source["content_ref"])
            if (subject.owner_email, subject.lineage_id) != (
                row.owner_email,
                federated.resource.resource_id,
            ):
                raise FeedbackError(404, "not_found", "Document is unavailable")
            caps = dto.FeedbackCapabilities(
                read=True,
                comment="comment" in federated.capabilities,
                act="act" in federated.capabilities,
            )
        elif actor.user_email and await self.content_access(db, subject, actor.user_email):
            if subject.owner_email == actor.user_email:
                caps = dto.FeedbackCapabilities(
                    read=True, comment=True, act=True, moderate=True, dispatch=True, disclose=True
                )
            else:
                grant = await db.get(rows.FeedbackGrantRow, (subject.subject_id, actor.user_email))
                source = SOURCE_ADAPTER.validate_python(subject.source)
                shared_comment = False
                shared_action = False
                if source.kind == "document":
                    model = (
                        DeliverableRow
                        if source.content_ref.startswith("dlv_")
                        else ArtifactRecordRow
                    )
                    document = await db.get(model, source.content_ref)
                    access = (
                        await direct_grant(db, document, actor.user_email) if document else None
                    )
                    shared_comment = bool(access and access.allow_comments)
                    shared_action = bool(access and access.allow_actions)
                project, membership = await resolve_project_role_by_id(
                    db, await self.current_project_id(db, subject), actor.user_email
                )
                # Membership that can use an active project writes; a viewer only reads.
                writes = (
                    project is not None
                    and project.status == "active"
                    and role_satisfies(membership.role, "use")
                )
                # Where a member may send is limited by Submissions._require_sender_scope.
                sends = writes and source.kind == "document"
                caps = dto.FeedbackCapabilities.model_validate(
                    grant.capabilities
                    if grant
                    else {
                        "read": True,
                        "comment": writes or shared_comment,
                        "act": writes or shared_action,
                        "dispatch": sends,
                        "disclose": sends,
                    }
                )
                # No explicit grant lets a non-owner send beyond what membership allows.
                caps = caps.model_copy(
                    update={
                        "dispatch": caps.dispatch and sends,
                        "disclose": caps.disclose and sends,
                    }
                )
        else:
            raise FeedbackError(404, "not_found", "Feedback source is unavailable")
        if not getattr(caps, capability, False):
            raise FeedbackError(403, "feedback_forbidden", "Feedback operation is not permitted")
        return subject, caps

    async def federated_access(self, db: AsyncSession, actor: Actor) -> FederatedAccess | None:
        """Ask the one predicate whether a person on another instance may use a document now.

        Their grant is for the document, or for a project that shows it to them.
        """
        if (
            self.grants is None
            or actor.federated_principal_id is None
            or actor.federation_grant_id is None
        ):
            return None
        from cognis.core.federation.projects import document_access, split_reference

        grant_id, document = split_reference(actor.federation_grant_id)
        access = await self.grants.authorize_person(db, actor.federated_principal_id, grant_id)
        return await document_access(db, access, document)

    async def shared_document(
        self, db: AsyncSession, actor: Actor, revision: str | None = None
    ) -> SharedRow:
        """Return what a federated reader sees: the current revision, or an older one by its ID.

        A grant is for the document. It opens the revisions that a person here with a grant for
        it can open, which are those of the owner who gave it. One of a project opens those that
        its members here can open.
        """
        return (await self._shared(db, actor, revision))[1]

    async def _shared(
        self, db: AsyncSession, actor: Actor, revision: str | None
    ) -> tuple[FederatedAccess, SharedRow]:
        """Return a revision, or the current one, and what the reader may do with it."""
        from cognis.core.federation.projects import revision_access

        access = await self.federated_access(db, actor)
        if access is None:
            raise FeedbackError(404, "not_found", "Document is unavailable")
        lineage = access.resource.resource_id
        row: SharedRow | None
        if access.resource.document_kind == "deliverable":
            row = (
                await db.get(DeliverableRow, revision)
                if revision
                else await get_deliverable_lineage_head(db, lineage)
            )
        else:
            row = (
                await db.get(ArtifactRecordRow, revision)
                if revision
                else await get_artifact_lineage_head(db, lineage)
            )
        if (
            row is None
            or (row.lineage_id or document_ref(row)) != lineage
            or row.owner_email != access.owner_email
            or not await self.document_access(db, access.owner_email, document_ref(row))
            or (access := await revision_access(db, access, row)) is None
        ):
            raise FeedbackError(404, "not_found", "Document is unavailable")
        return access, row

    async def member_identity(self, actor: Actor, content_ref: str) -> str | None:
        """Return who a federated reader is in the document's project, or None outside of it.

        A grant for the document alone does not make its reader one of the project's people.
        Neither does a chat of the project that shows a document from elsewhere.
        """
        async with self.factory() as db:
            access, _ = await self._shared(db, actor, content_ref)
        return actor.identity if access.project_id is not None and access.capabilities else None

    async def shared_revisions(self, actor: Actor) -> list[SharedRow]:
        """List the revisions that a federated reader can open, the newest first."""
        from cognis.core.federation.projects import revision_access

        async with self.factory() as db:
            access, head = await self._shared(db, actor, None)
            lineage = access.resource.resource_id
            listed: Sequence[SharedRow] = (
                await list_deliverable_lineage(db, lineage)
                if isinstance(head, DeliverableRow)
                else await list_artifact_lineage(db, lineage)
            )
            return [
                row
                for row in listed
                if row.owner_email == access.owner_email
                and await self.document_access(db, access.owner_email, document_ref(row))
                and await revision_access(db, access, row) is not None
            ]

    async def shared_revision(
        self, actor: Actor, revision: str | None = None
    ) -> tuple[str, dto.DocumentSourceRef]:
        """Return the comment subject and reference of what a federated reader sees.

        The subject is created when somebody reads this revision for the first time.
        """
        async with self.factory() as db:
            ref = document_ref(await self.shared_document(db, actor, revision))
            source = dto.DocumentSourceRef(kind="document", content_ref=ref)
            subject_id = await db.scalar(
                select(rows.FeedbackSubjectRow.subject_id).where(
                    rows.FeedbackSubjectRow.source_key
                    == digest(encode(source.model_dump(mode="json")))
                )
            )
        if subject_id is None:
            resolved = await self.resolve(
                actor,
                dto.ResolveSourceRequest(
                    source=source, context=dto.StandaloneFeedbackContext(kind="standalone")
                ),
            )
            subject_id = resolved.subject_id
        return subject_id, source

    async def document_access(self, db: AsyncSession, email: str, content_ref: str) -> bool:
        """Authorize exact document metadata without loading its private bytes."""
        if content_ref.startswith("dlv_"):
            document = await db.get(DeliverableRow, content_ref)
            # Exact reads include historical states; only lineage heads must be live.
            return bool(
                document
                and deliverable_row_is_readable(document)
                and (await person_may_read_document(db, document, email))
            )
        artifact = await db.get(ArtifactRecordRow, content_ref)
        return bool(
            artifact
            and artifact_row_is_live(artifact)
            and (artifact.expires_at is None or aware(artifact.expires_at) > datetime.now(UTC))
            and (await person_may_read_document(db, artifact, email))
        )

    async def rich_document(
        self, actor: Actor, subject_id: str, operation: str = "read"
    ) -> tuple[rows.FeedbackSubjectRow, DeliverableRow, dto.FeedbackCapabilities]:
        """Resolve an authorized Rich head without holding a transaction over payload I/O."""
        async with self.factory() as db:
            subject, caps = await self.authorize(db, actor, subject_id, operation)
            if subject.source.get("kind") != "document" or subject.lineage_id is None:
                raise FeedbackError(404, "not_found", "Rich document is unavailable")
            head = await get_deliverable_lineage_head(db, subject.lineage_id)
        if head is None:
            raise FeedbackError(404, "not_found", "Rich document is unavailable")
        await hydrate_deliverable_payload(head, self.store)
        if head.format != "rich" or not isinstance(head.rich_payload, dict):
            raise FeedbackError(404, "not_found", "Rich document is unavailable")
        return subject, head, caps

    async def document(self, email: str, source: dto.DocumentSourceRef) -> SourceEvidence:
        async with self.factory() as db:
            if source.content_ref.startswith("dlv_"):
                document = await db.get(DeliverableRow, source.content_ref)
                if (
                    document is None
                    or not document.owner_email
                    or not await self.document_access(db, email, source.content_ref)
                ):
                    raise FeedbackError(404, "not_found", "Document is unavailable")
                head = await get_deliverable_lineage_head(
                    db, document.lineage_id or document.deliverable_id
                )
                latest = head.deliverable_id if head is not None else None
                step = None
                if document.step_run_id:
                    step = await db.get(StepRun, document.step_run_id)
                artifact = None
            else:
                artifact = await db.get(ArtifactRecordRow, source.content_ref)
                if (
                    artifact is None
                    or not artifact_row_is_live(artifact)
                    or artifact.namespace == "feedback"
                    or (artifact.expires_at and aware(artifact.expires_at) <= datetime.now(UTC))
                    or not artifact.owner_email
                    or not (await person_may_read_document(db, artifact, email))
                ):
                    raise FeedbackError(404, "not_found", "Document is unavailable")
                artifact_head = await get_artifact_lineage_head(
                    db, artifact.lineage_id or artifact.artifact_id
                )
                latest = artifact_head.artifact_id if artifact_head is not None else None
                document, step = None, None
                if artifact.session_id:
                    step = await db.scalar(
                        select(StepRun).where(StepRun.session_id == artifact.session_id)
                    )
        # Never hold metadata transactions over payload I/O.
        text: str | None
        if document is not None:
            await hydrate_deliverable_payload(document, self.store)
            rich = document.rich_payload
            data = encode(
                {"format": document.format, "content": document.content, "rich_payload": rich}
            )
            text = canonical_text(rich_text(rich) if rich else document.content)
            return SourceEvidence(
                source=source,
                owner_email=document.owner_email or email,
                project_id=document.project_id,
                data=data,
                format=document.format,
                title=document.title,
                text=text,
                lineage_id=document.lineage_id or document.deliverable_id,
                revision=document.revision,
                latest_content_ref=latest or document.deliverable_id,
                locator_kinds=["whole", "rich", "text"] if rich else ["whole", "text"],
                rich_payload=rich,
                producer_conversation_id=document.conversation_id,
                producer_agent_id=document.owner_agent_id,
                task_id=step.task_id if step else None,
                step_name=step.step_name if step else None,
            )
        assert artifact is not None
        if artifact.size_bytes > 50 * 1024 * 1024:
            raise FeedbackError(413, "source_too_large", "Source exceeds the feedback byte limit")
        try:
            data, mime = await self.store.async_load(
                artifact.namespace, artifact.object_id, artifact.filename
            )
        except FileNotFoundError as exc:
            raise FeedbackError(410, "source_unavailable", "Source bytes are unavailable") from exc
        if len(data) > 50 * 1024 * 1024:
            raise FeedbackError(413, "source_too_large", "Source exceeds the feedback byte limit")
        mime = mime.split(";")[0]
        if mime.startswith("image/"):
            format_, kinds, text = "image", ["whole", "image"], None
        elif mime == "application/pdf":
            format_, kinds, text = "pdf", ["whole", "pdf"], None
        elif mime == "text/html" or artifact.filename.lower().endswith((".html", ".htm")):
            format_, kinds, text = "html", ["whole", "html"], None
        else:
            try:
                text = canonical_text(data.decode("utf-8"))
                format_, kinds = "text", ["whole", "text"]
            except UnicodeDecodeError:
                text, format_, kinds = None, "binary", ["whole"]
        return SourceEvidence(
            source=source,
            owner_email=artifact.owner_email or email,
            project_id=artifact.project_id,
            data=data,
            format=format_,
            title=artifact.filename,
            mime_type=mime,
            text=text,
            lineage_id=artifact.lineage_id or artifact.artifact_id,
            revision=artifact.revision,
            latest_content_ref=latest or artifact.artifact_id,
            locator_kinds=kinds,
            producer_conversation_id=artifact.conversation_id,
            producer_agent_id=artifact.owner_agent_id,
            task_id=step.task_id if step else None,
            step_name=step.step_name if step else None,
        )

    async def load(self, email: str, source: dto.FeedbackSourceRef) -> SourceEvidence:
        if source.kind == "document":
            return await self.document(email, source)
        return await self.event_loader(email, source)

    async def resolve(
        self, actor: Actor, request: dto.ResolveSourceRequest
    ) -> dto.ResolvedFeedbackSource:
        if actor.share_id:
            if request.context.kind != "standalone":
                raise FeedbackError(404, "not_found", "Public feedback requires standalone context")
            async with self.factory() as db:
                share = await db.get(rows.FeedbackShareRow, actor.share_id)
                if share is None:
                    raise FeedbackError(404, "not_found", "Comment share is unavailable")
                public_subject, caps = await self.authorize(db, actor, share.subject_id)
                if public_subject.source != request.source.model_dump(mode="json"):
                    raise FeedbackError(
                        404, "not_found", "Only the exact shared document is available"
                    )
            evidence = await self.load(public_subject.owner_email, request.source)
            if evidence.content_digest != share.content_digest:
                raise FeedbackError(410, "source_unavailable", "Exact shared source is unavailable")
            return self.descriptor(actor, request.context, public_subject, evidence, caps)
        if actor.federated_principal_id:
            if request.context.kind != "standalone":
                raise FeedbackError(404, "not_found", "Shared documents have no other context")
            if request.source.kind != "document":
                raise FeedbackError(404, "not_found", "Only the shared document is available")
            async with self.factory() as db:
                # Before a subject is created: naming something else must leave no trace.
                access, _ = await self._shared(db, actor, request.source.content_ref)
            evidence = await self.load(access.owner_email, request.source)
            subject = await self.subject_for(evidence)
            async with self.factory() as db:
                _, caps = await self.authorize(db, actor, subject.subject_id)
            return self.descriptor(actor, request.context, subject, evidence, caps)
        if actor.user_email is None:
            raise FeedbackError(403, "feedback_forbidden", "A signed-in source is required")
        async with self.factory() as db:
            await self.context(db, actor, request.context)
        evidence = await self.load(actor.user_email, request.source)
        subject = await self.subject_for(evidence)
        async with self.factory() as db:
            _, caps = await self.authorize(db, actor, subject.subject_id)
        return self.descriptor(actor, request.context, subject, evidence, caps)

    async def resolve_own(
        self, actor: Actor, request: dto.ResolveSourceRequest
    ) -> dto.OwnResolvedFeedbackSource:
        """Describe a source for a signed-in person, with what they can have explained in it."""
        resolved = await self.resolve(actor, request)
        explainable = False
        if request.source.kind == "document" and actor.user_email is not None:
            async with self.factory() as db:
                explainable = (
                    await own_document_producer(
                        db, user_email=actor.user_email, content_ref=request.source.content_ref
                    )
                    is not None
                )
        return dto.OwnResolvedFeedbackSource(**resolved.model_dump(), explainable=explainable)

    async def subject_for(self, evidence: SourceEvidence) -> rows.FeedbackSubjectRow:
        """Return the comment subject of one exact source, creating it on first use."""
        source_data = evidence.source.model_dump(mode="json")
        key = digest(encode(source_data))
        async with self.factory() as db:
            subject = await db.scalar(
                select(rows.FeedbackSubjectRow).where(rows.FeedbackSubjectRow.source_key == key)
            )
            if subject is None:
                # A subject on an exact revision keeps that revision from Trash:
                # hold it so a Trash of it and this subject never both commit.
                if isinstance(evidence.source, dto.DocumentSourceRef) and await hold_content(
                    db, exact=[evidence.source.content_ref]
                ):
                    raise FeedbackError(404, "not_found", "Document is unavailable")
                subject = rows.FeedbackSubjectRow(
                    subject_id=identifier("fbs"),
                    source_key=key,
                    owner_email=evidence.owner_email,
                    project_id=evidence.project_id,
                    source=source_data,
                    content_digest=evidence.content_digest,
                    lineage_id=evidence.lineage_id,
                )
                db.add(subject)
                try:
                    await db.commit()
                except IntegrityError:
                    await db.rollback()
                    subject = await db.scalar(
                        select(rows.FeedbackSubjectRow).where(
                            rows.FeedbackSubjectRow.source_key == key
                        )
                    )
                    assert subject is not None
            if subject.content_digest != evidence.content_digest:
                raise FeedbackError(409, "source_changed", "Exact source content changed")
            return subject

    def descriptor(
        self,
        actor: Actor,
        context: dto.FeedbackContext,
        subject: rows.FeedbackSubjectRow,
        evidence: SourceEvidence,
        caps: dto.FeedbackCapabilities,
    ) -> dto.ResolvedFeedbackSource:
        return dto.ResolvedFeedbackSource(
            subject_id=subject.subject_id,
            source=evidence.source,
            source_token=self.tokens.seal(
                {
                    "kind": "source",
                    "actor": source_actor(actor),
                    "subject_id": subject.subject_id,
                    "digest": subject.content_digest,
                    "context": context.model_dump(mode="json"),
                    "exp": (datetime.now(UTC) + timedelta(hours=1)).timestamp(),
                }
            ),
            content_digest=evidence.content_digest,
            availability=evidence.availability,
            context=context,
            lineage_id=evidence.lineage_id,
            revision=evidence.revision,
            latest_content_ref=evidence.latest_content_ref,
            format=evidence.format,
            title=evidence.title,
            canonical_text=(
                describe_text(evidence.text)
                if evidence.text is not None and evidence.format not in {"rich", "html", "pdf"}
                else None
            ),
            capabilities=caps,
            permitted_locator_kinds=evidence.locator_kinds,
        )

    async def validate_anchor(
        self, actor: Actor, anchor: dto.AnchorInput, context: dto.FeedbackContext
    ) -> tuple[rows.FeedbackSubjectRow, SourceEvidence]:
        token = self.tokens.open(anchor.source_token, kind="source", actor=source_actor(actor))
        if token["context"] != context.model_dump(mode="json"):
            raise FeedbackError(409, "stale_context", "Anchor belongs to another feedback context")
        async with self.factory() as db:
            await self.context(db, actor, context)
            subject, _ = await self.authorize(db, actor, token["subject_id"], "comment")
        source = SOURCE_ADAPTER.validate_python(subject.source)
        evidence = await self.load(
            subject.owner_email if actor.is_external else actor.identity, source
        )
        if (
            anchor.content_digest != evidence.content_digest
            or token["digest"] != evidence.content_digest
        ):
            raise FeedbackError(409, "source_changed", "Anchor source changed")
        if actor.is_external:
            evidence = evidence.for_outside_reader()
        locator = anchor.locator
        if locator.kind not in evidence.locator_kinds:
            raise FeedbackError(422, "unsupported_anchor", "Anchor is unsupported for this source")
        if isinstance(locator, dto.RichLocator) and locator.table_range is not None:
            from cognis.core.feedback.rich_tables import validate_table_range

            validate_table_range(evidence.rich_payload, locator)
        range_ = getattr(locator, "range", None)
        if range_ is not None and locator.kind != "html":
            text = evidence.text
            if locator.kind == "pdf":
                text = await asyncio.to_thread(self.pdf_page_text, evidence.data, locator.page)
            elif locator.kind == "rich":
                text = self.rich_field_text(
                    evidence.rich_payload,
                    dto.RichFieldTextScope(
                        kind="rich_field",
                        block_id=locator.block_id,
                        identity=locator.identity,
                        item_key=locator.item_key,
                        field_path=locator.field_path,
                    ),
                )
            if text is None:
                raise FeedbackError(422, "invalid_anchor", "Canonical text is unavailable")
            self.validate_range(text, range_)
        if locator.kind == "html" and locator.capture_id:
            async with self.factory() as db:
                capture = await db.get(rows.FeedbackCaptureRow, locator.capture_id)
                if (
                    capture is None
                    or capture.actor_id != actor.identity
                    or capture.subject_id != subject.subject_id
                    or capture.share_id != actor.share_id
                    or capture.status != "ready"
                    or capture.render_state_digest != locator.render_state_digest
                    or capture.viewport != locator.viewport.model_dump(mode="json")
                ):
                    raise FeedbackError(
                        422, "invalid_capture", "Confirmed source-bound capture required"
                    )
        if locator.kind == "diff" and locator.scope == "lines":
            if evidence.availability != "available" or evidence.text is None:
                raise FeedbackError(
                    422, "partial_evidence", "Only file-level feedback is available"
                )
            validate_diff_lines(evidence.text, locator)
        if isinstance(locator, (dto.ImageLocator, dto.PdfLocator)):
            await asyncio.to_thread(self.validate_geometry, evidence.data, locator)
        return subject, evidence

    async def scoped_text(
        self, actor: Actor, request: dto.ScopedTextRequest
    ) -> dto.ScopedCanonicalFeedbackText:
        resolved = await self.resolve(
            actor, dto.ResolveSourceRequest(source=request.source, context=request.context)
        )
        async with self.factory() as db:
            subject, _ = await self.authorize(db, actor, resolved.subject_id)
        evidence = await self.load(
            subject.owner_email if actor.is_external else actor.identity, request.source
        )
        if evidence.content_digest != resolved.content_digest:
            raise FeedbackError(409, "source_changed", "Source changed during text extraction")
        if actor.is_external:
            evidence = evidence.for_outside_reader()
        scope = request.scope
        text = await self.text_for_scope(evidence, scope)
        if len(text.encode()) > 8 * 1024 * 1024:
            raise FeedbackError(413, "text_budget", "Scoped text exceeds the extraction budget")
        descriptor = describe_text(text)
        if request.start > descriptor.length:
            raise FeedbackError(422, "invalid_range", "Text window lies outside the scope")
        end = min(descriptor.length, request.start + request.limit)
        # Windows must not split supplementary Unicode characters.
        try:
            selected = utf16_slice(text, request.start, end)
        except FeedbackError:
            if end == request.start:
                raise
            selected = utf16_slice(text, request.start, end - 1)
            end -= 1
        return dto.ScopedCanonicalFeedbackText(
            scope=scope,
            content_digest=evidence.content_digest,
            descriptor=descriptor,
            text_page=dto.CanonicalTextPage(
                text_digest=descriptor.text_digest,
                start=request.start,
                end=end,
                total_length=descriptor.length,
                text=selected,
            ),
        )

    async def text_for_scope(self, evidence: SourceEvidence, scope: dto.FeedbackTextScope) -> str:
        """Extract the same canonical field/page used by selection validation."""
        if scope.kind == "pdf_page":
            if evidence.format != "pdf":
                raise FeedbackError(422, "unsupported_scope", "A PDF page requires a PDF source")
            return await asyncio.to_thread(self.pdf_page_text, evidence.data, scope.page)
        if scope.kind == "rich_field":
            return self.rich_field_text(evidence.rich_payload, scope)
        if evidence.format in {"rich", "pdf", "html"} or evidence.text is None:
            raise FeedbackError(422, "unsupported_scope", "Select an exact field or page")
        return evidence.text

    @staticmethod
    def rich_field_text(payload: dict[str, Any] | None, scope: dto.RichFieldTextScope) -> str:
        from cognis.core.feedback.rich_tables import rich_block

        block, _ = rich_block(payload, scope.block_id, scope.identity)
        return Sources.block_field_text(block, scope.item_key, scope.field_path)

    @staticmethod
    def block_field_text(block: dict[str, Any], item_key: str | None, field_path: list[str]) -> str:
        """Canonical text of one authored field of an already resolved rich block."""
        value: Any = block
        if item_key is not None:
            items = value.get("items")
            candidates = (
                [
                    item
                    for item in items or []
                    if isinstance(item, dict) and item.get("key") == item_key
                ]
                if isinstance(items, list)
                else []
            )
            if len(candidates) != 1:
                raise FeedbackError(422, "scope_unavailable", "Rich item identity is unavailable")
            value = candidates[0]
        try:
            for key in field_path:
                value = value[int(key)] if isinstance(value, list) else value[key]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise FeedbackError(422, "scope_unavailable", "Rich field is unavailable") from exc
        if not isinstance(value, str):
            raise FeedbackError(422, "scope_unavailable", "Select one authored text field")
        value = canonical_text(value)
        if field_path and field_path[-1] in {"body", "content", "markdown"}:
            from markdown_it import MarkdownIt

            parts: list[str] = []
            for token in MarkdownIt("commonmark").parse(value):
                if token.type == "inline":
                    parts.append(
                        "".join(
                            "\n" if child.type in {"softbreak", "hardbreak"} else child.content
                            for child in token.children or []
                            if child.type not in {"html_inline"}
                        )
                    )
                elif token.type in {"fence", "code_block"}:
                    parts.append(token.content.rstrip("\n"))
            return "\n".join(parts)
        return str(value)

    @staticmethod
    def validate_range(text: str, range_: dto.TextRange) -> None:
        if (
            digest(text.encode()) != range_.text_digest
            or range_.end > utf16_length(text)
            or utf16_slice(text, range_.start, range_.end) != range_.exact
        ):
            raise FeedbackError(422, "invalid_anchor", "Exact text selection does not match")

    @staticmethod
    def pdf_page_text(data: bytes, page: int) -> str:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if page > len(reader.pages):
            raise FeedbackError(422, "invalid_anchor", "PDF page is unavailable")
        return canonical_text(str(reader.pages[page - 1].extract_text() or ""))

    @staticmethod
    def validate_geometry(data: bytes, locator: dto.ImageLocator | dto.PdfLocator) -> None:
        width: float
        height: float
        if locator.kind == "image":
            from PIL import Image, ImageOps

            with Image.open(io.BytesIO(data)) as image:
                width, height = ImageOps.exif_transpose(image).size
            if (width, height) != (locator.intrinsic_width, locator.intrinsic_height):
                raise FeedbackError(422, "invalid_anchor", "Image dimensions do not match")
        else:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            if locator.page > len(reader.pages):
                raise FeedbackError(422, "invalid_anchor", "PDF page is unavailable")
            page = reader.pages[locator.page - 1]
            width, height = float(page.cropbox.width), float(page.cropbox.height)
            if (
                abs(width - locator.page_width_pt) > 0.1
                or abs(height - locator.page_height_pt) > 0.1
            ):
                raise FeedbackError(422, "invalid_anchor", "PDF dimensions do not match")
        for shape in locator.shapes:
            points: list[dto.Point]
            if shape.kind == "pin":
                points = [shape.point]
            elif shape.kind == "arrow":
                points = [shape.from_, shape.to]
            elif shape.kind == "freehand":
                points = shape.points
            else:
                points = [
                    dto.Point(x=shape.x + shape.width, y=shape.y + shape.height),
                ]
            if any(point.x > width or point.y > height for point in points):
                raise FeedbackError(422, "invalid_anchor", "Shape lies outside the source")
