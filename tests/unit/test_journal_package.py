"""The Journal package against a real store: adopt, set up, reconfigure, remove.

Legacy deployments are built the way the retired journal_setup tool built them
(tests/unit/journal_package_fixtures.py); everything else goes through the
package service, so the plans and the writes are the ones a person reviews and
applies.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlan, PackagePlanRequest
from cognis.core.packages import manifest as package_manifest
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.planner import PackageError, canonical_hash
from cognis.core.packages.service import PackageRuntime, PackageService, seed_bundled_packages
from cognis.core.workflow_management import workflow_definition_digest
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import (
    Agent,
    AgentHookAssignmentRow,
    ArtifactGrantRow,
    ArtifactRecordRow,
    DeliverableRow,
    PackageClaimRow,
    PackageLedgerRow,
    Schedule,
    WorkflowRow,
)
from tests.unit.journal_package_fixtures import build_legacy_journal
from tests.unit.package_env import (
    ATLAS,
    BROOK,
    CEDAR,
    DUNE,
    OWNER,
    PackageEnv,
    as_before_apps_owned_their_resources,
    package_env,
)

pytestmark = pytest.mark.asyncio
JOURNAL = "cognis.journal"


async def make_service(env: PackageEnv) -> PackageService:
    async with env.factory() as db:
        await seed_bundled_packages(db)
        await db.commit()
    return PackageService(
        PackageRuntime(
            env.factory, env.store, env.official_store, controller_owner_id="controller:test"
        )
    )


async def plan(service: PackageService, **request: Any) -> PackagePlan:
    return await service.create_plan(
        OWNER, PackagePlanRequest.model_validate({"package_id": JOURNAL, **request})
    )


def actions(plan: PackagePlan) -> dict[str, tuple[str, str | None]]:
    return {op.resource_key: (op.action, op.detail) for op in plan.operations}


async def snapshot(env: PackageEnv) -> dict[str, Any]:
    """Everything a package may write, except its own tables."""
    async with env.factory() as db:
        schedules = {
            row.schedule_id: {
                column: getattr(row, column)
                for column in (
                    "name",
                    "workflow_id",
                    "agent_id",
                    "cron_expr",
                    "timezone",
                    "task_template",
                    "trigger_lineages",
                    "precheck",
                    "allow_silent_completion",
                    "enabled",
                    "creation_origin",
                    "configured_by_agent_id",
                    "agent_profile_id",
                    "consecutive_errors",
                )
            }
            for row in await db.scalars(sa.select(Schedule))
        }
        workflows = {
            row.workflow_id: workflow_definition_digest(row.definition)
            for row in await db.scalars(
                sa.select(WorkflowRow).where(WorkflowRow.is_system.is_(False))
            )
        }
        artifacts = sorted(await db.scalars(sa.select(ArtifactRecordRow.artifact_id)))
        documents = sorted(await db.scalars(sa.select(DeliverableRow.deliverable_id)))
        grants = sorted(
            (row.content_ref, row.agent_id, row.source, row.permission)
            for row in await db.scalars(sa.select(ArtifactGrantRow))
        )
    return {
        "schedules": schedules,
        "workflows": workflows,
        "artifacts": artifacts,
        "documents": documents,
        "grants": grants,
    }


async def test_a_journal_setup_deployment_adopts_in_place(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        legacy = await build_legacy_journal(env)
        service = await make_service(env)

        adopted = await plan(service, action="adopt", adopt={"journal": legacy.journal})

        assert adopted.config == {
            "collector": {
                "agent_id": ATLAS,
                "cron": "*/20 8-20 * * *",
                "enabled": True,
                "extra_vars": {"note": "collect"},
            },
            "handlers": [
                {
                    "agent_id": ATLAS,
                    "agent_profile_id": "",
                    "active_days": [1, 2, 3, 4, 5],
                    "cron": "0 8-20 * * 1-5",
                    "enabled": True,
                    "extra_vars": {"note": f"handler {ATLAS}"},
                },
                {
                    "agent_id": BROOK,
                    "agent_profile_id": "",
                    "active_days": [1, 2, 3, 4, 5, 6, 7],
                    "cron": "0 7-21 * * *",
                    "enabled": True,
                    "extra_vars": {"note": f"handler {BROOK}"},
                },
            ],
            "timezone": "Europe/Prague",
            "language": "en",
            "quiet_hours": "22-7",
            "triage_rules": "",
            "triage_interval_minutes": 60,
            "review": {
                "agent_id": CEDAR,
                "agent_profile_id": "",
                "cron": "0 17 * * 5",
                "enabled": False,
                "extra_vars": {"note": "review"},
            },
            "export": {
                "target": legacy.export,
                "agent_id": ATLAS,
                "cron": "0 5 * * *",
                "enabled": True,
                "extra_vars": {"note": "export"},
            },
            "dashboard": True,
            "capture_agents": [],
        }
        assert actions(adopted) == {
            "journal": ("adopt", None),
            f"grant[{ATLAS}]": ("adopt", "observed"),
            f"grant[{BROOK}]": ("adopt", "observed"),
            "workflow.handler": ("adopt", None),
            "workflow.collect": ("adopt", None),
            "workflow.export": ("adopt", None),
            "workflow.review": ("adopt", None),
            "dashboard": ("adopt", None),
            "settings": ("adopt", None),
            "schedule.collect": ("adopt", None),
            f"schedule.handler[{ATLAS}]": ("adopt", None),
            f"schedule.handler[{BROOK}]": ("update", "repair_provenance"),
            "schedule.export": ("adopt", None),
            "schedule.review": ("adopt", None),
            # Journal 1.6 turns on capture for the handlers.
            f"hook.capture[{ATLAS}]": ("create", "created"),
            f"hook.capture[{BROOK}]": ("create", "created"),
        }, json.dumps([op.model_dump() for op in adopted.operations], default=str)[:3000]
        repair = next(op for op in adopted.operations if op.action == "update")
        assert repair.resource_id == legacy.schedules[f"handler[{BROOK}]"]
        before = await snapshot(env)

        result = await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)

        assert result.status == "applied", result
        after = await snapshot(env)
        repaired = legacy.schedules[f"handler[{BROOK}]"]
        assert before["schedules"][repaired]["creation_origin"] == "agent_composed"
        assert after["schedules"][repaired]["creation_origin"] == "owner_configured"
        assert after["schedules"][repaired]["configured_by_agent_id"] is None
        before["schedules"][repaired]["creation_origin"] = "owner_configured"
        before["schedules"][repaired]["configured_by_agent_id"] = None
        assert after == before
        async with env.factory() as db:
            claims = list(await db.scalars(sa.select(PackageClaimRow)))
            ledger = {
                row.resource_key: row.resource_id
                for row in await db.scalars(sa.select(PackageLedgerRow))
            }
        assert [(row.primary_identity, row.configuration_id) for row in claims] == [
            (legacy.journal, result.configuration_id)
        ]
        assert ledger["journal"] == legacy.journal
        assert ledger["dashboard"] == legacy.dashboard
        assert ledger["schedule.collect"] == legacy.schedules["collect"]

        again = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert {op.action for op in again.operations} == {"noop"}, actions(again)

        with pytest.raises(PackageError) as conflict:
            await plan(service, action="adopt", adopt={"journal": legacy.journal})
        assert (conflict.value.status, conflict.value.code) == (409, "adopt_conflict")


# The digest of the dashboard/labels.json of the Journal 1.2.1 that Cognis 0.24.0 shipped;
# its setups recorded it in the dashboard's ledger digest. Changing the Journal's catalogs
# re-renders every Journal dashboard, so this is meant to change only together with them
# and a new Journal version.
LABELS_DIGEST_0_24 = "4744d8f6ce0d73295222016e9eca1c9718a2ea02cf2e2f836bbf25c85bdad02b"
JOURNAL_ROOT = Path(__file__).resolve().parents[2] / "cognis/system_skills/journal"
JOURNAL_1_2_1 = Path(__file__).resolve().parents[1] / "fixtures/journal_1_2_1"


def lay_journal_1_2_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Make the bundled Journal the 1.2.1 of Cognis 0.24 and 0.25; returns its dashboard template."""
    root = tmp_path / "system_skills"
    shutil.copytree(JOURNAL_ROOT, root / "journal")
    shutil.copy(
        JOURNAL_1_2_1 / "dashboard.rich.json", root / "journal/dashboard/dashboard.rich.json"
    )
    for language in ("cs", "en"):
        shutil.copy(JOURNAL_1_2_1 / f"{language}.json", root / f"journal/locales/{language}.json")
    shutil.copy(
        JOURNAL_1_2_1 / "exported-actions.json", root / "journal/dashboard/exported-actions.json"
    )
    manifest = root / "journal/cognis-package.json"
    manifest.write_text(
        re.sub(r'"version": "[^"]+"', '"version": "1.2.1"', manifest.read_text(), count=1)
    )
    monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", root)
    bundled_packages.cache_clear()
    return (root / "journal/dashboard/dashboard.rich.json").read_text()


