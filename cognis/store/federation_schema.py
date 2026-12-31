"""Portable, idempotent bootstrap shared with the federation migrations (from 236)."""

from __future__ import annotations

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, ForeignKey, String, inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.schema import CreateColumn

from cognis.store.models import Base

# Parents first.
FEDERATION_CORE_TABLES = (
    "federation_instances",
    "federation_outbox",
    "federation_inbound_sync",
)
FEDERATION_SHARING_TABLES = (
    "federated_principals",
    "federation_grants",
    "federation_inbound_items",
    "federation_user_blocks",
)
# Added to tables of migration 236.
FEDERATION_SHARING_COLUMNS = (
    ("federation_instances", "dropped_items", "INTEGER NOT NULL DEFAULT 0"),
    ("federation_inbound_sync", "resource", "JSON"),
    ("federation_inbound_sync", "generation", "VARCHAR(32) NOT NULL DEFAULT ''"),
)
FEDERATION_A2A_TABLES = ("a2a_tasks",)
FEDERATION_A2A_COLUMNS = (
    ("agents", "federation_step_profile_id", "VARCHAR"),
    ("agents", "federation_returns_documents", "BOOLEAN NOT NULL DEFAULT false"),
)
FEDERATION_A2A_CLIENT_TABLES = ("a2a_remote_tasks",)
FEDERATION_A2A_CLIENT_COLUMNS = (("federation_inbound_items", "remote_agent_id", "VARCHAR(255)"),)
FEDERATION_A2A_QUESTION_COLUMNS = (
    ("a2a_tasks", "takes_questions", "BOOLEAN NOT NULL DEFAULT false"),
    ("a2a_tasks", "question_id", "VARCHAR(64)"),
    ("a2a_remote_tasks", "question_id", "VARCHAR(64)"),
)
FEDERATION_DIRECTORY_TABLE = "federation_directory_entries"
FEDERATION_DIRECTORY_COLUMNS = (
    ("users", "federation_listed"),
    ("users", "short_handle"),
    ("federation_instances", "directory_read_at"),
    ("federated_principals", "short_handle"),
    ("federated_principals", "short_handle_checked_at"),
)
SHORT_HANDLE_INDEX = "uq_federated_principals_short_handle"
FEDERATION_HOME_LOGIN_TABLES = ("federation_home_links", "federation_login_codes")
FEDERATION_HOME_LOGIN_COLUMNS = (("mfa_challenges", "home_origin", "VARCHAR(300)"),)
# What a person decided for themselves about something that was shared with them.
FEDERATION_ITEM_CHOICES = (
    ("federation_inbound_items", "starred", "BOOLEAN NOT NULL DEFAULT false"),
    ("federation_inbound_items", "custom_views_allowed", "BOOLEAN NOT NULL DEFAULT false"),
)
FEDERATION_PROJECT_TABLES = ("federation_project_marks",)
# Whether the owner of an agent lets people on other instances use it in a project of somebody
# else.
FEDERATION_PROJECT_COLUMNS = (
    ("project_agents", "shared_with_remote_members", "BOOLEAN NOT NULL DEFAULT false"),
    # The project through which somebody elsewhere uses an agent.
    ("a2a_tasks", "project_id", "VARCHAR(128)"),
    # What a person on another instance chose last about who sees their chat.
    ("conversations", "project_choice", "BIGINT"),
    ("conversations", "project_choice_shared", "BOOLEAN"),
)
# Parents first. Tables of earlier migrations refer to them, so those create them as well.
EXTERNAL_AGENT_TABLES = ("external_agents", "agent_access_keys", "a2a_pushes")
EXTERNAL_AGENT_COLUMNS = (
    ("a2a_remote_tasks", "may_have_arrived_at"),
    ("a2a_remote_tasks", "answered_question_id"),
)
FEDERATION_PACKAGE_TABLES = ("package_offers", "federation_package_catalogs")
REMOTE_SOURCE_COLUMN = ("package_versions", "remote_source", "JSON")


def ensure_federation_core(connection: Connection) -> None:
    """Create the instance, outbox and intake tables with their indexes."""
    for name in FEDERATION_CORE_TABLES:
        Base.metadata.tables[name].create(connection, checkfirst=True)


