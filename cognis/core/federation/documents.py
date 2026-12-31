"""Documents as something that can be shared between instances (spec sections 7.2 and 10).

A grant names a document by its lineage, so the remote person always gets the current
revision. The rules are the ones of local sharing with people
(:mod:`cognis.core.document_people`), asked again for every request.
"""

from __future__ import annotations

from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.document_sharing import owned_document
from cognis.core.federation.access import ShareableType, SharedResource, SharedType
from cognis.core.packages.privacy import personal_setup
from cognis.store.document_locks import lock_document_lineages
from cognis.store.models import ArtifactRecordRow, DeliverableRow
from cognis.store.queries import get_artifact_lineage_head, get_deliverable_lineage_head

COMMENT = "comment"
ACT = "act"

DocumentKind = Literal["artifact", "deliverable"]


def document_resource(kind: DocumentKind, lineage_id: str) -> SharedResource:
    """Name a document for a grant."""
    return SharedResource(SharedType.DOCUMENT, lineage_id, kind)


async def shared_head(
    session: AsyncSession, resource: SharedResource, owner_email: str
) -> ArtifactRecordRow | DeliverableRow | None:
    """Return the current revision if its owner may share it now, and None otherwise.

    A recording is not shareable: its bytes are only a list of parts, and the routes that
    play it are not offered to other instances.
    """
    head: ArtifactRecordRow | DeliverableRow | None
    if resource.document_kind == "deliverable":
        head = await get_deliverable_lineage_head(session, resource.resource_id)
        ref = head.deliverable_id if head is not None else ""
    else:
        head = await get_artifact_lineage_head(session, resource.resource_id)
        ref = head.artifact_id if head is not None else ""
    if head is None or resource.document_kind is None:
        return None
    try:
        row = await owned_document(session, resource.document_kind, ref, owner_email)
    except LookupError:
        return None
    if isinstance(row, ArtifactRecordRow) and row.purpose == "recording":
        return None
    return None if await personal_setup(session, row) else row


async def _lock(session: AsyncSession, resource: SharedResource, owner_email: str) -> None:
    del owner_email  # The lineage lock holds for every owner.
    model = DeliverableRow if resource.document_kind == "deliverable" else ArtifactRecordRow
    await lock_document_lineages(session, model, [resource.resource_id])


async def _title(session: AsyncSession, resource: SharedResource, owner_email: str) -> str | None:
    head = await shared_head(session, resource, owner_email)
    if head is None:
        return None
    return (head.title if isinstance(head, DeliverableRow) else head.filename) or "Document"


DOCUMENTS = ShareableType(capabilities=frozenset({COMMENT, ACT}), lock=_lock, title=_title)
