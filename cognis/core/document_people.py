"""Owner-controlled sharing of a whole document with people, here and on other instances.

People with an account here get a :class:`DocumentUserGrant`. A person on another instance
gets a federation grant (:mod:`cognis.core.federation.grants`), which is the only thing that
can give them access. Routes and tools use :class:`DocumentPeople` for both.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.document_sharing import owned_document
from cognis.core.federation.documents import ACT, COMMENT, document_resource
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.grants import ACTIVE, FederationGrant, GrantOrigin, unsupported
from cognis.core.federation.sharing import FederationSharing
from cognis.core.feedback.primitives import FeedbackError, affected
from cognis.core.packages.privacy import personal_setup
from cognis.models.artifact import MEMORY_STORE_PURPOSES
from cognis.store.document_locks import lock_document_lineages
from cognis.store.models import (
    ArtifactRecordRow,
    AuditLog,
    DeliverableRow,
    DocumentUserGrant,
)
from cognis.store.queries import disabled_user_emails, get_active_user
from cognis.store.usernames import (
    RemotePersonError,
    names_remote_person,
    person_email,
    usernames_by_email,
)

DocumentKind = Literal["artifact", "deliverable"]


class PersonGrantRequest(BaseModel):
    """Explicit desired access plus the version the owner reviewed."""

    model_config = ConfigDict(extra="forbid")
    principal_email: str = Field(
        min_length=1,
        max_length=400,
        description="Email or exact username of the person. For a person on another Cognis "
        "instance their exact handle @user@host, or the target_ref of a people search.",
    )
    expected_version: int = Field(
        ge=0, description="0 for a new person, else the version of the access being changed."
    )
    reviewed_email: str | None = Field(
        default=None,
        description="Email of the person whose grant has expected_version. Required to change "
        "an existing grant by username; refused when that username names someone else by now.",
    )
    allow_comments: bool = False
    allow_actions: bool = False
    revoked: bool = False


class PersonGrant(BaseModel):
    """Revoked records retain their versions to prevent revoke/regrant ABA."""

    principal_email: str
    principal_username: str | None = None
    allow_comments: bool
    allow_actions: bool = False
    version: int
    revoked: bool
    principal_disabled: bool = False


class PeoplePage(BaseModel):
    """Whom a document is shared with directly."""

    kind: DocumentKind
    lineage_id: str
    items: list[PersonGrant]
    # People on other instances who have access, and those who declined it.
    remote: list[FederationGrant] = Field(default_factory=list)


async def people(db: AsyncSession, email: str, kind: DocumentKind, ref: str) -> PeoplePage:
    """Only the owner can enumerate direct recipients."""
    row = await owned_document(db, kind, ref, email)
    lineage = row.lineage_id or ref
    grants = (
        await db.scalars(
            sa.select(DocumentUserGrant)
            .where(
                DocumentUserGrant.kind == kind,
                DocumentUserGrant.lineage_id == lineage,
                DocumentUserGrant.owner_email == email,
            )
            .order_by(DocumentUserGrant.principal_email)
        )
    ).all()
    disabled = await disabled_user_emails(db, (item.principal_email for item in grants))
    usernames = await usernames_by_email(db, (item.principal_email for item in grants))
    return PeoplePage(
        kind=kind,
        lineage_id=lineage,
        items=[
            PersonGrant(
                principal_email=item.principal_email,
                principal_username=usernames.get(item.principal_email),
                allow_comments=item.allow_comments,
                allow_actions=item.allow_actions,
                version=item.version,
                revoked=item.revoked,
                principal_disabled=item.principal_email in disabled,
            )
            for item in grants
        ],
    )


async def set_person(
    db: AsyncSession, email: str, kind: DocumentKind, ref: str, request: PersonGrantRequest
) -> PeoplePage:
    """Serialize with document edits; CAS fences concurrent grants and revocation."""
    row = await owned_document(db, kind, ref, email, lock=True)
    if _memory_store(row):
        raise LookupError("Memory stores cannot be shared.")
    if await personal_setup(db, row):
        raise LookupError("Personal app documents cannot be shared.")
    try:
        principal = await person_email(db, request.principal_email)
    except RemotePersonError as exc:
        raise FeedbackError(exc.status, exc.code, str(exc)) from exc
    # A username can move to another person whose grant happens to have the same version,
    # so a reviewed version counts only for the email it was read with.
    reviewed = request.reviewed_email
    if reviewed is None and request.expected_version > 0:
        reviewed = request.principal_email.strip().lower()
    if reviewed is not None and reviewed != principal:
        raise FeedbackError(
            409, "version_conflict", "Access changed; reload sharing before retrying"
        )
    # Grants are stored and read in lower case, so they cannot name a mixed-case account.
    if (
        principal in {"", email}
        or principal != principal.lower()
        or (not request.revoked and await get_active_user(db, principal) is None)
    ):
        raise FeedbackError(422, "invalid_recipient", "Choose another active Cognis user")
    values = dict(
        kind=kind,
        lineage_id=row.lineage_id or ref,
        principal_email=principal,
        owner_email=email,
        allow_comments=request.allow_comments,
        allow_actions=request.allow_actions,
        revoked=request.revoked,
        updated_at=datetime.now(UTC),
    )
    if request.expected_version == 0:
        if request.revoked:
            raise FeedbackError(409, "version_conflict", "Reload sharing before changing access")
        result = await _insert_grant(db, values)
    else:
        result = await db.execute(
            sa.update(DocumentUserGrant)
            .where(
                DocumentUserGrant.kind == kind,
                DocumentUserGrant.lineage_id == values["lineage_id"],
                DocumentUserGrant.principal_email == principal,
                DocumentUserGrant.owner_email == email,
                DocumentUserGrant.version == request.expected_version,
            )
            .values(
                allow_comments=request.allow_comments,
                allow_actions=request.allow_actions,
                revoked=request.revoked,
                updated_at=values["updated_at"],
                version=request.expected_version + 1,
            )
        )
    if affected(result) != 1:
        raise FeedbackError(
            409, "version_conflict", "Access changed; reload sharing before retrying"
        )
    await db.commit()
    return await people(db, email, kind, ref)


def _memory_store(row: Any) -> bool:
    """Notes memory stores stay the person's own: no person grant reaches them."""
    return isinstance(row, ArtifactRecordRow) and row.purpose in MEMORY_STORE_PURPOSES


