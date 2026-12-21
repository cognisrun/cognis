"""Document actions keep writing rows of an installed app's data, through the real engine."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import duckdb
import pytest

from cognis.core.task_queue import _row_to_task_model
from cognis.models.task import TaskStatus
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    Task,
)
from tests.unit.test_artifact_copy import _builtin_engine
from tests.unit.test_feedback_runtime import OWNER, harness  # noqa: F401
from tests.unit.test_rich_actions_execution import _start
from tests.unit.test_rich_actions_runtime import actions, publish  # noqa: F401


def _data_sql_action(label: str, sql: str) -> dict[str, Any]:
    return {
        "label": label,
        "workflow": {
            "steps": [
                {
                    "name": "save",
                    "type": "tool_call",
                    "tool_call": {
                        "tool": "data_sql",
                        "allow_side_effects": True,
                        "args": {
                            "sources": {"db": "{{ sources.ledger }}"},
                            "sql": sql,
                            "commit": label,
                        },
                    },
                }
            ]
        },
    }


def _coffee(ledger_ref: str) -> dict[str, Any]:
    """An app document whose actions add a row, and (wrongly) add a table."""
    return {
        "type": "report",
        "title": "Coffee",
        "data_sources": {"ledger": {"artifact": ledger_ref}},
        "actions": {
            "record": _data_sql_action("Add a bag", "INSERT INTO db.bags VALUES ('Kenya')"),
            "reshape": _data_sql_action("Reshape", "CREATE TABLE db.extra (x INTEGER)"),
        },
        "blocks": [
            {"type": "action", "title": "Bag", "run": "record"},
            {
                "type": "data_table",
                "row_key": "name",
                "columns": [{"key": "name", "label": "Coffee"}],
                "rows": {"query": "SELECT name FROM ledger.bags"},
            },
        ],
    }


async def _owned_by_app(h: Any, document: str, data: str) -> None:
    """Record the document and its data in an installed setup's ledger, as an apply does."""
    now = datetime.now(UTC)
    async with h.factory() as db:
        db.add(
            PackageConfigurationRow(
                configuration_id="pcfg_coffee",
                package_id="local.example.coffee",
                package_version="1.0.0",
                owner_email=OWNER,
                title="Coffee",
                config={},
                status="active",
                created_at=now,
                updated_at=now,
            )
        )
        await db.flush()
        for key, kind, resource_id in (
            ("document", "rich_document", document),
            ("ledger", "duckdb_artifact", data),
        ):
            db.add(
                PackageLedgerRow(
                    configuration_id="pcfg_coffee",
                    resource_key=key,
                    kind=kind,
                    resource_id=resource_id,
                    applied_at=now,
                )
            )
        (await db.get(Agent, h.agent_id)).status = "active"
        await db.commit()


async def _run(h: Any, service: Any, client: Any, document: Any, engine: Any, name: str) -> Any:
    admitted = await client.post(
        f"/api/v1/deliverables/{document.deliverable_id}/actions/{name}/runs",
        headers={"x-test-user": OWNER},
        json={"idempotency_key": f"coffee-{name}", "inputs": {}},
    )
    assert admitted.status_code == 200, admitted.text
    async with h.factory() as db:
        task = _row_to_task_model(await db.get(Task, admitted.json()["task_id"]))
    task = await _start(h, task)
    workflow = await service.registry.get(task.workflow_id, owner_email=OWNER)
    return await engine.execute_workflow(task, workflow)


@pytest.mark.asyncio
async def test_an_app_documents_action_writes_rows_but_not_tables(actions, tmp_path):  # noqa: F811
    h, service, client = actions
    path = tmp_path / "coffee.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE TABLE bags (name VARCHAR)")
    source = await h.source(path.read_bytes(), "application/vnd.duckdb", "coffee.duckdb")
    async with h.factory() as db:
        file = await db.get(ArtifactRecordRow, source.source.content_ref)
        data = file.lineage_id or file.artifact_id
    document = await publish(h, body=_coffee(source.source.content_ref))
    await _owned_by_app(h, document.lineage_id or document.deliverable_id, data)
    engine = await _builtin_engine(h, tmp_path)

    added = await _run(h, service, client, document, engine, "record")

    assert added.status == TaskStatus.COMPLETED, added.workflow_state.step_outputs
    shown = await client.get(
        f"/api/v1/deliverables/{document.deliverable_id}/data", headers={"x-test-user": OWNER}
    )
    assert shown.json()["blocks"]["$.blocks[1]"]["fields"]["rows"] == [{"name": "Kenya"}]

    reshaped = await _run(h, service, client, document, engine, "reshape")

    assert reshaped.status != TaskStatus.COMPLETED
    assert "resource_owned_by_app" in str(reshaped.workflow_state.step_outputs)
