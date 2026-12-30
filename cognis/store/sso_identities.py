"""Persistence of single sign-on identities (``user_sso_identities``)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.models import User, UserSsoIdentity


async def get_sso_identity(
    session: AsyncSession, *, issuer: str, subject: str
) -> UserSsoIdentity | None:
    """Return the identity an issuer's subject is bound to."""
    identity: UserSsoIdentity | None = await session.scalar(
        select(UserSsoIdentity).where(
            UserSsoIdentity.issuer == issuer, UserSsoIdentity.subject == subject
        )
    )
    return identity


async def get_user_sso_identity(
    session: AsyncSession, *, issuer: str, user_email: str
) -> UserSsoIdentity | None:
    """Return the identity a user has at an issuer; there is at most one."""
    identity: UserSsoIdentity | None = await session.scalar(
        select(UserSsoIdentity).where(
            UserSsoIdentity.issuer == issuer, UserSsoIdentity.user_email == user_email
        )
    )
    return identity


async def create_sso_identity(
    session: AsyncSession, *, issuer: str, subject: str, user_email: str
) -> UserSsoIdentity:
    """Bind an issuer's subject to a user.

    Raises ``IntegrityError`` when the subject or the user is already bound at
    this issuer, which is how a concurrent first sign-in is detected.
    """
    now = datetime.now(UTC)
    identity = UserSsoIdentity(
        identity_id=f"sso_{uuid.uuid4().hex}",
        issuer=issuer,
        subject=subject,
        user_email=user_email,
        created_at=now,
        last_login_at=now,
    )
    session.add(identity)
    await session.flush()
    return identity


async def delete_user_sso_identity(session: AsyncSession, *, issuer: str, user_email: str) -> bool:
    """Remove a user's identity at an issuer. Returns whether one existed."""
    result = await session.execute(
        delete(UserSsoIdentity).where(
            UserSsoIdentity.issuer == issuer, UserSsoIdentity.user_email == user_email
        )
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0


async def sso_linked_user_emails(
    session: AsyncSession, *, issuer: str, user_emails: Iterable[str]
) -> set[str]:
    """Return which of the users have an identity at the issuer."""
    wanted = set(user_emails)
    if not wanted:
        return set()
    result = await session.execute(
        select(UserSsoIdentity.user_email).where(
            UserSsoIdentity.issuer == issuer, UserSsoIdentity.user_email.in_(wanted)
        )
    )
    return set(result.scalars().all())


async def find_users_by_email_ignoring_case(session: AsyncSession, email: str) -> list[User]:
    """Return every user whose email equals ``email`` when letter case is ignored."""
    result = await session.execute(
        select(User).where(func.lower(User.email) == email.lower()).order_by(User.email)
    )
    return list(result.scalars().all())
