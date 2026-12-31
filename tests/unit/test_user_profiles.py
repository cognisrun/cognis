"""Usernames and profiles: schema and backfill, account creation, the profile API and people search."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.util import await_only

from cognis.api.app import create_app
from cognis.bootstrap import maybe_seed_initial_admin, run_schema_bootstrap
from cognis.config import load_config
from cognis.core.project_management import ProjectManagementError
from cognis.core.user_deletion import delete_user_data
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import User
from cognis.store.queries import (
    create_agent,
    create_project,
    create_user,
    disable_user,
    list_knowledgebase_share_candidates,
    lock_user,
    update_user,
)
from cognis.store.user_profiles_schema import assign_missing_usernames, ensure_user_profiles
from cognis.store.usernames import (
    UsernameError,
    lock_username,
    person_email,
    username_candidates,
    validate_username,
)

PREVIOUS = "234_work_start_queue"
LATEST = "235_user_profiles"
PROFILE_COLUMNS = {
    "username": True,
    "username_locked_at": True,
    "bio": True,
    "federation_discoverable": False,
    "profile_version": False,
}
ALICE = "alice@example.com"
BOB = "bob@example.com"
ADMIN = "admin@example.com"
START = datetime(2026, 1, 1, tzinfo=UTC)
LONG = "a" * 40

# (email, minutes after START, role, expected username); inserted in reverse, so
# only created_at and email can decide who keeps the plain name.
EXISTING = [
    ("alice@example.com", 0, "user", "alice"),
    ("alice-2@example.com", 1, "user", "alice-2"),
    ("alice@example.net", 2, "user", "alice-3"),
    ("alice@example.org", 2, "user", "alice-4"),
    ("Alice@example.edu", 3, "user", "alice-5"),
    ("admin@example.com", 4, "admin", "user"),
    ("root@example.com", 5, "user", "user-2"),
    ("o'neil+test@example.com", 6, "user", "o-neil-test"),
    ("...@example.com", 7, "user", "user-3"),
    ("žofie@example.com", 8, "user", "ofie"),
    (f"{LONG}@example.com", 9, "user", "a" * 28),
    (f"{LONG}@example.org", 10, "user", "a" * 28 + "-2"),
    ("system@cognis.local", 11, "system", None),
    ("robot@example.com", 12, "service", "robot"),
]
EXPECTED = {email: username for email, _, _, username in EXISTING}


async def _alembic(engine: AsyncEngine, action: str, revision: str) -> None:
    config = Config()
    config.set_main_option("script_location", "cognis/store/migrations")

    def run(connection: sa.Connection) -> None:
        config.attributes["connection"] = connection
        getattr(command, action)(config, revision)
        connection.commit()

    async with engine.connect() as connection:
        await connection.run_sync(run)


async def _columns(engine: AsyncEngine) -> dict[str, bool]:
    async with engine.connect() as connection:
        columns = await connection.run_sync(lambda conn: sa.inspect(conn).get_columns("users"))
    return {
        column["name"]: column["nullable"]
        for column in columns
        if column["name"] in PROFILE_COLUMNS
    }


async def _username_indexes(engine: AsyncEngine) -> list[tuple[Any, bool]]:
    async with engine.connect() as connection:
        indexes = await connection.run_sync(lambda conn: sa.inspect(conn).get_indexes("users"))
    return [(index["column_names"], bool(index["unique"])) for index in indexes]


async def _insert(engine: AsyncEngine, email: str, created_at: datetime, role: str) -> None:
    # Only the columns the previous release writes.
    table = sa.table(
        "users",
        sa.column("email", sa.String),
        sa.column("name", sa.String),
        sa.column("role", sa.String),
        sa.column("created_at", sa.TIMESTAMP(timezone=True)),
        sa.column("updated_at", sa.TIMESTAMP(timezone=True)),
    )
    async with engine.begin() as connection:
        await connection.execute(
            sa.insert(table).values(
                email=email,
                name=f"Name of {email}",
                role=role,
                created_at=created_at,
                updated_at=created_at,
            )
        )


async def _profiles(engine: AsyncEngine) -> dict[str, tuple[Any, ...]]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            sa.select(
                User.email,
                User.username,
                User.federation_discoverable,
                User.profile_version,
                User.name,
                User.username_locked_at,
            )
        )
        return {email: tuple(values) for email, *values in rows}


async def _exercise_schema(engine: AsyncEngine) -> None:
    await _alembic(engine, "upgrade", PREVIOUS)
    assert await _columns(engine) == {}
    for email, minutes, role, _ in reversed(EXISTING):
        await _insert(engine, email, START + timedelta(minutes=minutes), role)
    migrated = {
        email: (username, False, 1, f"Name of {email}", None)
        for email, username in EXPECTED.items()
    }

    await _alembic(engine, "upgrade", LATEST)
    assert await _columns(engine) == PROFILE_COLUMNS
    assert (["username"], True) in await _username_indexes(engine)
    assert await _profiles(engine) == migrated

    await _alembic(engine, "downgrade", PREVIOUS)
    assert await _columns(engine) == {}
    assert (["username"], True) not in await _username_indexes(engine)
    async with engine.connect() as connection:
        assert await connection.scalar(sa.text("SELECT count(*) FROM users")) == len(EXISTING)

    # Startup bootstrap on the old schema gives the same result, and the migration
    # accepts a schema that bootstrap already changed.
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _columns(engine) == PROFILE_COLUMNS
    assert await _profiles(engine) == migrated
    await _alembic(engine, "upgrade", LATEST)
    assert (await _username_indexes(engine)).count((["username"], True)) == 1
    assert await _profiles(engine) == migrated

    # An older replica creates an account mid-upgrade; the next bootstrap names it.
    await _insert(engine, "alice@example.info", START + timedelta(days=1), "user")
    assert (await _profiles(engine))["alice@example.info"][:2] == (None, True)
    await run_schema_bootstrap(engine)
    assert (await _profiles(engine))["alice@example.info"][:2] == ("alice-6", True)

    # Two replicas start on the old schema at the same time.
    if engine.dialect.name == "postgresql":
        await _alembic(engine, "downgrade", PREVIOUS)
        async with engine.connect() as first, engine.connect() as second:
            await first.run_sync(ensure_user_profiles)
            waiting = asyncio.create_task(second.run_sync(ensure_user_profiles))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await first.commit()
            await waiting
            await second.commit()
        assert await _columns(engine) == PROFILE_COLUMNS
        assert (await _profiles(engine))["alice@example.info"][0] == "alice-6"
        await _alembic(engine, "upgrade", LATEST)

    async with create_session_factory(engine)() as session:
        created = await create_user(session, "alice@example.co", None, "!")
        await session.commit()
        assert (created.username, created.federation_discoverable) == ("alice-7", True)
        with pytest.raises(IntegrityError):
            await create_user(session, "alice@example.co", None, "!")
        await session.rollback()
        system = await create_user(session, "second-system@cognis.local", None, "!", role="system")
        assert system.username is None


async def _exercise_races(engine: AsyncEngine) -> None:
    await run_schema_bootstrap(engine)
    factory = create_session_factory(engine)

    async def create(email: str) -> str | None:
        async with factory() as session:
            user = await create_user(session, email, None, "!")
            await session.commit()
            return user.username

    # Another account takes the same generated username but has not committed yet.
    async with factory() as first:
        await create_user(first, ALICE, None, "!")
        waiting = asyncio.create_task(create("alice@example.org"))
        await asyncio.sleep(0.2)
        assert not waiting.done()
        await first.commit()
    assert await waiting == "alice-2"

    names = await asyncio.gather(*(create(f"bob@site{number}.example.com") for number in range(5)))
    assert sorted(map(str, names)) == ["bob", "bob-2", "bob-3", "bob-4", "bob-5"]

    # A first federation use that is still in its transaction beats a waiting change.
    async def change() -> str:
        async with factory() as session:
            with pytest.raises(UsernameError) as refused:
                await update_user(session, ALICE, username="alicia")
            return refused.value.code

    async with factory() as using:
        assert await lock_username(using, ALICE) == "alice"
        changing = asyncio.create_task(change())
        await asyncio.sleep(0.2)
        assert not changing.done()
        await using.commit()
    assert await changing == "username_locked"

    async with factory() as session:
        locked_at = (await session.get_one(User, ALICE)).username_locked_at
        assert locked_at is not None
        assert await lock_username(session, ALICE) == "alice"
        assert (await session.get_one(User, ALICE)).username_locked_at == locked_at
        # The lock belongs to the caller's transaction.
        assert await lock_username(session, "alice@example.org") == "alice-2"
        await session.rollback()
        assert (await session.get_one(User, "alice@example.org")).username_locked_at is None


@pytest.fixture
async def sqlite_engine(tmp_path: Path) -> Any:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'profiles.db'}")
    yield engine
    await engine.dispose()


async def test_migration_and_bootstrap_on_sqlite(sqlite_engine: AsyncEngine) -> None:
    await _exercise_schema(sqlite_engine)


async def test_migration_and_bootstrap_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise_schema(postgres_migration_engine)


async def test_concurrent_usernames_on_sqlite(sqlite_engine: AsyncEngine) -> None:
    await _exercise_races(sqlite_engine)


async def test_concurrent_usernames_on_postgresql(postgres_migration_engine: AsyncEngine) -> None:
    await _exercise_races(postgres_migration_engine)


# --- Usernames of deleted accounts ---


async def _delete(session: AsyncSession, email: str) -> None:
    await disable_user(session, email, ADMIN)
    await delete_user_data(session, email, actor_email=ADMIN, artifact_store=None)


async def _retired(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as connection:
        rows = await connection.execute(sa.text("SELECT * FROM retired_usernames"))
        # The name and the time, and nothing about whose it was.
        assert set(rows.keys()) == {"username", "retired_at"}
        return sorted(row.username for row in rows)


class _Hasher:
    def hash(self, password: str) -> str:
        return "!"


async def _exercise_retirement(engine: AsyncEngine) -> None:
    # The formal migrations alone, because production does not run the bootstrap.
    await _alembic(engine, "upgrade", "head")
    factory = create_session_factory(engine)

    async with factory() as session:
        for email in (ALICE, BOB):
            await create_user(session, email, None, "!")
        await lock_username(session, ALICE)
        await session.commit()
        for email in (ALICE, BOB):
            await _delete(session, email)
        await session.rollback()
    # The retirement belongs to the deletion.
    assert await _retired(engine) == []
    async with factory() as session:
        for email in (ALICE, BOB):
            await _delete(session, email)
        await session.commit()
    # Nobody elsewhere ever saw bob's name.
    assert await _retired(engine) == ["alice"]

    # No other person exists, and still the name is not free for the first admin.
    config = replace(
        load_config(), initial_admin_email="alice@example.org", initial_admin_password="synthetic"
    )
    async with factory() as session:
        await maybe_seed_initial_admin(session, config, _Hasher())
        # The same email is a new account as well.
        again = await create_user(session, ALICE, None, "!")
        assert again.username == "alice-3"
        assert (await create_user(session, "bob@example.org", None, "!")).username == "bob"
        await session.commit()
        assert (await session.get_one(User, "alice@example.org")).username == "alice-2"
        # People cannot tell a retired name from one in use.
        answers = set()
        for taken in ("alice", "Alice", "alice-2"):
            with pytest.raises(UsernameError) as refused:
                await update_user(session, "bob@example.org", username=taken)
            answers.add((refused.value.status, refused.value.code, str(refused.value)))
        assert answers == {(409, "username_taken", "This username is already taken.")}
        await session.rollback()

    # During the upgrade a replica that knows no retired names gives one away. That account
    # can be deleted like any other.
    await _insert(engine, "alice@example.dev", START, "user")
    async with factory() as session:
        retired_at = await session.scalar(sa.text("SELECT retired_at FROM retired_usernames"))
        await session.execute(
            sa.text("UPDATE users SET username = 'alice' WHERE email = 'alice@example.dev'")
        )
        assert await lock_username(session, "alice@example.dev") == "alice"
        await _delete(session, "alice@example.dev")
        await session.commit()
        again = await session.scalar(sa.text("SELECT retired_at FROM retired_usernames"))
        assert again == retired_at is not None

    # Accounts that an older replica created get their names later, at startup or when used.
    await _insert(engine, "alice@example.net", START, "user")
    async with factory() as session:
        assert await lock_username(session, "alice@example.net") == "alice-4"
        await session.commit()
    await _insert(engine, "alice@example.edu", START, "user")
    async with engine.begin() as connection:
        await connection.run_sync(assign_missing_usernames)
    assert (await _profiles(engine))["alice@example.edu"][0] == "alice-5"
    await _insert(engine, "alice@example.info", START, "user")
    await run_schema_bootstrap(engine)
    assert (await _profiles(engine))["alice@example.info"][0] == "alice-6"
    assert await _retired(engine) == ["alice"]


async def test_a_fixed_username_is_never_given_again_on_sqlite(sqlite_engine: AsyncEngine) -> None:
    await _exercise_retirement(sqlite_engine)


async def test_a_fixed_username_is_never_given_again_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise_retirement(postgres_migration_engine)


async def _exercise_deletion_races(engine: AsyncEngine) -> None:
    """People want a name while another replica deletes the account that had it."""
    await run_schema_bootstrap(engine)
    factory = create_session_factory(engine)
    async with factory() as session:
        for email in (ALICE, BOB, ADMIN):
            await create_user(session, email, None, "!")
        await lock_username(session, ALICE)
        await session.commit()
    for number in range(3):
        await _insert(engine, f"dave@site{number}.example.com", START, "user")

    async def choose(username: str) -> str:
        async with factory() as session:
            try:
                await update_user(session, BOB, username=username)
            except UsernameError as refused:
                return refused.code
            await session.commit()
            return username

    async def create(email: str) -> str | None:
        async with factory() as session:
            user = await create_user(session, email, None, "!")
            await session.commit()
            return user.username

    async def use(email: str) -> str:
        async with factory() as session:
            username = await lock_username(session, email)
            await session.commit()
            return username

    # The deletion is not committed yet when the others look.
    async with factory() as deleting:
        await _delete(deleting, ALICE)
        racers = asyncio.gather(choose("alice"), create("alice@example.org"))
        await asyncio.sleep(0.3)
        await deleting.commit()
    assert await racers == ["username_taken", "alice-2"]

    # The name was free when the others looked. Before they could write it, somebody took
    # it, used it with another instance, and was deleted.
    async with factory() as deleting:
        await create_user(deleting, "dave@example.com", None, "!")
        waiting = [
            asyncio.create_task(racer)
            for racer in (
                choose("dave"),
                create("dave@example.org"),
                use("dave@site0.example.com"),
            )
        ]
        await asyncio.sleep(0.3)
        assert not any(racer.done() for racer in waiting)
        assert await lock_username(deleting, "dave@example.com") == "dave"
        await _delete(deleting, "dave@example.com")
        await deleting.commit()
    chosen, *generated = await asyncio.gather(*waiting)
    assert chosen == "username_taken"
    assert sorted(map(str, generated)) == ["dave-2", "dave-3"]
    profiles = await _profiles(engine)
    # Getting the name late is still a change of the profile.
    assert profiles["dave@site0.example.com"][2] == 2
    assert profiles[BOB][0] == "bob"
    assert await _retired(engine) == ["alice", "dave"]

    # Startup repair on one replica, while another one deletes.
    async with factory() as session:
        await create_user(session, "zoe@example.com", None, "!")
        await lock_username(session, "zoe@example.com")
        await session.commit()
    await _insert(engine, "zoe@example.org", START, "user")

    async def repair() -> None:
        async with engine.begin() as connection:
            await connection.run_sync(assign_missing_usernames)

    async with factory() as deleting:
        await _delete(deleting, "zoe@example.com")
        repairing = asyncio.create_task(repair())
        await asyncio.sleep(0.3)
        assert not repairing.done()
        await deleting.commit()
    await repairing
    assert (await _profiles(engine))["zoe@example.org"][0] == "zoe-2"


async def test_startup_repair_on_sqlite_keeps_writers_out(
    sqlite_engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await run_schema_bootstrap(sqlite_engine)
    await _insert(sqlite_engine, ALICE, START, "user")

    def retired_meanwhile(email: str) -> Iterator[str]:
        # The repair knows all names by now. Another process gives one up.
        with (
            contextlib.closing(sqlite3.connect(tmp_path / "profiles.db", timeout=0)) as other,
            contextlib.suppress(sqlite3.OperationalError),
        ):
            other.execute("INSERT INTO retired_usernames VALUES ('alice', '2026-01-01 00:00:00')")
            other.commit()
        return username_candidates(email)

    monkeypatch.setattr("cognis.store.user_profiles_schema.username_candidates", retired_meanwhile)
    async with sqlite_engine.begin() as connection:
        await connection.run_sync(assign_missing_usernames)
    assert (await _profiles(sqlite_engine))[ALICE][0] == "alice"
    assert await _retired(sqlite_engine) == []


async def test_startup_repair_never_blocks_who_changes_an_account(
    postgres_migration_engine: AsyncEngine,
) -> None:
    """Neither the repair nor the other transaction has to be aborted as a deadlock."""
    engine = postgres_migration_engine
    await run_schema_bootstrap(engine)
    for email in (ALICE, BOB):
        await _insert(engine, email, START, "user")

    async def repair() -> None:
        async with asyncio.timeout(10), engine.begin() as connection:
            await connection.run_sync(assign_missing_usernames)

    # Alice's profile is being edited: her row is held, but not written yet.
    async with create_session_factory(engine)() as editing:
        await lock_user(editing, ALICE)
        repairing = asyncio.create_task(repair())
        await asyncio.sleep(0.3)
        await update_user(editing, ALICE, bio="Likes tea")
        await editing.commit()
    await repairing
    profiles = await _profiles(engine)
    # The repair did not wait for her, and named everybody else.
    assert (profiles[ALICE][0], profiles[BOB][0]) == (None, "bob")

    # Next time she logs in just when the repair is about to lock the table.
    async def login() -> None:
        async with engine.begin() as connection:
            await connection.execute(
                sa.update(User).where(User.email == ALICE).values(last_login_at=START)
            )

    logins: list[asyncio.Future[None]] = []

    def while_locking(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith("LOCK TABLE"):
            logins.append(asyncio.ensure_future(login()))
            await_only(asyncio.sleep(0.3))

    sa.event.listen(engine.sync_engine, "before_cursor_execute", while_locking)
    await repair()
    [logged_in] = logins
    await logged_in
    username, _, version, *_ = (await _profiles(engine))[ALICE]
    assert (username, version) == ("alice", 3)


async def test_a_name_whose_account_is_being_deleted_on_sqlite(sqlite_engine: AsyncEngine) -> None:
    await _exercise_deletion_races(sqlite_engine)


async def test_a_name_whose_account_is_being_deleted_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise_deletion_races(postgres_migration_engine)


@pytest.mark.parametrize(
    ("typed", "stored"),
    [("Alice", "alice"), (" a ", "a"), ("a.b_c-9", "a.b_c-9"), ("x" * 32, "x" * 32)],
)
def test_valid_usernames(typed: str, stored: str) -> None:
    assert validate_username(typed) == stored


@pytest.mark.parametrize(
    "typed", ["", "-a", "a.", "a b", "a@b", "é", "x" * 33, "alice\n\nbob", "Admin", "noreply"]
)
def test_refused_usernames(typed: str) -> None:
    with pytest.raises(UsernameError) as refused:
        validate_username(typed)
    assert refused.value.status == 400


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[TestClient]:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:

        async def seed() -> None:
            async with client.app.state.session_factory() as session:
                for email, name, role in (
                    (ALICE, "Alice Example", "user"),
                    (BOB, None, "user"),
                    (ADMIN, "Admin", "admin"),
                ):
                    await create_user(session, email, name, "!", role=role)
                await update_user(session, BOB, username="bobby")
                await create_project(
                    session, project_id="proj_1", owner_email=ALICE, name="Synthetic project"
                )
                await create_agent(
                    session, agent_id="helper", owner_email=ALICE, name="helper", status="active"
                )
                await session.commit()

        client.portal.call(seed)
        yield client


def _headers(client: TestClient, email: str, role: str = "user") -> dict[str, str]:
    token = client.app.state.auth_provider.sign_access_token(email, None, role)
    return {"Authorization": f"Bearer {token}"}


def test_a_person_edits_their_own_profile(client: TestClient) -> None:
    alice = _headers(client, ALICE)
    profile = client.get("/api/auth/me", headers=alice).json()
    assert profile["username"] == "alice"
    assert (profile["bio"], profile["username_locked_at"]) == (None, None)
    assert (profile["federation_discoverable"], profile["profile_version"]) == (True, 1)

    def patch(**changes: Any) -> dict[str, Any]:
        response = client.patch("/api/auth/me", headers=alice, json=changes)
        assert response.status_code == 200, response.text
        return dict(response.json())

    assert patch(username="Alice.E")["username"] == "alice.e"
    assert patch(bio="  Likes synthetic data.  ")["bio"] == "Likes synthetic data."
    assert patch(name="Alice E")["profile_version"] == 4
    # Discoverability is not part of the public profile; saving the same values changes nothing.
    assert patch(federation_discoverable=False)["federation_discoverable"] is False
    same = patch(username="alice.e", name="Alice E", bio="Likes synthetic data.")
    assert same["profile_version"] == 4
    cleared = patch(bio="")
    assert (cleared["bio"], cleared["profile_version"]) == (None, 5)
    assert client.get("/api/auth/me", headers=alice).json() == cleared

    def refused(**changes: Any) -> tuple[int, str]:
        response = client.patch("/api/auth/me", headers=alice, json=changes)
        return response.status_code, response.json()["error"]["code"]

    assert refused(username="bobby") == (409, "username_taken")
    assert refused(username="root") == (400, "validation_error")
    # A refused username leaves the rest of the same request unsaved.
    assert refused(username="not valid", name="Changed") == (400, "validation_error")
    assert client.patch("/api/auth/me", headers=alice, json={"bio": "x" * 281}).status_code == 422
    assert client.get("/api/auth/me", headers=alice).json() == cleared


def test_a_locked_username_stays_fixed_for_the_person_and_the_admin(client: TestClient) -> None:
    alice, admin = _headers(client, ALICE), _headers(client, ADMIN, "admin")
    path = f"/api/v1/admin/users/{ALICE}"
    assert client.patch(path, headers=alice, json={"username": "al"}).status_code == 403
    changed = client.patch(path, headers=admin, json={"username": "al"})
    assert (changed.status_code, changed.json()["username"]) == (200, "al")

    async def lock() -> None:
        async with client.app.state.session_factory() as session:
            await lock_username(session, ALICE)
            await session.commit()

    client.portal.call(lock)
    for url, headers in (("/api/auth/me", alice), (path, admin)):
        response = client.patch(url, headers=headers, json={"username": "alice"})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "username_locked"
        # Forms send the unchanged username along with other edits.
        assert (
            client.patch(url, headers=headers, json={"username": "al", "name": "A"}).status_code
            == 200
        )
    listed = client.get("/api/v1/admin/users", headers=admin).json()["items"]
    user = next(item for item in listed if item["email"] == ALICE)
    assert user["username"] == "al" and user["username_locked_at"]


def test_a_retired_username_looks_taken_to_the_person_and_the_admin(client: TestClient) -> None:
    alice, admin = _headers(client, ALICE), _headers(client, ADMIN, "admin")

    async def lock() -> None:
        async with client.app.state.session_factory() as session:
            await lock_username(session, BOB)
            await session.commit()

    client.portal.call(lock)
    account = f"/api/v1/admin/users/{BOB}"
    own, managed = "/api/auth/me", f"/api/v1/admin/users/{ALICE}"

    def ask(url: str, headers: dict[str, str]) -> tuple[int, Any]:
        answer = client.patch(url, headers=headers, json={"username": "bobby"})
        error = answer.json()["error"]
        return answer.status_code, {key: error[key] for key in ("code", "message")}

    in_use = [ask(own, alice), ask(managed, admin)]
    assert client.post(f"{account}/disable", headers=admin).status_code == 200
    assert client.delete(f"{account}?confirm=true", headers=admin).status_code == 200
    assert [ask(own, alice), ask(managed, admin)] == in_use
    assert in_use[0][0] == 409
    # An admin who creates the account again gets a new name for it.
    created = client.post(
        "/api/v1/admin/users",
        headers=admin,
        json={"email": "bobby@example.com", "password": "synthetic-password", "role": "user"},
    )
    assert created.json()["username"] == "bobby-2", created.text


def test_people_are_found_and_shared_with_by_username(client: TestClient) -> None:
    alice = _headers(client, ALICE)
    app = client.app

    def find(query: str) -> list[dict[str, Any]]:
        service = app.state.project_management_service
        return list(client.portal.call(service.find_recipients, "proj_1", ALICE, query))

    async def candidates(query: str) -> list[str]:
        async with app.state.session_factory() as session:
            rows = await list_knowledgebase_share_candidates(
                session, owner_email=ALICE, query=query
            )
            return [row.email for row in rows]

    async def rename_bob(username: str) -> None:
        async with app.state.session_factory() as session:
            await update_user(session, BOB, username=username)
            await session.commit()

    bob = [{"email": BOB, "name": None, "username": "bobby"}]
    assert find("Bobby") == find("@bobby") == find(BOB) == bob
    # Bob set no name: part of his username must not reveal him, as part of his email does not.
    # A short username needs the "@"; short names are never searched.
    client.portal.call(rename_bob, "b")
    assert [person["email"] for person in find("@b")] == [BOB]
    assert client.portal.call(candidates, "@b") == [BOB]
    with pytest.raises(ProjectManagementError):
        find("b")
    client.portal.call(rename_bob, "bobby")
    assert find("bobb") == find("bob@example") == find("@alice") == []

    assert client.portal.call(candidates, "obby") == [BOB]
    assert client.portal.call(candidates, "@bo") == [BOB]
    assert client.portal.call(candidates, "@b") == []

    shared = client.post(
        "/api/v1/projects/proj_1/grants",
        headers=alice,
        json={"grantee_user_email": "@Bobby", "permission": "member"},
    )
    assert shared.status_code == 201, shared.text
    assert shared.json()["grantee_user_email"] == BOB
    assert shared.json()["grantee_username"] == "bobby"
    grants = client.get("/api/v1/projects/proj_1/grants", headers=alice).json()
    assert [grant["grantee_username"] for grant in grants] == ["bobby"]
    detail = client.get("/api/v1/projects/proj_1", headers=alice).json()
    assert detail["owner_username"] == "alice"
    assert [grant["grantee_username"] for grant in detail["grants"]] == ["bobby"]

    agent_share = client.post(
        "/api/v1/agents/helper/shares",
        headers=alice,
        json={"grantee_email": "bobby", "executor_scope": "grantee_executor"},
    )
    assert agent_share.status_code == 201, agent_share.text
    assert agent_share.json()["grantee_user_email"] == BOB
    listed = client.get("/api/v1/agents/helper/shares", headers=alice).json()
    assert [grant["grantee_username"] for grant in listed] == ["bobby"]
    unknown = client.post(
        "/api/v1/agents/helper/shares",
        headers=alice,
        json={"grantee_email": "nobody", "executor_scope": "grantee_executor"},
    )
    assert unknown.status_code == 404

    async def disable_bob() -> None:
        async with app.state.session_factory() as session:
            await disable_user(session, BOB, ADMIN)
            await session.commit()

    client.portal.call(disable_bob)
    assert find("bobby") == client.portal.call(candidates, "bobby") == []


async def test_startup_and_federation_use_name_an_account_of_an_older_replica(
    sqlite_engine: AsyncEngine,
) -> None:
    await run_schema_bootstrap(sqlite_engine)
    await _insert(sqlite_engine, ALICE, START, "user")
    await _insert(sqlite_engine, BOB, START, "user")
    async with create_session_factory(sqlite_engine)() as session:
        assert await lock_username(session, BOB) == "bob"
        await session.commit()
    assert (await _profiles(sqlite_engine))[BOB][2] == 2
    async with sqlite_engine.begin() as connection:
        await connection.run_sync(assign_missing_usernames)
    profiles = await _profiles(sqlite_engine)
    assert {email: (row[0], row[2]) for email, row in profiles.items()} == {
        ALICE: ("alice", 2),
        BOB: ("bob", 2),
    }


async def test_an_email_wins_over_someone_elses_username(sqlite_engine: AsyncEngine) -> None:
    await run_schema_bootstrap(sqlite_engine)
    async with create_session_factory(sqlite_engine)() as session:
        # Account identifiers are not validated as emails, so one may look like a username.
        await create_user(session, "carol", None, "!")
        await update_user(session, "carol", username="carol.b")
        await create_user(session, ALICE, None, "!")
        await update_user(session, ALICE, username="carol")
        assert await person_email(session, "carol") == "carol"
        assert await person_email(session, "@carol") == ALICE
        assert await person_email(session, " Bob@Example.com ") == "Bob@Example.com"
        assert await person_email(session, " Alice@Example.com ") == ALICE
        # An identifier in mixed case is not somebody's lower-case username.
        await create_user(session, "Dave", None, "!")
        await update_user(session, "Dave", username="dave.b")
        await create_user(session, BOB, None, "!")
        await update_user(session, BOB, username="dave")
        assert await person_email(session, "Dave") == "Dave"
        assert await person_email(session, "dave") == BOB