def restore_bundled_journal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    bundled_packages.cache_clear()


@pytest.fixture
def bundled_journal_1_2_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The bundled Journal as 1.2.1, undone even when the test skips before it can restore."""
    yield lay_journal_1_2_1(tmp_path, monkeypatch)
    restore_bundled_journal(monkeypatch)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("language", ["en", "cs"])
async def test_a_journal_set_up_on_1_2_1_updates_to_the_new_dashboard_and_keeps_everything_else(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_journal_1_2_1: str,
    language: str,
    backend: str,
) -> None:
    template = bundled_journal_1_2_1
    assert bundled_packages()[JOURNAL].manifest.version == "1.2.1"
    async with package_env(tmp_path, backend) as env:
        legacy = await build_legacy_journal(env, language=language)
        service = await make_service(env)
        adopted = await plan(service, action="adopt", adopt={"journal": legacy.journal})
        assert adopted.config["language"] == language
        result = await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)
        assert result.status == "applied", result
        # The dashboard's ledger row exactly as Cognis 0.24 wrote it: its digest over the
        # labels file, and no language.
        digest_0_24 = canonical_hash(
            {
                "template": hashlib.sha256(template.encode()).hexdigest(),
                "labels": LABELS_DIGEST_0_24,
                "bindings": {"journal": legacy.journal, "timezone": "Europe/Prague"},
            }
        )
        async with env.factory() as db:
            row = await db.scalar(
                sa.select(PackageLedgerRow).where(PackageLedgerRow.resource_key == "dashboard")
            )
            assert row is not None
            assert row.payload_digest == digest_0_24
            row.detail = {"adopted": True}
            await db.commit()
        old_head = await dashboard_head(env, str(result.configuration_id))
        quiet = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert {op.action for op in quiet.operations} == {"noop"}, actions(quiet)

        # Starting the Cognis that ships 1.3.0 installs the new bundle next to the old one.
        restore_bundled_journal(monkeypatch)
        async with env.factory() as db:
            await seed_bundled_packages(db)
            await db.commit()
        before = await snapshot(env)

        update = await plan(service, action="configure", configuration_id=result.configuration_id)

        # Only the dashboard changes, and the person reviews exactly that; its language stays.
        bundled = json.loads((JOURNAL_ROOT / "cognis-package.json").read_text())["version"]
        assert update.package_version == bundled
        assert update.config["language"] == language
        changed = {key: value for key, value in actions(update).items() if value[0] != "noop"}
        assert list(changed) == ["dashboard"], actions(update)
        assert changed["dashboard"][0] == "update"
        applied = await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
        assert applied.status == "applied", applied
        setup = await service.get_configuration(OWNER, str(result.configuration_id))
        assert (setup.package_version, setup.config["language"]) == (bundled, language)
        after = await snapshot(env)
        # Schedules, workflows and grants are as they were; the only new documents are the
        # dashboard's next revision and its mirror, and nothing was removed.
        for kept in ("schedules", "workflows"):
            assert after[kept] == before[kept], kept
        # The agents' access to the journal stays; the dashboard's new revision is granted as the old one was.
        for kind in ("art_", "dlv_"):
            assert {grant[1:] for grant in after["grants"] if grant[0].startswith(kind)} == {
                grant[1:] for grant in before["grants"] if grant[0].startswith(kind)
            }
        assert [grant for grant in after["grants"] if grant[0].startswith("art_")] == [
            grant for grant in before["grants"] if grant[0].startswith("art_")
        ]
        for grown in ("artifacts", "documents"):
            assert set(before[grown]) < set(after[grown]), grown
            assert len(after[grown]) - len(before[grown]) == 1, grown
        new_head = await dashboard_head(env, str(result.configuration_id))
        assert new_head["revision"] > old_head["revision"]
        # The new dashboard: the same document with the new lists, Today first, and the garden.
        assert new_head["payload"]["params"]["period"]["default"] == "day"
        assert [page["id"] for page in new_head["payload"]["pages"]] == [
            page["id"] for page in old_head["payload"]["pages"]
        ]
        assert new_head["payload"]["title"] == old_head["payload"]["title"]
        assert set(new_head["payload"]["actions"]) == set(old_head["payload"]["actions"])
        again = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert {op.action for op in again.operations} == {"noop"}, actions(again)


async def dashboard_head(env: PackageEnv, configuration_id: str) -> dict[str, Any]:
    """The live dashboard of a setup: its latest revision number and payload."""
    async with env.factory() as db:
        ledger = await db.scalar(
            sa.select(PackageLedgerRow).where(
                PackageLedgerRow.configuration_id == configuration_id,
                PackageLedgerRow.resource_key == "dashboard",
            )
        )
        assert ledger is not None
        head = await db.scalar(
            sa.select(DeliverableRow)
            .where(DeliverableRow.lineage_id == ledger.resource_id)
            .order_by(DeliverableRow.revision.desc())
        )
        assert head is not None
        await hydrate_deliverable_payload(head, env.store)
        return {"revision": head.revision, "payload": head.rich_payload}


async def build_rollout_journal(env: PackageEnv) -> dict[str, Any]:
    """A journal_setup deployment in the shape the first rollout adopts.

    Schema 2; collector atlas; handlers atlas, brook and cedar on the shared
    handler workflow; an enabled review by dune; no export; every schedule made
    from the owner's chat; the dashboard named in meta; checks added afterwards
    with the real journal_add_check program.
    """
    from cognis.core.artifact_sharing import manage_document_shares
    from cognis.core.deliverable_writes import write_deliverable_source
    from cognis.core.workflow_management import create_user_workflow
    from tests.unit.journal_package_fixtures import (
        RICH,
        Legacy,
        legacy_dashboard,
        legacy_digest,
        legacy_workflow,
    )
    from tests.unit.journal_skill_platform import GMAIL
    from tests.unit.journal_skill_support import skill_text
    from tests.unit.test_journal_collect_tools_race import OTHER_TOOL, RealTools

    legacy = Legacy(env)
    timezone, handlers = "Europe/Prague", [ATLAS, BROOK, CEDAR]
    journal = (
        await legacy.sql({"sql": skill_text("schema/v2.sql"), "save_as": {"format": "duckdb"}})
    )["artifact_id"]
    owner_key = hashlib.sha256(OWNER.encode()).hexdigest()[:12]
    ids = {
        "handler": f"journal-handler-{owner_key}",
        "collect": f"journal-collect-{journal[4:16]}",
        "review": f"journal-review-{journal[4:16]}",
    }
    # journal_setup created the views before it wrote the dashboard that reads them.
    await legacy.sql(
        {
            "sources": {"j": journal},
            "sql": [
                skill_text("schema/guard.sql"),
                skill_text("schema/export.sql"),
                skill_text("schema/notice.sql"),
                skill_text("schema/attention.sql"),
            ],
            "commit": "journal: views",
        }
    )
    written, _view = await write_deliverable_source(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=legacy.actor,
        content=legacy_dashboard(journal, timezone, handlers, "en").encode(),
        mime_type=RICH,
        supersedes=None,
        project_id=None,
        staged=None,
        transaction_participant=None,
        agent_ids=None,
    )
    meta = {
        "schema_version": "2",
        "timezone": timezone,
        "quiet_hours": "22-7",
        "check_failure_limit": "5",
        "allowed_tools": "[]",
        "owner": "user:" + OWNER,
        "collector": ATLAS,
        "collect_workflow": ids["collect"],
        "guard_digest": legacy_digest(skill_text("schema/guard.sql")),
        "views_digest": legacy_digest(
            [
                skill_text("schema/export.sql"),
                skill_text("schema/notice.sql"),
                skill_text("schema/attention.sql"),
            ]
        ),
        "dashboard": written.artifact_id,
    }
    params = {}
    for index, (name, value) in enumerate(meta.items()):
        params[f"k{index}"], params[f"v{index}"] = name, value
    await legacy.sql(
        {
            "sources": {"j": journal},
            "sql": [
                "INSERT INTO j.meta VALUES "
                + ", ".join(f"($k{index}, $v{index})" for index in range(len(meta))),
                "INSERT INTO j.events VALUES (now(), NULL, current_actor(), 'setup', "
                "'journal_setup')",
            ],
            "params": params,
            "commit": "journal: setup",
        }
    )
    async with env.factory() as db:
        for agent in (BROOK, CEDAR, DUNE):
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=ATLAS,
                content_ref=journal,
                action="grant",
                agent_id=agent,
                permission="write",
            )
        await db.commit()
    for role, tools in (("handler", None), ("collect", ["builtin:data_sql"]), ("review", None)):
        await create_user_workflow(
            session_factory=env.factory,
            owner_email=OWNER,
            payload=legacy_workflow(role, ids[role], tools),
        )
    common = {
        "schedule_type": "cron",
        "timezone": timezone,
        "precheck": True,
        "allow_silent_completion": True,
        "enabled": True,
    }
    schedules = [
        ("Journal collect", ids["collect"], ATLAS, "*/30 7-21 * * *", [], {"journal": journal}),
        *(
            (
                f"Journal handler - {agent}",
                ids["handler"],
                agent,
                "0 7-21 * * *",
                [journal],
                {"journal": journal, "active_days": [1, 2, 3, 4, 5, 6, 7]},
            )
            for agent in handlers
        ),
        ("Journal review", ids["review"], DUNE, "0 18 * * 0", [], {"journal": journal}),
    ]
    for name, workflow_id, agent, cron, lineages, variables in schedules:
        await legacy.schedule(
            {
                **common,
                "name": name,
                "task_title": name,
                "task_description": f"Run {workflow_id} for journal {journal}.",
                "workflow_id": workflow_id,
                "agent_id": agent,
                "cron_expr": cron,
                "trigger_lineages": lineages,
                "vars": variables,
            },
            "owner_delegated",
        )
    tools = RealTools(env)
    for check_id, tool in (("parcels", GMAIL), ("things", OTHER_TOOL)):
        added = await tools.add_check(journal, check_id, tool)
        assert (added["applied"], added["collect_workflow"]) == (True, "updated"), added
    # Journals created before data_sql labelled DuckDB output carry a generic MIME type.
    async with env.factory() as db:
        await db.execute(
            sa.update(ArtifactRecordRow)
            .where(
                sa.or_(
                    ArtifactRecordRow.artifact_id == journal,
                    ArtifactRecordRow.lineage_id == journal,
                )
            )
            .values(mime_type="application/octet-stream", filename="journal.duckdb")
        )
        await db.commit()
    return {"journal": journal, "dashboard": written.artifact_id, "workflows": ids}


async def test_the_rollout_deployment_adopts_without_a_single_write(tmp_path: Path) -> None:
    from cognis.store.queries import get_artifact_lineage_head, get_deliverable_lineage_head
    from tests.unit.journal_skill_platform import GMAIL
    from tests.unit.test_journal_collect_tools_race import OTHER_TOOL

    async with package_env(tmp_path) as env:
        rollout = await build_rollout_journal(env)
        service = await make_service(env)

        adopted = await plan(service, action="adopt", adopt={"journal": rollout["journal"]})

        # The only writes are the capture hooks Journal 1.6 turns on for the handlers.
        writes = {key for key, (action, _) in actions(adopted).items() if action == "create"}
        assert writes == {f"hook.capture[{agent}]" for agent in (ATLAS, BROOK, CEDAR)}
        assert {op.action for op in adopted.operations} <= {"adopt", "noop", "create"}
        assert all(op.detail != "repair_provenance" for op in adopted.operations)
        assert sorted(actions(adopted)) == sorted(
            [
                "journal",
                *(f"grant[{agent}]" for agent in (ATLAS, BROOK, CEDAR, DUNE)),
                "workflow.handler",
                "workflow.collect",
                "workflow.review",
                "dashboard",
                "settings",
                "schedule.collect",
                *(f"schedule.handler[{agent}]" for agent in (ATLAS, BROOK, CEDAR)),
                "schedule.review",
                *(f"hook.capture[{agent}]" for agent in (ATLAS, BROOK, CEDAR)),
            ]
        )
        assert [item["agent_id"] for item in adopted.config["handlers"]] == [ATLAS, BROOK, CEDAR]
        assert adopted.config["review"]["agent_id"] == DUNE
        assert adopted.config["review"]["enabled"] is True
        assert adopted.config["export"] is None
        collect = next(op for op in adopted.operations if op.resource_key == "workflow.collect")
        tools = collect.payload["definition"]["steps"][0]["program"]["tools"]
        assert tools == ["builtin:data_sql", *sorted([GMAIL, OTHER_TOOL])]

        async def heads() -> tuple[str, str]:
            async with env.factory() as db:
                journal = await get_artifact_lineage_head(db, rollout["journal"])
                dashboard = await get_deliverable_lineage_head(db, rollout["dashboard"])
            assert journal is not None and dashboard is not None
            return journal.artifact_id, dashboard.deliverable_id

        before, heads_before = await snapshot(env), await heads()

        result = await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)

        assert result.status == "applied", result
        assert await snapshot(env) == before
        assert await heads() == heads_before
        again = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert {op.action for op in again.operations} == {"noop"}, actions(again)


async def test_two_collect_schedules_are_ambiguous_until_one_is_selected(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        legacy = await build_legacy_journal(env, second_collect=True)
        service = await make_service(env)

        with pytest.raises(PackageError) as ambiguous:
            await plan(service, action="adopt", adopt={"journal": legacy.journal})

        assert (ambiguous.value.status, ambiguous.value.code) == (422, "adopt_ambiguous")
        candidates = ambiguous.value.details["candidates"]  # type: ignore[index]
        assert list(candidates) == ["collect"]
        assert {item["schedule_id"] for item in candidates["collect"]} == {
            legacy.schedules["collect"],
            legacy.schedules["collect-2"],
        }

        chosen = await plan(
            service,
            action="adopt",
            adopt={"journal": legacy.journal, "select": {"collect": legacy.schedules["collect-2"]}},
        )

        assert chosen.config["collector"] == {
            "agent_id": BROOK,
            "cron": "15 * * * *",
            "enabled": True,
            "extra_vars": {},
        }
        kept = [op for op in chosen.operations if op.action == "kept"]
        assert [(op.resource_id, op.detail) for op in kept] == [
            (legacy.schedules["collect"], "unselected")
        ]
        collect = next(op for op in chosen.operations if op.resource_key == "schedule.collect")
        assert collect.resource_id == legacy.schedules["collect-2"]
        before = await snapshot(env)
        result = await service.apply_plan(OWNER, chosen.plan_id, chosen.plan_hash)
        assert result.status == "applied"
        # The other collect schedule is untouched.
        after = await snapshot(env)
        assert (
            after["schedules"][legacy.schedules["collect"]]
            == before["schedules"][legacy.schedules["collect"]]
        )


TRIAGE_ITEM = [
    "INSERT INTO j.items VALUES ('mail:t1:m1', 'triage', 'Mail: Parcel', 'atlas', "
    "'agent:atlas', 'check:mail-triage', 't1', 'm1', 'open', 'silent', NULL, now(), NULL, "
    "NULL, NULL, now(), current_actor(), now(), current_actor(), NULL)",
    "INSERT INTO j.events VALUES (now(), 'mail:t1:m1', current_actor(), 'add', NULL)",
]


async def test_adopting_a_journal_with_an_older_guard_installs_the_current_guard(
    tmp_path: Path,
) -> None:
    from cognis.core.artifact_revisions import ContentActor
    from cognis.core.data_sql import controller_sql
    from tests.unit.journal_package_fixtures import Legacy, legacy_digest
    from tests.unit.journal_skill_support import skill_text

    async with package_env(tmp_path) as env:
        legacy = await build_legacy_journal(env)
        # A journal set up before triage items existed.
        old_guard = skill_text("schema/guard.sql").replace(", 'triage'", "")
        await Legacy(env).sql(
            {
                "sources": {"j": legacy.journal},
                "sql": [old_guard, "UPDATE j.meta SET value = $d WHERE key = 'guard_digest'"],
                "params": {"d": legacy_digest(old_guard)},
                "commit": "journal: older guard",
            }
        )

        async def add_triage_item(call_id: str) -> Any:
            return await controller_sql(
                {"sources": {"j": legacy.journal}, "sql": TRIAGE_ITEM, "commit": "triage"},
                factory=env.factory,
                store=env.store,
                actor=ContentActor(OWNER, ATLAS, env.conversations[ATLAS], None),
                call_id=call_id,
            )

        refused = await add_triage_item("triage:before")
        assert refused.is_error and "unknown kind triage" in refused.output
        service = await make_service(env)

        adopted = await plan(service, action="adopt", adopt={"journal": legacy.journal})

        journal = next(op for op in adopted.operations if op.resource_key == "journal")
        assert journal.action == "update"
        assert [entry.path for entry in journal.diff or []] == ["/maintain/guard"]
        assert {
            op.action
            for op in adopted.operations
            if op.resource_key != "journal" and op.kind != "hook_assignment"
        } <= {"adopt", "update"}
        result = await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)
        assert result.status == "applied", result
        added = await add_triage_item("triage:after")
        assert not added.is_error, added.output
        meta = await read_meta(env, legacy.journal)
        assert meta["guard_digest"] == legacy_digest(skill_text("schema/guard.sql"))
        again = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert {op.action for op in again.operations} == {"noop"}, actions(again)


NEW_CONFIG = {
    "collector": {"agent_id": ATLAS},
    "handlers": [{"agent_id": ATLAS}, {"agent_id": BROOK, "active_days": [1, 2, 3, 4, 5]}],
    "timezone": "Europe/Prague",
    "review": {"agent_id": CEDAR, "enabled": True},
}


async def read_meta(env: PackageEnv, journal: str) -> dict[str, str]:
    from cognis.core.packages.live import LiveReader

    reader = LiveReader(env.factory, env.store, OWNER)
    return (await reader.table(journal, "j", "meta", "key", "value")).values


async def ledger_of(env: PackageEnv, configuration_id: str) -> dict[str, str]:
    async with env.factory() as db:
        return {
            row.resource_key: row.resource_id
            for row in await db.scalars(
                sa.select(PackageLedgerRow).where(
                    PackageLedgerRow.configuration_id == configuration_id
                )
            )
        }


def changes(plan: PackagePlan) -> dict[str, tuple[str, str | None]]:
    return {key: value for key, value in actions(plan).items() if value[0] != "noop"}


async def test_a_new_journal_is_created_reconfigured_and_removed(tmp_path: Path) -> None:
    import hashlib

    from cognis.core.artifact_revisions import ContentActor
    from cognis.core.data_sql import controller_sql
    from cognis.store.deliverable_storage import hydrate_deliverable_payload
    from cognis.store.queries import get_deliverable_lineage_head
    from tests.unit.journal_package_fixtures import legacy_digest, legacy_workflow
    from tests.unit.journal_skill_support import skill_text

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        async with env.factory() as db:
            for agent_id, label in ((ATLAS, "Research helper"), (BROOK, "Inbox helper")):
                agent = await db.get(Agent, agent_id)
                assert agent is not None
                agent.display_name = label
            await db.commit()

        created = await plan(service, action="configure", config=NEW_CONFIG)

        assert {op.action for op in created.operations} == {"create"}
        assert [op.resource_key for op in created.operations] == [
            "journal",
            f"grant[{ATLAS}]",
            f"grant[{BROOK}]",
            f"grant[{CEDAR}]",
            "workflow.handler",
            "workflow.collect",
            "workflow.review",
            "dashboard",
            "settings",
            "schedule.collect",
            f"schedule.handler[{ATLAS}]",
            f"schedule.handler[{BROOK}]",
            "schedule.review",
            f"hook.capture[{ATLAS}]",
            f"hook.capture[{BROOK}]",
        ]
        copy = {op.resource_key: (op.title, op.summary) for op in created.operations}
        assert copy[f"hook.capture[{ATLAS}]"][0] == "Capture open loops for Research helper"
        assert copy[f"grant[{ATLAS}]"][0] == "Access for Research helper"
        assert copy[f"grant[{BROOK}]"][0] == "Access for Inbox helper"
        assert copy["schedule.collect"] == (
            "Journal collect",
            "Every 30 minutes, 7:00–21:30 (Europe/Prague), as Research helper. "
            "Runs a quick check first (approved by you).",
        )
        assert copy["schedule.review"][1] == (
            f"Every Sunday at 18:00 (Europe/Prague), as {CEDAR}. "
            "Runs a quick check first (approved by you)."
        )
        collect = next(op for op in created.operations if op.resource_key == "workflow.collect")
        assert collect.payload["workflow_id"] == {
            "$new": "journal",
            "slice": [4, 16],
            "prefix": "journal-collect-",
            "suffix": "",
        }
        assert collect.payload["definition"]["tags"][-1] == "<computed at apply>"

        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)

        assert result.status == "applied", result
        assert result.configuration_id is not None
        ledger = await ledger_of(env, result.configuration_id)
        journal = ledger["journal"]
        async with env.factory() as db:
            row = await db.get(ArtifactRecordRow, journal)
            assert row is not None
            assert (row.owner_email, row.owner_agent_id, row.mime_type, row.filename) == (
                OWNER,
                None,
                "application/x-duckdb",
                "dataset.duckdb",
            )
            claim = await db.scalar(sa.select(PackageClaimRow))
            assert claim is not None and claim.primary_identity == journal
        meta = await read_meta(env, journal)
        owner_key = hashlib.sha256(OWNER.encode()).hexdigest()[:12]
        ids = {
            "handler": f"journal-handler-{owner_key}",
            "collect": f"journal-collect-{journal[4:16]}",
            "review": f"journal-review-{journal[4:16]}",
        }
        assert {key: value for key, value in meta.items() if key != "dashboard"} == {
            "schema_version": "2",
            "timezone": "Europe/Prague",
            "quiet_hours": "22-7",
            "check_failure_limit": "5",
            "allowed_tools": "[]",
            "guard_digest": legacy_digest(skill_text("schema/guard.sql")),
            "views_digest": legacy_digest(
                [
                    skill_text("schema/export.sql"),
                    skill_text("schema/notice.sql"),
                    skill_text("schema/attention.sql"),
                ]
            ),
            "owner": f"user:{OWNER}",
            "collector": ATLAS,
            "collect_workflow": ids["collect"],
        }
        assert meta["dashboard"] == ledger["dashboard"]
        async with env.factory() as db:
            for role, workflow_id in ids.items():
                stored = await db.get(WorkflowRow, workflow_id)
                assert stored is not None and stored.owner_email == OWNER
                expected = legacy_workflow(
                    role, workflow_id, ["builtin:data_sql"] if role == "collect" else None
                )
                # The same IDs and digest tags journal_setup would have written.
                assert stored.definition["tags"] == expected["tags"], role
            schedules = list(await db.scalars(sa.select(Schedule)))
            grants = {
                (row.agent_id, row.permission)
                for row in await db.scalars(
                    sa.select(ArtifactGrantRow).where(
                        ArtifactGrantRow.content_ref == journal,
                        ArtifactGrantRow.source == "explicit",
                    )
                )
            }
            head = await get_deliverable_lineage_head(db, ledger["dashboard"])
        assert grants == {(ATLAS, "write"), (BROOK, "write"), (CEDAR, "write")}
        assert len(schedules) == 4
        assert {(row.creation_origin, row.configured_by_agent_id) for row in schedules} == {
            ("owner_configured", None)
        }
        handler = next(row for row in schedules if row.agent_id == BROOK)
        assert handler.task_template["vars"] == {
            "journal": journal,
            "active_days": [1, 2, 3, 4, 5],
        }
        assert handler.trigger_lineages == [journal] and handler.precheck
        assert head is not None
        assert (head.owner_agent_id, head.author_agent_id) == (ATLAS, None)
        assert head.conversation_id is None
        assert (head.render_metadata or {}).get("actions_origin") == "owner_configured"

        # A dashboard action runs as the collector, for the person, and passes the guard.
        await hydrate_deliverable_payload(head, env.store)
        assert head.rich_payload["pages"][-1]["id"] == "garden"
        remind = head.rich_payload["actions"]["remind"]["workflow"]["steps"][0]["tool_call"]
        reminded = await controller_sql(
            {
                **remind["args"],
                "params": {"title": "Call the plumber", "when": "2026-12-11T09:00:00Z", "note": ""},
            },
            factory=env.factory,
            store=env.store,
            actor=ContentActor(OWNER, ATLAS, None, None),
            call_id="action:remind",
            initiated_by=f"user:{OWNER}",
        )
        assert not reminded.is_error, reminded.output

        again = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert {op.action for op in again.operations} == {"noop"}, actions(again)

        # Add a handler and change the collect cron: exactly those operations.
        changed = {
            **NEW_CONFIG,
            "collector": {"agent_id": ATLAS, "cron": "*/15 7-21 * * *"},
            "handlers": [*NEW_CONFIG["handlers"], {"agent_id": DUNE}],  # type: ignore[list-item]
        }
        reconfigured = await plan(
            service, action="configure", configuration_id=result.configuration_id, config=changed
        )
        assert changes(reconfigured) == {
            f"grant[{DUNE}]": ("create", "created"),
            "schedule.collect": ("update", None),
            f"schedule.handler[{DUNE}]": ("create", None),
            f"hook.capture[{DUNE}]": ("create", "created"),
        }
        cron = next(op for op in reconfigured.operations if op.resource_key == "schedule.collect")
        assert [entry.model_dump(by_alias=True) for entry in cron.diff or []] == [
            {"path": "/cron_expr", "from": "*/30 7-21 * * *", "to": "*/15 7-21 * * *"}
        ]
        applied = await service.apply_plan(OWNER, reconfigured.plan_id, reconfigured.plan_hash)
        assert applied.status == "applied", applied

        # Dropping a handler deletes its schedule and the access the package gave it.
        fewer = {**changed, "handlers": [{"agent_id": ATLAS}, {"agent_id": DUNE}]}
        dropped = await plan(
            service, action="configure", configuration_id=result.configuration_id, config=fewer
        )
        assert changes(dropped) == {
            f"schedule.handler[{BROOK}]": ("delete", None),
            f"hook.capture[{BROOK}]": ("delete", None),
            f"grant[{BROOK}]": ("delete", None),
        }
        applied = await service.apply_plan(OWNER, dropped.plan_id, dropped.plan_hash)
        assert applied.status == "applied", applied
        async with env.factory() as db:
            assert await db.get(Schedule, handler.schedule_id) is None
            brook = await db.scalar(
                sa.select(ArtifactGrantRow).where(
                    ArtifactGrantRow.content_ref == journal, ArtifactGrantRow.agent_id == BROOK
                )
            )
            assert brook is None
            # The app turned it on where there was none: taking it back deletes it.
            brook_hook = await db.get(AgentHookAssignmentRow, (BROOK, "app:cognis.journal:capture"))
            assert brook_hook is None

        # Remove: schedules and workflows go, data and documents stay.
        removal = await plan(service, action="remove", configuration_id=result.configuration_id)
        removed = actions(removal)
        assert removed["journal"] == ("kept", "detached")
        assert removed["dashboard"] == ("kept", "detached")
        assert removed["settings"] == ("kept", "detached")
        # The dashboard's execution agent still needs its access.
        assert removed[f"grant[{ATLAS}]"] == ("kept", "in_use")
        assert {key for key, value in removed.items() if value[0] == "delete"} == {
            "schedule.collect",
            f"schedule.handler[{ATLAS}]",
            f"schedule.handler[{DUNE}]",
            "schedule.review",
            "workflow.handler",
            "workflow.collect",
            "workflow.review",
            f"grant[{CEDAR}]",
            f"grant[{DUNE}]",
            f"hook.capture[{ATLAS}]",
            f"hook.capture[{DUNE}]",
        }
        done = await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)
        assert done.status == "applied", done
        async with env.factory() as db:
            assert list(await db.scalars(sa.select(Schedule))) == []
            assert await db.get(WorkflowRow, ids["collect"]) is None
            assert await db.get(ArtifactRecordRow, journal) is not None
            assert await get_deliverable_lineage_head(db, ledger["dashboard"]) is not None
            assert list(await db.scalars(sa.select(PackageClaimRow))) == []
            hooks_on = await db.scalars(
                sa.select(AgentHookAssignmentRow).where(AgentHookAssignmentRow.enabled.is_(True))
            )
            assert list(hooks_on) == []
        detail = await service.get_configuration(OWNER, result.configuration_id)
        assert detail.status == "removed" and detail.resources == []


def lay_journal_without_profiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the bundled Journal 1.4.3, the last one without the profile settings."""
    root = tmp_path / "system_skills"
    shutil.copytree(JOURNAL_ROOT, root / "journal")
    path = root / "journal/cognis-package.json"
    manifest = json.loads(path.read_text())
    manifest["version"] = "1.4.3"
    fields = manifest["config_schema"]["properties"]
    del fields["handlers"]["items"]["properties"]["agent_profile_id"]
    del fields["review"]["properties"]["agent_profile_id"]
    for resource in manifest["resources"]:
        resource.pop("agent_profile_id", None)
    del fields["capture_agents"]
    manifest["resources"] = [
        resource for resource in manifest["resources"] if resource["key"] != "hook.capture"
    ]
    path.write_text(json.dumps(manifest))
    monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", root)
    bundled_packages.cache_clear()