async def _insert_grant(db: AsyncSession, values: dict[str, Any]) -> Any:
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    return await db.execute(
        insert(DocumentUserGrant).values(**values, version=1).on_conflict_do_nothing()
    )


async def _hold_documents(
    db: AsyncSession, documents: Iterable[tuple[DocumentKind, str, str]]
) -> None:
    """Lock documents before any grant, or two senders could wait for each other.

    In the order of :func:`cognis.store.document_locks.hold_content`: deliverables first.
    """
    lineages = [(kind, lineage_id) for kind, _, lineage_id in documents]
    for kind, model in (("deliverable", DeliverableRow), ("artifact", ArtifactRecordRow)):
        await lock_document_lineages(
            db, model, [lineage_id for own, lineage_id in lineages if own == kind]
        )


async def _attachment_document(
    db: AsyncSession, owner_email: str, attachment: dict[str, Any]
) -> tuple[DocumentKind, str, str] | None:
    """Return ``(kind, ref, lineage_id)`` of an owner's attached document.

    A deliverable's Markdown copy, which deliveries carried before deliverables were
    sent natively, is the deliverable document itself.
    """
    from cognis.core.artifact_inputs import is_deliverable_attachment

    ref = str(attachment.get("artifact_id") or "")
    if is_deliverable_attachment(attachment):
        return "deliverable", ref, str(attachment["deliverable"]["lineage_id"] or ref)
    row = await db.get(ArtifactRecordRow, ref)
    if row is None or row.owner_email != owner_email:
        return None
    if row.purpose == "conversation_deliverable":
        document = await db.get(DeliverableRow, ref)
        return "deliverable", ref, (document.lineage_id if document else None) or ref
    return "artifact", ref, row.lineage_id or ref


