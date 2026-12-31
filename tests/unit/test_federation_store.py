"""What is remembered about other instances: schema, compare-and-set, row limit and retention."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, insert, inspect, select, text
from sqlalchemy.exc import IntegrityError

from cognis.core.federation.events import EventKind, ResourceType
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.federation.instances import InstanceStore, ensure_instance, has_federated
from cognis.core.federation.outbox import OutboundEvent, enqueue_events
from cognis.store.database import create_session_factory
from cognis.store.federation_models import (
    AgentAccessKeyRow,
    ExternalAgentRow,
    FederatedPrincipalRow,
    FederationInstanceRow,
    FederationLoginCodeRow,
)
from cognis.store.federation_schema import (
    ensure_external_agents,
    ensure_federation_a2a,
    ensure_federation_a2a_client,
    ensure_federation_a2a_questions,
    ensure_federation_channels,
    ensure_federation_core,
    ensure_federation_directory,
    ensure_federation_home_login,
    ensure_federation_item_choices,
    ensure_federation_packages,
    ensure_federation_projects,
    ensure_federation_retention,
    ensure_federation_sharing,
)
from cognis.store.models import (
    Agent,
    AppChannelDeliveryRow,
    ChannelAccountRow,
    ChannelDeliveryOutboxRow,
    Conversation,
    ManagedChannelBinding,
    ManagedConversationLink,
    PackageVersionRow,
    User,
)
from tests.unit.federation_env import ALICE, START, A, B, C, Clock, Database, database, record

MIGRATION = "cognis.store.migrations.versions.236_federation_core"
TABLES = ("federation_inbound_sync", "federation_instances", "federation_outbox")

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.fixture
async def db(backend: str, tmp_path: Path) -> AsyncIterator[Database]:
    async with database(backend, tmp_path) as opened:
        yield opened


# --- Schema ---


def _layout(connection: Connection, tables: tuple[str, ...] = TABLES) -> dict[str, Any]:
    inspector = inspect(connection)
    return {
        table: {
            "columns": {
                column["name"]: (str(column["type"]), column["nullable"], column["default"])
                for column in inspector.get_columns(table)
            },
            "key": inspector.get_pk_constraint(table)["constrained_columns"],
            "checks": len(inspector.get_check_constraints(table)),
            "unique": sorted(
                [item["column_names"] for item in inspector.get_unique_constraints(table)]
            ),
            "indexes": {
                index["name"]: (index["column_names"], bool(index["unique"]))
                for index in inspector.get_indexes(table)
            },
            "references": sorted(
                (key["constrained_columns"], key["referred_table"], key["referred_columns"])
                for key in inspector.get_foreign_keys(table)
            ),
        }
        for table in tables
        if inspector.has_table(table)
    }


@both_databases
async def test_bootstrap_and_migration_converge_and_keep_rows(backend: str, tmp_path: Path) -> None:
    migration = importlib.import_module(MIGRATION)

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def seed(connection: Connection) -> None:
        connection.execute(
            text(
                "INSERT INTO federation_instances (instance_id, origin, discovery, "
                "discovery_fetched_at, created_at, last_contact_at) VALUES ('fin_1', "
                "'https://a.example.org', '{}', 1800000000, '2027-01-01 08:00:00+00:00', "
                "'2027-01-02 08:00:00+00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO federation_outbox (instance_id, resource_type, resource_id, kind, "
                "recipient, version, event_id, enqueued_at) VALUES ('fin_1', 'grant', 'g-1', "
                "'resource.updated', 'bob', 9000000000, 'e-1', '2027-01-02 08:00:00+00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO federation_inbound_sync (instance_id, resource_type, resource_id, "
                "kind, recipient, version, received_at) VALUES ('fin_1', 'channel', 'c-1', "
                "'resource.updated', 'alice', 2, '2027-01-02 08:00:00+00:00')"
            )
        )

    def contents(connection: Connection) -> list[list[Any]]:
        return [
            [tuple(row) for row in connection.execute(text(f"SELECT * FROM {table}"))]
            for table in TABLES
        ]

    def exercise(connection: Connection) -> None:
        # Bootstrap first, as after an upgrade that started before its migration ran.
        ensure_federation_core(connection)
        expected = _layout(connection)
        assert set(expected) == set(TABLES)
        assert expected["federation_outbox"]["key"] == [
            "instance_id",
            "resource_type",
            "resource_id",
        ]
        assert expected["federation_outbox"]["references"] == [
            (["instance_id"], "federation_instances", ["instance_id"])
        ]
        assert "BIGINT" in expected["federation_outbox"]["columns"]["version"][0]
        seed(connection)
        rows = contents(connection)
        assert [len(table) for table in rows] == [1, 1, 1]
        ensure_federation_core(connection)
        migrate(connection, "upgrade")
        migrate(connection, "upgrade")
        assert (_layout(connection), contents(connection)) == (expected, rows)

        # The migration alone, on the previous schema.
        migrate(connection, "downgrade")
        assert _layout(connection) == {}
        migrate(connection, "upgrade")
        assert _layout(connection) == expected
        seed(connection)
        ensure_federation_core(connection)
        assert contents(connection) == rows

        # A bootstrap that stopped halfway.
        connection.execute(text("DROP TABLE federation_inbound_sync"))
        ensure_federation_core(connection)
        assert _layout(connection) == expected

    async with (
        database(backend, tmp_path, empty=True) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


SHARING = (
    "federation_instances",
    "federation_inbound_sync",
    "federated_principals",
    "federation_grants",
    "federation_inbound_items",
    "federation_user_blocks",
)
_AT = "'2027-01-02 08:00:00+00:00'"


@both_databases
async def test_the_sharing_tables_converge_and_keep_rows(backend: str, tmp_path: Path) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.237_federation_sharing")

    def run(connection: Connection, *statements: str) -> None:
        for statement in statements:
            connection.execute(text(statement))

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def seed(connection: Connection) -> None:
        run(
            connection,
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'bob', {_AT}, {_AT})",
            "INSERT INTO federation_grants (grant_id, owner_email, owner_username, resource_type, "
            "resource_id, principal_id, capabilities, origin, created_at, updated_at) VALUES "
            "('fgr_1', 'alice@example.com', 'alice', 'document', 'art_1', 'fpr_1', "
            f"'[\"comment\"]', 'share', {_AT}, {_AT})",
            "INSERT INTO federation_inbound_items (item_id, recipient_email, instance_id, kind, "
            "resource_type, remote_id, title, owner_principal_id, capabilities, version, status, "
            "created_at, updated_at) VALUES ('fit_1', 'alice@example.com', 'fin_1', 'document', "
            f"'grant', 'g-1', 'Trip plan', 'fpr_1', '[]', 9000000000, 'declined', {_AT}, {_AT})",
            "INSERT INTO federation_user_blocks (block_id, user_email, principal_id, created_at) "
            f"VALUES ('fbl_1', 'alice@example.com', 'fpr_1', {_AT})",
        )

    def contents(connection: Connection) -> list[list[Any]]:
        return [
            [tuple(row) for row in connection.execute(text(f"SELECT * FROM {table}"))]
            for table in SHARING
        ]

    def exercise(connection: Connection) -> None:
        # The release before: other instances are known, and one event waits for them.
        run(
            connection,
            # Later releases have these, and they refer to the tables of this one.
            "DROP TABLE app_channel_deliveries",
            "DROP TABLE a2a_remote_tasks",
            "DROP TABLE a2a_tasks",
            "ALTER TABLE federation_instances DROP COLUMN dropped_items",
            "ALTER TABLE federation_inbound_sync DROP COLUMN resource",
            "ALTER TABLE federation_inbound_sync DROP COLUMN generation",
            *(f"DROP TABLE {table}" for table in reversed(SHARING[2:])),
            "INSERT INTO users (email, role, is_active, username, created_at, updated_at) VALUES "
            f"('alice@example.com', 'user', true, 'alice', {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federation_outbox (instance_id, resource_type, resource_id, kind, "
            "recipient, version, event_id, enqueued_at) VALUES ('fin_1', 'grant', 'g-1', "
            f"'resource.updated', 'bob', 1, 'e-1', {_AT})",
            "INSERT INTO federation_inbound_sync (instance_id, resource_type, resource_id, kind, "
            "recipient, version, received_at) VALUES ('fin_1', 'grant', 'g-9', "
            f"'resource.updated', 'alice', 1, {_AT})",
        )
        before = _layout(connection, SHARING)
        assert set(before) == {"federation_instances", "federation_inbound_sync"}
        ensure_federation_sharing(connection)
        expected = _layout(connection, SHARING)
        assert set(expected) == set(SHARING)
        assert expected["federation_user_blocks"]["checks"] == 1
        active = expected["federation_grants"]["indexes"]["uq_federation_grants_active"]
        assert active == (["resource_type", "resource_id", "principal_id", "origin"], True)
        assert connection.scalar(text("SELECT dropped_items FROM federation_instances")) == 0
        run(
            connection,
            "UPDATE federation_instances SET dropped_items = 3",
            "UPDATE federation_inbound_sync SET resource = '{}'",
        )
        seed(connection)
        rows = contents(connection)
        assert [len(table) for table in rows] == [1] * 6
        ensure_federation_sharing(connection)
        migrate(connection, "upgrade")
        migrate(connection, "upgrade")
        assert (_layout(connection, SHARING), contents(connection)) == (expected, rows)

        # The older release cannot send declines, but the event is its own.
        run(
            connection,
            "INSERT INTO federation_outbox (instance_id, resource_type, resource_id, kind, "
            "recipient, version, event_id, enqueued_at) VALUES ('fin_1', 'grant_decline', 'g-1', "
            f"'declined', 'alice', 1, 'e-2', {_AT})",
        )
        migrate(connection, "downgrade")
        assert _layout(connection, SHARING) == before
        assert connection.scalars(text("SELECT event_id FROM federation_outbox")).all() == ["e-1"]
        migrate(connection, "upgrade")
        assert _layout(connection, SHARING) == expected
        seed(connection)
        ensure_federation_sharing(connection)
        assert contents(connection)[2:] == rows[2:]

        # A bootstrap that stopped halfway.
        run(connection, "DROP TABLE federation_user_blocks")
        ensure_federation_sharing(connection)
        assert _layout(connection, SHARING) == expected

    async with database(backend, tmp_path) as opened, opened.open().begin() as connection:
        await connection.run_sync(exercise)


RETENTION = ("retired_usernames", "federation_inbound_items")


@both_databases
async def test_retired_names_and_places_converge_and_keep_rows(
    backend: str, tmp_path: Path
) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.238_federation_retention")
    items = "SELECT item_id, status, place_until IS NULL FROM federation_inbound_items"

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def exercise(connection: Connection) -> None:
        expected = _layout(connection, RETENTION)
        assert expected["retired_usernames"]["key"] == ["username"]
        assert set(expected["retired_usernames"]["columns"]) == {"username", "retired_at"}
        # The release before, with an item that was withdrawn there.
        for statement in (
            "DROP TABLE retired_usernames",
            "ALTER TABLE federation_inbound_items DROP COLUMN place_until",
            "INSERT INTO users (email, role, is_active, username, created_at, updated_at) VALUES "
            f"('alice@example.com', 'user', true, 'alice', {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'bob', {_AT}, {_AT})",
            "INSERT INTO federation_inbound_items (item_id, recipient_email, instance_id, kind, "
            "resource_type, remote_id, title, owner_principal_id, capabilities, version, status, "
            "created_at, updated_at) VALUES ('fit_1', 'alice@example.com', 'fin_1', 'document', "
            f"'grant', 'g-1', 'Trip plan', 'fpr_1', '[]', 2, 'revoked', {_AT}, {_AT})",
        ):
            connection.execute(text(statement))
        before = _layout(connection, RETENTION)

        # Bootstrap on the old layout, then the migration on what bootstrap left.
        for step in (ensure_federation_retention, ensure_federation_retention):
            step(connection)
            assert _layout(connection, RETENTION) == expected
        connection.execute(text(f"INSERT INTO retired_usernames VALUES ('carol', {_AT})"))
        connection.execute(text(f"UPDATE federation_inbound_items SET place_until = {_AT}"))
        for _ in range(2):
            migrate(connection, "upgrade")
            assert _layout(connection, RETENTION) == expected
        assert connection.scalar(text("SELECT username FROM retired_usernames")) == "carol"
        assert [tuple(row) for row in connection.execute(text(items))] == [("fit_1", "revoked", 0)]

        # The migration alone, back and forth.
        migrate(connection, "downgrade")
        assert _layout(connection, RETENTION) == before
        migrate(connection, "upgrade")
        assert _layout(connection, RETENTION) == expected
        assert [tuple(row) for row in connection.execute(text(items))] == [("fit_1", "revoked", 1)]

    async with (
        database(backend, tmp_path, tables=("retired_usernames",)) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


DIRECTORY = (
    "users",
    "federation_instances",
    "federated_principals",
    "federation_directory_entries",
)


@both_databases
async def test_the_directory_and_short_handles_converge_and_keep_rows(
    backend: str, tmp_path: Path
) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.241_federation_directory")
    people = (
        "SELECT email, username, federation_listed, short_handle FROM users "
        "WHERE email = 'alice@example.com'"
    )
    known = "SELECT principal_id, username, short_handle FROM federated_principals ORDER BY 1"

    def rows(connection: Connection, query: str) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in connection.execute(text(query))]

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def exercise(connection: Connection) -> None:
        expected = _layout(connection, DIRECTORY)
        for statement in (
            "DROP TABLE federation_directory_entries",
            "DROP INDEX uq_federated_principals_short_handle",
            "ALTER TABLE federated_principals DROP COLUMN short_handle",
            "ALTER TABLE federated_principals DROP COLUMN short_handle_checked_at",
            "ALTER TABLE federation_instances DROP COLUMN directory_read_at",
            "ALTER TABLE users DROP COLUMN short_handle",
            "ALTER TABLE users DROP COLUMN federation_listed",
            "INSERT INTO users (email, role, is_active, username, federation_discoverable, "
            f"created_at, updated_at) VALUES ('alice@example.com', 'user', true, 'alice', true, "
            f"{_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            *(
                "INSERT INTO federated_principals (principal_id, instance_id, username, "
                f"last_used_at, created_at) VALUES ('fpr_{name}', 'fin_1', '{name}', {_AT}, {_AT})"
                for name in ("ben", "bob")
            ),
        ):
            connection.execute(text(statement))
        before = _layout(connection, DIRECTORY)

        def added() -> dict[str, Any]:
            """The layout, apart from how each dialect spells the default that it was given."""
            layout = _layout(connection, DIRECTORY)
            kind, nullable, default = layout["users"]["columns"]["federation_listed"]
            assert (nullable, str(default).lower()) in ((False, "0"), (False, "false"))
            return layout

        # Bootstrap on the old layout, twice, then the migration on what bootstrap left.
        for _ in range(2):
            ensure_federation_directory(connection)
            assert added() == expected
        # Nobody who was here before is listed or has a short handle, however findable.
        assert rows(connection, people) == [("alice@example.com", "alice", False, None)]
        connection.execute(
            text("UPDATE users SET federation_listed = true, short_handle = '@alice@example.org'")
        )
        connection.execute(
            text(
                "UPDATE federated_principals SET short_handle = '@bob@example.org' WHERE username = 'bob'"
            )
        )
        connection.execute(
            text("INSERT INTO federation_directory_entries VALUES ('fin_1', 'bea', 'Bea', NULL)")
        )
        for _ in range(2):
            migrate(connection, "upgrade")
            assert added() == expected
        assert rows(connection, people) == [
            ("alice@example.com", "alice", True, "@alice@example.org")
        ]
        assert rows(connection, known) == [
            ("fpr_ben", "ben", None),
            ("fpr_bob", "bob", "@bob@example.org"),
        ]
        assert len(rows(connection, "SELECT * FROM federation_directory_entries")) == 1

        # The migration alone, back and forth. Who was listed has to choose it again.
        migrate(connection, "downgrade")
        assert _layout(connection, DIRECTORY) == before
        migrate(connection, "upgrade")
        assert added() == expected
        assert rows(connection, people) == [("alice@example.com", "alice", False, None)]
        assert rows(connection, known) == [("fpr_ben", "ben", None), ("fpr_bob", "bob", None)]

        # A bootstrap that stopped halfway.
        connection.execute(text("DROP TABLE federation_directory_entries"))
        connection.execute(text("DROP INDEX uq_federated_principals_short_handle"))
        ensure_federation_directory(connection)
        assert added() == expected

    async with database(backend, tmp_path) as opened, opened.open().begin() as connection:
        await connection.run_sync(exercise)


PACKAGES = ("package_versions", "package_offers", "federation_package_catalogs")


@both_databases
async def test_packages_of_other_instances_converge_and_keep_rows(
    backend: str, tmp_path: Path
) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.245_federation_packages")
    releases = "SELECT package_id, version, source, remote_source FROM package_versions"

    def rows(connection: Connection, query: str) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in connection.execute(text(query))]

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def exercise(connection: Connection) -> None:
        expected = _layout(connection, PACKAGES)
        for statement in (
            "DROP TABLE package_offers",
            "DROP TABLE federation_package_catalogs",
            "ALTER TABLE package_versions DROP COLUMN remote_source",
            "INSERT INTO package_versions (package_id, version, source, manifest, content_hash, "
            "visibility, executable, created_at) VALUES ('local.alice.notes', '1.0.0', 'instance', "
            f"'{{}}', 'x', 'everyone', false, {_AT})",
        ):
            connection.execute(text(statement))
        before = _layout(connection, PACKAGES[:1])
        published = [("local.alice.notes", "1.0.0", "instance", None)]

        # Bootstrap on the old layout, twice, then the migration on what bootstrap left.
        for _ in range(2):
            ensure_federation_packages(connection)
            assert _layout(connection, PACKAGES) == expected
        # Nothing that was published before is offered to anybody.
        assert rows(connection, "SELECT * FROM package_offers") == []
        for statement in (
            f"INSERT INTO package_offers VALUES ('local.alice.notes', 'alice@example.com', {_AT})",
            "INSERT INTO federation_package_catalogs (origin, digest) "
            "VALUES ('https://a.example.org', 'd')",
        ):
            connection.execute(text(statement))
        for _ in range(2):
            migrate(connection, "upgrade")
            assert _layout(connection, PACKAGES) == expected
        assert rows(connection, releases) == published
        assert len(rows(connection, "SELECT * FROM package_offers")) == 1
        assert len(rows(connection, "SELECT * FROM federation_package_catalogs")) == 1

        # The migration alone, back and forth. An offer has to be made again.
        migrate(connection, "downgrade")
        assert _layout(connection, PACKAGES[:1]) == before
        assert not set(PACKAGES[1:]) & set(inspect(connection).get_table_names())
        migrate(connection, "upgrade")
        assert _layout(connection, PACKAGES) == expected
        assert rows(connection, releases) == published
        assert rows(connection, "SELECT * FROM package_offers") == []

        # A bootstrap that stopped halfway.
        connection.execute(text("DROP TABLE federation_package_catalogs"))
        ensure_federation_packages(connection)
        assert _layout(connection, PACKAGES) == expected

    async with (
        database(backend, tmp_path, tables=PACKAGES) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


@both_databases
async def test_choices_about_items_converge_and_start_with_no(backend: str, tmp_path: Path) -> None:
    migration = importlib.import_module(
        "cognis.store.migrations.versions.246_federation_item_choices"
    )
    chosen = "SELECT item_id, starred, custom_views_allowed FROM federation_inbound_items"
    items = ("federation_inbound_items",)

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def exercise(connection: Connection) -> None:
        expected = _layout(connection, items)
        for statement in (
            "ALTER TABLE federation_inbound_items DROP COLUMN starred",
            "ALTER TABLE federation_inbound_items DROP COLUMN custom_views_allowed",
            "INSERT INTO users (email, role, is_active, federation_listed, federation_discoverable, "
            f"created_at, updated_at) VALUES ('alice@example.com', 'user', true, false, true, {_AT}, "
            f"{_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'bob', {_AT}, {_AT})",
            "INSERT INTO federation_inbound_items (item_id, recipient_email, instance_id, kind, "
            "resource_type, remote_id, title, owner_principal_id, capabilities, version, status, "
            "created_at, updated_at) VALUES ('fit_1', 'alice@example.com', 'fin_1', 'document', "
            f"'grant', 'g-1', 'Trip plan', 'fpr_1', '[]', 2, 'accepted', {_AT}, {_AT})",
        ):
            connection.execute(text(statement))
        before = _layout(connection, items)

        def added() -> dict[str, Any]:
            """The layout, apart from how each dialect spells the defaults that it was given."""
            layout = _layout(connection, items)
            for name in ("starred", "custom_views_allowed"):
                columns = layout[items[0]]["columns"]
                _, nullable, default = columns[name]
                assert (nullable, str(default).lower()) in ((False, "0"), (False, "false"))
                columns[name] = expected[items[0]]["columns"][name]
            return layout

        def choices() -> list[tuple[Any, ...]]:
            return [
                (row[0], bool(row[1]), bool(row[2])) for row in connection.execute(text(chosen))
            ]

        # Bootstrap on the old layout, twice, then the migration on what bootstrap left.
        for _ in range(2):
            ensure_federation_item_choices(connection)
            assert added() == expected
        assert choices() == [("fit_1", False, False)]
        connection.execute(text("UPDATE federation_inbound_items SET starred = true"))
        for _ in range(2):
            migrate(connection, "upgrade")
            assert added() == expected
        assert choices() == [("fit_1", True, False)]
        migrate(connection, "downgrade")
        assert _layout(connection, items) == before
        migrate(connection, "upgrade")
        assert choices() == [("fit_1", False, False)]

    async with database(backend, tmp_path) as opened, opened.open().begin() as connection:
        await connection.run_sync(exercise)


PROJECTS = ("project_agents", "a2a_tasks", "conversations", "federation_project_marks")


@both_databases
async def test_shared_projects_converge_and_no_agent_is_offered_by_that(
    backend: str, tmp_path: Path
) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.248_federation_projects")

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def exercise(connection: Connection) -> None:
        expected = _layout(connection, PROJECTS)
        for statement in (
            "DROP TABLE federation_project_marks",
            "ALTER TABLE project_agents DROP COLUMN shared_with_remote_members",
            "ALTER TABLE a2a_tasks DROP COLUMN project_id",
            "ALTER TABLE conversations DROP COLUMN project_choice",
            "ALTER TABLE conversations DROP COLUMN project_choice_shared",
            "INSERT INTO users (email, role, is_active, federation_listed, federation_discoverable, "
            f"created_at, updated_at) VALUES ('alice@example.com', 'user', true, false, true, {_AT}, "
            f"{_AT})",
            "INSERT INTO agents (agent_id, owner_email, name, agent_type, is_system, hidden, status, "
            f"created_at, updated_at) VALUES ('helper', 'alice@example.com', 'Helper', 'primary', "
            f"false, false, 'active', {_AT}, {_AT})",
            "INSERT INTO projects (project_id, owner_email, name, created_at, updated_at) VALUES "
            f"('p-1', 'alice@example.com', 'Garden', {_AT}, {_AT})",
            "INSERT INTO project_agents (project_id, agent_id, shared_with_members, added_by, "
            f"created_at, updated_at) VALUES ('p-1', 'helper', true, 'alice@example.com', {_AT}, "
            f"{_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'bob', {_AT}, {_AT})",
            "INSERT INTO a2a_tasks (task_id, context_id, principal_id, agent_id, message_id, "
            "message_hash, direct_turn_request_id, state, artifact_ids, created_at, updated_at) "
            f"VALUES ('t-1', 'c-1', 'fpr_1', 'helper', 'm-1', 'h', 'r', 'working', '[]', {_AT}, "
            f"{_AT})",
        ):
            connection.execute(text(statement))
        before = _layout(connection, PROJECTS)
        assert "federation_project_marks" not in before

        def added() -> dict[str, Any]:
            """The layout, apart from how each dialect spells the default that it was given."""
            layout = _layout(connection, PROJECTS)
            columns = layout["project_agents"]["columns"]
            _, nullable, default = columns["shared_with_remote_members"]
            assert (nullable, str(default).lower()) in ((False, "0"), (False, "false"))
            columns["shared_with_remote_members"] = expected["project_agents"]["columns"][
                "shared_with_remote_members"
            ]
            return layout

        def contents() -> tuple[Any, ...]:
            agent = connection.execute(
                text("SELECT shared_with_members, shared_with_remote_members FROM project_agents")
            ).one()
            tasks = connection.execute(text("SELECT task_id, state, project_id FROM a2a_tasks"))
            return (bool(agent[0]), bool(agent[1]), [tuple(row) for row in tasks])

        # Nobody agreed yet that people elsewhere use the agent.
        old = (True, False, [("t-1", "working", None)])
        # Bootstrap on the old layout, twice, then the migration on what bootstrap left.
        for _ in range(2):
            ensure_federation_projects(connection)
            assert added() == expected
        assert contents() == old
        connection.execute(text("UPDATE project_agents SET shared_with_remote_members = true"))
        for _ in range(2):
            migrate(connection, "upgrade")
            assert added() == expected
        assert contents() == (True, True, [("t-1", "working", None)])
        migrate(connection, "downgrade")
        assert _layout(connection, PROJECTS) == before
        migrate(connection, "upgrade")
        assert added() == expected
        assert contents() == old

        # A bootstrap that stopped halfway.
        connection.execute(text("DROP TABLE federation_project_marks"))
        ensure_federation_projects(connection)
        assert added() == expected

    async with (
        database(backend, tmp_path, tables=PROJECTS) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


@both_databases
async def test_two_people_cannot_be_stored_under_one_short_handle(db: Database) -> None:
    engine = db.open()
    person = (
        "INSERT INTO federated_principals (principal_id, instance_id, username, short_handle, "
        f"last_used_at, created_at) VALUES ('fpr_{{0}}', 'fin_1', '{{0}}', {{1}}, {_AT}, {_AT})"
    )
    async with engine.begin() as connection:
        for statement in (
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            person.format("bob", "'@bob@example.org'"),
            person.format("ben", "NULL"),
            person.format("zoe", "NULL"),
        ):
            await connection.execute(text(statement))
    with pytest.raises(IntegrityError):
        async with engine.begin() as connection:
            await connection.execute(text(person.format("cid", "'@bob@example.org'")))


@both_databases
async def test_the_home_login_converges_and_keeps_rows(backend: str, tmp_path: Path) -> None:
    migration = importlib.import_module(
        "cognis.store.migrations.versions.244_federation_home_login"
    )
    tables = ("federation_home_links", "federation_login_codes", "mfa_challenges")
    challenge = (
        "INSERT INTO mfa_challenges (challenge_id, token_hash, user_email, purpose, method, "
        "login_mode, auth_version, attempts, max_attempts, created_at, expires_at{0}) VALUES "
        "('{1}', '{1}', 'alice@example.com', 'login_verify', 'totp', 'browser', 1, 0, 5, "
        f"{_AT}, {_AT}{{2}})"
    )
    links = "SELECT user_email, instance_id, username FROM federation_home_links"
    challenges = "SELECT token_hash, home_origin FROM mfa_challenges ORDER BY 1"

    def rows(connection: Connection, query: str) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in connection.execute(text(query))]

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def exercise(connection: Connection) -> None:
        expected = _layout(connection, tables)
        assert set(expected) == set(tables)
        assert expected["federation_home_links"]["unique"] == [["instance_id", "username"]]
        for statement in (
            "DROP TABLE federation_home_links",
            "DROP TABLE federation_login_codes",
            "ALTER TABLE mfa_challenges DROP COLUMN home_origin",
            "INSERT INTO users (email, role, is_active, username, auth_version, created_at, "
            f"updated_at) VALUES ('alice@example.com', 'user', true, 'alice', 1, {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://k.example.org', {_AT}, {_AT})",
            challenge.format("", "password", ""),
        ):
            connection.execute(text(statement))
        before = _layout(connection, tables)
        assert set(before) == {"mfa_challenges"}

        # Bootstrap on the old layout, twice, then the migration on what bootstrap left.
        for _ in range(2):
            ensure_federation_home_login(connection)
            assert _layout(connection, tables) == expected
        for statement in (
            "INSERT INTO federation_home_links (user_email, instance_id, username, linked_at) "
            f"VALUES ('alice@example.com', 'fin_1', 'karel', {_AT})",
            challenge.format(", home_origin", "home", ", 'https://k.example.org'"),
        ):
            connection.execute(text(statement))
        for _ in range(2):
            migrate(connection, "upgrade")
            assert _layout(connection, tables) == expected
        assert rows(connection, links) == [("alice@example.com", "fin_1", "karel")]
        assert rows(connection, challenges) == [
            ("home", "https://k.example.org"),
            ("password", None),
        ]

        # An older release beside this one deletes an account without knowing the tables.
        connection.execute(
            text(
                "INSERT INTO federation_login_codes (code_hash, user_email, auth_version, "
                "client_origin, code_challenge, nonce, expires_at) VALUES ('h', "
                f"'alice@example.com', 1, 'https://a.example.org', 'c', 'n', {_AT})"
            )
        )
        with connection.begin_nested() as savepoint:
            connection.execute(text("DELETE FROM mfa_challenges"))
            connection.execute(text("DELETE FROM users WHERE email = 'alice@example.com'"))
            for table in ("federation_home_links", "federation_login_codes"):
                assert rows(connection, f"SELECT * FROM {table}") == []
            savepoint.rollback()
        assert rows(connection, links) == [("alice@example.com", "fin_1", "karel")]

        # The migration alone, back and forth. The older release does not check who vouched
        # for the person, so it must not go on with what a home instance began.
        migrate(connection, "downgrade")
        assert _layout(connection, tables) == before
        assert rows(connection, "SELECT token_hash FROM mfa_challenges") == [("password",)]
        migrate(connection, "upgrade")
        assert _layout(connection, tables) == expected
        assert rows(connection, links) == []

        # A bootstrap that stopped halfway.
        connection.execute(text("DROP TABLE federation_login_codes"))
        ensure_federation_home_login(connection)
        assert _layout(connection, tables) == expected

    async with (
        database(backend, tmp_path, tables=tables) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


@both_databases
async def test_the_a2a_table_and_columns_converge_and_keep_rows(
    backend: str, tmp_path: Path
) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.240_federation_a2a")
    tables = ("agents", "a2a_tasks")

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def seed(connection: Connection) -> None:
        task = (
            "INSERT INTO a2a_tasks (task_id, context_id, principal_id, agent_id, message_id, "
            "message_hash, direct_turn_request_id, state, artifact_ids, created_at, updated_at) "
            f"VALUES ('{{0}}', 'c-1', 'fpr_1', 'helper', '{{0}}', 'h', 'r', '{{1}}', '[]', {_AT}, "
            f"{_AT})"
        )
        for name, state in (("t-1", "completed"), ("t-2", "working")):
            connection.execute(text(task.format(name, state)))

    def rows(connection: Connection, table: str) -> list[Any]:
        return [tuple(row) for row in connection.execute(text(f"SELECT * FROM {table}"))]

    def exercise(connection: Connection) -> None:
        # The release before: an agent, a remote person and an event wait.
        for statement in (
            "DROP TABLE a2a_tasks",
            "ALTER TABLE agents DROP COLUMN federation_step_profile_id",
            "ALTER TABLE agents DROP COLUMN federation_returns_documents",
            "INSERT INTO users (email, role, is_active, username, created_at, updated_at) VALUES "
            f"('alice@example.com', 'user', true, 'alice', {_AT}, {_AT})",
            "INSERT INTO agents (agent_id, owner_email, name, agent_type, is_system, hidden, status, "
            f"created_at, updated_at) VALUES ('helper', 'alice@example.com', 'Helper', 'primary', "
            f"false, false, 'active', {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'bob', {_AT}, {_AT})",
            "INSERT INTO federation_outbox (instance_id, resource_type, resource_id, kind, "
            "recipient, version, event_id, enqueued_at) VALUES ('fin_1', 'grant', 'g-1', "
            f"'resource.updated', 'bob', 1, 'e-1', {_AT})",
        ):
            connection.execute(text(statement))
        before, agents = _layout(connection, tables), rows(connection, "agents")
        ensure_federation_a2a(connection)
        expected = _layout(connection, tables)
        assert set(expected) == set(tables)
        one_open = expected["a2a_tasks"]["indexes"]["uq_a2a_tasks_open_context"]
        assert one_open == (["context_id"], True)
        # Nobody is given more than before: the default profile, and no documents.
        choice = (
            "SELECT federation_step_profile_id, federation_returns_documents FROM agents "
            "WHERE agent_id = 'helper'"
        )
        [(profile, documents)] = connection.execute(text(choice)).all()
        assert (profile, bool(documents)) == (None, False)
        seed(connection)
        kept = [rows(connection, table) for table in tables]
        ensure_federation_a2a(connection)
        migrate(connection, "upgrade")
        migrate(connection, "upgrade")
        assert _layout(connection, tables) == expected
        assert [rows(connection, table) for table in tables] == kept

        for statement in (
            # A second open task of the context, and a repeated message.
            "UPDATE a2a_tasks SET state = 'submitted' WHERE task_id = 't-1'",
            "UPDATE a2a_tasks SET message_id = 't-1' WHERE task_id = 't-2'",
        ):
            with pytest.raises(IntegrityError), connection.begin_nested():
                connection.execute(text(statement))

        # The older release has no answer about a task, so its events go; the others stay.
        connection.execute(
            text(
                "INSERT INTO federation_outbox (instance_id, resource_type, resource_id, kind, "
                "recipient, version, event_id, enqueued_at) VALUES ('fin_1', 'a2a_task', 't-1', "
                f"'resource.updated', 'bob', 1, 'e-2', {_AT})"
            )
        )
        migrate(connection, "downgrade")
        assert (_layout(connection, tables), rows(connection, "agents")) == (before, agents)
        assert connection.scalars(text("SELECT event_id FROM federation_outbox")).all() == ["e-1"]
        migrate(connection, "upgrade")
        ensure_federation_a2a(connection)
        assert _layout(connection, tables) == expected
        seed(connection)

    async with (
        database(backend, tmp_path, tables=tables) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


CHANNELS = ("managed_channel_bindings", "app_channel_deliveries")
REMOTE = "@bob@a.example.org"


def _seed_chat(connection: Connection, name: str, channel_type: str, chat_id: str) -> None:
    """Insert an open managed chat and one message that waits to be sent."""
    for model, values in (
        (
            Conversation,
            {
                "conversation_id": f"c_{name}",
                "user_email": ALICE,
                "agent_id": "helper",
                "context_type": "web",
            },
        ),
        (
            ManagedConversationLink,
            {
                "link_id": f"l_{name}",
                "user_email": ALICE,
                "controller_agent_id": "helper",
                "controller_conversation_id": f"c_{name}",
                "target_agent_id": "helper",
                "target_conversation_id": f"c_{name}",
                "conversation_state": "open",
                "kind": "channel",
            },
        ),
        (
            ManagedChannelBinding,
            {
                "binding_id": f"b_{name}",
                "link_id": f"l_{name}",
                "user_email": ALICE,
                "account_id": "app",
                "channel_type": channel_type,
                "chat_id": chat_id,
                "sender_id": chat_id,
                "active_route_key": f"r_{name}",
                "state": "waiting_external",
                "expires_at": START,
                "objective": "Pick a present",
                "safety_guidance": "",
                "explicit_tool_allowlist": [],
            },
        ),
        (
            ChannelDeliveryOutboxRow,
            {
                "delivery_id": f"d_{name}",
                "user_email": ALICE,
                "conversation_id": f"c_{name}",
                "source_type": "managed_channel_final",
                "channel_type": channel_type,
                "account_id": "app",
                "chat_id": chat_id,
                "status": "pending",
            },
        ),
    ):
        connection.execute(insert(model).values(**values))


@both_databases
async def test_chats_with_remote_people_converge_and_leave_with_a_downgrade(
    backend: str, tmp_path: Path
) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.242_federated_channels")

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def rows(connection: Connection, query: str) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in connection.execute(text(query))]

    def exercise(connection: Connection) -> None:
        expected = _layout(connection, CHANNELS)
        migrate(connection, "downgrade")
        before = _layout(connection, CHANNELS)
        columns = before["app_channel_deliveries"]["columns"]
        assert columns["recipient_email"][1] is False and "recipient_principal_id" not in columns
        assert not any(
            name.startswith("federation") for name in before["managed_channel_bindings"]["columns"]
        )
        for model, values in (
            (User, {"email": ALICE}),
            (Agent, {"agent_id": "helper", "owner_email": ALICE, "name": "Helper"}),
            (
                ChannelAccountRow,
                {
                    "account_id": "app",
                    "channel_type": "web",
                    "display_name": "App",
                    "agent_id": "helper",
                    "user_email": ALICE,
                },
            ),
            (
                FederationInstanceRow,
                {"instance_id": "fin_1", "origin": A, "last_contact_at": START},
            ),
            (
                FederatedPrincipalRow,
                {
                    "principal_id": "fpr_1",
                    "instance_id": "fin_1",
                    "username": "bob",
                    "last_used_at": START,
                    "created_at": START,
                },
            ),
        ):
            connection.execute(insert(model).values(**values))

        # A chat with somebody here, stored by the release before.
        connection.execute(
            insert(Conversation).values(
                conversation_id="c_0", user_email=ALICE, agent_id="helper", context_type="web"
            )
        )
        connection.execute(
            insert(ChannelDeliveryOutboxRow).values(
                delivery_id="d_0",
                user_email=ALICE,
                conversation_id="c_0",
                source_type="channel_tool",
                channel_type="web",
                account_id="app",
                chat_id=ALICE,
                status="sent",
            )
        )
        connection.execute(
            text(
                "INSERT INTO app_channel_deliveries (delivery_id, recipient_email, "
                f"sender_agent_name, published_at) VALUES ('d_0', 'alice@example.com', 'Helper', {_AT})"
            )
        )
        local = "SELECT delivery_id, recipient_email, sender_agent_name FROM app_channel_deliveries"
        kept = [("d_0", ALICE, "Helper")]

        # Bootstrap twice on the old layout, then the migration on what bootstrap left.
        for _ in range(2):
            ensure_federation_channels(connection)
            assert (_layout(connection, CHANNELS), rows(connection, local)) == (expected, kept)
        for _ in range(2):
            migrate(connection, "upgrade")
            assert (_layout(connection, CHANNELS), rows(connection, local)) == (expected, kept)

        # What the older release cannot serve ends with the downgrade. The rest stays.
        _seed_chat(connection, "here", "web", ALICE)
        _seed_chat(connection, "there", "federated", REMOTE)
        connection.execute(
            insert(AppChannelDeliveryRow).values(
                delivery_id="d_there", recipient_principal_id="fpr_1", sender_agent_name="Helper"
            )
        )
        migrate(connection, "downgrade")
        assert (_layout(connection, CHANNELS), rows(connection, local)) == (before, kept)
        assert rows(
            connection,
            "SELECT b.active_route_key, b.state, l.conversation_state, o.status "
            "FROM managed_channel_bindings b JOIN managed_conversation_links l "
            "ON l.link_id = b.link_id JOIN channel_delivery_outbox o "
            "ON o.conversation_id = l.target_conversation_id ORDER BY b.binding_id",
        ) == [
            ("r_here", "waiting_external", "open", "pending"),
            (None, "cancelled", "cancelled", "suppressed"),
        ]
        migrate(connection, "upgrade")
        assert (_layout(connection, CHANNELS), rows(connection, local)) == (expected, kept)

    async with (
        database(backend, tmp_path, tables=("channel_observed_targets",)) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


@both_databases
async def test_a_delivery_names_exactly_one_recipient(db: Database) -> None:
    async with db.open().begin() as connection:
        await connection.execute(insert(User).values(email=ALICE))
        for person, remote in ((ALICE, "fpr_1"), (None, None)):
            with pytest.raises(IntegrityError, match="one_recipient"):
                async with connection.begin_nested():
                    await connection.execute(
                        insert(AppChannelDeliveryRow).values(
                            delivery_id="d_1",
                            recipient_email=person,
                            recipient_principal_id=remote,
                            sender_agent_name="Helper",
                        )
                    )


@both_databases
async def test_messages_to_other_instances_converge_and_keep_rows(
    backend: str, tmp_path: Path
) -> None:
    migration = importlib.import_module(
        "cognis.store.migrations.versions.243_federation_a2a_client"
    )
    tables = ("federation_inbound_items", "a2a_remote_tasks")

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def seed(connection: Connection) -> None:
        for name in ("r-1", "r-2"):
            connection.execute(
                text(
                    "INSERT INTO a2a_remote_tasks (task_id, item_id, remote_agent_id, "
                    "direct_turn_request_id, turn_id, message_id, state, created_at, updated_at) "
                    f"VALUES ('{name}', 'fit_1', 'travel', '{name}', 't', 'm', 'waiting', {_AT}, "
                    f"{_AT})"
                )
            )

    def rows(connection: Connection, table: str) -> list[Any]:
        return [tuple(row) for row in connection.execute(text(f"SELECT * FROM {table}"))]

    def exercise(connection: Connection) -> None:
        # The release before, with an agent that somebody accepted there.
        for statement in (
            "DROP TABLE a2a_remote_tasks",
            "ALTER TABLE federation_inbound_items DROP COLUMN remote_agent_id",
            "INSERT INTO users (email, role, is_active, username, created_at, updated_at) VALUES "
            f"('bob@example.com', 'user', true, 'bob', {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'alice', {_AT}, {_AT})",
            "INSERT INTO federation_inbound_items (item_id, recipient_email, instance_id, kind, "
            "resource_type, remote_id, title, owner_principal_id, capabilities, version, status, "
            "created_at, updated_at) VALUES ('fit_1', 'bob@example.com', 'fin_1', 'agent', "
            f"'grant', 'g-1', 'Travel', 'fpr_1', '[]', 2, 'accepted', {_AT}, {_AT})",
        ):
            connection.execute(text(statement))
        before, items = _layout(connection, tables), rows(connection, tables[0])
        ensure_federation_a2a_client(connection)
        expected = _layout(connection, tables)
        assert set(expected) == set(tables)
        assert expected["a2a_remote_tasks"]["unique"] == [["direct_turn_request_id"]]
        seed(connection)
        kept = [rows(connection, table) for table in tables]
        ensure_federation_a2a_client(connection)
        for _ in range(2):
            migrate(connection, "upgrade")
        assert _layout(connection, tables) == expected
        assert [rows(connection, table) for table in tables] == kept
        # A turn has one message, however often it runs.
        again = "UPDATE a2a_remote_tasks SET direct_turn_request_id = 'r-1' WHERE task_id = 'r-2'"
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(text(again))

        migrate(connection, "downgrade")
        assert (_layout(connection, tables), rows(connection, tables[0])) == (before, items)
        migrate(connection, "upgrade")
        ensure_federation_a2a_client(connection)
        assert _layout(connection, tables) == expected
        seed(connection)

    async with (
        database(backend, tmp_path, tables=tables) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


@both_databases
async def test_tasks_learn_to_wait_for_an_answer(backend: str, tmp_path: Path) -> None:
    migration = importlib.import_module(
        "cognis.store.migrations.versions.247_federation_a2a_questions"
    )

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def insert_task(connection: Connection, name: str) -> None:
        # As a controller of the release before writes it, also during a rolling upgrade.
        connection.execute(
            text(
                "INSERT INTO a2a_tasks (task_id, context_id, principal_id, agent_id, message_id, "
                "message_hash, state, artifact_ids, version, created_at, updated_at) VALUES "
                f"('{name}', '{name}', 'fpr_1', 'travel', '{name}', 'h', 'working', '[]', 1, "
                f"{_AT}, {_AT})"
            )
        )

    def exercise(connection: Connection) -> None:
        for statement in (
            "ALTER TABLE a2a_tasks DROP COLUMN question_id",
            "ALTER TABLE a2a_tasks DROP COLUMN takes_questions",
            "INSERT INTO users (email, role, is_active, username, created_at, updated_at) VALUES "
            f"('alice@example.com', 'user', true, 'alice', {_AT}, {_AT})",
            "INSERT INTO agents (agent_id, owner_email, name, agent_type, is_system, hidden, status, "
            f"created_at, updated_at) VALUES ('travel', 'alice@example.com', 'Travel', 'primary', "
            f"false, false, 'active', {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'bob', {_AT}, {_AT})",
        ):
            connection.execute(text(statement))
        before = _layout(connection, ("a2a_tasks",))
        insert_task(connection, "t-1")
        ensure_federation_a2a_questions(connection)
        expected = _layout(connection, ("a2a_tasks",))
        assert expected != before
        for _ in range(2):
            ensure_federation_a2a_questions(connection)
            migrate(connection, "upgrade")
        assert _layout(connection, ("a2a_tasks",)) == expected
        insert_task(connection, "t-2")
        asked = connection.execute(
            text("SELECT task_id, takes_questions, question_id FROM a2a_tasks ORDER BY task_id")
        )
        assert [(row[0], bool(row[1]), row[2]) for row in asked] == [
            ("t-1", False, None),
            ("t-2", False, None),
        ]
        migrate(connection, "downgrade")
        assert _layout(connection, ("a2a_tasks",)) == before
        migrate(connection, "upgrade")
        assert _layout(connection, ("a2a_tasks",)) == expected

    async with (
        database(backend, tmp_path, tables=("a2a_tasks",)) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


@both_databases
async def test_the_sharing_tables_refuse_what_must_not_exist(db: Database) -> None:
    grant = (
        "INSERT INTO federation_grants (grant_id, owner_username, resource_type, resource_id, "
        "principal_id, capabilities, origin, status, created_at, updated_at) VALUES "
        "('{id}', 'alice', 'project', 'p-1', 'fpr_1', '[]', '{origin}', '{status}', "
        f"{_AT}, {_AT})"
    )
    block = (
        "INSERT INTO federation_user_blocks (block_id, user_email, principal_id, instance_id, "
        f"created_at) VALUES ('{{id}}', 'alice@example.com', {{person}}, {{instance}}, {_AT})"
    )
    engine = db.open()
    async with engine.begin() as connection:
        for statement in (
            "INSERT INTO users (email, role, is_active, username, created_at, updated_at) VALUES "
            f"('alice@example.com', 'user', true, 'alice', {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'bob', {_AT}, {_AT})",
            grant.format(id="g-1", origin="share", status="active"),
            grant.format(id="g-2", origin="share", status="revoked"),
            grant.format(id="g-3", origin="project", status="active"),
            block.format(id="b-1", person="'fpr_1'", instance="NULL"),
            block.format(id="b-2", person="NULL", instance="'fin_1'"),
        ):
            await connection.execute(text(statement))
    for statement in (
        grant.format(id="g-4", origin="share", status="active"),
        block.format(id="b-3", person="'fpr_1'", instance="NULL"),
        block.format(id="b-4", person="NULL", instance="NULL"),
        block.format(id="b-5", person="'fpr_1'", instance="'fin_1'"),
    ):
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(text(statement))


# --- The durable discovery store ---


async def _software(store: InstanceStore, origin: Any = A) -> str | None:
    stored = await store.load(origin)
    return stored.document.software.version if stored else None


@both_databases
async def test_a_record_is_replaced_only_while_it_is_the_one_that_was_read(db: Database) -> None:
    store = InstanceStore(create_session_factory(db.open()))
    assert await store.load(A) is None
    first, second = record(A, 1_800_000_000, "first"), record(A, 1_700_000_000, "second")
    await store.replace(None, first)
    assert await store.load(A) == first
    # Another request was faster.
    await store.replace(None, second)
    assert await _software(store) == "first"
    await store.replace(record(A, 1_800_000_001), second)
    assert await _software(store) == "first"
    # An older date is no obstacle, because clocks are corrected.
    await store.replace(first, second)
    assert await store.load(A) == second
    await store.replace(first, first)
    assert await store.load(A) == second
    assert await store.load(B) is None


@both_databases
async def test_a_known_instance_without_a_document_gets_its_first_one(db: Database) -> None:
    factory = create_session_factory(db.open())
    store = InstanceStore(factory)
    async with factory() as session:
        instance_id = await ensure_instance(session, A)
        assert await ensure_instance(session, A) == instance_id
        await session.commit()
    assert await store.load(A) is None
    await store.replace(None, record(A, 1))
    assert await store.load(A) == record(A, 1)
    async with factory() as session:
        assert (await session.scalars(select(FederationInstanceRow.instance_id))).all() == [
            instance_id
        ]


@both_databases
async def test_replicas_that_race_store_exactly_one_record(db: Database) -> None:
    stores = [InstanceStore(create_session_factory(db.open())) for _ in range(4)]
    for previous in (None, "read"):
        read = await stores[0].load(A) if previous else None
        await asyncio.gather(
            *(
                store.replace(read, record(A, 10 + index + (10 if previous else 0), str(index)))
                for index, store in enumerate(stores)
            )
        )
        stored = await stores[0].load(A)
        assert stored is not None
        index = int(stored.document.software.version)
        assert stored.fetched_at == 10 + index + (10 if previous else 0)
    async with create_session_factory(db.open())() as session:
        assert len((await session.scalars(select(FederationInstanceRow))).all()) == 1


async def test_a_write_that_waited_for_a_faster_one_changes_nothing(tmp_path: Path) -> None:
    async with database("postgres", tmp_path) as db:
        store = InstanceStore(create_session_factory(db.open()))
        first = record(A, 1, "first")
        await store.replace(None, first)
        async with db.open().connect() as faster:
            await faster.execute(text("SELECT 1 FROM federation_instances FOR UPDATE"))
            slower = asyncio.create_task(store.replace(first, record(A, 3, "slower")))
            await asyncio.sleep(0.5)
            assert not slower.done()
            await faster.execute(text("UPDATE federation_instances SET discovery_fetched_at = 2"))
            await faster.commit()
        await slower
        stored = await store.load(A)
        assert stored is not None
        assert (stored.fetched_at, stored.document.software.version) == (2, "first")


# --- Row limit and retention ---


@both_databases
async def test_the_row_limit_admits_only_instances_that_something_refers_to(db: Database) -> None:
    factory = create_session_factory(db.open())
    store = InstanceStore(factory, max_instances=2)
    for origin in (A, B, C):
        await store.replace(None, record(origin, 1))
    assert [await store.load(origin) is not None for origin in (A, B, C)] == [True, True, False]
    # A known instance is still updated at the limit.
    await store.replace(record(A, 1), record(A, 2))
    assert await store.load(A) == record(A, 2)
    # A local decision leads to C.
    async with factory() as session:
        await ensure_instance(session, C)
        await session.commit()
    await store.replace(None, record(C, 1))
    assert await store.load(C) == record(C, 1)


async def test_first_contacts_that_race_respect_the_limit(tmp_path: Path) -> None:
    async with database("postgres", tmp_path) as db:
        stores = [
            InstanceStore(create_session_factory(db.open()), max_instances=20) for _ in range(2)
        ]
        origins = [canonicalize_origin(f"https://n{index}.example.org") for index in range(200)]
        await asyncio.gather(
            *(
                stores[index % 2].replace(None, record(origin, 1))
                for index, origin in enumerate(origins)
            )
        )
        stored = [origin for origin in origins if await stores[0].load(origin) is not None]
        assert len(stored) == 20


async def test_a_first_contact_does_not_wait_for_another_origin(tmp_path: Path) -> None:
    async with database("postgres", tmp_path) as db:
        factory = create_session_factory(db.open())
        store = InstanceStore(create_session_factory(db.open()))
        async with factory() as sharing:
            # A local change that refers to A is not committed yet.
            await ensure_instance(sharing, A)
            waiting = asyncio.create_task(store.replace(None, record(A, 1)))
            await asyncio.sleep(0.5)
            assert not waiting.done()
            await asyncio.wait_for(store.replace(None, record(B, 1)), 5)
            await sharing.commit()
        await waiting
        assert await store.load(A) == record(A, 1)
        assert await store.load(B) == record(B, 1)


@both_databases
async def test_forgotten_instances_are_removed_unless_something_refers_to_them(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    factory = create_session_factory(db.open())
    store = InstanceStore(factory, now=lambda: clock.now)
    for origin in (A, B, C):
        await store.replace(None, record(origin, 1))
    async with factory() as session:
        event = OutboundEvent(
            instance_id=await ensure_instance(session, A),
            kind=EventKind.RESOURCE_UPDATED,
            resource_type=ResourceType.GRANT,
            resource_id="g-1",
            recipient="bob",
            version=1,
        )
        await enqueue_events(session, [event])
        await session.commit()
    clock.advance(days=29)
    await store.record_contact(B)
    clock.advance(days=1)
    assert await store.remove_forgotten() == 0
    clock.advance(seconds=1)
    assert await store.remove_forgotten() == 1
    assert [await store.load(origin) is not None for origin in (A, B, C)] == [True, True, False]
    # Once the event is gone, nothing keeps A.
    async with factory() as session:
        await session.execute(text("DELETE FROM federation_outbox"))
        await session.commit()
    assert await store.remove_forgotten() == 1
    clock.advance(days=30)
    assert await store.remove_forgotten() == 1


@both_databases
async def test_contact_is_dated_but_not_with_every_request(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    factory = create_session_factory(db.open())
    store = InstanceStore(factory, now=lambda: clock.now)
    await store.replace(None, record(A, 1))

    async def contact_after(**delta: float) -> timedelta:
        clock.advance(**delta)
        await store.record_contact(A)
        async with factory() as session:
            row = (await session.scalars(select(FederationInstanceRow))).one()
        return row.last_contact_at.replace(tzinfo=START.tzinfo) - START

    assert await contact_after(seconds=59) == timedelta(0)
    assert await contact_after(seconds=2) == timedelta(seconds=61)


async def test_removal_does_not_race_with_a_new_reference(tmp_path: Path) -> None:
    """A share that starts while its instance is being removed must not fail."""
    async with database("postgres", tmp_path) as db:
        remover, sharer = (create_session_factory(db.open()) for _ in range(2))
        store = InstanceStore(remover, now=lambda: START)
        cleanup = InstanceStore(remover, now=lambda: START + timedelta(days=40))
        for _ in range(20):
            await store.replace(None, record(A, 1))

            async def share() -> None:
                async with sharer() as session:
                    event = OutboundEvent(
                        instance_id=await ensure_instance(session, A),
                        kind=EventKind.RESOURCE_UPDATED,
                        resource_type=ResourceType.GRANT,
                        resource_id="g-1",
                        recipient="bob",
                        version=1,
                    )
                    await enqueue_events(session, [event])
                    await session.commit()

            await asyncio.gather(share(), cleanup.remove_forgotten())
            async with sharer() as session:
                rows = await session.scalar(text("SELECT count(*) FROM federation_outbox"))
                assert rows == 1
                await session.execute(text("DELETE FROM federation_outbox"))
                await session.execute(text("DELETE FROM federation_instances"))
                await session.commit()


@both_databases
async def test_messages_can_go_to_an_external_agent_instead(backend: str, tmp_path: Path) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.249_external_agents")
    tables = ("external_agents", "a2a_remote_tasks")

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def insert(connection: Connection, name: str, **more: str) -> None:
        columns = {"remote_agent_id": "travel", "turn_id": "t", "message_id": "m", **more}
        connection.execute(
            text(
                f"INSERT INTO a2a_remote_tasks (task_id, direct_turn_request_id, state, "
                f"created_at, updated_at, {', '.join(columns)}) VALUES ('{name}', '{name}', "
                f"'waiting', {_AT}, {_AT}, {', '.join(map(repr, columns.values()))})"
            )
        )

    def names(connection: Connection) -> list[str]:
        found = connection.execute(text("SELECT task_id FROM a2a_remote_tasks ORDER BY task_id"))
        return list(found.scalars())

    def exercise(connection: Connection) -> None:
        postgres = connection.dialect.name == "postgresql"
        no, time = ("false", "TIMESTAMP WITH TIME ZONE") if postgres else ("0", "TIMESTAMP")
        for statement in (
            "DROP TABLE a2a_remote_tasks",
            "DROP TABLE external_agents",
            # The release before, as its migrations left it.
            f"""
            CREATE TABLE a2a_remote_tasks (
                task_id VARCHAR(64) NOT NULL,
                local_conversation_id VARCHAR,
                item_id VARCHAR(64) NOT NULL,
                remote_agent_id VARCHAR(255) NOT NULL,
                direct_turn_request_id VARCHAR(64) NOT NULL,
                turn_id VARCHAR(64) NOT NULL,
                message_id VARCHAR(64) NOT NULL,
                context_id VARCHAR(255),
                remote_task_id VARCHAR(255),
                state VARCHAR(16) NOT NULL,
                error_code VARCHAR(64),
                question_id VARCHAR(64),
                result_ref JSON,
                cancel_pending BOOLEAN DEFAULT {no} NOT NULL,
                next_check_at {time},
                checks INTEGER DEFAULT '0' NOT NULL,
                contacted_at {time},
                version BIGINT DEFAULT '1' NOT NULL,
                created_at {time} NOT NULL,
                updated_at {time} NOT NULL,
                PRIMARY KEY (task_id),
                CONSTRAINT uq_a2a_remote_tasks_turn UNIQUE (direct_turn_request_id),
                FOREIGN KEY(local_conversation_id) REFERENCES conversations (conversation_id)
                    ON DELETE SET NULL,
                FOREIGN KEY(item_id) REFERENCES federation_inbound_items (item_id)
            )
            """,
            "CREATE INDEX ix_a2a_remote_tasks_conversation ON a2a_remote_tasks "
            "(local_conversation_id, created_at)",
            "CREATE INDEX ix_a2a_remote_tasks_item ON a2a_remote_tasks (item_id, remote_task_id)",
            "CREATE INDEX ix_a2a_remote_tasks_due ON a2a_remote_tasks (next_check_at)",
            "INSERT INTO users (email, role, is_active, username, created_at, updated_at) VALUES "
            f"('bob@example.com', 'user', true, 'bob', {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'alice', {_AT}, {_AT})",
            "INSERT INTO federation_inbound_items (item_id, recipient_email, instance_id, kind, "
            "resource_type, remote_id, title, owner_principal_id, capabilities, version, status, "
            "created_at, updated_at) VALUES ('fit_1', 'bob@example.com', 'fin_1', 'agent', "
            f"'grant', 'g-1', 'Travel', 'fpr_1', '[]', 2, 'accepted', {_AT}, {_AT})",
        ):
            connection.execute(text(statement))
        before = _layout(connection, tables)
        insert(connection, "r-1", item_id="fit_1")
        ensure_external_agents(connection)
        expected = _layout(connection, tables)
        assert set(expected) == set(tables)
        assert expected["a2a_remote_tasks"]["unique"] == [["direct_turn_request_id"]]
        for _ in range(2):
            ensure_external_agents(connection)
            migrate(connection, "upgrade")
        assert _layout(connection, tables) == expected and names(connection) == ["r-1"]

        # A controller of the release before still writes its rows, and nobody writes others.
        insert(connection, "r-2", item_id="fit_1")
        agent = (
            "INSERT INTO external_agents (external_agent_id, owner_email, origin, card_target, "
            "card, card_read_at, created_at, updated_at) VALUES ('fxa_1', 'bob@example.com', "
            f"'https://agent.example.net', '/card', '{{}}', {_AT}, {_AT}, {_AT})"
        )
        connection.execute(text(agent))
        insert(connection, "r-3", external_agent_id="fxa_1")
        for wrong in ({}, {"item_id": "fit_1", "external_agent_id": "fxa_1"}):
            with pytest.raises(IntegrityError), connection.begin_nested():
                insert(connection, "r-4", **wrong)

        migrate(connection, "downgrade")
        assert _layout(connection, tables) == before and names(connection) == ["r-1", "r-2"]
        migrate(connection, "upgrade")
        assert _layout(connection, tables) == expected
        # The same layout as in a new database.
        connection.execute(text("DROP TABLE a2a_remote_tasks"))
        connection.execute(text("DROP TABLE external_agents"))
        ensure_federation_a2a_client(connection)
        assert _layout(connection, tables) == expected

    async with (
        database(backend, tmp_path, tables=(*tables, "federation_inbound_items")) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


@both_databases
async def test_tasks_can_be_of_a_program_instead(backend: str, tmp_path: Path) -> None:
    migration = importlib.import_module("cognis.store.migrations.versions.249_external_agents")
    tables = ("agent_access_keys", "a2a_tasks", "a2a_pushes")

    def migrate(connection: Connection, step: str) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()

    def insert(connection: Connection, name: str, message: str, **caller: str) -> None:
        columns = {"context_id": name, "message_id": message, **caller}
        connection.execute(
            text(
                f"INSERT INTO a2a_tasks (task_id, agent_id, message_hash, state, artifact_ids, "
                f"created_at, updated_at, {', '.join(columns)}) VALUES ('{name}', 'travel', 'h', "
                f"'working', '[]', {_AT}, {_AT}, {', '.join(map(repr, columns.values()))})"
            )
        )

    def names(connection: Connection) -> list[str]:
        found = connection.execute(text("SELECT task_id FROM a2a_tasks ORDER BY task_id"))
        return list(found.scalars())

    def exercise(connection: Connection) -> None:
        postgres = connection.dialect.name == "postgresql"
        no, time = ("false", "TIMESTAMP WITH TIME ZONE") if postgres else ("0", "TIMESTAMP")
        for statement in (
            "DROP TABLE a2a_pushes",
            "DROP TABLE a2a_tasks",
            "DROP TABLE agent_access_keys",
            # The release before, as its migrations left it.
            f"""
            CREATE TABLE a2a_tasks (
                task_id VARCHAR(64) NOT NULL,
                context_id VARCHAR(64) NOT NULL,
                conversation_id VARCHAR,
                principal_id VARCHAR(64) NOT NULL,
                agent_id VARCHAR NOT NULL,
                message_id VARCHAR(255) NOT NULL,
                message_hash VARCHAR(64) NOT NULL,
                direct_turn_request_id VARCHAR(64),
                state VARCHAR(16) NOT NULL,
                error_code VARCHAR(64),
                cancel_requested_at {time},
                takes_questions BOOLEAN DEFAULT {no} NOT NULL,
                question_id VARCHAR(64),
                final_event_ref JSON,
                artifact_ids JSON NOT NULL,
                files_after {time},
                version BIGINT DEFAULT '1' NOT NULL,
                created_at {time} NOT NULL,
                updated_at {time} NOT NULL,
                project_id VARCHAR(128),
                PRIMARY KEY (task_id),
                CONSTRAINT uq_a2a_tasks_message UNIQUE (principal_id, message_id),
                FOREIGN KEY(conversation_id) REFERENCES conversations (conversation_id)
                    ON DELETE SET NULL,
                FOREIGN KEY(principal_id) REFERENCES federated_principals (principal_id),
                FOREIGN KEY(agent_id) REFERENCES agents (agent_id) ON DELETE CASCADE
            )
            """,
            "CREATE UNIQUE INDEX uq_a2a_tasks_open_context ON a2a_tasks (context_id) "
            "WHERE state IN ('submitted', 'working')",
            "CREATE INDEX ix_a2a_tasks_context ON a2a_tasks (context_id)",
            "CREATE INDEX ix_a2a_tasks_conversation ON a2a_tasks (conversation_id)",
            "CREATE INDEX ix_a2a_tasks_agent_state ON a2a_tasks (agent_id, state)",
            "CREATE INDEX ix_a2a_tasks_principal_created ON a2a_tasks (principal_id, created_at)",
            "INSERT INTO users (email, role, is_active, username, created_at, updated_at) VALUES "
            f"('alice@example.com', 'user', true, 'alice', {_AT}, {_AT})",
            "INSERT INTO agents (agent_id, owner_email, name, agent_type, is_system, hidden, status, "
            f"created_at, updated_at) VALUES ('travel', 'alice@example.com', 'Travel', 'primary', "
            f"false, false, 'active', {_AT}, {_AT})",
            "INSERT INTO federation_instances (instance_id, origin, created_at, last_contact_at) "
            f"VALUES ('fin_1', 'https://a.example.org', {_AT}, {_AT})",
            "INSERT INTO federated_principals (principal_id, instance_id, username, last_used_at, "
            f"created_at) VALUES ('fpr_1', 'fin_1', 'bob', {_AT}, {_AT})",
        ):
            connection.execute(text(statement))
        before = _layout(connection, tables)
        assert set(before) == {"a2a_tasks"}
        insert(connection, "t-1", "m-1", principal_id="fpr_1")
        ensure_external_agents(connection)
        expected = _layout(connection, tables)
        assert set(expected) == set(tables)
        for _ in range(2):
            ensure_external_agents(connection)
            migrate(connection, "upgrade")
        assert _layout(connection, tables) == expected and names(connection) == ["t-1"]

        # A controller of the release before still writes its rows.
        insert(connection, "t-2", "m-2", principal_id="fpr_1")
        for key in ("fak_1", "fak_2"):
            connection.execute(
                text(
                    "INSERT INTO agent_access_keys (access_key_id, agent_id, owner_email, name, "
                    f"created_at) VALUES ('{key}', 'travel', 'alice@example.com', 'x', {_AT})"
                )
            )
        # Every program has its own message IDs, and each of them starts one task.
        insert(connection, "t-3", "m-1", access_key_id="fak_1")
        insert(connection, "t-4", "m-1", access_key_id="fak_2")
        both = {"principal_id": "fpr_1", "access_key_id": "fak_1"}
        for message, caller in (("m-9", {}), ("m-9", both), ("m-1", {"access_key_id": "fak_1"})):
            with pytest.raises(IntegrityError), connection.begin_nested():
                insert(connection, "t-9", message, **caller)
        connection.execute(
            text(
                "INSERT INTO a2a_pushes (task_id, config_id, access_key_id, target, sealed, "
                "sent_version, attempts, next_at, created_at) "
                f"VALUES ('t-3', 'c', 'fak_1', '/', '', 0, 0, {_AT}, {_AT})"
            )
        )

        migrate(connection, "downgrade")
        assert _layout(connection, tables) == before and names(connection) == ["t-1", "t-2"]
        migrate(connection, "upgrade")
        assert _layout(connection, tables) == expected
        # The same layout as in a new database.
        for table in reversed(tables):
            connection.execute(text(f"DROP TABLE {table}"))
        ensure_federation_a2a(connection)
        ensure_external_agents(connection)
        assert _layout(connection, tables) == expected

    async with (
        database(
            backend, tmp_path, tables=(*tables, "a2a_remote_tasks", "external_agents")
        ) as opened,
        opened.open().begin() as connection,
    ):
        await connection.run_sync(exercise)


@both_databases
@pytest.mark.parametrize(
    "trace", ["instance", "login code", "package", "access key", "external agent"]
)
async def test_an_instance_knows_whether_it_has_federated(
    backend: str, trace: str, tmp_path: Path
) -> None:
    def release(source: str) -> PackageVersionRow:
        return PackageVersionRow(
            package_id=f"local.{source}",
            version="1.0.0",
            source=source,
            manifest={},
            content_hash="0" * 64,
            created_at=START,
        )

    tables = (
        "package_versions",
        "federation_login_codes",
        "agents",
        "agent_grants",
        "agent_access_keys",
        "external_agents",
    )
    async with (
        database(backend, tmp_path, tables=tables) as db,
        create_session_factory(db.open())() as session,
    ):
        session.add(User(email=ALICE, role="user"))
        session.add(release("instance"))
        await session.flush()
        assert await has_federated(session) is False
        if trace == "instance":
            await ensure_instance(session, A)
        elif trace == "package":
            session.add(release("federated"))
        elif trace == "access key":
            session.add(Agent(agent_id="gardener", owner_email=ALICE, name="Gardener"))
            await session.flush()
            session.add(
                AgentAccessKeyRow(
                    access_key_id="fak_1",
                    agent_id="gardener",
                    owner_email=ALICE,
                    name="Planner",
                    # Its tasks have to end as well.
                    revoked_at=START,
                    created_at=START,
                )
            )
        elif trace == "external agent":
            session.add(
                ExternalAgentRow(
                    external_agent_id="fxa_1",
                    owner_email=ALICE,
                    origin="https://agent.example.net",
                    card_target="/card",
                    card={},
                    card_read_at=START,
                    created_at=START,
                    updated_at=START,
                )
            )
        else:
            session.add(
                FederationLoginCodeRow(
                    code_hash="0" * 64,
                    user_email=ALICE,
                    auth_version=0,
                    client_origin=A,
                    code_challenge="c",
                    nonce="n",
                    expires_at=START,
                )
            )
        await session.flush()
        assert await has_federated(session) is True
