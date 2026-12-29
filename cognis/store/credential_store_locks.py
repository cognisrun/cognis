"""Row locks that serialize vault connections against the credentials they relate to.

The rule on SQLite and PostgreSQL alike: a transaction that checks a relation first writes the
row it checks, and only then reads. On PostgreSQL the no-op ``UPDATE`` is a row lock; on SQLite
it takes the database write lock (and a deferred transaction only begins at its first write).

Lock order is connection, then credentials, then agents (sorted by ID). A link approval takes
its notification claim first. Nothing may take them in reverse.

``updated_at`` is set to itself so the ``onupdate`` default does not move the row's timestamp.
"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.models import CredentialRow, CredentialStoreConnectionRow


async def lock_connection(session: AsyncSession, *, user_email: str, connection_id: str) -> bool:
    """Lock the user's connection row; ``False`` when it does not exist (or is not theirs)."""

    result = await session.execute(
        update(CredentialStoreConnectionRow)
        .where(
            CredentialStoreConnectionRow.connection_id == connection_id,
            CredentialStoreConnectionRow.user_email == user_email,
        )
        .values(updated_at=CredentialStoreConnectionRow.updated_at)
    )
    return bool(getattr(result, "rowcount", 0))


async def lock_credential(session: AsyncSession, *, user_email: str, credential_id: str) -> bool:
    """Lock the user's credential row; ``False`` when it does not exist."""

    result = await session.execute(
        update(CredentialRow)
        .where(
            CredentialRow.user_email == user_email,
            CredentialRow.credential_id == credential_id,
        )
        .values(updated_at=CredentialRow.updated_at)
    )
    return bool(getattr(result, "rowcount", 0))