async def person_share_target(
    db: AsyncSession, owner_email: str, attachment: dict[str, Any]
) -> tuple[DocumentKind, str, str] | None:
    """Return ``(kind, ref, lineage_id)`` when sending an attachment shares its document.

    Deliverables and Library documents are shared like Library people sharing.
    Temporary, expiring, tool-output and other non-Library artifacts are not; the
    recipient keeps delivery-scoped access to the exact bytes instead.
    """
    target = await _attachment_document(db, owner_email, attachment)
    if target is None or target[0] == "deliverable":
        return target
    try:
        row = await owned_document(db, "artifact", target[1], owner_email)
    except LookupError:
        return None
    if (
        not isinstance(row, ArtifactRecordRow)
        or row.status == "temporary"
        or row.expires_at is not None
        or row.namespace in {"avatars", "tool_outputs"}
        or _memory_store(row)
    ):
        return None
    return target


async def person_access_revoked(
    db: AsyncSession, kind: DocumentKind, lineage_id: str, principal_email: str
) -> bool:
    """Return whether the document owner revoked this person's access to a lineage."""
    grant = await db.get(DocumentUserGrant, (kind, lineage_id, principal_email.strip().lower()))
    return grant is not None and grant.revoked


async def revoked_person_refs(
    db: AsyncSession, owner_email: str, principal_email: str, attachments: list[dict[str, Any]]
) -> list[str]:
    """Return attachment refs whose document access the owner revoked for this person.

    This covers every attached document, including ones a send would not share, so a
    revoked person cannot receive the bytes through a delivery instead.
    """
    revoked: list[str] = []
    for attachment in attachments:
        target = await _attachment_document(db, owner_email, attachment)
        if target is not None and await person_access_revoked(
            db, target[0], target[2], principal_email
        ):
            revoked.append(target[1])
    return revoked


async def grant_person_on_send(
    db: AsyncSession,
    *,
    owner_email: str,
    agent_id: str | None,
    kind: DocumentKind,
    ref: str,
    principal_email: str,
    delivery_id: str,
) -> Literal["created", "existing", "revoked"]:
    """Give a delivery recipient read access to the whole lineage, as Library sharing does.

    Existing grants keep their permissions; a revoked grant is never reopened and is
    reported as ``"revoked"`` without an audit entry. The lineage lock serializes this
    with revisions and owner edits; the caller's transaction owns the commit.
    """
    row = await owned_document(db, kind, ref, owner_email, lock=True)
    if _memory_store(row):
        raise LookupError("Memory stores cannot be shared.")
    if await personal_setup(db, row):
        raise LookupError("Personal app documents cannot be shared.")
    principal = principal_email.strip().lower()
    lineage_id = row.lineage_id or ref
    outcome: Literal["created", "existing", "revoked"] = "existing"
    existing = await db.get(DocumentUserGrant, (kind, lineage_id, principal))
    if existing is None:
        if await get_active_user(db, principal) is None:
            raise LookupError("Recipient is unavailable")
        await _insert_grant(
            db,
            dict(
                kind=kind,
                lineage_id=lineage_id,
                principal_email=principal,
                owner_email=owner_email,
                allow_comments=False,
                allow_actions=False,
                revoked=False,
                updated_at=datetime.now(UTC),
            ),
        )
        existing = await db.get(
            DocumentUserGrant, (kind, lineage_id, principal), populate_existing=True
        )
        outcome = "created"
    if existing is None or existing.owner_email != owner_email:
        raise LookupError("Document not found")
    if existing.revoked:
        return "revoked"
    db.add(
        AuditLog(
            log_id=f"audit_{uuid.uuid4().hex[:12]}",
            event_type="document_person_grant",
            user_email=owner_email,
            agent_id=agent_id,
            details={
                "source": "channel_send",
                "kind": kind,
                "lineage_id": lineage_id,
                "content_ref": ref,
                "principal_email": principal,
                "delivery_id": delivery_id,
                "result": outcome,
            },
        )
    )
    return outcome


