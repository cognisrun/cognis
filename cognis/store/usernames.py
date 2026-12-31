"""Usernames: the one owner of their validation, generation, changes, lock and retirement.

Email stays the internal identifier; a username is how people name each other and,
once it is used in federation, a fixed part of a public handle. A fixed one is never
given to another account, also not after its own account was deleted.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.federation.identity import USERNAME_FORMAT
from cognis.store.models import RetiredUsernameRow, User

USERNAME_MAX_LENGTH = 32
RESERVED_USERNAMES = frozenset(
    {
        "abuse",
        "admin",
        "administrator",
        "api",
        "cognis",
        "federation",
        "mail",
        "noreply",
        "postmaster",
        "root",
        "security",
        "support",
        "system",
        "www",
    }
)
_PUNCTUATION = "._-"
_FALLBACK = "user"
# ID of a ``federated_principals`` row; longer than a username can be.
_TARGET_REF = re.compile(r"fpr_[0-9a-f]{32}")
# Leaves room for "-2" to "-999" without changing the base between collisions.
_BASE_LENGTH = USERNAME_MAX_LENGTH - 4


class UsernameError(ValueError):
    """A refused username; ``status``, ``code`` and the message are API-safe."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class RemotePersonError(UsernameError):
    """The reference names a person on another instance, for an action limited to people here."""

    def __init__(self) -> None:
        super().__init__(
            422,
            "remote_person_unsupported",
            "This is not available for people on other Cognis instances. For someone with an "
            "account here, use their email or @username.",
        )


def validate_username(value: str) -> str:
    """Return the stored form of a username a person typed, or raise."""
    username = value.strip().lower()
    if USERNAME_FORMAT.fullmatch(username) is None:
        raise UsernameError(
            400,
            "validation_error",
            "Use 1 to 32 letters a-z, digits, dots, underscores or hyphens. "
            "Start and end with a letter or digit.",
        )
    if username in RESERVED_USERNAMES:
        raise UsernameError(400, "validation_error", "This username is reserved. Choose another.")
    return username


def username_candidates(email: str) -> Iterator[str]:
    """Yield the generated usernames for an account: the base, then ``-2``, ``-3``, ..."""
    local_part = email.rpartition("@")[0] or email
    base = re.sub(r"[^a-z0-9._-]", "-", local_part.lower()).strip(_PUNCTUATION)
    base = base[:_BASE_LENGTH].rstrip(_PUNCTUATION)
    if not base or base in RESERVED_USERNAMES:
        base = _FALLBACK
    yield base
    number = 2
    while True:
        suffix = f"-{number}"
        yield base[: USERNAME_MAX_LENGTH - len(suffix)].rstrip(_PUNCTUATION) + suffix
        number += 1


def username_query(value: str) -> str | None:
    """The username a typed person reference names (``alice`` or ``@alice``), if it can be one."""
    username = value.strip().lower().removeprefix("@")
    return username if USERNAME_FORMAT.fullmatch(username) else None


def _is_retired(username: str) -> ColumnElement[bool]:
    return exists().where(RetiredUsernameRow.username == username)


async def username_taken(session: AsyncSession, username: str) -> bool:
    """Whether an account has this username, or a deleted one had it fixed.

    One statement, so an account that is deleted meanwhile counts as one or the other.
    """
    in_use = exists().where(User.username == username)
    return bool(await session.scalar(select(or_(in_use, _is_retired(username)))))


class _RetiredMeanwhileError(Exception):
    """The name was fixed for another account, which is gone since the first look."""


async def _write_username(session: AsyncSession, email: str, username: str) -> bool:
    """Set a username; False when it is taken, or another account concurrently takes it.

    The caller's transaction must already hold the user's row, so SQLite is in a
    write transaction and the savepoint does not commit on release.
    """
    if await username_taken(session, username):
        return False
    try:
        async with session.begin_nested():
            await session.execute(update(User).where(User.email == email).values(username=username))
            # The write waits for whoever took the name since the look above, and succeeds if
            # that account is deleted. From here on nobody else can take or retire the name.
            if await session.scalar(select(_is_retired(username))):
                raise _RetiredMeanwhileError
    except (IntegrityError, _RetiredMeanwhileError):
        return False
    return True


