"""A person's own SQL publication and Rich document, without a conversation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cognis.core.artifact_revisions import ContentActor
from cognis.core.artifact_sharing import manage_document_shares
from cognis.core.data_sql import controller_sql
from cognis.core.deliverable_authoring import DeliverableAuthoringError
from cognis.core.deliverable_writes import publish_human_rich_document
from cognis.store.models import ArtifactRecordRow
from tests.unit.package_env import ATLAS, OTHER, OWNER, STRANGER, package_env

pytestmark = pytest.mark.asyncio

DASHBOARD = {
    "type": "report",
    "title": "Counts",
    "data_sources": {"d": {"artifact": "${dataset}"}},
    "blocks": [
        {
            "type": "metric",
            "label": "Rows",
            "unit": "none",
            "value": {"query": "SELECT count(*) AS value FROM d.t"},
        }
    ],
}


def _dashboard(dataset: str) -> dict[str, object]:
    return json.loads(json.dumps(DASHBOARD).replace("${dataset}", dataset))


async def test_a_person_publishes_sql_and_a_document_run_by_their_agent(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        owner = ContentActor(OWNER, None, None, None, human=True)
        created = await controller_sql(
            {"sql": "CREATE TABLE t (n INTEGER)", "save_as": {"format": "duckdb"}},
            factory=env.factory,
            store=env.store,
            actor=owner,
            call_id="plan:0",
        )
        assert not created.is_error, created.output
        dataset = json.loads(created.output)["artifact_id"]
        committed = await controller_sql(
            {"sources": {"d": dataset}, "sql": "INSERT INTO d.t VALUES (1)", "commit": "one"},
            factory=env.factory,
            store=env.store,
            actor=owner,
            call_id="plan:1",
        )
        assert not committed.is_error, committed.output
        async with env.factory() as db:
            row = await db.get(ArtifactRecordRow, dataset)
        assert row is not None
        assert (row.owner_email, row.owner_agent_id, row.author_agent_id) == (OWNER, None, None)

        # Another person cannot reach it, with or without an agent.
        foreign = await controller_sql(
            {"sources": {"d": dataset}, "sql": "SELECT * FROM d.t"},
            factory=env.factory,
            store=env.store,
            actor=ContentActor(OTHER, None, None, None, human=True),
        )
        assert foreign.is_error and json.loads(foreign.output)["code"] == "not_found"

        # The execution agent must read every data source before the document exists.
        with pytest.raises(Exception, match="(?i)source|access|not found"):
            await publish_human_rich_document(
                session_factory=env.factory,
                artifact_store=env.store,
                owner_email=OWNER,
                execution_agent_id=ATLAS,
                payload=_dashboard(dataset),
                deliverable_id="dlv_" + "1" * 32,
            )
        with pytest.raises(DeliverableAuthoringError, match="own active primary agent"):
            await publish_human_rich_document(
                session_factory=env.factory,
                artifact_store=env.store,
                owner_email=OWNER,
                execution_agent_id=STRANGER,
                payload=_dashboard(dataset),
                deliverable_id="dlv_" + "1" * 32,
            )
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=None,
                content_ref=dataset,
                action="grant",
                agent_id=ATLAS,
                permission="read",
            )
            await db.commit()

        published = await publish_human_rich_document(
            session_factory=env.factory,
            artifact_store=env.store,
            owner_email=OWNER,
            execution_agent_id=ATLAS,
            payload=_dashboard(dataset),
            deliverable_id="dlv_" + "1" * 32,
        )

        assert published.deliverable_id == "dlv_" + "1" * 32
        assert (published.owner_email, published.owner_agent_id) == (OWNER, ATLAS)
        assert (published.author_email, published.author_agent_id) == (OWNER, None)
        assert published.conversation_id is None and published.step_run_id is None
        again = await publish_human_rich_document(
            session_factory=env.factory,
            artifact_store=env.store,
            owner_email=OWNER,
            execution_agent_id=ATLAS,
            payload=_dashboard(dataset),
            deliverable_id="dlv_" + "1" * 32,
        )
        assert again.deliverable_id == published.deliverable_id
        assert again.revision == published.revision == 1