class DocumentPeople:
    """Sharing of a document with people, wherever their account is."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], sharing: FederationSharing
    ) -> None:
        """``sharing`` finds people on other instances and owns their grants."""
        self._session_factory = session_factory
        self._sharing = sharing

    async def list(self, owner_email: str, kind: DocumentKind, ref: str) -> PeoplePage:
        """List whom the owner shared a document with. Raises ``LookupError``."""
        async with self._session_factory() as db:
            page = await people(db, owner_email, kind, ref)
            return await self._with_remote(db, owner_email, page)

    async def change(
        self, owner_email: str, kind: DocumentKind, ref: str, request: PersonGrantRequest
    ) -> PeoplePage:
        """Give a person access, change what they may do, or end it.

        Looking up the handle of a person on another instance asks that instance, so hold no
        database session. Raises ``LookupError`` or :class:`FeedbackError`.
        """
        person = await self._sharing.people.local_query(request.principal_email.strip())
        if not names_remote_person(person):
            async with self._session_factory() as db:
                page = await set_person(
                    db,
                    owner_email,
                    kind,
                    ref,
                    request.model_copy(update={"principal_email": person}),
                )
                return await self._with_remote(db, owner_email, page)
        try:
            if person.startswith("@") and (request.revoked or request.expected_version):
                target_ref = await self._shared_with(owner_email, kind, ref, person)
            else:
                target_ref = await self._sharing.target_of(person)
            return await self._change_remote(owner_email, kind, ref, target_ref, request)
        except FederationSharingError as exc:
            raise FeedbackError(exc.status, exc.code, str(exc)) from exc

    async def refuses_remote(
        self,
        db: AsyncSession,
        owner_email: str,
        target_ref: str,
        attachments: Sequence[dict[str, Any]],
    ) -> bool:
        """Tell whether the owner stopped sharing one of these with a remote person.

        The counterpart of :func:`revoked_person_refs`. Holds the documents until the caller
        commits. Who stops sharing one holds it too, so that comes before this answer or
        after the message.
        """
        documents = [
            document
            for attachment in attachments
            if (document := await _attachment_document(db, owner_email, attachment)) is not None
        ]
        await _hold_documents(db, documents)
        return any(
            [
                await self._sharing.grants.was_revoked(
                    db, document_resource(kind, lineage_id), target_ref
                )
                for kind, _, lineage_id in documents
            ]
        )

    async def grant_remote_on_send(
        self,
        db: AsyncSession,
        *,
        owner_email: str,
        agent_id: str | None,
        target_ref: str,
        sent: Mapping[str, Sequence[dict[str, Any]]],
    ) -> None:
        """Let a remote person read the documents of messages, by delivery ID.

        The counterpart of :func:`grant_person_on_send`. What they have already stays as it
        is, and what the owner stopped sharing stays closed. Never commits.
        """
        targets: dict[tuple[DocumentKind, str, str], str] = {}
        for delivery_id, attachments in sent.items():
            for attachment in attachments:
                target = await person_share_target(db, owner_email, attachment)
                if target is not None:
                    targets.setdefault(target, delivery_id)
        await _hold_documents(db, targets)
        granted: set[str] = set()
        for (kind, ref, lineage_id), delivery_id in targets.items():
            resource = document_resource(kind, lineage_id)
            if lineage_id in granted or await self._sharing.grants.was_revoked(
                db, resource, target_ref
            ):
                continue
            granted.add(lineage_id)
            outcome = "existing"
            if await self._sharing.grants.active(db, resource, target_ref) is None:
                await self._sharing.grants.create(
                    db,
                    owner_email=owner_email,
                    resource=resource,
                    target_ref=target_ref,
                    origin=GrantOrigin.CHANNEL_SEND,
                )
                outcome = "created"
            db.add(
                AuditLog(
                    log_id=f"audit_{uuid.uuid4().hex[:12]}",
                    event_type="document_person_grant",
                    user_email=owner_email,
                    agent_id=agent_id,
                    details={
                        "source": "channel_send",
                        "kind": kind,
                        "lineage_id": lineage_id,
                        "content_ref": ref,
                        "target_ref": target_ref,
                        "delivery_id": delivery_id,
                        "result": outcome,
                    },
                )
            )

    async def _shared_with(
        self, owner_email: str, kind: DocumentKind, ref: str, handle: str
    ) -> str:
        """Find somebody who has access. Works also while their instance cannot be reached."""
        page = await self.list(owner_email, kind, ref)
        for grant in page.remote:
            if grant.status == ACTIVE and grant.person.handle == handle.lower():
                return grant.person.target_ref
        raise FeedbackError(
            409, "version_conflict", "Access changed; reload sharing before retrying"
        )

    async def _change_remote(
        self,
        owner_email: str,
        kind: DocumentKind,
        ref: str,
        target_ref: str,
        request: PersonGrantRequest,
    ) -> PeoplePage:
        grants = self._sharing.grants
        capabilities = [
            name
            for name, allowed in ((COMMENT, request.allow_comments), (ACT, request.allow_actions))
            if allowed
        ]
        async with self._session_factory() as db:
            # Stopping waits for a message that shares the document at this moment. Otherwise
            # the message could share it again right after.
            row = await owned_document(db, kind, ref, owner_email, lock=request.revoked)
            if await personal_setup(db, row):
                raise LookupError("Personal app documents cannot be shared.")
            if isinstance(row, ArtifactRecordRow) and row.purpose == "recording":
                raise unsupported("recording")
            lineage_id = row.lineage_id or ref
            resource = document_resource(kind, lineage_id)
            if request.revoked:
                # Whatever gave this person the document, stopping ends all of it, also when
                # it changed since the owner looked.
                while grant := await grants.active(db, resource, target_ref):
                    await grants.revoke(db, owner_email=owner_email, grant_id=grant.grant_id)
            elif request.expected_version == 0:
                await grants.create(
                    db,
                    owner_email=owner_email,
                    resource=resource,
                    target_ref=target_ref,
                    capabilities=capabilities,
                )
            else:
                grant = await grants.active(
                    db, resource, target_ref, origin=GrantOrigin.SHARE
                ) or await grants.active(db, resource, target_ref)
                if grant is None:
                    raise FederationSharingError(
                        409, "version_conflict", "Access changed; reload sharing before retrying."
                    )
                await grants.change(
                    db,
                    owner_email=owner_email,
                    grant_id=grant.grant_id,
                    expected_version=request.expected_version,
                    capabilities=capabilities,
                )
            await db.commit()
            return await self._with_remote(
                db, owner_email, await people(db, owner_email, kind, ref)
            )

    async def _with_remote(
        self, db: AsyncSession, owner_email: str, page: PeoplePage
    ) -> PeoplePage:
        grants = await self._sharing.grants.list_grants(
            db,
            owner_email=owner_email,
            resource=document_resource(page.kind, page.lineage_id),
        )
        shown = [grant for grant in grants if grant.status == ACTIVE]
        seen = {grant.person.target_ref for grant in shown}
        for grant in grants:
            # The newest one tells how it ended. What the owner ended is of no more interest.
            if grant.person.target_ref not in seen:
                seen.add(grant.person.target_ref)
                if grant.status == "declined":
                    shown.append(grant)
        return page.model_copy(update={"remote": shown})
