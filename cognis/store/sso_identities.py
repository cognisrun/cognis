"""Persistence of single sign-on identities (``user_sso_identities``)."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.models import User, UserSsoIdentity


async def identity_for(
    session: AsyncSession, *, issuer: str, subject: str
) -> UserSsoIdentity | None:
    """Return the link of an identity, read again from the database."""
    identity: UserSsoIdentity | None = await session.scalar(
        select(UserSsoIdentity)
        .where(UserSsoIdentity.issuer == issuer, UserSsoIdentity.subject == subject)
        .execution_options(populate_existing=True)
    )
    return identity


async def user_identity(
    session: AsyncSession, *, user_email: str, provider_id: str
) -> UserSsoIdentity | None:
    """Return the identity a user has at a provider; there is at most one."""
    identity: UserSsoIdentity | None = await session.scalar(
        select(UserSsoIdentity).where(
            UserSsoIdentity.user_email == user_email, UserSsoIdentity.provider_id == provider_id
        )
    )
    return identity


async def user_identities(
    session: AsyncSession, emails: Collection[str]
) -> dict[str, list[UserSsoIdentity]]:
    """Return the identities of each account that has some, oldest link first."""
    if not emails:
        return {}
    rows = await session.scalars(
        select(UserSsoIdentity)
        .where(UserSsoIdentity.user_email.in_(emails))
        .order_by(UserSsoIdentity.created_at, UserSsoIdentity.identity_id)
    )
    result: dict[str, list[UserSsoIdentity]] = {}
    for row in rows:
        result.setdefault(row.user_email, []).append(row)
    return result


async def create_identity(
    session: AsyncSession,
    *,
    provider_id: str,
    issuer: str,
    subject: str,
    user_email: str,
    provider_email: str | None,
    signed_in: bool,
) -> UserSsoIdentity:
    """Link an identity to a user.

    Raises ``IntegrityError`` when the identity or the user's link at this provider exists
    already, which is how a concurrent link is detected.
    """
    now = datetime.now(UTC)
    identity = UserSsoIdentity(
        identity_id=f"sso_{uuid.uuid4().hex}",
        provider_id=provider_id,
        issuer=issuer,
        subject=subject,
        user_email=user_email,
        provider_email=provider_email,
        created_at=now,
        last_login_at=now if signed_in else None,
    )
    session.add(identity)
    await session.flush()
    return identity


async def delete_identity(session: AsyncSession, *, user_email: str, provider_id: str) -> bool:
    """Remove a user's link at a provider. Returns whether there was one."""
    result = await session.execute(
        delete(UserSsoIdentity)
        .where(UserSsoIdentity.user_email == user_email, UserSsoIdentity.provider_id == provider_id)
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0


async def users_with_email(session: AsyncSession, email: str) -> list[User]:
    """Return every user whose email equals ``email`` when letter case is ignored."""
    result = await session.scalars(
        select(User).where(func.lower(User.email) == email.lower()).order_by(User.email)
    )
    return list(result)
