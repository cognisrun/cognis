"""An app update whose document fails: what applied stays, the rest waits and retries;
a plan that would fail is refused before anything applies.

Every test runs on SQLite and, with ``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.core.data_sql import controller_sql
from cognis.core.packages.health import configuration_health
from cognis.core.packages.live import LiveReader, owner_actor
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageService
from cognis.store.models import (
    ArtifactRecordRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
)
from tests.unit.instance_package_fixtures import PACKAGE_ID
from tests.unit.package_env import BROOK, OWNER, PackageEnv, package_env
from tests.unit.test_package_app_ownership import (
    apply,
    configure,
    ledger,
    ledger_resource,
    notes_app,
    packages,
    reading_its_data,
    update_to,
)

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])

# 1.1.0's maintenance adds a view that reads every note body as a number, and its
# document shows that view: a body that is not a number fails the document's binding.
SCORED = "CREATE OR REPLACE VIEW n.scored AS SELECT id, CAST(body AS INTEGER) AS score FROM notes"
SCORES = {
    "type": "data_table",
    "row_key": "id",
    "columns": [{"key": "score", "label": "Score"}],
    "rows": {"query": "SELECT id, score FROM n.scored ORDER BY id"},
}


def _reading() -> dict[str, Any]:
    reading = reading_its_data()
    reading.pop("grant")
    return reading


def _reader() -> dict[str, Any]:
    return {
        "key": "reader",
        "kind": "artifact_grant",
        "artifact": {"$eval": "res.ledger.id"},
        "agent_id": {"$eval": "config.agent_id"},
        "permission": "read",
    }


async def _installed(env: PackageEnv, tmp_path: Path, body: str) -> tuple[str, str]:
    """The notes app on 1.0.0 with one note; its configuration and data lineage."""
    configuration_id, resources = await notes_app(env, tmp_path, _reader(), **_reading())
    data = resources["ledger"][1]
    result = await controller_sql(
        {
            "sources": {"n": data},
            "sql": f"INSERT INTO n.notes (id, body) VALUES (1, '{body}')",
            "commit": True,
        },
        factory=env.factory,
        store=env.store,
        actor=owner_actor(OWNER),
        call_id=f"note:{body}",
    )
    assert not result.is_error, result.output
    return configuration_id, data


async def _update(env: PackageEnv, tmp_path: Path, configuration_id: str) -> Any:
    return await update_to(
        env,
        tmp_path,
        configuration_id,
        "1.1.0",
        resources=[ledger_resource(SCORED), _reader()],
        blocks=[SCORES],
        **_reading(),
    )


def _changes(plan: Any) -> list[str]:
    return [op.resource_key for op in plan.operations if op.action not in {"noop", "kept"}]


async def _configuration(env: PackageEnv, configuration_id: str) -> PackageConfigurationRow:
    async with env.factory() as db:
        row = await db.get(PackageConfigurationRow, configuration_id)
    assert row is not None
    return row


async def _set_body(env: PackageEnv, data: str, body: str) -> None:
    result = await controller_sql(
        {"sources": {"n": data}, "sql": f"UPDATE n.notes SET body = '{body}'", "commit": True},
        factory=env.factory,
        store=env.store,
        actor=owner_actor(OWNER),
        call_id=f"fix:{body}",
    )
    assert not result.is_error, result.output


@BACKENDS
async def test_a_document_that_fails_after_the_data_updated_waits_and_retries(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, data = await _installed(env, tmp_path, "x")
        before = await ledger(env, configuration_id)
        # The plan's own check would refuse this update: let apply meet the failure, as
        # it does when the data changes between the review and the apply.
        checked = getattr(LiveReader, "check_bindings", None)
        monkeypatch.setattr(LiveReader, "check_bindings", lambda *args: _passes(), raising=False)
        plan = await _update(env, tmp_path, configuration_id)
        assert {"ledger", "document.notes"} <= set(_changes(plan))

        result = await apply(env, plan)

        assert result.status == "failed"
        by_key = {op.resource_key: op.index for op in plan.operations}
        statuses = {item.index: item.status for item in result.operation_results}
        assert statuses[by_key["ledger"]] == "done"
        assert statuses[by_key["document.notes"]] == "failed"
        failed = next(
            item for item in result.operation_results if item.index == by_key["document.notes"]
        )
        assert failed.model_extra["pending"] is True
        assert failed.error_code == "rich_binding_failed"
        # The data is on 1.1.0 (its view exists); the setup still says 1.0.0.
        configuration = await _configuration(env, configuration_id)
        assert (configuration.package_version, configuration.status) == ("1.0.0", "needs_attention")
        applied = len(_changes(plan)) - 1
        assert f"{applied} of {len(_changes(plan))} changes applied" in (
            configuration.status_detail or ""
        )
        async with env.factory() as db:
            document = await db.get(PackageLedgerRow, (configuration_id, "document.notes"))
            findings = (await configuration_health(db, [(configuration, None)]))[configuration_id]
        assert document is not None and document.resource_id == before["document.notes"][1]
        (finding,) = [item for item in findings if item.code == "apply_failed"]
        assert finding.resource_key == "document.notes"
        assert "The setup stays on version 1.0.0" in finding.message

        # Planned again, only the document is left; the real check finds it still failing,
        # so a plan with nothing else to do is refused.
        monkeypatch.setattr(LiveReader, "check_bindings", checked, raising=False)
        retry = await configure(env, configuration_id)
        assert _changes(retry) == ["document.notes"]
        assert any("still fails" in warning for warning in retry.warnings)
        with pytest.raises(PackageError) as refused:
            await apply(env, retry)
        assert refused.value.code == "plan_blocked"

        # Another change still applies; the document keeps waiting.
        moved = await _configure_as(env, configuration_id, BROOK)
        assert "document.notes" in _changes(moved) and len(_changes(moved)) > 1
        assert (await apply(env, moved)).status == "failed"
        configuration = await _configuration(env, configuration_id)
        assert (configuration.config["agent_id"], configuration.package_version) == (BROOK, "1.0.0")
        assert (await ledger(env, configuration_id))["document.notes"] == before["document.notes"]
        assert _changes(await _configure_as(env, configuration_id, BROOK)) == ["document.notes"]

        await _set_body(env, data, "7")
        fixed = await _configure_as(env, configuration_id, BROOK)
        assert _changes(fixed) == ["document.notes"]
        assert fixed.warnings == []
        assert (await apply(env, fixed)).status == "applied"
        configuration = await _configuration(env, configuration_id)
        assert (configuration.package_version, configuration.status) == ("1.1.0", "active")
        assert _changes(await _configure_as(env, configuration_id, BROOK)) == []


async def _passes() -> None:
    return None


async def _configure_as(env: PackageEnv, configuration_id: str, agent_id: str) -> Any:
    return await packages(env).create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {
                "package_id": PACKAGE_ID,
                "action": "configure",
                "config": {"agent_id": agent_id, "actions": {}},
                "configuration_id": configuration_id,
            }
        ),
    )


@BACKENDS
async def test_recovery_finishes_an_incomplete_apply_its_worker_did_not_end(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, _ = await _installed(env, tmp_path, "x")
        monkeypatch.setattr(LiveReader, "check_bindings", lambda *args: _passes())
        plan = await _update(env, tmp_path, configuration_id)

        async def lost(*args: Any) -> None:
            raise asyncio.CancelledError  # the worker is gone after its last operation

        monkeypatch.setattr(PackageService, "_incomplete", lost)
        with pytest.raises(asyncio.CancelledError):
            await apply(env, plan)
        monkeypatch.undo()
        async with env.factory() as db:
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == plan.plan_id)
                .values(claimed_at=datetime.now(UTC) - timedelta(hours=2))
            )
            await db.commit()

        assert await packages(env).recover(owner_email=OWNER) == 1

        configuration = await _configuration(env, configuration_id)
        assert (configuration.package_version, configuration.status) == ("1.0.0", "needs_attention")
        assert "changes applied" in (configuration.status_detail or "")
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, plan.plan_id)
        assert row is not None and row.status == "failed"
        assert _changes(await configure(env, configuration_id)) == ["document.notes"]


@BACKENDS
async def test_a_plan_whose_document_fails_on_a_copy_of_the_data_is_refused(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, data = await _installed(env, tmp_path, "x")
        async with env.factory() as db:
            head = (
                await db.scalars(
                    sa.select(ArtifactRecordRow.artifact_id).where(
                        sa.func.coalesce(
                            ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id
                        )
                        == data
                    )
                )
            ).all()

        plan = await _update(env, tmp_path, configuration_id)

        (warning,) = [item for item in plan.warnings if "fails on a copy" in item]
        assert "$.blocks[1]" in warning and "binding_failed" in warning
        with pytest.raises(PackageError) as refused:
            await apply(env, plan)
        assert (refused.value.status, refused.value.code) == (409, "plan_blocked")
        # Nothing applied: the data is as it was, the plan still waits, and the copy is gone.
        configuration = await _configuration(env, configuration_id)
        assert (configuration.package_version, configuration.status) == ("1.0.0", "active")
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, plan.plan_id)
            assert row is not None and row.status == "pending"
            files = (
                await db.scalars(
                    sa.select(ArtifactRecordRow).where(
                        sa.func.coalesce(
                            ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id
                        )
                        == data
                    )
                )
            ).all()
            copies = (
                await db.scalars(
                    sa.select(ArtifactRecordRow).where(
                        ArtifactRecordRow.purpose == "package_preflight"
                    )
                )
            ).all()
        assert sorted(file.artifact_id for file in files) == sorted(head)
        assert copies == []


@BACKENDS
async def test_a_document_reading_what_the_update_adds_passes_on_the_copy(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        # The view the document reads exists only once the update ran: on the live data
        # the binding would fail, on the copy the plan makes it does not.
        configuration_id, _ = await _installed(env, tmp_path, "7")

        plan = await _update(env, tmp_path, configuration_id)

        assert plan.warnings == [], json.dumps(plan.warnings)
        assert (await apply(env, plan)).status == "applied"
        configuration = await _configuration(env, configuration_id)
        assert configuration.package_version == "1.1.0"
