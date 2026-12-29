"""A data artifact's version moves only along the manifest's explicit ``upgrade_from`` list.

The planner reruns every maintain step for a listed older version, one of the steps
sets the version row in the same data commit, and the applier refuses a commit that
leaves another version, so a failed migration keeps the old data and version.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from cognis.core.data_sql import controller_sql
from cognis.core.packages import releases
from cognis.core.packages.live import owner_actor
from cognis.core.packages.manifest import VersionSpec
from tests.unit.instance_package_fixtures import PACKAGE_ID
from tests.unit.package_env import OWNER, PackageEnv, package_env
from tests.unit.test_package_boundary import setup_ledger
from tests.unit.test_package_instances import apply, configure, error, get, lifecycle, publish

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])

CREATE_V1 = [
    "CREATE TABLE meta (key VARCHAR PRIMARY KEY, value VARCHAR)",
    "CREATE TABLE notes (id INTEGER PRIMARY KEY, body VARCHAR)",
    "INSERT INTO meta VALUES ('schema_version', '1')",
]
TAGS = {
    "name": "tags",
    "sql": [
        "ALTER TABLE n.notes ADD COLUMN IF NOT EXISTS tag VARCHAR",
        "CREATE OR REPLACE VIEW n.tagged AS SELECT id, body, tag FROM notes WHERE tag IS NOT NULL",
    ],
    "digest_row": "tags_digest",
}
# Version 3 keeps each note's text in its own table and marks the version in the same batch.
MIGRATE = {
    "name": "migrate",
    "sql": [
        "CREATE TABLE IF NOT EXISTS n.bodies (note_id INTEGER PRIMARY KEY, body VARCHAR)",
        "INSERT INTO n.bodies SELECT id, body FROM n.notes WHERE id NOT IN (SELECT note_id FROM n.bodies)",
        "UPDATE n.meta SET value = '3' WHERE key = 'schema_version'",
    ],
    "digest_row": "migrate_digest",
}


def ledger(value: str, maintain: list[dict[str, Any]], upgrade_from: list[str]) -> dict[str, Any]:
    version: dict[str, Any] = {"key": "schema_version", "value": value, "message": "Unknown notes."}
    if upgrade_from:
        version["upgrade_from"] = upgrade_from
    return {
        "key": "ledger",
        "kind": "duckdb_artifact",
        "title": "Notes data",
        "alias": "n",
        "create_sql": CREATE_V1,
        "meta": {"table": "meta", "key_column": "key", "value_column": "value"},
        "version": version,
        "maintain": maintain,
    }


async def query(env: PackageEnv, artifact_id: str, sql: str) -> list[dict[str, Any]]:
    result = await controller_sql(
        {"sources": {"n": artifact_id}, "sql": sql},
        factory=env.factory,
        store=env.store,
        actor=owner_actor(OWNER),
        call_id=f"read:{sql}",
    )
    assert not result.is_error, result.output
    return list(json.loads(result.output)["rows"])


async def write(env: PackageEnv, artifact_id: str, sql: list[str]) -> None:
    result = await controller_sql(
        {"sources": {"n": artifact_id}, "sql": sql, "commit": "test"},
        factory=env.factory,
        store=env.store,
        actor=owner_actor(OWNER),
        call_id=f"write:{sql}",
    )
    assert not result.is_error, result.output


async def set_up_v1(env: PackageEnv, tmp_path: Path) -> tuple[str, str]:
    releases._cache.clear()
    await publish(env, tmp_path, "1.0.0", resources=[ledger("1", [TAGS], [])])
    await get(env, "1.0.0")
    result = await apply(env, await configure(env))
    assert result.status == "applied", result.operation_results
    artifact = (await setup_ledger(env, result.configuration_id))["ledger"]
    await write(env, artifact, ["INSERT INTO n.notes VALUES (1, 'one', 'a'), (2, 'two', NULL)"])
    return result.configuration_id, artifact


async def state(env: PackageEnv, artifact: str) -> tuple[str, list[dict[str, Any]]]:
    (version,) = await query(env, artifact, "SELECT value FROM n.meta WHERE key = 'schema_version'")
    return version["value"], await query(env, artifact, "SELECT * FROM n.notes ORDER BY id")


@BACKENDS
async def test_a_listed_older_version_plans_the_migration_and_moves_once(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, artifact = await set_up_v1(env, tmp_path)
        notes = (await state(env, artifact))[1]
        await publish(env, tmp_path, "1.1.0", resources=[ledger("3", [MIGRATE, TAGS], ["1"])])
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")

        upgrade = await configure(env, configuration_id=configuration_id)
        (op,) = [op for op in upgrade.operations if op.resource_key == "ledger"]
        assert op.action == "update"
        # Every step reruns, not only the one whose digest changed.
        assert [change.path for change in op.diff] == [
            "/version",
            "/maintain/migrate",
            "/maintain/tags",
        ]
        assert (op.diff[0].from_, op.diff[0].to) == ("1", "3")
        assert (await apply(env, upgrade)).status == "applied"

        assert await state(env, artifact) == ("3", notes)
        assert await query(env, artifact, "SELECT * FROM n.bodies ORDER BY note_id") == [
            {"note_id": 1, "body": "one"},
            {"note_id": 2, "body": "two"},
        ]
        again = await configure(env, configuration_id=configuration_id)
        assert {op.resource_key: op.action for op in again.operations}["ledger"] == "noop"


@BACKENDS
async def test_a_version_not_listed_is_refused(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, artifact = await set_up_v1(env, tmp_path)
        await write(env, artifact, ["UPDATE n.meta SET value = '2' WHERE key = 'schema_version'"])
        await publish(env, tmp_path, "1.1.0", resources=[ledger("3", [MIGRATE, TAGS], ["1"])])
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert await error(configure(env, configuration_id=configuration_id)) == (
            422,
            "resource_invalid",
        )


@BACKENDS
@pytest.mark.parametrize(
    "broken",
    [
        # Fails after it changed tables and the version.
        [*MIGRATE["sql"], "SELECT error('the migration broke')"],
        # Runs, but never marks the new version.
        MIGRATE["sql"][:2],
    ],
    ids=["fails_halfway", "forgets_the_version"],
)
async def test_a_failed_migration_keeps_the_old_version_and_data(
    tmp_path: Path, backend: str, broken: list[str]
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, artifact = await set_up_v1(env, tmp_path)
        before = await state(env, artifact)
        await publish(
            env,
            tmp_path,
            "1.1.0",
            resources=[ledger("3", [{**MIGRATE, "sql": broken}, TAGS], ["1"])],
        )
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        upgrade = await configure(env, configuration_id=configuration_id)
        assert (await apply(env, upgrade)).status == "failed"

        assert await state(env, artifact) == before
        assert await query(
            env,
            artifact,
            "SELECT count(*) AS n FROM information_schema.tables WHERE table_name = 'bodies'",
        ) == [{"n": 0}]
        # Still version 1, so the same upgrade is planned again.
        retry = await configure(env, configuration_id=configuration_id)
        assert {op.resource_key: op.action for op in retry.operations}["ledger"] == "update"


@BACKENDS
async def test_the_plan_names_the_rows_an_upgrade_check_would_refuse_and_apply_recovers(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, artifact = await set_up_v1(env, tmp_path)
        before = await state(env, artifact)
        # Version 3 adds a check that every note has a tag; note 2 has none.
        checked = {
            **MIGRATE,
            "sql": [
                *MIGRATE["sql"],
                "CREATE OR REPLACE VIEW n.cognis_guard AS SELECT 'note_without_tag' AS rule, "
                "'note ' || id || ' has no tag' AS problem FROM notes WHERE tag IS NULL",
            ],
        }
        await publish(env, tmp_path, "1.1.0", resources=[ledger("3", [TAGS, checked], ["1"])])
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        refused = (
            "Notes data: The change did not pass the app’s data checks: 1 row breaks the "
            "rule note_without_tag. Applying will fail until it is fixed."
        )

        upgrade = await configure(env, configuration_id=configuration_id)

        assert refused in upgrade.warnings
        # The rehearsal published nothing.
        assert await state(env, artifact) == before
        failed = await apply(env, upgrade)
        assert failed.status == "failed"
        assert [op.error for op in failed.operation_results if op.error] == [
            "The change did not pass the app’s data checks: 1 row breaks the rule note_without_tag."
        ]
        assert await state(env, artifact) == before

        # After the data is fixed, the same upgrade plans without the warning and applies.
        await write(env, artifact, ["UPDATE n.notes SET tag = 'b' WHERE id = 2"])
        retry = await configure(env, configuration_id=configuration_id)
        assert refused not in retry.warnings
        assert (await apply(env, retry)).status == "applied"
        assert (await state(env, artifact))[0] == "3"


@pytest.mark.parametrize(
    ("value", "upgrade_from"),
    [("1", ["3"]), ("3", ["3"]), ("3", ["2", "2"]), ("v3", ["1"]), ("3", ["one"])],
)
async def test_a_manifest_cannot_declare_a_downgrade_or_an_unordered_version(
    value: str, upgrade_from: list[str]
) -> None:
    with pytest.raises(ValidationError, match="upgrade_from"):
        VersionSpec.model_validate(
            {"key": "schema_version", "value": value, "message": "m", "upgrade_from": upgrade_from}
        )
