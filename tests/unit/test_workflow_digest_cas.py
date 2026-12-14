"""update_workflow's expected_digest is a compare-and-set on the stored definition."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognis.api.serializers import workflow_to_response
from cognis.core.workflow_management import (
    WorkflowDigestConflict,
    create_user_workflow,
    update_user_workflow,
)
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, User
from cognis.store.queries import get_workflow

OWNER = "alice@example.org"


def _steps(command: str) -> list[dict[str, object]]:
    return [
        {
            "name": "inspect",
            "type": "tool_call",
            "tool_call": {"tool": "bash", "args": {"command": command}},
        }
    ]


@pytest.mark.asyncio
async def test_update_with_a_stale_digest_writes_nothing(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/cognis.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    async with factory() as session:
        session.add(User(email=OWNER, name="Alice", role="user"))
        await session.commit()
    try:
        created = await create_user_workflow(
            session_factory=factory,
            owner_email=OWNER,
            payload={"workflow_id": "wf_cas", "name": "Inspect", "steps": _steps("true")},
        )
        read = workflow_to_response(
            await WorkflowRegistry(factory).get_for_management("wf_cas", owner_email=OWNER)
        )
        # The digest a reader sees is the one the row reports.
        assert read.definition_digest == workflow_to_response(created).definition_digest

        updated = await update_user_workflow(
            session_factory=factory,
            workflow_id="wf_cas",
            owner_email=OWNER,
            payload={"steps": _steps("pwd")},
            expected_digest=read.definition_digest,
        )
        assert workflow_to_response(updated).definition_digest != read.definition_digest

        with pytest.raises(WorkflowDigestConflict) as conflict:
            await update_user_workflow(
                session_factory=factory,
                workflow_id="wf_cas",
                owner_email=OWNER,
                payload={"steps": _steps("ls")},
                expected_digest=read.definition_digest,
            )
        assert conflict.value.current == workflow_to_response(updated).definition_digest
        async with factory() as session:
            row = await get_workflow(session, "wf_cas")
        assert row is not None
        assert row.definition["steps"][0]["tool_call"]["args"] == {"command": "pwd"}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_concurrent_update_after_the_read_cannot_build_on_the_same_definition(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from cognis.core import workflow_management
    from tests.unit.package_env import package_env

    async with package_env(tmp_path, backend) as env:
        await create_user_workflow(
            session_factory=env.factory,
            owner_email=OWNER,
            payload={"workflow_id": "wf_race", "name": "Inspect", "steps": _steps("true")},
        )
        read = workflow_to_response(
            await WorkflowRegistry(env.factory).get_for_management("wf_race", owner_email=OWNER)
        )
        validate = workflow_management.validate_workflow_definition
        rival: list[asyncio.Task[object]] = []

        def validate_then_race(definition: dict[str, object]) -> dict[str, object]:
            if not rival:
                # The first update has read the row; a second editor read the same digest.
                rival.append(
                    asyncio.ensure_future(
                        update_user_workflow(
                            session_factory=env.factory,
                            workflow_id="wf_race",
                            owner_email=OWNER,
                            payload={"steps": _steps("ls")},
                            expected_digest=read.definition_digest,
                        )
                    )
                )
            return validate(definition)

        monkeypatch.setattr(workflow_management, "validate_workflow_definition", validate_then_race)

        first = await update_user_workflow(
            session_factory=env.factory,
            workflow_id="wf_race",
            owner_email=OWNER,
            payload={"steps": _steps("pwd")},
            expected_digest=read.definition_digest,
        )

        with pytest.raises(WorkflowDigestConflict):
            await rival[0]
        async with env.factory() as session:
            row = await get_workflow(session, "wf_race")
        assert row is not None
        assert row.definition["steps"][0]["tool_call"]["args"] == {"command": "pwd"}
        assert workflow_to_response(first).definition_digest != read.definition_digest
