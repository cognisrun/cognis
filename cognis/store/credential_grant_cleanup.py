"""One-time removal of orphaned agent credential grants, shared by bootstrap and Alembic."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Connection, Table, select, update
from sqlalchemy.dialects import postgresql, sqlite

from cognis.store.models import Agent, CredentialRow, Setting, SystemAgentOverride

# Marks the cleanup as done for this database. It must run once: owners may allow an ID
# before its credential is stored, which a later startup must not mistake for a leftover.
CLEANUP_DONE_KEY = "internal.orphaned_credential_grants_removed"


def remove_orphaned_credential_grants(connection: Connection) -> int:
    """Once per database, drop allowlist entries whose credential exists in no store.

    Deleting a credential did not use to clean grants, so an agent could keep an ID that a
    later credential under the same name would silently satisfy. Only IDs that no user holds
    are removed: an entry another user's store can still serve (a grantee on their own
    executor) stays. Covers agents and overrides of shipped system agents. Returns the
    number of entries removed (0 when an earlier run already did it).
    """

    if not _claim(connection):
        return 0
    agents = cast(Table, Agent.__table__)
    overrides = cast(Table, SystemAgentOverride.__table__)
    credentials = cast(Table, CredentialRow.__table__)
    # Allowlists are locked (sorted) before credentials are read. A replica granting
    # meanwhile stores its credential first and then waits for the lock, so every grant
    # read here has its credential committed and visible to the read below. The marker
    # insert above already holds the SQLite write lock.
    agent_rows = connection.execute(
        select(agents.c.agent_id, agents.c.permissions)
        .order_by(agents.c.agent_id)
        .with_for_update()
    ).all()
    override_rows = connection.execute(
        select(overrides.c.override_id, overrides.c.permissions_override)
        .order_by(overrides.c.agent_id, overrides.c.override_id)
        .with_for_update()
    ).all()
    existing = set(connection.execute(select(credentials.c.credential_id).distinct()).scalars())
    removed = 0
    for agent_id, permissions in agent_rows:
        kept = _kept(permissions, existing)
        if kept is not None:
            connection.execute(
                update(agents).where(agents.c.agent_id == agent_id).values(permissions=kept[0])
            )
            removed += kept[1]
    for override_id, permissions in override_rows:
        kept = _kept(permissions, existing)
        if kept is not None:
            connection.execute(
                update(overrides)
                .where(overrides.c.override_id == override_id)
                .values(permissions_override=kept[0])
            )
            removed += kept[1]
    return removed


def _claim(connection: Connection) -> bool:
    """Insert the done marker; False when another run (or replica) already did."""

    settings = cast(Table, Setting.__table__)
    values = {
        "key": CLEANUP_DONE_KEY,
        "value": True,
        "category": "internal",
        "updated_at": datetime.now(UTC),
    }
    dialect = postgresql if connection.dialect.name == "postgresql" else sqlite
    statement = (
        dialect.insert(settings)
        .values(**values)
        .on_conflict_do_nothing(index_elements=[settings.c.key])
    )
    return bool(connection.execute(statement).rowcount)


def _kept(permissions: Any, existing: set[str]) -> tuple[dict[str, Any], int] | None:
    """Return the permissions without orphaned IDs and how many went; None if unchanged."""

    if not isinstance(permissions, dict):
        return None
    allowed = permissions.get("allowed_credentials")
    if not isinstance(allowed, list):
        return None
    remaining = [item for item in allowed if str(item) in existing]
    if len(remaining) == len(allowed):
        return None
    return {**permissions, "allowed_credentials": remaining}, len(allowed) - len(remaining)
