"""Schema and backfill for usernames and profiles (migration 235)."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from cognis.store.models import RetiredUsernameRow
from cognis.store.usernames import username_candidates

USER_PROFILE_COLUMNS = (
    "username",
    "username_locked_at",
    "bio",
    "federation_discoverable",
    "profile_version",
)
USERNAME_INDEX = "uq_users_username"

_COLUMN_TYPES: tuple[tuple[str, sa.types.TypeEngine[Any], str], ...] = (
    ("username", sa.String(32), ""),
    ("username_locked_at", sa.TIMESTAMP(timezone=True), ""),
    ("bio", sa.String(280), ""),
    ("federation_discoverable", sa.Boolean(), " NOT NULL DEFAULT TRUE"),
    ("profile_version", sa.Integer(), " NOT NULL DEFAULT 1"),
)
_USERS = sa.table(
    "users",
    sa.column("email", sa.String),
    sa.column("role", sa.String),
    sa.column("created_at", sa.TIMESTAMP(timezone=True)),
    sa.column("username", sa.String),
    sa.column("federation_discoverable", sa.Boolean),
    sa.column("profile_version", sa.Integer),
)


def ensure_user_profiles(connection: Connection) -> None:
    """Add the profile columns, give every person a username, and enforce uniqueness.

    Accounts that exist when ``federation_discoverable`` is added opt out; the column
    default covers later accounts.
    """
    inspector = sa.inspect(connection)
    if not inspector.has_table("users"):
        return
    existing = {column["name"] for column in inspector.get_columns("users")}
    if connection.dialect.name == "postgresql" and not existing.issuperset(USER_PROFILE_COLUMNS):
        # Another replica may be adding the columns right now: wait for it, then look again.
        connection.execute(sa.text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
        inspector = sa.inspect(connection)
        existing = {column["name"] for column in inspector.get_columns("users")}
    indexes = {index["name"] for index in inspector.get_indexes("users")}
    # The column's existence marks the opt-out as done, so both commit together. The
    # savepoint opens a real transaction even where pysqlite would run ALTER in autocommit.
    with connection.begin_nested():
        for name, column_type, suffix in _COLUMN_TYPES:
            if name not in existing:
                ddl = column_type.compile(dialect=connection.dialect)
                connection.execute(sa.text(f"ALTER TABLE users ADD COLUMN {name} {ddl}{suffix}"))
        if "federation_discoverable" not in existing:
            connection.execute(sa.update(_USERS).values(federation_discoverable=False))
        assign_missing_usernames(connection, first_time="username" not in existing)
        if USERNAME_INDEX not in indexes:
            connection.execute(sa.text(f"CREATE UNIQUE INDEX {USERNAME_INDEX} ON users (username)"))


def assign_missing_usernames(connection: Connection, *, first_time: bool = False) -> None:
    """Name every person who has no username yet.

    The initial backfill (``first_time``) is part of profile version 1. A later one
    changes a profile that may already have been read, so it raises the version.

    Startup runs this in every schema mode: an older replica may still create accounts
    without one after the migration, until the rollout ends. An account that another
    transaction holds is left out. It gets its name on its first use or the next startup.
    """
    missing = (
        sa.select(_USERS.c.email)
        .where(_USERS.c.username.is_(None), _USERS.c.role != "system")
        .order_by(_USERS.c.created_at, _USERS.c.email)
    )
    if connection.execute(missing.limit(1)).first() is None:
        return
    # Nobody may take or give up a name between the look at all of them and the last write.
    if connection.dialect.name == "postgresql":
        # Another replica may be creating accounts or running this same backfill.
        connection.execute(sa.text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
        # Whoever holds an account now can only read it, and waits for this lock to change
        # it. Waiting for them in turn would be a deadlock.
        emails = connection.scalars(missing.with_for_update(skip_locked=True)).all()
    else:
        # Only a write takes the lock of SQLite. This one changes nothing.
        connection.execute(
            sa.update(_USERS).where(_USERS.c.username.is_(None)).values(username=None)
        )
        emails = connection.scalars(missing).all()
    taken = set(
        connection.scalars(sa.select(_USERS.c.username).where(_USERS.c.username.is_not(None)))
    )
    # Migration 235 runs this too, before the table exists and any name could be retired.
    if sa.inspect(connection).has_table(RetiredUsernameRow.__tablename__):
        taken.update(connection.scalars(sa.select(RetiredUsernameRow.username)))
    for email in emails:
        username = next(name for name in username_candidates(email) if name not in taken)
        taken.add(username)
        connection.execute(
            sa.update(_USERS)
            .where(_USERS.c.email == email, _USERS.c.username.is_(None))
            .values(
                username=username,
                profile_version=_USERS.c.profile_version + (0 if first_time else 1),
            )
        )
