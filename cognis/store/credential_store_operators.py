"""Who may operate a vault connection: the operator rows and the one question asked of them.

A row only counts while its agent is still owned by the connection owner, so a transferred or
shared agent never keeps an operator's access. Reads take no lock; a caller that acts on the
answer first locks the connection row (see ``credential_store_locks``) in its own transaction.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.models import Agent, CredentialStoreConnectionRow, CredentialStoreOperatorRow

MODE_READ: Final = "read"
MODE_READ_WRITE: Final = "read_write"
OPERATOR_MODES: Final = (MODE_READ, MODE_READ_WRITE)
# Modes a caller may set today; ``read_write`` stays in the model for a later release.
ACCEPTED_OPERATOR_MODES: Final = (MODE_READ,)


async def operator_mode(
    session: AsyncSession, *, user_email: str, connection_id: str, agent_id: str
) -> str | None:
    """The agent's mode on the user's connection, or ``None`` when it is not an operator."""

    row = (
        await session.execute(
            select(CredentialStoreOperatorRow.mode)
            .join(
                CredentialStoreConnectionRow,
                CredentialStoreConnectionRow.connection_id
                == CredentialStoreOperatorRow.connection_id,
            )
            .join(Agent, Agent.agent_id == CredentialStoreOperatorRow.agent_id)
            .where(
                CredentialStoreOperatorRow.connection_id == connection_id,
                CredentialStoreOperatorRow.agent_id == agent_id,
                CredentialStoreConnectionRow.user_email == user_email,
                Agent.owner_email == user_email,
            )
        )
    ).first()
    return None if row is None else str(row[0])


async def operator_modes(
    session: AsyncSession, *, user_email: str, agent_id: str
) -> dict[str, str]:
    """The agent's mode per connection of the user (only connections it operates)."""

    rows = (
        await session.execute(
            select(CredentialStoreOperatorRow.connection_id, CredentialStoreOperatorRow.mode)
            .join(
                CredentialStoreConnectionRow,
                CredentialStoreConnectionRow.connection_id
                == CredentialStoreOperatorRow.connection_id,
            )
            .join(Agent, Agent.agent_id == CredentialStoreOperatorRow.agent_id)
            .where(
                CredentialStoreOperatorRow.agent_id == agent_id,
                CredentialStoreConnectionRow.user_email == user_email,
                Agent.owner_email == user_email,
            )
        )
    ).all()
    return {str(connection_id): str(mode) for connection_id, mode in rows}
