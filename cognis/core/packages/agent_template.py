"""Which app setup made an agent: what agent settings and ``manage_agents get`` show."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from cognis.core.packages.agent_resources import group_label, live_digests
from cognis.store.models import Agent, PackageConfigurationRow, PackageLedgerRow


async def agent_template(db: Any, owner: str, agent_id: str) -> dict[str, Any] | None:
    """The owner's live setup that keeps this agent, or None.

    ``kept_groups`` are the parts the person changed, as the next plan sees them: a
    group kept before, or one whose live value is no longer the one the setup wrote.
    The setup never writes over them.
    """
    row = (
        await db.execute(
            sa.select(PackageConfigurationRow, PackageLedgerRow.detail)
            .join(
                PackageLedgerRow,
                PackageLedgerRow.configuration_id == PackageConfigurationRow.configuration_id,
            )
            .where(
                PackageLedgerRow.kind == "agent",
                PackageLedgerRow.resource_id == agent_id,
                PackageConfigurationRow.owner_email == owner,
                PackageConfigurationRow.status != "removed",
            )
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    configuration, detail = row
    recorded: dict[str, str] = dict((detail or {}).get("groups") or {})
    kept = set((detail or {}).get("kept_groups") or [])
    agent = await db.get(Agent, agent_id)
    if agent is not None:
        live = live_digests(agent, sorted(recorded))
        kept |= {group for group, digest in recorded.items() if live[group] != digest}
    groups = sorted(kept)
    return {
        "configuration_id": configuration.configuration_id,
        "package_id": configuration.package_id,
        "package_version": configuration.package_version,
        "title": configuration.title,
        "kept_groups": groups,
        "kept_labels": [group_label(group) for group in groups],
    }