async def assign_username(session: AsyncSession, email: str) -> str:
    """Give an account without a username its generated one and return it.

    Like every write of a username, it needs the user's row held by this transaction.
    """
    candidates = username_candidates(email)
    while not await _write_username(session, email, username := next(candidates)):
        pass
    return username


async def retire_username(session: AsyncSession, user: User) -> None:
    """Keep the fixed username of an account from everybody else, before it is deleted.

    Call it in the transaction that deletes the account, under its row lock. Other
    instances know the person only by this name, so its next holder would inherit what
    they shared with the person. A name that was never fixed becomes free.
    """
    if user.username is None or user.username_locked_at is None:
        return
    # During an upgrade, a replica that knows no retired names may have given one away.
    if not await session.scalar(select(_is_retired(user.username))):
        session.add(RetiredUsernameRow(username=user.username, retired_at=datetime.now(UTC)))


async def change_username(session: AsyncSession, user: User, value: str) -> bool:
    """Change the username of a row-locked user; True when it is a different one."""
    username = validate_username(value)
    if username == user.username:
        return False
    if user.username_locked_at is not None:
        raise UsernameError(
            409,
            "username_locked",
            "This username is already used with other Cognis instances and can no longer change.",
        )
    if not await _write_username(session, user.email, username):
        raise UsernameError(409, "username_taken", "This username is already taken.")
    return True


async def lock_username(session: AsyncSession, email: str) -> str:
    """Fix a person's username on its first federation use and return it.

    Runs in the caller's transaction and never commits. Repeated calls keep the
    first ``username_locked_at``. The row update serializes with a concurrent
    username change. An account created by an older replica after the migration
    has no username yet and gets its generated one here.
    """
    await session.execute(
        update(User)
        .where(User.email == email, User.role != "system")
        .values(username_locked_at=func.coalesce(User.username_locked_at, datetime.now(UTC)))
        .execution_options(synchronize_session=False)
    )
    user = await session.scalar(
        select(User)
        .where(User.email == email, User.role != "system")
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise LookupError("Only a person's account has a username to lock")
    if user.username is None:
        username = await assign_username(session, email)
        # A refused candidate rolls back a savepoint, which expires the loaded row.
        await session.refresh(user)
        user.profile_version += 1
        await session.flush()
        return username
    return user.username


def names_remote_person(reference: str) -> bool:
    """Whether a reference can only mean someone elsewhere: ``@user@host`` or a ``target_ref``.

    ``user@host`` without the first ``@`` is an email address here.
    """
    reference = reference.strip()
    return _TARGET_REF.fullmatch(reference) is not None or (
        reference.startswith("@") and "@" in reference.removeprefix("@")
    )


async def usernames_by_email(session: AsyncSession, emails: Iterable[str | None]) -> dict[str, str]:
    """Usernames of the given accounts, for identity display."""
    wanted = {email for email in emails if email}
    if not wanted:
        return {}
    rows = await session.execute(
        select(User.email, User.username).where(User.email.in_(wanted), User.username.is_not(None))
    )
    return {email: username for email, username in rows.tuples() if username}


async def person_email(session: AsyncSession, reference: str) -> str:
    """Turn an email or exact username typed as a recipient into that account's email.

    An account identifier (as typed, then in lower case) wins over somebody else's
    username. A reference that names nobody comes back trimmed, so the caller's own
    recipient check decides who may receive access. Pass what the person typed: folding
    its case first could hide the exact identifier. Raises ``RemotePersonError`` for people
    on other instances, so no caller can take a handle for an email address.
    """
    if names_remote_person(reference):
        raise RemotePersonError
    reference = reference.strip()
    identifiers = (reference, reference.lower())
    username = username_query(reference)
    matches: ColumnElement[bool] = User.email.in_(identifiers)
    if username is not None:
        matches = or_(matches, User.username == username)
    emails = set(await session.scalars(select(User.email).where(matches)))
    for identifier in identifiers:
        if identifier in emails:
            return identifier
    return emails.pop() if emails else reference