def ensure_federation_sharing(connection: Connection) -> None:
    """Create the tables of remote people, grants, incoming items and personal blocks."""
    _ensure(connection, FEDERATION_SHARING_COLUMNS, FEDERATION_SHARING_TABLES)


def ensure_federation_a2a(connection: Connection) -> None:
    """Create the table of A2A tasks and what an agent's owner decides about remote use."""
    _ensure(connection, FEDERATION_A2A_COLUMNS, ("agent_access_keys",))
    _ensure(connection, (), FEDERATION_A2A_TABLES)


def ensure_federation_a2a_client(connection: Connection) -> None:
    """Create the table of messages to agents elsewhere, and where a share names its agent."""
    _ensure(connection, (), ("external_agents",))
    _ensure(connection, FEDERATION_A2A_CLIENT_COLUMNS, FEDERATION_A2A_CLIENT_TABLES)


def ensure_federation_a2a_questions(connection: Connection) -> None:
    """Let a task wait for the answer of the person whose message it works on."""
    _ensure(connection, FEDERATION_A2A_QUESTION_COLUMNS, ())


def ensure_federation_home_login(connection: Connection) -> None:
    """Create home identities and sign-in codes, and note them on second-factor challenges."""
    _ensure(connection, FEDERATION_HOME_LOGIN_COLUMNS, FEDERATION_HOME_LOGIN_TABLES)


def _ensure(
    connection: Connection, columns: tuple[tuple[str, str, str], ...], tables: tuple[str, ...]
) -> None:
    for table, name, definition in columns:
        _add_column(connection, table, name, definition)
    for name in tables:
        Base.metadata.tables[name].create(connection, checkfirst=True)


def ensure_federation_retention(connection: Connection) -> None:
    """Add what outlives a deleted account and a withdrawn item: its name and its place."""
    Base.metadata.tables["retired_usernames"].create(connection, checkfirst=True)
    place = Base.metadata.tables["federation_inbound_items"].c.place_until
    _add_column(
        connection, place.table.name, place.name, place.type.compile(dialect=connection.dialect)
    )


def ensure_federation_directory(connection: Connection) -> None:
    """Add short handles, the choice to be listed, and the copies of other directories."""
    _add_columns_of_the_model(connection, FEDERATION_DIRECTORY_COLUMNS)
    [index] = [
        index
        for index in Base.metadata.tables["federated_principals"].indexes
        if index.name == SHORT_HANDLE_INDEX
    ]
    index.create(connection, checkfirst=True)
    Base.metadata.tables[FEDERATION_DIRECTORY_TABLE].create(connection, checkfirst=True)


def ensure_federation_item_choices(connection: Connection) -> None:
    """Add the star of an incoming item, and the leave to run its custom views."""
    _ensure(connection, FEDERATION_ITEM_CHOICES, ())


def ensure_federation_projects(connection: Connection) -> None:
    """Create the table of what people noted about projects of other instances."""
    _ensure(connection, FEDERATION_PROJECT_COLUMNS, FEDERATION_PROJECT_TABLES)


def ensure_federation_channels(connection: Connection) -> None:
    """Let a managed app channel lead to a person on another instance instead of an account."""
    bindings = Base.metadata.tables["managed_channel_bindings"]
    # On PostgreSQL the lock of this change also lets one replica alone change the other table.
    for counter in ("federation_version", "federation_notified_version"):
        _add_column(connection, bindings.name, counter, "BIGINT NOT NULL DEFAULT '0'")
    _add_column(
        connection,
        bindings.name,
        "federation_ended_at",
        bindings.c.federation_ended_at.type.compile(dialect=connection.dialect),
    )
    deliveries = Base.metadata.tables["app_channel_deliveries"]
    if "recipient_principal_id" not in {
        column["name"] for column in inspect(connection).get_columns(deliveries.name)
    }:
        # SQLite cannot drop NOT NULL, so there the table is written again.
        operations = Operations(MigrationContext.configure(connection))
        with operations.batch_alter_table(deliveries.name) as batch:
            batch.alter_column("recipient_email", existing_type=String(), nullable=True)
            batch.add_column(
                Column(
                    "recipient_principal_id",
                    String(64),
                    ForeignKey(
                        "federated_principals.principal_id",
                        name="fk_app_channel_deliveries_principal",
                    ),
                    nullable=True,
                )
            )
            batch.create_check_constraint(
                "ck_app_channel_deliveries_one_recipient",
                "(recipient_email IS NULL) <> (recipient_principal_id IS NULL)",
            )
    for index in deliveries.indexes:
        index.create(connection, checkfirst=True)


