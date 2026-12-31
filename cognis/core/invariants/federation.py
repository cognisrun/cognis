"""Grants to people on other instances whose resource is gone (spec section 7.2).

Such a grant gives no access, because access checks the resource itself. But its person's
instance would never learn that it ended.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.federation.grants import revoke_grants
from cognis.store.content_liveness import artifact_live_clause, deliverable_live_clause
from cognis.store.federation_models import FederationGrantRow
from cognis.store.models import Agent, ArtifactRecordRow, DeliverableRow, ProjectRow

_BATCH = 500


def _without_resource() -> sa.ColumnElement[bool]:
    grant = FederationGrantRow

    def gone(
        resource_type: str, model: Any, resource_id: Any, *live: sa.ColumnElement[bool]
    ) -> sa.ColumnElement[bool]:
        return sa.and_(
            grant.resource_type == resource_type,
            ~sa.exists().where(
                resource_id == grant.resource_id, model.owner_email == grant.owner_email, *live
            ),
        )

    deliverable, artifact = DeliverableRow, ArtifactRecordRow
    return sa.and_(
        grant.status == "active",
        sa.or_(
            sa.and_(
                gone(
                    "document",
                    deliverable,
                    sa.func.coalesce(deliverable.lineage_id, deliverable.deliverable_id),
                    deliverable_live_clause(),
                ),
                gone(
                    "document",
                    artifact,
                    sa.func.coalesce(artifact.lineage_id, artifact.artifact_id),
                    artifact_live_clause(),
                ),
            ),
            gone("agent", Agent, Agent.agent_id, Agent.status != "archived"),
            gone(
                "project",
                ProjectRow,
                ProjectRow.project_id,
                ProjectRow.status.not_in(("archived", "deleted")),
            ),
        ),
    )


async def count_grants_without_resource(session: AsyncSession) -> int:
    """Count active grants whose resource was deleted, archived or left its owner."""
    return await session.scalar(sa.select(sa.func.count()).where(_without_resource())) or 0


async def revoke_grants_without_resource(session: AsyncSession) -> int:
    """End those grants, which tells the instances of their people. Commits."""
    ended = 0
    while True:
        grant_ids = (
            await session.scalars(
                sa.select(FederationGrantRow.grant_id).where(_without_resource()).limit(_BATCH)
            )
        ).all()
        ended += await revoke_grants(session, grant_ids)
        await session.commit()
        if len(grant_ids) < _BATCH:
            return ended
