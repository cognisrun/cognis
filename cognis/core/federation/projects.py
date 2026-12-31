"""Projects as something that can be shared between instances (spec sections 7.2 and 12).

A grant of type ``project`` has a role in the place of capabilities. For one request it makes
its person a :class:`RemoteMember`, and :mod:`cognis.core.project_access` then decides what
they read, with the rules for people here. This module has no rule of its own about chats,
tasks or documents.

A document of a project has no grant. Requests name it as ``<grant>-<document>``, and get the
same :class:`FederatedAccess` as for a document that its owner shares alone, so everything
that works for such a document works here too.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime

from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.content_lifecycle import SYSTEM_PURPOSES
from cognis.core.federation.access import (
    FederatedAccess,
    ShareableType,
    SharedResource,
    SharedType,
)
from cognis.core.federation.document_api import DOCUMENT_SEPARATOR
from cognis.core.federation.documents import ACT, COMMENT, document_resource
from cognis.core.federation.text import MAX_TITLE_LENGTH, clean_line
from cognis.core.project_access import (
    can_project_read_artifact,
    can_project_read_deliverable,
    resolve_project_role_by_id,
)
from cognis.core.project_readers import RemoteMember
from cognis.models.artifact import SHARED_CONTENT_ID_PATTERN
from cognis.store.library_queries import discoverable_content_clause
from cognis.store.models import ArtifactRecordRow, DeliverableRow, ProjectRow, Task
from cognis.store.queries import (
    disabled_user_emails,
    get_artifact_lineage_head,
    get_deliverable_lineage_head,
    lock_resource_share_transition,
)

VIEWER = "viewer"
MEMBER = "member"
# Managing touches membership, sources and what other people own, so it needs an account here.
ROLES = frozenset({VIEWER, MEMBER})

# Tasks that nobody is told about, such as silent ones, can stand before the one that counts.
_RESULTS_TO_CHECK = 20

_LINEAGE = re.compile(SHARED_CONTENT_ID_PATTERN)


def project_resource(project_id: str) -> SharedResource:
    """Name a project for a grant."""
    return SharedResource(SharedType.PROJECT, project_id)


def role_of(capabilities: Collection[str]) -> str | None:
    """Return the role that a project grant gives, or None when it does not name one."""
    named = set(capabilities)
    return named.pop() if len(named) == 1 and named <= ROLES else None


def member_of(access: FederatedAccess) -> RemoteMember | None:
    """Return who a remote person is in the project that they may use now. Do not keep it."""
    role = role_of(access.capabilities)
    if access.resource.resource_type is not SharedType.PROJECT or role is None:
        return None
    return RemoteMember(f"federated:{access.principal_id}", access.resource.resource_id, role)


async def _lock(session: AsyncSession, resource: SharedResource, owner_email: str) -> None:
    del owner_email  # The lock of a project holds for every owner.
    await lock_resource_share_transition(
        session, resource_type="project", resource_id=resource.resource_id
    )


async def _title(session: AsyncSession, resource: SharedResource, owner_email: str) -> str | None:
    name: str | None = await session.scalar(
        select(ProjectRow.name).where(
            ProjectRow.project_id == resource.resource_id,
            ProjectRow.owner_email == owner_email,
            ProjectRow.status == "active",
        )
    )
    return name


async def _last_result_at(session: AsyncSession, access: FederatedAccess) -> datetime | None:
    """Return when the last task ended whose result this member is told about."""
    from cognis.core.project_task_delivery import project_result_recipient_allowed

    member = member_of(access)
    if member is None:
        return None
    ended = await session.execute(
        select(Task.task_id, Task.completed_at)
        .where(
            Task.project_id == member.project_id,
            Task.visibility == "project",
            Task.status == "completed",
            Task.completed_at.is_not(None),
        )
        .order_by(Task.completed_at.desc())
        .limit(_RESULTS_TO_CHECK)
    )
    for task_id, completed_at in ended.tuples():
        if await project_result_recipient_allowed(session, task_id, member):
            return completed_at
    return None


PROJECTS = ShareableType(
    capabilities=ROLES, lock=_lock, title=_title, last_result_at=_last_result_at
)


# --- Documents of a project ---


def split_reference(reference: str) -> tuple[str, str | None]:
    """Return the grant that a request for a document names, and the document of its project.

    None for the document when the grant is for one itself.
    """
    grant_id, _, document = reference.partition(DOCUMENT_SEPARATOR)
    return grant_id, document or None


async def document_access(
    session: AsyncSession, access: FederatedAccess | None, lineage_id: str | None
) -> FederatedAccess | None:
    """Decide whether a remote person may use a document now, by the grant that they named.

    ``access`` is what the grant gives at this moment, and ``lineage_id`` the document from
    :func:`split_reference`. None for every reason, also for a document of another project, a
    private one and one that does not exist. Do not keep the result.
    """
    if access is None:
        return None
    if lineage_id is None:
        return access if access.resource.resource_type is SharedType.DOCUMENT else None
    member = member_of(access)
    if member is None or _LINEAGE.fullmatch(lineage_id) is None:
        return None
    head = await project_document(session, member, lineage_id)
    if head is None or not head.owner_email:
        return None
    title = head.title if isinstance(head, DeliverableRow) else head.filename
    return replace(
        access,
        owner_email=head.owner_email,
        resource=document_resource(
            "deliverable" if isinstance(head, DeliverableRow) else "artifact", lineage_id
        ),
        title=clean_line(title or "", MAX_TITLE_LENGTH) or "Document",
        capabilities=await _rights(session, member, head),
        project_id=member.project_id,
    )


async def revision_access(
    session: AsyncSession, access: FederatedAccess, row: DeliverableRow | ArtifactRecordRow
) -> FederatedAccess | None:
    """Return what the access to a document, decided a moment ago, gives for one revision.

    A grant for the document is for all of them. In a project each one follows the rules for
    people here, so what was written before the document came into the project stays outside,
    with its comments, unless a chat or task of the project shows it.
    """
    if access.project_id is None:
        return access
    # What a member may do with a document does not depend on the role.
    member = RemoteMember(f"federated:{access.principal_id}", access.project_id, VIEWER)
    if not await _shows(session, member, row):
        return None
    return replace(access, capabilities=await _rights(session, member, row))


async def _rights(
    session: AsyncSession, member: RemoteMember, row: DeliverableRow | ArtifactRecordRow
) -> frozenset[str]:
    # Whoever has a role in the document's own project takes part in it. One that is only
    # shown in a chat or task of the project can be read, as by people here.
    _, own = await resolve_project_role_by_id(session, row.project_id, member)
    if own.role is None:
        return frozenset()
    return document_rights(row, await disabled_user_emails(session, [row.owner_email]))


def document_rights(
    row: DeliverableRow | ArtifactRecordRow, disabled: Collection[str]
) -> frozenset[str]:
    """Return what somebody who takes part in a document's project may do with it.

    Actions, uploads and the document's chat work as its owner. Nobody elsewhere starts such
    work for an account that is among the ``disabled`` ones.
    """
    return frozenset({COMMENT} if row.owner_email in disabled else {COMMENT, ACT})


async def project_document(
    session: AsyncSession, member: RemoteMember, lineage_id: str
) -> DeliverableRow | ArtifactRecordRow | None:
    """Return the current revision of a document that a member of the project reads now."""
    head: DeliverableRow | ArtifactRecordRow | None
    if lineage_id.startswith("dlv_"):
        head = await get_deliverable_lineage_head(session, lineage_id)
    else:
        head = await get_artifact_lineage_head(session, lineage_id)
    return head if head is not None and await _shows(session, member, head) else None


async def _shows(
    session: AsyncSession, member: RemoteMember, row: DeliverableRow | ArtifactRecordRow
) -> bool:
    if isinstance(row, DeliverableRow):
        return await can_project_read_deliverable(session, row, member)
    if not await can_project_read_artifact(session, row, member):
        return False
    shown = await session.scalar(
        select(ArtifactRecordRow.artifact_id).where(
            ArtifactRecordRow.artifact_id == row.artifact_id, file_may_leave()
        )
    )
    return shown is not None


def file_may_leave() -> ColumnElement[bool]:
    """Which files of a project are documents for members on other instances.

    Not what a tool returned, which people here see in the activity of a project, and no
    recordings, whose parts other instances cannot play.
    """
    return and_(
        ArtifactRecordRow.purpose.not_in(sorted(SYSTEM_PURPOSES)),
        discoverable_content_clause(ArtifactRecordRow, exact=True),
    )