def ensure_federation_packages(connection: Connection) -> None:
    """Add offers to trusted instances, copies of theirs, and where a fetched app came from."""
    _ensure(connection, (REMOTE_SOURCE_COLUMN,), FEDERATION_PACKAGE_TABLES)


def ensure_external_agents(connection: Connection) -> None:
    """Let messages go to an agent outside Cognis, and come from a program outside it."""
    _add_columns_of_the_model(connection, EXTERNAL_AGENT_COLUMNS)
    _ensure(connection, (), EXTERNAL_AGENT_TABLES)
    _let_another_take_its_place(
        connection,
        table="a2a_remote_tasks",
        column="item_id",
        other="external_agent_id",
        refers_to="external_agents.external_agent_id",
        foreign_key="fk_a2a_remote_tasks_external_agent",
        check="ck_a2a_remote_tasks_one_agent",
    )
    _let_another_take_its_place(
        connection,
        table="a2a_tasks",
        column="principal_id",
        other="access_key_id",
        refers_to="agent_access_keys.access_key_id",
        foreign_key="fk_a2a_tasks_access_key",
        check="ck_a2a_tasks_one_caller",
    )


def _let_another_take_its_place(
    connection: Connection,
    *,
    table: str,
    column: str,
    other: str,
    refers_to: str,
    foreign_key: str,
    check: str,
) -> None:
    """Add a reference of which a row has exactly one: this, or the one it had to have before."""
    model = Base.metadata.tables[table]

    def is_missing() -> bool:
        return other not in {found["name"] for found in inspect(connection).get_columns(table)}

    missing = is_missing()
    if missing and connection.dialect.name == "postgresql":
        # Replicas that start together both find it missing. The second one waits and looks again.
        connection.execute(text(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE"))
        missing = is_missing()
    if missing:
        # SQLite cannot drop NOT NULL, so there the table is written again.
        operations = Operations(MigrationContext.configure(connection))
        with operations.batch_alter_table(table) as batch:
            batch.alter_column(column, existing_type=String(64), nullable=True)
            batch.add_column(
                Column(other, String(64), ForeignKey(refers_to, name=foreign_key), nullable=True)
            )
            batch.create_check_constraint(check, f"({column} IS NULL) <> ({other} IS NULL)")
    for index in model.indexes:
        index.create(connection, checkfirst=True)


def take_it_back(
    connection: Connection, *, table: str, column: str, other: str, check: str
) -> None:
    """Undo that for a downgrade. Rows that have only the other reference go."""
    connection.execute(text(f"DELETE FROM {table} WHERE {column} IS NULL"))
    for index in Base.metadata.tables[table].indexes:
        if other in {part.name for part in index.columns}:
            index.drop(connection, checkfirst=True)
    operations = Operations(MigrationContext.configure(connection))
    with operations.batch_alter_table(table) as batch:
        batch.drop_constraint(check, type_="check")
        batch.drop_column(other)
        batch.alter_column(column, existing_type=String(64), nullable=False)


def _add_columns_of_the_model(connection: Connection, columns: tuple[tuple[str, str], ...]) -> None:
    for table, name in columns:
        column = Base.metadata.tables[table].c[name]
        ddl = str(CreateColumn(column).compile(dialect=connection.dialect))
        _add_column(connection, table, name, ddl.removeprefix(name).strip())


def _add_column(connection: Connection, table: str, name: str, definition: str) -> None:
    if name in {column["name"] for column in inspect(connection).get_columns(table)}:
        return
    # Replicas that start together may both find the column missing.
    guard = "IF NOT EXISTS " if connection.dialect.name == "postgresql" else ""
    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {guard}{name} {definition}"))