def lay_journal_1_5_0(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the bundled Journal 1.5.0: the capture hook, turned on by hand."""
    root = tmp_path / "system_skills"
    shutil.copytree(JOURNAL_ROOT, root / "journal")
    path = root / "journal/cognis-package.json"
    manifest = json.loads(path.read_text())
    manifest["version"] = "1.5.0"
    del manifest["config_schema"]["properties"]["capture_agents"]
    manifest["resources"] = [
        resource for resource in manifest["resources"] if resource["key"] != "hook.capture"
    ]
    path.write_text(json.dumps(manifest))
    monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", root)
    bundled_packages.cache_clear()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_journal_in_use_keeps_its_entries_and_documents_through_1_6(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    from cognis.core.artifact_revisions import ContentActor
    from cognis.core.data_sql import controller_sql
    from cognis.core.packages.live import LiveReader
    from cognis.store.queries import get_deliverable_lineage_head

    lay_journal_1_5_0(tmp_path, monkeypatch)
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert result.status == "applied", result
        ledger = await ledger_of(env, result.configuration_id)
        journal, dashboard = ledger["journal"], ledger["dashboard"]
        # A journal in use: an entry an agent wrote, and one from the dashboard's action.
        added = await controller_sql(
            {"sources": {"j": journal}, "sql": TRIAGE_ITEM, "commit": "triage"},
            factory=env.factory,
            store=env.store,
            actor=ContentActor(OWNER, ATLAS, env.conversations[ATLAS], None),
            call_id="triage:1",
        )
        assert not added.is_error, added.output
        async with env.factory() as db:
            head = await get_deliverable_lineage_head(db, dashboard)
        assert head is not None
        await hydrate_deliverable_payload(head, env.store)
        remind = head.rich_payload["actions"]["remind"]["workflow"]["steps"][0]["tool_call"]
        reminded = await controller_sql(
            {
                **remind["args"],
                "params": {"title": "Call the plumber", "when": "2026-12-11T09:00:00Z", "note": ""},
            },
            factory=env.factory,
            store=env.store,
            actor=ContentActor(OWNER, ATLAS, None, None),
            call_id="action:remind",
            initiated_by=f"user:{OWNER}",
        )
        assert not reminded.is_error, reminded.output

        async def state() -> dict[str, Any]:
            reader = LiveReader(env.factory, env.store, OWNER)
            items = (await reader.table(journal, "j", "items", "id", "title")).values
            async with env.factory() as db:
                head = await get_deliverable_lineage_head(db, dashboard)
            assert head is not None
            await hydrate_deliverable_payload(head, env.store)
            return {
                "items": items,
                "meta_dashboard": (await read_meta(env, journal))["dashboard"],
                "ledger": await ledger_of(env, result.configuration_id),
                "dashboard_reads_journal": journal in json.dumps(head.rich_payload),
            }

        before = await state()
        assert sorted(before["items"].values()) == ["Call the plumber", "Mail: Parcel"]
        assert before["meta_dashboard"] == dashboard and before["dashboard_reads_journal"]

        monkeypatch.undo()
        bundled_packages.cache_clear()
        service = await make_service(env)
        update = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert {
            key: value for key, value in changes(update).items() if not key.startswith("hook.")
        } == {}
        applied = await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
        assert applied.status == "applied", applied

        after = await state()
        assert after["items"] == before["items"]
        assert (after["meta_dashboard"], after["dashboard_reads_journal"]) == (dashboard, True)
        assert {
            key: value for key, value in after["ledger"].items() if not key.startswith("hook.")
        } == before["ledger"]

        again = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert changes(again) == {}, actions(again)
        assert (await service.apply_plan(OWNER, again.plan_id, again.plan_hash)).status == (
            "applied"
        )
        assert await state() == after


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_journal_1_6_turns_capture_on_and_keeps_what_the_person_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    lay_journal_1_5_0(tmp_path, monkeypatch)
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert result.status == "applied", result
        capture = "app:cognis.journal:capture"
        async with env.factory() as db:
            # Under 1.5.0 the person turned capture on for atlas by hand, and on and off
            # again with a different setting for brook.
            db.add(AgentHookAssignmentRow(agent_id=ATLAS, hook_id=capture, enabled=True))
            db.add(
                AgentHookAssignmentRow(
                    agent_id=BROOK, hook_id=capture, enabled=False, run_separately=True
                )
            )
            await db.commit()
        monkeypatch.undo()
        bundled_packages.cache_clear()
        service = await make_service(env)

        update = await plan(
            service,
            action="configure",
            configuration_id=result.configuration_id,
            config={**NEW_CONFIG, "capture_agents": [{"agent_id": DUNE}]},
        )

        # A capture agent also gets access to write what it captures.
        assert changes(update) == {
            f"grant[{DUNE}]": ("create", "created"),
            f"hook.capture[{ATLAS}]": ("adopt", "observed"),
            f"hook.capture[{DUNE}]": ("create", "created"),
        }
        assert actions(update)[f"hook.capture[{BROOK}]"] == ("noop", "changed_locally")
        applied = await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
        assert applied.status == "applied", applied
        async with env.factory() as db:
            enabled = {
                row.agent_id: row.enabled
                for row in await db.scalars(
                    sa.select(AgentHookAssignmentRow).where(
                        AgentHookAssignmentRow.hook_id == capture
                    )
                )
            }
        assert enabled == {ATLAS: True, BROOK: False, DUNE: True}
        again = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert changes(again) == {}, actions(again)

        # Removing the setup restores only what it changed: the hook it turned on goes,
        # the ones the person had set up before stay as they are.
        removal = await plan(service, action="remove", configuration_id=result.configuration_id)
        assert {key: value for key, value in actions(removal).items() if "hook" in key} == {
            f"hook.capture[{ATLAS}]": ("kept", "detached"),
            f"hook.capture[{DUNE}]": ("delete", None),
        }
        assert (await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)).status == (
            "applied"
        )
        async with env.factory() as db:
            left = {
                row.agent_id: row.enabled
                for row in await db.scalars(
                    sa.select(AgentHookAssignmentRow).where(
                        AgentHookAssignmentRow.hook_id == capture
                    )
                )
            }
        assert left == {ATLAS: True, BROOK: False}


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_removed_capture_hook_stays_removed_when_its_agent_comes_back(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.agent_writes import prepare_agent_update
    from cognis.core.hooks import manage_hooks
    from cognis.store.queries import update_agent

    capture = "app:cognis.journal:capture"
    with_dune = {**NEW_CONFIG, "capture_agents": [{"agent_id": DUNE}]}
    key = f"hook.capture[{DUNE}]"

    async def dune_capture() -> bool | None:
        async with env.factory() as db:
            row = await db.get(AgentHookAssignmentRow, (DUNE, capture))
            return None if row is None else row.enabled

    async def reconfigure(config: dict[str, Any]) -> Any:
        made = await plan(
            service, action="configure", configuration_id=result.configuration_id, config=config
        )
        applied = await service.apply_plan(OWNER, made.plan_id, made.plan_hash)
        assert applied.status == "applied", applied
        return made

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=with_dune)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert result.status == "applied", result
        assert await dune_capture() is True

        # The person removes the hook the app turned on, then saves the agent's settings
        # from a client that does not know about opt-outs.
        async with env.factory() as db:
            await manage_hooks(
                db, owner=OWNER, action="hook_assignments_remove", agent_id=DUNE, hook_id=capture
            )
            await db.commit()
        async with env.factory() as db:
            row = await db.get(Agent, DUNE)
            updates, _ = await prepare_agent_update(
                db, row, {"tools": {"delegation_tools": True}}, memory=None
            )
            await update_agent(db, DUNE, updates=updates)
            await db.commit()

        # The agent leaves the setup and comes back: the app never sets the hook again.
        await reconfigure(NEW_CONFIG)
        back = await reconfigure(with_dune)
        assert actions(back)[key] == ("noop", "opted_out")
        assert await dune_capture() is None
        health = (await service.get_configuration(OWNER, result.configuration_id)).health
        assert "hook_off" not in {issue.code for issue in health.issues}

        # Only the person turning it on again lets the app manage it again.
        async with env.factory() as db:
            await manage_hooks(
                db,
                owner=OWNER,
                action="hook_assignments_put",
                agent_id=DUNE,
                assignment={"hook_id": capture, "enabled": True},
            )
            await db.commit()
        assert actions(await reconfigure(with_dune))[key] != ("noop", "opted_out")


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_an_existing_journal_gets_a_profile_for_a_handler_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    lay_journal_without_profiles(tmp_path, monkeypatch)
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert result.status == "applied", result
        fired = datetime(2026, 12, 27, 8, 0, tzinfo=UTC)
        async with env.factory() as db:
            for agent_id in (ATLAS, CEDAR):
                (await db.get(Agent, agent_id)).agent_profiles = {"light": {}}
            await db.execute(sa.update(Schedule).values(last_fired_at=fired, consecutive_errors=2))
            await db.commit()

        async def schedules() -> dict[str, tuple[Any, ...]]:
            async with env.factory() as db:
                return {
                    row.name: (row.schedule_id, row.consecutive_errors, row.agent_profile_id)
                    for row in await db.scalars(sa.select(Schedule))
                    if row.last_fired_at is not None
                }

        before = await schedules()
        monkeypatch.undo()
        bundled_packages.cache_clear()
        service = await make_service(env)
        update = await plan(service, action="configure", configuration_id=result.configuration_id)
        assert changes(update) == {
            f"hook.capture[{ATLAS}]": ("create", "created"),
            f"hook.capture[{BROOK}]": ("create", "created"),
        }
        assert (await service.apply_plan(OWNER, update.plan_id, update.plan_hash)).status == (
            "applied"
        )

        chosen = {
            **NEW_CONFIG,
            "handlers": [
                {"agent_id": ATLAS, "agent_profile_id": "light"},
                NEW_CONFIG["handlers"][1],  # type: ignore[index]
            ],
            "review": {"agent_id": CEDAR, "agent_profile_id": "light", "enabled": True},
        }
        switched = await plan(
            service, action="configure", configuration_id=result.configuration_id, config=chosen
        )
        assert changes(switched) == {
            f"schedule.handler[{ATLAS}]": ("update", None),
            "schedule.review": ("update", None),
        }
        applied = await service.apply_plan(OWNER, switched.plan_id, switched.plan_hash)
        assert applied.status == "applied", applied
        profiles = {f"Journal handler - {ATLAS}": "light", "Journal review": "light"}
        assert await schedules() == {
            name: (schedule_id, errors, profiles.get(name))
            for name, (schedule_id, errors, _) in before.items()
        }


async def test_a_configuration_names_its_resources_as_a_person_knows_them(tmp_path: Path) -> None:
    from cognis.core.schedule_management import update_user_schedule

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        async with env.factory() as db:
            for agent_id, label in ((ATLAS, "Research helper"), (BROOK, "Inbox helper")):
                agent = await db.get(Agent, agent_id)
                assert agent is not None
                agent.display_name = label
            await db.commit()
        created = await plan(service, action="configure", config=NEW_CONFIG)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert result.status == "applied" and result.configuration_id
        ledger = await ledger_of(env, result.configuration_id)

        async def rename(db: Any, row: Any) -> dict[str, Any]:
            return {"name": "Morning sweep"}

        with as_before_apps_owned_their_resources():
            await update_user_schedule(
                session_factory=env.factory,
                scheduler=None,
                notification_service=None,
                owner_email=OWNER,
                schedule_id=ledger["schedule.collect"],
                prepare=rename,
            )

        detail = await service.get_configuration(OWNER, result.configuration_id)

        assert {item.key: item.title for item in detail.resources} == {
            "journal": "Journal data",
            f"grant[{ATLAS}]": "Access for Research helper",
            f"grant[{BROOK}]": "Access for Inbox helper",
            f"grant[{CEDAR}]": "Agent access",
            "workflow.handler": "Journal handler",
            "workflow.collect": "Journal collect",
            "workflow.review": "Journal review",
            "dashboard": "Journal",
            "settings": "settings",
            "schedule.collect": "Morning sweep",
            f"schedule.handler[{ATLAS}]": "Journal handler for Research helper",
            f"schedule.handler[{BROOK}]": "Journal handler for Inbox helper",
            "schedule.review": "Journal review",
            f"hook.capture[{ATLAS}]": "Capture open loops for Research helper",
            f"hook.capture[{BROOK}]": "Capture open loops for Inbox helper",
        }
        # The review named the same resources the same way.
        planned = {op.resource_key: op.title for op in created.operations}
        named = {item.key: item.title for item in detail.resources}
        same = set(named) - {"schedule.collect", "settings"}
        assert {key: named[key] for key in same} == {key: planned[key] for key in same}
        assert detail.entry is not None and detail.entry.title == "Journal"


async def test_a_note_longer_than_a_dashboard_value_keeps_every_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from uuid import uuid4

    from cognis.core.data_sql import controller_sql
    from cognis.core.packages.live import owner_actor
    from tests.unit.test_document_watch_access import viewer

    async with viewer(tmp_path, "sqlite", monkeypatch) as view:
        env = view.env
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert result.status == "applied" and result.configuration_id
        ledger = await ledger_of(env, result.configuration_id)
        # Longer than the 16,384 characters a Rich value may hold.
        note = "Called the garage, they need the papers first. " * 400
        # A reminder on the owner and a prepared item on the collector agent.
        for item_id, kind, owner in (
            ("rem:long", "reminder", "current_actor()"),
            ("prep:long", "prep", "'agent:' || (SELECT value FROM j.meta WHERE key = 'collector')"),
        ):
            response = await controller_sql(
                {
                    "sources": {"j": ledger["journal"]},
                    "params": {"note": note},
                    "sql": [
                        f"INSERT INTO j.items SELECT '{item_id}', '{kind}', 'Car papers', "
                        "(SELECT value FROM j.meta WHERE key = 'collector'), "
                        f"{owner}, 'dashboard', NULL, NULL, 'open', 'immediate', NULL, "
                        "now() + INTERVAL 1 DAY, NULL, NULL, $note, now(), current_actor(), "
                        "now(), current_actor(), NULL",
                        f"INSERT INTO j.events SELECT now(), '{item_id}', current_actor(), "
                        "'add', 'Car papers'",
                    ],
                    "commit": "journal: long note",
                },
                actor=owner_actor(OWNER),
                factory=env.factory,
                store=env.store,
                call_id=uuid4().hex,
            )
            assert not response.is_error, response.output

        view.app.state.current_user = SimpleNamespace(email=OWNER, role="user")
        shown: list[str] = []
        for page in ("overview", "agents", "garden"):
            response = await view.client.get(
                f"/api/v1/deliverables/{ledger['dashboard']}/data", params={"page": page}
            )
            assert response.status_code == 200, response.text
            blocks = response.json()["blocks"]
            assert {
                path: block["error"]
                for path, block in blocks.items()
                if block["status"] not in {"fresh", "empty"}
            } == {}, page
            shown += [
                row["note"]
                for block in blocks.values()
                for row in block["fields"].get("rows") or []
                if isinstance(row, dict) and row.get("note")
            ]
        # Every list holding one of the items shows the note's start, short enough to edit.
        assert shown and all(text == note[:2000] + "…" for text in shown)
