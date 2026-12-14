"""Who can read an app's configuration (docs/specs/apps-store.md, P4).

The owner reads their own configurations. A configuration in a project is also
readable by every project member with role viewer or above. Only the owner plans,
applies, discards and removes: those paths never use this query.
"""

from __future__ import annotations

import sqlalchemy as sa

from cognis.core.project_access import PROJECT_GRANT_ROLES
from cognis.store.models import PackageConfigurationRow, ProjectGrantRow, ProjectRow

# The pre-role grant value that means member (``normalize_project_role``).
_GRANT_PERMISSIONS = (*PROJECT_GRANT_ROLES, "use")


def readable_configurations(
    user_email: str, project_id: str | None = None, *, with_own_removed: bool = False
) -> sa.Select[tuple[PackageConfigurationRow]]:
    """Live configurations ``user_email`` may read, newest first.

    ``project_id`` limits the result to one project's configurations (the caller
    still needs a role in it). ``with_own_removed`` also returns the caller's own
    removed configurations, which the owner can still open; nobody else sees them.
    """
    member_projects = sa.select(ProjectRow.project_id).where(
        ProjectRow.status != "deleted",
        sa.or_(
            ProjectRow.owner_email == user_email,
            ProjectRow.project_id.in_(
                sa.select(ProjectGrantRow.project_id).where(
                    ProjectGrantRow.grantee_type == "user",
                    ProjectGrantRow.grantee_user_email == user_email,
                    ProjectGrantRow.revoked_at.is_(None),
                    ProjectGrantRow.permission.in_(_GRANT_PERMISSIONS),
                )
            ),
        ),
    )
    readable = sa.or_(
        PackageConfigurationRow.owner_email == user_email,
        PackageConfigurationRow.project_id.in_(member_projects),
    )
    stmt = (
        sa.select(PackageConfigurationRow)
        .where(
            sa.or_(
                PackageConfigurationRow.status != "removed",
                sa.and_(
                    sa.literal(with_own_removed),
                    PackageConfigurationRow.owner_email == user_email,
                ),
            ),
            readable,
        )
        .order_by(PackageConfigurationRow.updated_at.desc())
    )
    if project_id is not None:
        stmt = stmt.where(PackageConfigurationRow.project_id == project_id)
    return stmt
