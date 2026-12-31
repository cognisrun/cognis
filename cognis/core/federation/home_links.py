"""The home identity of accounts here: which one, and how it ends (spec section 16.2).

Works also while federation is inactive. :mod:`cognis.core.federation.home_login` links one.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.federation.identity import FederatedHandle, InstanceOrigin, origin_authority
from cognis.core.federation.instances import affected_rows
from cognis.mfa import revoke_user_auth_sessions
from cognis.store.federation_models import FederationHomeLinkRow, FederationInstanceRow
from cognis.store.queries import lock_user


async def home_identities(session: AsyncSession, emails: Collection[str]) -> dict[str, str]:
    """Return the handle of the home identity of each account that has one."""
    rows = await session.execute(
        select(
            FederationHomeLinkRow.user_email,
            FederationHomeLinkRow.username,
            FederationInstanceRow.origin,
        )
        .join(
            FederationInstanceRow,
            FederationInstanceRow.instance_id == FederationHomeLinkRow.instance_id,
        )
        .where(FederationHomeLinkRow.user_email.in_(emails))
    )
    return {
        email: str(FederatedHandle(username, origin_authority(InstanceOrigin(origin))))
        for email, username, origin in rows.tuples()
    }


async def unlink_home(session: AsyncSession, email: str) -> bool:
    """Remove an account's home identity. False when it had none. The caller commits.

    It also signs the account out everywhere, as a new password does: whoever came in through
    the home instance has to leave too, and no sign-in or linking that is under way goes on.
    """
    await lock_user(session, email, no_key=True)
    result = await session.execute(
        delete(FederationHomeLinkRow)
        .where(FederationHomeLinkRow.user_email == email)
        .execution_options(synchronize_session=False)
    )
    if not affected_rows(result):
        return False
    await revoke_user_auth_sessions(session, user_email=email)
    return True
