"""What a published package may act on, and how its languages follow a setup (Phase E).

A published (instance or Cognis Store) package may create, read, change, share or
delete only what its setup made and its ledger records, and the documents the person
picked. The plan never shows anything else, and apply checks every operation's actual
target again, so a planner bug cannot reach the person's other things. Synthetic
releases come from ``instance_package_fixtures``; every test runs on SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import base64
import copy
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.core.artifact_sharing import manage_document_shares
from cognis.core.data_sql import controller_sql
from cognis.core.packages import releases
from cognis.core.packages.applier import Applier
from cognis.core.packages.catalog import StoreCatalogService
from cognis.core.packages.expressions import sha256_12
from cognis.core.packages.live import LiveReader, owner_actor, schedule_digest
from cognis.core.packages.planner import PackageError, Planner, canonical_hash
from cognis.core.packages.validate import validate_archive
from cognis.store.models import (
    DeliverableRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    PackageVersionRow,
    Schedule,
    WorkflowRow,
)
from cognis.store.queries import upsert_user_ui_state
from tests.unit.instance_package_fixtures import PACKAGE_ID, notes_release, own_notes
from tests.unit.package_env import (
    ATLAS,
    OWNER,
    PackageEnv,
    as_before_apps_owned_their_resources,
    package_env,
)
from tests.unit.test_package_instances import (
    TWO_LANGUAGES,
    apply,
    configure,
    error,
    get,
    lifecycle,
    notes_document,
    publish,
    revisions,
    service,
)

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
# Apply refuses a plan naming something outside the setup before it reads or writes.
OUT_OF_SCOPE = (422, "out_of_scope")


@pytest.fixture(autouse=True)
def _cold_release_cache() -> None:
    releases._cache.clear()


def failed(plan: Any, result: Any) -> list[tuple[str, str | None]]:
    """The failed operations of an applied plan, by resource key and error code."""
    return [
        (plan.operations[item.index].resource_key, item.error_code)
        for item in result.operation_results
        if item.status == "failed"
    ]


async def setup_ledger(env: PackageEnv, configuration_id: str) -> dict[str, str]:
    async with env.factory() as db:
        rows = await db.scalars(
            sa.select(PackageLedgerRow).where(PackageLedgerRow.configuration_id == configuration_id)
        )
        return {row.resource_key: row.resource_id for row in rows}


async def ledgered(env: PackageEnv, resource_id: str) -> bool:
    async with env.factory() as db:
        return bool(
            await db.scalar(
                sa.select(sa.func.count())
                .select_from(PackageLedgerRow)
                .where(PackageLedgerRow.resource_id == resource_id)
            )
        )


async def removed(env: PackageEnv, configuration_id: str) -> None:
    removal = await service(env).create_plan(
        OWNER,
        PackagePlanRequest(
            package_id=PACKAGE_ID, action="remove", configuration_id=configuration_id
        ),
    )
    assert (await apply(env, removal)).status == "applied"


async def persons_schedule(env: PackageEnv, workflow_id: str = "wf_own") -> str:
    """A schedule the owner made themselves, of their own workflow, run by Atlas."""
    from cognis.core.schedule_management import create_user_schedule
    from cognis.core.workflow_management import create_user_workflow
    from cognis.core.workflow_registry import WorkflowRegistry

    await create_user_workflow(
        session_factory=env.factory,
        owner_email=OWNER,
        payload={
            "workflow_id": workflow_id,
            "name": "Own",
            "steps": [
                {
                    "name": "look",
                    "type": "tool_call",
                    "tool_call": {"tool": "bash", "args": {"command": "true"}},
                }
            ],
        },
    )
    row = await create_user_schedule(
        session_factory=env.factory,
        scheduler=None,
        workflow_registry=WorkflowRegistry(env.factory),
        owner_email=OWNER,
        payload={
            "name": "Morning look",
            "schedule_type": "cron",
            "cron_expr": "0 6 * * *",
            "timezone": "Europe/Prague",
            "agent_id": ATLAS,
            "workflow_id": workflow_id,
            "task_template": {"title": "Look", "description": "Look around.", "vars": {}},
            "enabled": True,
            "precheck": False,
            "trigger_lineages": [],
        },
        creation_origin="owner_configured",
        configured_by_agent_id=None,
    )
    return str(row.schedule_id)


async def schedule_state(env: PackageEnv, schedule_id: str) -> tuple[str, str | None] | None:
    async with env.factory() as db:
        row = await db.get(Schedule, schedule_id)
    return None if row is None else (schedule_digest(row), row.creation_origin)


async def rewritten(
    env: PackageEnv, plan: Any, index: int, *, without_expect: str | None = None, **payload: Any
) -> str:
    """Change one operation's payload (or drop one of its ``expect`` keys) in a stored
    plan, as a planner bug could have made it, and return the hash of the plan as it is."""
    async with env.factory() as db:
        row = await db.get(PackagePlanRow, plan.plan_id)
        assert row is not None
        operations = [dict(op) for op in row.operations]
        operations[index] = {
            **operations[index],
            "payload": operations[index]["payload"] | payload,
            "expect": {
                key: value
                for key, value in operations[index]["expect"].items()
                if key != without_expect
            },
        }
        row.operations = operations
        row.plan_hash = canonical_hash(
            {
                "package_version": row.package_version,
                "config": row.config,
                "operations": operations,
                **({"project_id": row.project_id} if row.project_id else {}),
                **({"release_digest": row.release_digest} if row.release_digest else {}),
            }
        )
        await db.commit()
        return str(row.plan_hash)


# -- schedules ----------------------------------------------------------------------------


@BACKENDS
async def test_a_release_never_takes_over_a_schedule_it_matches(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        # It names schedules by their agent only: any schedule Atlas runs would match.
        await publish(env, tmp_path, "1.0.0", match=["agent_id"])
        await get(env, "1.0.0")
        theirs = await persons_schedule(env)
        before = await schedule_state(env, theirs)

        plan = await configure(env)
        (schedule,) = [op for op in plan.operations if op.kind == "schedule"]
        assert (schedule.action, schedule.resource_id) == ("create", None)
        result = await apply(env, plan)
        assert result.status == "applied", result.operation_results
        own = (await setup_ledger(env, str(result.configuration_id)))["schedule.notes"]
        assert own != theirs
        assert await schedule_state(env, theirs) == before

        await removed(env, str(result.configuration_id))
        assert await schedule_state(env, own) is None
        assert await schedule_state(env, theirs) == before


@BACKENDS
async def test_apply_refuses_a_schedule_its_setup_does_not_record(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", match=["agent_id"])
        await get(env, "1.0.0")
        theirs = await persons_schedule(env)
        before = await schedule_state(env, theirs)

        async def matched(self: Planner, spec: Any, key: str, desired: Any) -> Any:
            # A planner that still took the person's schedule by matching it.
            return await self.reader.schedule(theirs)

        monkeypatch.setattr(Planner, "_live_schedule", matched)
        plan = await configure(env)
        (schedule,) = [op for op in plan.operations if op.kind == "schedule"]
        assert (schedule.action, schedule.resource_id) == ("update", theirs)

        # Refused before apply reads or writes anything.
        assert await error(apply(env, plan)) == OUT_OF_SCOPE
        assert await schedule_state(env, theirs) == before
        assert not await ledgered(env, theirs)


# -- documents ----------------------------------------------------------------------------

# Package data shaped like the planner's reference to the data document it creates, with
# the stand-in ID inside so it reads as one, resolving to the document in ``target``.
FORGED = {
    "$new": "ledger",
    "slice": [0, 0],
    "prefix": {"$eval": "config.target"},
    "suffix": "",
    "via": {"$eval": "res.ledger.id"},
}


@BACKENDS
async def test_package_data_shaped_like_a_new_document_is_refused(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", ledger=True, settings=FORGED)
        await get(env, "1.0.0")
        unpicked = await own_notes(env, OWNER, [(1, "Private")])
        before = await revisions(env, unpicked)

        assert await error(configure(env, config={"agent_id": ATLAS, "target": unpicked})) == (
            422,
            "invalid_manifest_value",
        )
        assert await revisions(env, unpicked) == before


@BACKENDS
async def test_apply_writes_settings_only_to_a_document_of_the_setup(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            ledger=True,
            settings={"$eval": "config.target | default(res.ledger.id)"},
        )
        await get(env, "1.0.0")
        unpicked = await own_notes(env, OWNER, [(1, "Private")])
        before = await revisions(env, unpicked)

        # The plan's reference to the document it creates, changed to resolve elsewhere.
        plan = await configure(env)
        (settings,) = [op for op in plan.operations if op.resource_key == "settings"]
        assert settings.payload["artifact_id"] == {
            "$new": "ledger",
            "slice": None,
            "prefix": "",
            "suffix": "",
        }
        forged = {"$new": "ledger", "slice": [0, 0], "prefix": unpicked, "suffix": ""}
        plan_hash = await rewritten(env, plan, settings.index, artifact_id=forged)
        # Refused before anything of the plan is made.
        assert await error(service(env).apply_plan(OWNER, plan.plan_id, plan_hash)) == (
            OUT_OF_SCOPE
        )
        assert await revisions(env, unpicked) == before
        assert await setup_workflows(env) == []

        # A document the planner let through.
        monkeypatch.setattr(Planner, "_document_in_scope", lambda self, artifact: True)
        plan = await configure(env, config={"agent_id": ATLAS, "target": unpicked})
        (settings,) = [op for op in plan.operations if op.resource_key == "settings"]
        assert (settings.action, settings.resource_id) == ("update", unpicked)
        assert await error(apply(env, plan)) == OUT_OF_SCOPE
        assert await revisions(env, unpicked) == before


@BACKENDS
async def test_a_release_gives_its_agent_access_only_to_its_own_or_picked_documents(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            ledger=True,
            grant={"$eval": "config.target | default(res.ledger.id)"},
        )
        await get(env, "1.0.0")
        unpicked = await own_notes(env, OWNER, [(1, "Private")])
        reader = LiveReader(env.factory, env.store, OWNER)
        before = await reader.access(unpicked, ATLAS)

        assert await error(configure(env, config={"agent_id": ATLAS, "target": unpicked})) == (
            422,
            "resource_invalid",
        )
        # Its own data, the agent gets.
        own = await apply(env, await configure(env))
        assert own.status == "applied", own.operation_results
        data = (await setup_ledger(env, str(own.configuration_id)))["ledger"]
        assert (await reader.access(data, ATLAS)).explicit == "write"

        # Apply checks the document itself, whatever the plan says.
        monkeypatch.setattr(Planner, "_document_in_scope", lambda self, artifact: True)
        plan = await configure(env, config={"agent_id": ATLAS, "target": unpicked})
        (grant,) = [op for op in plan.operations if op.kind == "artifact_grant"]
        assert grant.payload["artifact_id"] == unpicked
        assert await error(apply(env, plan)) == OUT_OF_SCOPE
        assert await reader.access(unpicked, ATLAS) == before


# -- taking a picked document over --------------------------------------------------------


async def add_note(env: PackageEnv, lineage: str, call_id: str) -> None:
    edited = await controller_sql(
        {
            "sources": {"n": lineage},
            "sql": "INSERT INTO n.notes (id, body) SELECT max(id) + 1, 'Later' FROM n.notes",
            "commit": "x",
        },
        factory=env.factory,
        store=env.store,
        actor=owner_actor(OWNER),
        call_id=call_id,
    )
    assert not edited.is_error, edited.output


# -- languages ----------------------------------------------------------------------------


@BACKENDS
@pytest.mark.parametrize("recorded", [True, False])
async def test_a_0_24_setup_keeps_the_language_its_document_is_in(
    tmp_path: Path, backend: str, recorded: bool
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(
            env, tmp_path, "1.0.0", config_actions=True, legacy_labels={"$eval": "'c' + 's'"}
        )
        await get(env, "1.0.0")
        result = await apply(env, await configure(env, config={"agent_id": ATLAS, "actions": {}}))
        assert result.status == "applied", result.operation_results
        configuration_id = str(result.configuration_id)
        assert (await notes_document(env, configuration_id))["title"] == "Poznámky"
        if not recorded:
            # Cognis 0.24 did not record the language in the ledger.
            async with env.factory() as db:
                row = await db.get(PackageLedgerRow, (configuration_id, "document.notes"))
                assert row is not None
                row.detail = {key: value for key, value in row.detail.items() if key != "language"}
                await db.commit()
        await publish(env, tmp_path, "1.1.0", config_actions=True, languages=TWO_LANGUAGES)
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")

        settings = await service(env).get_configuration(OWNER, configuration_id)
        assert settings.config["language"] == "cs"
        # A plan that leaves the language out keeps it too.
        upgrade = await configure(
            env, config={"agent_id": ATLAS, "actions": {}}, configuration_id=configuration_id
        )
        assert (upgrade.package_version, upgrade.config["language"]) == ("1.1.0", "cs")
        (document,) = [op for op in upgrade.operations if op.resource_key == "document.notes"]
        assert "/language" not in {item.path for item in document.diff or []}
        assert (await apply(env, upgrade)).status == "applied"
        assert (await notes_document(env, configuration_id))["title"] == "Poznámky"


@BACKENDS
async def test_an_instance_listing_is_in_the_persons_language_text_by_text(
    tmp_path: Path, backend: str
) -> None:
    languages = {
        "en": {"heading": "Notes", "store.name": "Notes", "store.tagline": "Notes kept for you"},
        "cs": {"heading": "Poznámky", "store.name": "Poznámky"},
    }
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", languages=languages, readmes={"cs": "Česky"})
        catalog = StoreCatalogService(service(env))

        async def shown() -> tuple[tuple[str, str], tuple[str, str, str]]:
            card = next(
                item
                for item in (await catalog.catalog(OWNER)).listings
                if item.package_id == PACKAGE_ID
            )
            product = await catalog.product(OWNER, PACKAGE_ID)
            assert product is not None
            return (card.name, card.tagline), (
                product.name,
                product.tagline,
                product.description_md,
            )

        # The default catalog's listing texts come before the manifest's.
        assert await shown() == (
            ("Notes", "Notes kept for you"),
            ("Notes", "Notes kept for you", "Notes"),
        )
        async with env.factory() as db:
            await upsert_user_ui_state(db, OWNER, "ui.preferences", {"display": {"language": "cs"}})
            await db.commit()
        # Czech where the Czech catalog has the text, else the default catalog's.
        assert await shown() == (
            ("Poznámky", "Notes kept for you"),
            ("Poznámky", "Notes kept for you", "Česky"),
        )


@BACKENDS
async def test_a_listing_whose_archive_is_gone_keeps_its_card(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", languages=TWO_LANGUAGES)
        async with env.factory() as db:
            row = await db.get(PackageVersionRow, (PACKAGE_ID, "1.0.0"))
        assert row is not None and row.storage_ref is not None
        await asyncio.to_thread(
            env.store.delete,
            releases.RELEASE_NAMESPACE,
            row.storage_ref,
            releases.release_filename(PACKAGE_ID, "1.0.0"),
        )
        releases._cache.clear()

        listings = (await StoreCatalogService(service(env)).catalog(OWNER)).listings
        (card,) = [item for item in listings if item.package_id == PACKAGE_ID]
        assert (card.name, card.tagline) == ("Notes", "Take a note")


# -- after the first review round --------------------------------------------------------


async def repointed(env: PackageEnv, configuration_id: str, key: str, resource_id: str) -> None:
    """Point a ledger row elsewhere, as a Cognis 0.24 setup could have recorded it."""
    async with env.factory() as db:
        row = await db.get(PackageLedgerRow, (configuration_id, key))
        assert row is not None
        row.resource_id = resource_id
        await db.commit()


@BACKENDS
async def test_a_schedule_a_setup_did_not_make_is_let_go_and_never_changed(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        setup = await apply(env, await configure(env))
        configuration_id = str(setup.configuration_id)
        own = (await setup_ledger(env, configuration_id))["schedule.notes"]
        # Cognis 0.24 could record a schedule of the person's it matched.
        theirs = await persons_schedule(env)
        before = await schedule_state(env, theirs)
        await repointed(env, configuration_id, "schedule.notes", theirs)

        plan = await configure(env, configuration_id=configuration_id)
        assert {(op.resource_key, op.action, op.resource_id) for op in plan.operations} >= {
            ("schedule.notes", "create", None),
            (f"released.schedule.notes.{theirs}", "kept", theirs),
        }
        assert (await apply(env, plan)).status == "applied"
        made = (await setup_ledger(env, configuration_id))["schedule.notes"]
        assert made not in {own, theirs}
        assert await schedule_state(env, theirs) == before

        # Apply holds to it whatever the plan says.
        await repointed(env, configuration_id, "schedule.notes", theirs)
        monkeypatch.setattr(Planner, "_made_schedules", _everything)
        plan = await configure(env, configuration_id=configuration_id)
        (schedule,) = [op for op in plan.operations if op.kind == "schedule"]
        assert (schedule.action, schedule.resource_id) == ("update", theirs)
        assert await error(apply(env, plan)) == OUT_OF_SCOPE
        assert await schedule_state(env, theirs) == before
        removal = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID, action="remove", configuration_id=configuration_id
            ),
        )
        (delete,) = [op for op in removal.operations if op.kind == "schedule"]
        assert (delete.action, delete.resource_id) == ("delete", theirs)
        assert await error(apply(env, removal)) == OUT_OF_SCOPE
        assert await schedule_state(env, theirs) == before

        # Without the help, a removal lets it go and deletes nothing of the person's.
        monkeypatch.undo()
        await removed(env, configuration_id)
        assert await schedule_state(env, theirs) == before
        assert not await ledgered(env, theirs)


async def _everything(self: Planner) -> set[str]:
    return {row.schedule_id for row in await self.reader.schedules()}


async def test_a_workflow_id_of_an_app_cannot_be_taken_by_a_person(tmp_path: Path) -> None:
    from cognis.core.workflow_management import create_user_workflow

    async with package_env(tmp_path) as env:
        with pytest.raises(ValueError, match="reserved for apps"):
            await create_user_workflow(
                session_factory=env.factory,
                owner_email=OWNER,
                payload={
                    "workflow_id": "pkg-0123456789ab-workflow.notes",
                    "name": "Mine",
                    "steps": [
                        {"name": "look", "type": "run", "objective": "Look.", "prompt": "Look."}
                    ],
                },
            )


@BACKENDS
async def test_a_removal_changes_back_only_the_share_its_ledger_records(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.artifact_sharing import manage_document_shares

    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", ledger=True, grant={"$eval": "res.ledger.id"})
        await get(env, "1.0.0")
        setup = await apply(env, await configure(env))
        assert setup.status == "applied", setup.operation_results
        unpicked = await own_notes(env, OWNER, [(1, "Private")])
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=None,
                content_ref=unpicked,
                action="grant",
                agent_id=ATLAS,
                permission="write",
            )
            await db.commit()
        reader = LiveReader(env.factory, env.store, OWNER)
        before = await reader.access(unpicked, ATLAS)

        removal = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID,
                action="remove",
                configuration_id=str(setup.configuration_id),
            ),
        )
        (revoke,) = [op for op in removal.operations if op.kind == "artifact_grant"]
        assert revoke.action == "delete"
        plan_hash = await rewritten(env, removal, revoke.index, artifact_id=unpicked)

        assert await error(service(env).apply_plan(OWNER, removal.plan_id, plan_hash)) == (
            OUT_OF_SCOPE
        )
        assert await reader.access(unpicked, ATLAS) == before


@BACKENDS
async def test_a_schedule_of_a_release_watches_only_its_own_or_picked_documents(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.artifact_sharing import manage_document_shares

    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            ledger=True,
            grant={"$eval": "res.ledger.id"},
            triggers={"$eval": "[config.target | default(res.ledger.id)]"},
        )
        await get(env, "1.0.0")
        unpicked = await own_notes(env, OWNER, [(1, "Private")])
        # The agent may read it, so a schedule of the agent could watch it.
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=None,
                content_ref=unpicked,
                action="grant",
                agent_id=ATLAS,
                permission="read",
            )
            await db.commit()

        assert await error(configure(env, config={"agent_id": ATLAS, "target": unpicked})) == (
            422,
            "resource_invalid",
        )
        own = await apply(env, await configure(env))
        assert own.status == "applied", own.operation_results
        ledger = await setup_ledger(env, str(own.configuration_id))
        async with env.factory() as db:
            schedule = await db.get(Schedule, ledger["schedule.notes"])
        assert schedule is not None and list(schedule.trigger_lineages) == [ledger["ledger"]]

        monkeypatch.setattr(Planner, "_document_in_scope", lambda self, artifact: True)
        plan = await configure(env, config={"agent_id": ATLAS, "target": unpicked})
        assert await error(apply(env, plan)) == OUT_OF_SCOPE
        async with env.factory() as db:
            watching = [
                row.schedule_id
                for row in await db.scalars(sa.select(Schedule))
                if unpicked in (row.trigger_lineages or [])
            ]
        assert watching == []


@BACKENDS
async def test_a_0_24_setup_keeps_the_language_its_document_shows(
    tmp_path: Path, backend: str
) -> None:
    lang = {"lang": {"type": "string", "title": "Language", "enum": ["en", "cs"]}}
    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            config_actions=True,
            config=lang,
            legacy_labels={"$eval": "config.lang"},
        )
        await get(env, "1.0.0")
        config = {"agent_id": ATLAS, "actions": {}, "lang": "cs"}
        result = await apply(env, await configure(env, config=config))
        assert result.status == "applied", result.operation_results
        configuration_id = str(result.configuration_id)
        # On 0.24 a changed language was saved without rendering the document again, and
        # the ledger did not record the language.
        async with env.factory() as db:
            row = await db.get(PackageLedgerRow, (configuration_id, "document.notes"))
            assert row is not None
            row.detail = {key: value for key, value in row.detail.items() if key != "language"}
            configuration = await db.get(PackageConfigurationRow, configuration_id)
            assert configuration is not None
            configuration.config = {**configuration.config, "lang": "en"}
            await db.commit()
        await publish(
            env, tmp_path, "1.1.0", config_actions=True, config=lang, languages=TWO_LANGUAGES
        )
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")

        settings = await service(env).get_configuration(OWNER, configuration_id)
        assert settings.config["language"] == "cs"
        upgrade = await configure(
            env,
            config={key: value for key, value in settings.config.items() if key != "language"},
            configuration_id=configuration_id,
        )
        assert upgrade.config["language"] == "cs"
        assert (await apply(env, upgrade)).status == "applied"
        assert (await notes_document(env, configuration_id))["title"] == "Poznámky"


# -- what a release names ------------------------------------------------------------------

# A document of someone, written into a release or a setting by ID.
SOMEONES = "art_" + "5e" * 16
# What templates fill a slot with until a patch replaces it; it names nothing.
UNSET = "art_" + "0" * 32
NAMED = (
    "names a document by its ID or holds a link Cognis can't check. Links in published "
    "apps must point to a document by its ID; name the app's own documents through "
    "res.<key>.id and the person's through a pick field"
)


def look(sources: dict[str, Any], **action: Any) -> dict[str, Any]:
    """A Rich action that reads ``sources`` with data_sql."""
    return {
        "label": "Look",
        "workflow": {
            "steps": [
                {
                    "name": "read",
                    "type": "tool_call",
                    "tool_call": {
                        "tool": "data_sql",
                        "args": {"sources": sources, "sql": "SELECT 1"},
                    },
                }
            ]
        },
        **action,
    }


async def test_a_release_naming_a_document_by_id_is_refused(tmp_path: Path) -> None:
    named = notes_release(
        tmp_path / "named",
        "1.0.0",
        config_actions=True,
        rich={
            "data_sources": {"n": {"artifact": SOMEONES}},
            "actions": {"look": look({"x": SOMEONES})},
            # A link that is not a document by its ID.
            "metadata": {"help": "[Help](links/Kq3vT9xLmP2rY7wZ)"},
        },
        schedule_vars={"notes": SOMEONES, SOMEONES: "a key"},
        languages={
            "en": {
                "heading": "Notes",
                "hint": f"See {SOMEONES}",
                # Catalog texts are texts whatever their key.
                "link": "Open the link",
                "err_no_link": "There is no such link.",
            }
        },
    )
    report = validate_archive(named)

    assert sorted(
        (issue.path, issue.message)
        for issue in report.errors
        if "names a document" in issue.message
    ) == sorted(
        [
            (
                "cognis-package.json",
                f"resource 'schedule.notes' at /resources/1/vars/notes {NAMED}",
            ),
            (
                "cognis-package.json",
                f"resource 'schedule.notes' at /resources/1/vars/{SOMEONES} {NAMED}",
            ),
            (
                "documents/notes.json",
                "resource 'document.notes' at "
                f"/actions/look/workflow/steps/0/tool_call/args/sources/x {NAMED}",
            ),
            (
                "documents/notes.json",
                f"resource 'document.notes' at /data_sources/n/artifact {NAMED}",
            ),
            ("documents/notes.json", f"resource 'document.notes' at /metadata/help {NAMED}"),
            ("locales/en.json", f"text at /hint {NAMED}"),
        ]
    )
    # A slot a patch fills names nothing, as in the Cognis Store apps.
    filled = notes_release(
        tmp_path / "filled",
        "1.0.0",
        ledger=True,
        config_actions=True,
        rich={"data_sources": {"n": {"artifact": UNSET}}},
        patches=[
            {
                "op": "replace",
                "path": "/data_sources/n/artifact",
                "value": {"$eval": "res.ledger.id"},
            }
        ],
    )
    assert validate_archive(filled).errors == []


def sourced(shown: Any = None, **config: Any) -> dict[str, Any]:
    """A release whose dashboard shows the notes ``shown`` names: by default those of
    ``config.source``, else its own."""
    if shown is None:
        shown = {"$eval": "config.source | default(res.ledger.id)"}
    return {
        "ledger": True,
        # The document's agent reads its data source.
        "grant": {"$eval": "res.ledger.id"},
        "config_actions": True,
        "config": config,
        # Its own action makes the release one that runs programs; ``config.actions``
        # replaces it.
        "rich": {
            "data_sources": {"n": {"artifact": UNSET}},
            "actions": {"own": look({"x": "{{ sources.n }}"})},
        },
        "patches": [{"op": "replace", "path": "/data_sources/n/artifact", "value": shown}],
    }


async def deliverables_of(env: PackageEnv) -> int:
    async with env.factory() as db:
        return int(
            await db.scalar(
                sa.select(sa.func.count())
                .select_from(DeliverableRow)
                .where(DeliverableRow.owner_email == OWNER)
            )
            or 0
        )


@BACKENDS
async def test_a_setting_cannot_point_an_app_document_at_another_document(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", **sourced(source={"type": "string", "title": "Show"}))
        await get(env, "1.0.0")
        unpicked = await own_notes(env, OWNER, [(1, "Private")])

        # Typed in where the form asks for text.
        assert await error(
            configure(env, config={"agent_id": ATLAS, "actions": {}, "source": unpicked})
        ) == (422, "resource_invalid")
        # An action that reads what the person types in, or runs one of their workflows.
        for action in (
            look({"x": "{{ inputs.doc }}"}, inputs={"doc": {"type": "text"}}),
            {"label": "Run", "workflow": "wf_own"},
        ):
            assert await error(
                configure(env, config={"agent_id": ATLAS, "actions": {"look": action}})
            ) == (422, "resource_invalid")
        assert await deliverables_of(env) == 0

        # Its own data, read through the document's own data source, is fine.
        own = await configure(
            env, config={"agent_id": ATLAS, "actions": {"look": look({"x": "{{ sources.n }}"})}}
        )
        result = await apply(env, own)
        assert result.status == "applied", result.operation_results
        ledger = await setup_ledger(env, str(result.configuration_id))
        document = await notes_document(env, str(result.configuration_id))
        assert document["data_sources"]["n"]["artifact"] == ledger["ledger"]


@BACKENDS
async def test_a_document_the_person_picks_can_be_shown(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            **sourced(source={"type": "string", "title": "Show", "x-cognis": "artifact"}),
        )
        await get(env, "1.0.0")
        picked = await own_notes(env, OWNER, [(1, "Shared")])
        # The app does not share it; the person did.
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=None,
                content_ref=picked,
                action="grant",
                agent_id=ATLAS,
                permission="read",
            )
            await db.commit()

        result = await apply(
            env, await configure(env, config={"agent_id": ATLAS, "actions": {}, "source": picked})
        )
        assert result.status == "applied", result.operation_results
        document = await notes_document(env, str(result.configuration_id))
        assert document["data_sources"]["n"]["artifact"] == picked


@BACKENDS
async def test_schedule_vars_name_only_own_or_picked_documents(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            ledger=True,
            config={"extra": {"type": "object", "title": "Extra settings", "default": {}}},
            schedule_vars={"notes": {"$eval": "res.ledger.id"}, "copy": {"$eval": "config.target"}},
            extra_vars={"$eval": "config.extra"},
        )
        await get(env, "1.0.0")
        picked = await own_notes(env, OWNER, [(1, "Copy here")])
        unpicked = await own_notes(env, OWNER, [(1, "Private")])

        # By ID, or by a link that is not a document by its ID: through a token (a signed
        # document link, or a comment link whose token names nothing by itself), the
        # routes such links lead to, a storage key, or anything else only the instance
        # resolves, written as it is or as a browser or the server reads it.
        token = base64.urlsafe_b64encode(f"{unpicked}.signature".encode()).decode().rstrip("=")
        encoded = "".join(f"%{ord(char):02X}" for char in unpicked[:4]) + unpicked[4:]
        for other in (
            unpicked,
            f"https://cognis.example.org/s/{token}",
            "https://cognis.example.org/s/Kq3vT9xLmP2rY7wZ",
            f"https://cognis.example.org/api/v1/deliverables/share/{token}/view",
            f"https://cognis.example.org/api/v1/links/{token}",
            "https://cognis.example.org/api/v1/public/feedback/source",
            f"https://cognis.example.org/d/{encoded}",
            f"[Open](https://cognis.example.org/notes/../api/v1/artifacts/content/ns/{token}/)",
            f"[Open](/api/v1/./links/{token})",
            f"[Open](/api/v1/notes/../links/{token})",
            f"[Open](/api\\v1\\links\\{token})",
            f"[Open](../../links/{token})",
            f"[Open](links/{token})",
            f"[Open](/d/{picked}/../../s/{token})",
            f"[Open](/d/{encoded})",
            # A reference definition whose destination starts on the next line.
            "[Open][guide]\n\n[guide]:\n  ./guide",
            # A URL that does not parse.
            "See https://[example.org/guide",
        ):
            assert await error(
                configure(
                    env, config={"agent_id": ATLAS, "target": picked, "extra": {"other": other}}
                )
            ) == (422, "resource_invalid")
        with pytest.raises(PackageError) as refused:
            await configure(
                env,
                config={"agent_id": ATLAS, "target": picked, "extra": {"other": "[x](links/y)"}},
            )
        assert "must point to a document by its ID" in refused.value.message
        # Fragments, other sites and the picked document by its ID are fine.
        fine = f"[Top](#top) [Guide](https://docs.example.com/guide) [Copy](/d/{picked})"
        await configure(env, config={"agent_id": ATLAS, "target": picked, "extra": {"note": fine}})
        result = await apply(
            env, await configure(env, config={"agent_id": ATLAS, "target": picked})
        )
        assert result.status == "applied", result.operation_results
        ledger = await setup_ledger(env, str(result.configuration_id))
        async with env.factory() as db:
            schedule = await db.get(Schedule, ledger["schedule.notes"])
        assert schedule is not None
        assert (schedule.task_template or {}).get("vars") == {
            "notes": ledger["ledger"],
            "copy": picked,
        }


@BACKENDS
async def test_a_schedule_of_a_release_runs_only_the_apps_workflow(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        # Its workflow is "notes" in the release; a setup gets its own ID for it, so a
        # schedule naming "notes" would run a workflow of the person's with that ID.
        await publish(env, tmp_path, "1.0.0", workflow_id="notes", schedule_workflow="notes")
        await get(env, "1.0.0")
        theirs = await persons_schedule(env, workflow_id="notes")
        before = await schedule_state(env, theirs)

        assert await error(configure(env)) == (422, "resource_invalid")
        assert await schedule_state(env, theirs) == before


@BACKENDS
async def test_apply_checks_what_a_release_names_whatever_the_plan_says(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", **sourced(source={"type": "string", "title": "Show"}))
        await get(env, "1.0.0")
        unpicked = await own_notes(env, OWNER, [(1, "Private")])
        # The agent may read it, for something else the person does.
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=None,
                content_ref=unpicked,
                action="grant",
                agent_id=ATLAS,
                permission="read",
            )
            await db.commit()
        monkeypatch.setattr(Planner, "_check_references", lambda self, op: None)

        plan = await configure(env, config={"agent_id": ATLAS, "actions": {}, "source": unpicked})

        assert await error(apply(env, plan)) == OUT_OF_SCOPE
        assert await deliverables_of(env) == 0


# -- after the third review round ----------------------------------------------------------

PICKER = {"type": "string", "title": "Show", "x-cognis": "artifact"}


async def shared_with_atlas(env: PackageEnv, document: str) -> None:
    """The person lets the app's agent read ``document`` themselves."""
    async with env.factory() as db:
        await manage_document_shares(
            db,
            owner_email=OWNER,
            owner_agent_id=None,
            content_ref=document,
            action="grant",
            agent_id=ATLAS,
            permission="read",
        )
        await db.commit()


async def add_meta(env: PackageEnv, lineage: str, key: str, value: str) -> None:
    edited = await controller_sql(
        {
            "sources": {"n": lineage},
            "sql": "INSERT INTO n.meta VALUES ($key, $value)",
            "params": {"key": key, "value": value},
            "commit": "x",
        },
        factory=env.factory,
        store=env.store,
        actor=owner_actor(OWNER),
        call_id=f"meta:{lineage}:{key}",
    )
    assert not edited.is_error, edited.output


@BACKENDS
async def test_a_field_that_becomes_a_document_field_needs_a_new_pick(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        text = {"type": "string", "title": "Show"}
        # 1.0.0 keeps the text and shows its own notes; 1.1.0 shows the notes it names.
        await publish(env, tmp_path, "1.0.0", **sourced({"$eval": "res.ledger.id"}, source=text))
        await get(env, "1.0.0")
        unpicked = await own_notes(env, OWNER, [(1, "Private")])
        await shared_with_atlas(env, unpicked)
        setup = await apply(
            env, await configure(env, config={"agent_id": ATLAS, "actions": {}, "source": unpicked})
        )
        assert setup.status == "applied", setup.operation_results
        configuration_id = str(setup.configuration_id)
        await publish(
            env, tmp_path, "1.1.0", **sourced(source=PICKER), languages={"en": {"heading": "Shown"}}
        )
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.version == "1.1.0"

        # A plan that keeps the saved config, as an update does.
        kept = service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID, action="configure", configuration_id=configuration_id
            ),
        )
        assert await error(kept) == (422, "resource_invalid")
        # Once the person submits it in the document field, it is their pick.
        chosen = await configure(
            env,
            configuration_id=configuration_id,
            config={"agent_id": ATLAS, "actions": {}, "source": unpicked},
        )
        result = await apply(env, chosen)
        assert result.status == "applied", result.operation_results
        assert (await notes_document(env, configuration_id))["data_sources"]["n"][
            "artifact"
        ] == unpicked
        # ... and stays theirs in later plans that keep the saved config.
        again = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID, action="configure", configuration_id=configuration_id
            ),
        )
        assert {op.action for op in again.operations} == {"noop"}


@BACKENDS
async def test_changing_a_pick_used_only_in_a_patch_updates_the_document(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", **sourced(source=PICKER))
        await get(env, "1.0.0")
        first = await own_notes(env, OWNER, [(1, "First")])
        second = await own_notes(env, OWNER, [(1, "Second")])
        for document in (first, second):
            await shared_with_atlas(env, document)
        setup = await apply(
            env, await configure(env, config={"agent_id": ATLAS, "actions": {}, "source": first})
        )
        assert setup.status == "applied", setup.operation_results
        configuration_id = str(setup.configuration_id)

        switch = await configure(
            env,
            configuration_id=configuration_id,
            config={"agent_id": ATLAS, "actions": {}, "source": second},
        )
        (document,) = [op for op in switch.operations if op.resource_key == "document.notes"]
        assert document.action == "update"
        assert (await apply(env, switch)).status == "applied"
        assert (await notes_document(env, configuration_id))["data_sources"]["n"][
            "artifact"
        ] == second


@BACKENDS
async def test_removing_a_setup_lets_go_of_a_legacy_schedule_that_is_gone(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        setup = await apply(env, await configure(env))
        configuration_id = str(setup.configuration_id)
        # A 0.24 setup recorded a schedule of the person's that they deleted since.
        gone = await persons_schedule(env)
        await repointed(env, configuration_id, "schedule.notes", gone)
        async with env.factory() as db:
            await db.execute(sa.delete(Schedule).where(Schedule.schedule_id == gone))
            await db.commit()

        await removed(env, configuration_id)
        assert await setup_ledger(env, configuration_id) == {}


@BACKENDS
async def test_a_template_shaped_like_a_plan_reference_is_refused(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        reference = {"$new": "ledger", "slice": [0, 4], "prefix": "", "suffix": ""}
        await publish(
            env,
            tmp_path,
            "1.0.0",
            ledger=True,
            config_actions=True,
            rich={"metadata": {"note": reference}},
        )
        await get(env, "1.0.0")

        assert await error(configure(env, config={"agent_id": ATLAS, "actions": {}})) == (
            422,
            "invalid_manifest_value",
        )


@BACKENDS
async def test_actions_run_only_the_setups_own_workflow_instances(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        topics = {"type": "array", "title": "Topics", "items": {"type": "string"}, "default": []}
        # One workflow per topic.
        await publish(
            env,
            tmp_path,
            "1.0.0",
            **sourced({"$eval": "res.ledger.id"}, topics=topics),
            resources=[
                {
                    "key": "workflow.each",
                    "kind": "workflow",
                    "for_each": {"$eval": "config.topics"},
                    "for_each_key": {"$eval": "item"},
                    "workflow_id": {"$text": "each-{{ item }}"},
                    "definition": {"$asset": "workflows/notes.json", "as": "json"},
                }
            ],
        )
        await get(env, "1.0.0")
        config = {"agent_id": ATLAS, "actions": {}, "topics": ["garden"]}
        result = await apply(env, await configure(env, config=config))
        assert result.status == "applied", result.operation_results
        configuration_id = str(result.configuration_id)
        ledger = await setup_ledger(env, configuration_id)
        garden = ledger["workflow.each[garden]"]

        async def running(workflow_id: str) -> Any:
            """Apply a plan whose dashboard action runs ``workflow_id``; a release can
            only compute that name, so the plan is changed after it was made."""
            # As after a release changed its template, so the plan updates the dashboard.
            async with env.factory() as db:
                row = await db.get(PackageLedgerRow, (configuration_id, "document.notes"))
                assert row is not None
                row.payload_digest = "an earlier template"
                await db.commit()
            plan = await configure(env, config=config, configuration_id=configuration_id)
            (dashboard,) = [op for op in plan.operations if op.resource_key == "document.notes"]
            assert dashboard.action == "update"
            changed = copy.deepcopy(dashboard.payload["document"])
            changed.setdefault("actions", {})["garden"] = {
                "label": "Garden",
                "workflow": workflow_id,
            }
            plan_hash = await rewritten(env, plan, dashboard.index, document=changed)
            return await service(env).apply_plan(OWNER, plan.plan_id, plan_hash)

        # A setup's own workflow instance.
        assert (await running(garden)).status == "applied"
        assert (await notes_document_actions(env, configuration_id))["garden"]["workflow"] == garden

        # A workflow with an ID of the setup's kind that the setup did not make (one from
        # before such IDs were reserved for apps).
        from cognis.core.workflow_management import create_user_workflow

        stray = f"pkg-{sha256_12(PACKAGE_ID + configuration_id)}-workflow.each[stray]"
        await create_user_workflow(
            session_factory=env.factory,
            owner_email=OWNER,
            payload={
                "workflow_id": stray,
                "name": "Stray",
                "steps": [
                    {
                        "name": "look",
                        "type": "tool_call",
                        "tool_call": {"tool": "bash", "args": {"command": "true"}},
                    }
                ],
            },
            package_workflow=True,
        )
        assert await error(running(stray)) == OUT_OF_SCOPE
        assert (await notes_document_actions(env, configuration_id))["garden"]["workflow"] == garden


async def notes_document_actions(env: PackageEnv, configuration_id: str) -> dict[str, Any]:
    """The actions of the setup's notes document, as it is live."""
    from cognis.store.deliverable_storage import hydrate_deliverable_payload

    reader = LiveReader(env.factory, env.store, OWNER)
    lineage = (await setup_ledger(env, configuration_id))["document.notes"]
    head = await reader.deliverable_head(lineage)
    assert head is not None
    await hydrate_deliverable_payload(head, env.store)
    return dict(head.rich_payload.get("actions") or {})


# -- file labels (purposes) ----------------------------------------------------------------

# The notes package's own file label (``local.alice.notes``).
OWN_LABEL = "local__alice__notes__photo"


def photos(purpose: Any) -> dict[str, Any]:
    """A table that shows the owner's photos with the file label ``purpose``."""
    return {
        "type": "data_table",
        "row_key": "name",
        "rows": [{"name": "Ann"}],
        "columns": [
            {"key": "name", "label": "Name"},
            {"key": "photo", "label": "Photo", "format": "image", "image_purpose": purpose},
        ],
    }


# The photos table's label, from the setup's ``photos`` field.
LABEL_FROM_SETUP = {
    "op": "replace",
    "path": "/blocks/1/columns/1/image_purpose",
    "value": {"$eval": "config.photos"},
}


def saving(purpose: str | None) -> dict[str, Any]:
    """A Rich action that saves a file, labelled ``purpose`` (None: no label given)."""
    args: dict[str, Any] = {"filename": "note.txt", "content": "Buy milk"}
    if purpose is not None:
        args["purpose"] = purpose
    return {
        "label": "Save",
        "workflow": {
            "steps": [
                {
                    "name": "save",
                    "type": "tool_call",
                    "tool_call": {"tool": "artifact_publish", "args": args},
                }
            ]
        },
    }


def test_a_release_uses_only_its_own_file_labels(tmp_path: Path) -> None:
    own = notes_release(
        tmp_path / "own",
        "1.0.0",
        config_actions=True,
        blocks=[photos(OWN_LABEL)],
        rich={"actions": {"save": saving(OWN_LABEL)}},
    )
    assert validate_archive(own).errors == []

    foreign = notes_release(
        tmp_path / "foreign",
        "1.0.0",
        config_actions=True,
        config={
            # Defaults a patch could put where they grant or label files, at any depth.
            "look": {"type": "object", "title": "Look", "default": {"image_purpose": "pet_photo"}},
            "shelf": {
                "type": "array",
                "title": "Shelf",
                "items": {"type": "object"},
                "default": [{"document_purpose": "scans"}],
            },
        },
        blocks=[photos("family_photo")],
        rich={"actions": {"save": saving(None)}},
        patches=[{**LABEL_FROM_SETUP, "value": "car_photo"}],
    )
    report = validate_archive(foreign)
    found = sorted(
        (issue.path, issue.message.split(" uses ")[0].split(" saves ")[0])
        for issue in report.errors
        if "label" in issue.message
    )
    assert found == [
        ("cognis-package.json", "resource 'document.notes' at /resources/2/patches/1/value"),
        (
            "cognis-package.json",
            "the default at /config_schema/properties/look/default/image_purpose",
        ),
        (
            "cognis-package.json",
            "the default at /config_schema/properties/shelf/default/0/document_purpose",
        ),
        (
            "documents/notes.json",
            "resource 'document.notes' at /actions/save/workflow/steps/0/tool_call/args/purpose",
        ),
        ("documents/notes.json", "resource 'document.notes' at /blocks/1/columns/1/image_purpose"),
    ]
    messages = " ".join(issue.message for issue in report.errors)
    assert "'family_photo'" in messages and "'local__alice__notes'" in messages
    assert "saves a file without a purpose" in messages

    # Ordinary text and data pass: units with slashes, regular expressions in SQL, a
    # setting named "tool" that holds an object.
    plain = notes_release(
        tmp_path / "plain",
        "1.0.0",
        config={
            "units": {"type": "string", "title": "Units", "default": "Wind (m/s), lift (m/s/s)"},
            "gear": {"type": "object", "title": "Gear", "default": {"tool": {"name": "Caliper"}}},
        },
        rich={"metadata": {"pattern": "regexp_matches(s, '^(est\\.?|ca\\.) ')"}},
    )
    assert validate_archive(plain).errors == []

    # The person picks no labels: a setup field for one is not a field Cognis knows.
    picker = notes_release(
        tmp_path / "picker",
        "1.0.0",
        config={"photos": {"type": "string", "title": "Photo label", "x-cognis": "purpose"}},
    )
    assert any("x-cognis 'purpose'" in issue.message for issue in validate_archive(picker).errors)


@BACKENDS
async def test_a_label_from_a_setting_must_be_the_apps_own(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        label = {"type": "string", "title": "Photo label", "default": OWN_LABEL}
        await publish(
            env,
            tmp_path,
            "1.0.0",
            config_actions=True,
            config={"photos": label},
            blocks=[photos(OWN_LABEL)],
            patches=[LABEL_FROM_SETUP],
        )
        await get(env, "1.0.0")

        # The person's own label is not the app's to show, whoever enters it.
        with pytest.raises(PackageError) as refused:
            await configure(
                env, config={"agent_id": ATLAS, "actions": {}, "photos": "family_photo"}
            )
        assert (refused.value.status, refused.value.code) == (422, "resource_invalid")
        assert "“family_photo”" in refused.value.message
        assert refused.value.details == {"labels": ["family_photo"]}
        assert await deliverables_of(env) == 0

        result = await apply(env, await configure(env, config={"agent_id": ATLAS, "actions": {}}))
        assert result.status == "applied", result.operation_results
        document = await notes_document(env, str(result.configuration_id))
        assert document["blocks"][1]["columns"][1]["image_purpose"] == OWN_LABEL


@BACKENDS
async def test_a_file_an_app_saves_carries_its_own_label(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            config_actions=True,
            rich={"actions": {"save": saving(OWN_LABEL)}},
        )
        await get(env, "1.0.0")

        # Without a label the file would get one shared with the person's other files.
        with pytest.raises(PackageError) as refused:
            await configure(env, config={"agent_id": ATLAS, "actions": {"save": saving(None)}})
        assert (refused.value.status, refused.value.code) == (422, "resource_invalid")
        assert "without a label of its own" in refused.value.message
        assert await deliverables_of(env) == 0

        config = {"agent_id": ATLAS, "actions": {"save": saving(OWN_LABEL)}}
        result = await apply(env, await configure(env, config=config))
        assert result.status == "applied", result.operation_results
        # What the save step passes the tool when the action runs.
        actions = await notes_document_actions(env, str(result.configuration_id))
        step = actions["save"]["workflow"]["steps"][0]["tool_call"]
        assert (step["tool"], step["args"]["purpose"]) == ("artifact_publish", OWN_LABEL)


@BACKENDS
async def test_apply_refuses_a_file_saved_without_the_apps_label(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            config_actions=True,
            rich={"actions": {"save": saving(OWN_LABEL)}},
        )
        await get(env, "1.0.0")
        monkeypatch.setattr(Planner, "_check_purposes", lambda self, written, key: None)

        plan = await configure(env, config={"agent_id": ATLAS, "actions": {"save": saving(None)}})

        assert await error(apply(env, plan)) == OUT_OF_SCOPE
        assert await deliverables_of(env) == 0


# -- after the fourth review round ---------------------------------------------------------


async def setup_workflows(env: PackageEnv) -> list[str]:
    """The workflows setups made (their IDs start with ``pkg-``)."""
    async with env.factory() as db:
        return list(
            await db.scalars(
                sa.select(WorkflowRow.workflow_id).where(WorkflowRow.workflow_id.like("pkg-%"))
            )
        )


@BACKENDS
async def test_apply_checks_every_schedule_before_reading_its_workflow(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        # The schedule names the data document the same plan creates.
        await publish(
            env, tmp_path, "1.0.0", ledger=True, schedule_vars={"notes": {"$eval": "res.ledger.id"}}
        )
        await get(env, "1.0.0")
        await persons_schedule(env, workflow_id="wf_own")
        config = {"agent_id": ATLAS}
        plan = await configure(env, config=config)
        (schedule,) = [op for op in plan.operations if op.kind == "schedule"]
        assert schedule.action == "create"
        plan_hash = await rewritten(env, plan, schedule.index, workflow_id="wf_own")

        # Refused before anything of the plan is made.
        assert await error(service(env).apply_plan(OWNER, plan.plan_id, plan_hash)) == (
            OUT_OF_SCOPE
        )
        assert await setup_workflows(env) == []

        result = await apply(env, await configure(env, config=config))
        assert result.status == "applied", result.operation_results
        # A schedule the plan leaves as it is, too.
        again = await configure(env, config=config, configuration_id=str(result.configuration_id))
        (unchanged,) = [op for op in again.operations if op.kind == "schedule"]
        assert unchanged.action == "noop"
        plan_hash = await rewritten(env, again, unchanged.index, workflow_id="wf_own")

        assert await error(service(env).apply_plan(OWNER, again.plan_id, plan_hash)) == (
            OUT_OF_SCOPE
        )


@BACKENDS
async def test_an_action_cannot_run_a_workflow_its_plan_removes(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        extra = {
            "key": "workflow.extra",
            "kind": "workflow",
            "workflow_id": "extra",
            "definition": {"$asset": "workflows/notes.json", "as": "json"},
        }
        release = sourced({"$eval": "res.ledger.id"})
        await publish(env, tmp_path, "1.0.0", **release, resources=[extra])
        await get(env, "1.0.0")
        config = {"agent_id": ATLAS, "actions": {}}
        result = await apply(env, await configure(env, config=config))
        assert result.status == "applied", result.operation_results
        configuration_id = str(result.configuration_id)
        gone = (await setup_ledger(env, configuration_id))["workflow.extra"]
        # 1.1.0 no longer has that workflow.
        await publish(env, tmp_path, "1.1.0", **release, languages={"en": {"heading": "Shown"}})
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.version == "1.1.0"

        plan = await configure(env, config=config, configuration_id=configuration_id)
        (removal,) = [op for op in plan.operations if op.resource_key == "workflow.extra"]
        assert removal.action == "delete"
        (dashboard,) = [op for op in plan.operations if op.resource_key == "document.notes"]
        assert dashboard.action == "update"
        changed = copy.deepcopy(dashboard.payload["document"])
        changed["actions"]["extra"] = {"label": "Extra", "workflow": gone}
        plan_hash = await rewritten(env, plan, dashboard.index, document=changed)

        assert await error(service(env).apply_plan(OWNER, plan.plan_id, plan_hash)) == (
            OUT_OF_SCOPE
        )
        assert "extra" not in await notes_document_actions(env, configuration_id)
        assert gone in await setup_workflows(env)


# -- after the fifth review round ----------------------------------------------------------


EXTRA_WORKFLOW = {
    "key": "workflow.extra",
    "kind": "workflow",
    "workflow_id": "extra",
    "definition": {"$asset": "workflows/notes.json", "as": "json"},
}


async def dashboard_running_extra(env: PackageEnv, tmp_path: Path) -> tuple[str, str]:
    """A setup of 1.0.0 (its dashboard and an extra workflow) whose live dashboard has
    an action that runs the extra workflow; its configuration and the workflow."""
    await publish(
        env, tmp_path, "1.0.0", **sourced({"$eval": "res.ledger.id"}), resources=[EXTRA_WORKFLOW]
    )
    await get(env, "1.0.0")
    config = {"agent_id": ATLAS, "actions": {}}
    result = await apply(env, await configure(env, config=config))
    assert result.status == "applied", result.operation_results
    configuration_id = str(result.configuration_id)
    extra = (await setup_ledger(env, configuration_id))["workflow.extra"]
    # Written by the app while 1.0.0 had the workflow (a release can only compute the
    # action's workflow, so the plan is changed after it was made).
    async with env.factory() as db:
        row = await db.get(PackageLedgerRow, (configuration_id, "document.notes"))
        assert row is not None
        digest, row.payload_digest = row.payload_digest, "an earlier template"
        await db.commit()
    plan = await configure(env, config=config, configuration_id=configuration_id)
    (dashboard,) = [op for op in plan.operations if op.resource_key == "document.notes"]
    changed = copy.deepcopy(dashboard.payload["document"])
    changed["actions"]["extra"] = {"label": "Extra", "workflow": extra}
    plan_hash = await rewritten(env, plan, dashboard.index, document=changed)
    assert (await service(env).apply_plan(OWNER, plan.plan_id, plan_hash)).status == "applied"
    async with env.factory() as db:
        row = await db.get(PackageLedgerRow, (configuration_id, "document.notes"))
        assert row is not None
        row.payload_digest = digest
        await db.commit()
    assert (await notes_document_actions(env, configuration_id))["extra"]["workflow"] == extra
    return configuration_id, extra


@BACKENDS
async def test_a_workflow_a_document_left_as_it_is_runs_is_kept(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, extra = await dashboard_running_extra(env, tmp_path)
        # 1.1.0 drops the workflow; the dashboard is unchanged, so the plan leaves it.
        await publish(env, tmp_path, "1.1.0", **sourced({"$eval": "res.ledger.id"}))
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.version == "1.1.0"

        plan = await configure(
            env, config={"agent_id": ATLAS, "actions": {}}, configuration_id=configuration_id
        )

        (dashboard,) = [op for op in plan.operations if op.resource_key == "document.notes"]
        assert dashboard.action == "noop"
        (workflow,) = [op for op in plan.operations if op.resource_key == "workflow.extra"]
        assert (workflow.action, workflow.detail) == ("kept", "in_use")
        assert "a document of this app still runs it" in workflow.summary
        assert (await apply(env, plan)).status == "applied"
        assert extra in await setup_workflows(env)


@BACKENDS
async def test_a_workflow_a_dropped_document_runs_is_kept(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, extra = await dashboard_running_extra(env, tmp_path)
        # 1.1.0 has neither the dashboard nor the workflow; the dashboard stays in the
        # Library and keeps its action.
        await publish(env, tmp_path, "1.1.0", ledger=True)
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.version == "1.1.0"

        plan = await configure(env, config={"agent_id": ATLAS}, configuration_id=configuration_id)

        (dashboard,) = [op for op in plan.operations if op.resource_key == "document.notes"]
        assert (dashboard.action, dashboard.detail) == ("kept", "detached")
        (workflow,) = [op for op in plan.operations if op.resource_key == "workflow.extra"]
        assert (workflow.action, workflow.detail) == ("kept", "in_use")
        assert (await apply(env, plan)).status == "applied"
        assert extra in await setup_workflows(env)


@BACKENDS
async def test_a_workflow_is_not_removed_once_a_dropped_document_is_restored(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.content_lifecycle import ContentLifecycleService, LifecycleActor

    async with package_env(tmp_path, backend) as env:
        configuration_id, extra = await dashboard_running_extra(env, tmp_path)
        lineage = (await setup_ledger(env, configuration_id))["document.notes"]
        head = await LiveReader(env.factory, env.store, OWNER).deliverable_head(lineage)
        assert head is not None
        lifecycle_service = ContentLifecycleService(
            session_factory=env.factory, artifact_store=env.store
        )
        person = LifecycleActor(kind="person", email=OWNER)
        # Trashed before installed apps owned their documents.
        with as_before_apps_owned_their_resources():
            trashed = await lifecycle_service.trash(person, "deliverable", head.deliverable_id)
        # 1.1.0 has neither the dashboard nor the workflow; the dashboard is in Trash, so
        # nothing runs the workflow and the plan removes it.
        await publish(env, tmp_path, "1.1.0", ledger=True)
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.version == "1.1.0"
        plan = await configure(env, config={"agent_id": ATLAS}, configuration_id=configuration_id)
        (workflow,) = [op for op in plan.operations if op.resource_key == "workflow.extra"]
        assert workflow.action == "delete"

        # Restored before the plan is applied, it runs the workflow again.
        await lifecycle_service.restore(person, trashed.entry.trash_id)

        with pytest.raises(PackageError) as stale:
            await apply(env, plan)
        assert stale.value.code == "plan_stale"
        assert workflow.index in stale.value.details["operations"]
        assert extra in await setup_workflows(env)


@BACKENDS
async def test_a_workflow_an_unchanged_document_runs_by_setting_is_kept(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        release = sourced({"$eval": "res.ledger.id"})
        await publish(env, tmp_path, "1.0.0", **release, resources=[EXTRA_WORKFLOW])
        await get(env, "1.0.0")
        result = await apply(env, await configure(env, config={"agent_id": ATLAS, "actions": {}}))
        assert result.status == "applied", result.operation_results
        configuration_id = str(result.configuration_id)
        extra = (await setup_ledger(env, configuration_id))["workflow.extra"]
        # The person's settings give the dashboard an action that runs the workflow (the
        # patch is outside the template digest, so the update is forced).
        config = {"agent_id": ATLAS, "actions": {"extra": {"label": "Extra", "workflow": extra}}}
        async with env.factory() as db:
            row = await db.get(PackageLedgerRow, (configuration_id, "document.notes"))
            assert row is not None
            digest, row.payload_digest = row.payload_digest, "an earlier template"
            await db.commit()
        applied = await apply(
            env, await configure(env, config=config, configuration_id=configuration_id)
        )
        assert applied.status == "applied", applied.operation_results
        assert (await notes_document_actions(env, configuration_id))["extra"]["workflow"] == extra
        async with env.factory() as db:
            row = await db.get(PackageLedgerRow, (configuration_id, "document.notes"))
            assert row is not None and row.payload_digest == digest
        # 1.1.0 drops the workflow; the dashboard, rendered and live, still runs it.
        await publish(env, tmp_path, "1.1.0", **release)
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.version == "1.1.0"

        plan = await configure(env, config=config, configuration_id=configuration_id)

        (dashboard,) = [op for op in plan.operations if op.resource_key == "document.notes"]
        assert dashboard.action == "noop"
        (workflow,) = [op for op in plan.operations if op.resource_key == "workflow.extra"]
        assert (workflow.action, workflow.detail) == ("kept", "in_use")
        assert (await apply(env, plan)).status == "applied"
        assert extra in await setup_workflows(env)


@BACKENDS
async def test_a_workflow_is_not_removed_once_a_kept_document_runs_it(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.deliverable_writes import publish_human_rich_document

    async with package_env(tmp_path, backend) as env:
        await publish(
            env,
            tmp_path,
            "1.0.0",
            **sourced({"$eval": "res.ledger.id"}),
            resources=[EXTRA_WORKFLOW],
        )
        await get(env, "1.0.0")
        config = {"agent_id": ATLAS, "actions": {}}
        result = await apply(env, await configure(env, config=config))
        assert result.status == "applied", result.operation_results
        configuration_id = str(result.configuration_id)
        extra = (await setup_ledger(env, configuration_id))["workflow.extra"]

        async def edited(document: dict[str, Any], name: str) -> None:
            """A revision of the dashboard the person writes outside the app, as before
            installed apps owned their documents."""
            reader = LiveReader(env.factory, env.store, OWNER)
            head = await reader.deliverable_head(
                (await setup_ledger(env, configuration_id))["document.notes"]
            )
            assert head is not None
            with as_before_apps_owned_their_resources():
                await publish_human_rich_document(
                    session_factory=env.factory,
                    artifact_store=env.store,
                    owner_email=OWNER,
                    execution_agent_id=ATLAS,
                    payload=document,
                    deliverable_id=f"dlv_{name * 32}",
                    supersedes=head.deliverable_id,
                )

        live = copy.deepcopy(await notes_document(env, configuration_id))
        # 1.1.0 has neither the dashboard nor the workflow; the dashboard stays in the
        # Library and does not run the workflow, so the plan removes it.
        await publish(env, tmp_path, "1.1.0", ledger=True)
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.version == "1.1.0"
        plan = await configure(env, config={"agent_id": ATLAS}, configuration_id=configuration_id)
        (dashboard,) = [op for op in plan.operations if op.resource_key == "document.notes"]
        assert (dashboard.action, dashboard.detail) == ("kept", "detached")
        (workflow,) = [op for op in plan.operations if op.resource_key == "workflow.extra"]
        assert workflow.action == "delete"

        # Before the plan is applied, the person adds an action that runs it.
        actions = {**live.get("actions", {}), "extra": {"label": "Extra", "workflow": extra}}
        await edited({**live, "actions": actions}, "f")

        assert await error(apply(env, plan)) == (409, "plan_stale")
        assert extra in await setup_workflows(env)

        # Edited right after apply's checks read it: the removal itself still sees it.
        plan = await configure(env, config={"agent_id": ATLAS}, configuration_id=configuration_id)
        (workflow,) = [op for op in plan.operations if op.resource_key == "workflow.extra"]
        assert workflow.action == "kept"
        await edited({**live}, "a")
        plan = await configure(env, config={"agent_id": ATLAS}, configuration_id=configuration_id)
        (workflow,) = [op for op in plan.operations if op.resource_key == "workflow.extra"]
        assert workflow.action == "delete"
        reviewed = Applier.current_expect

        async def before_the_edit(self: Applier, op: dict[str, Any]) -> Any:
            found = await reviewed(self, op)
            if op["resource_key"] == "workflow.extra":
                await edited({**live, "actions": actions}, "b")
                return op["expect"]
            return found

        with pytest.MonkeyPatch.context() as later:
            later.setattr(Applier, "current_expect", before_the_edit)
            result = await apply(env, plan)

        assert failed(plan, result) == [("workflow.extra", "changed_since_review")]
        assert extra in await setup_workflows(env)


@BACKENDS
async def test_a_workflow_is_created_under_the_id_apply_checked(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        plan = await configure(env, config={"agent_id": ATLAS})
        (workflow,) = [op for op in plan.operations if op.kind == "workflow"]
        checked = workflow.payload["workflow_id"]
        definition = {**workflow.payload["definition"], "workflow_id": "wf_elsewhere"}
        plan_hash = await rewritten(env, plan, workflow.index, definition=definition)

        result = await service(env).apply_plan(OWNER, plan.plan_id, plan_hash)

        assert result.status == "applied", result.operation_results
        assert await setup_workflows(env) == [checked]
        async with env.factory() as db:
            assert await db.get(WorkflowRow, "wf_elsewhere") is None
        assert (await setup_ledger(env, str(result.configuration_id)))["workflow.notes"] == checked


@BACKENDS
async def test_removing_a_schedule_reads_nothing_the_person_changed_on_it(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        # A schedule that can watch documents; the person later makes it watch one of
        # theirs the app's agent cannot read.
        await publish(env, tmp_path, "1.0.0", triggers=[])
        await get(env, "1.0.0")
        result = await apply(env, await configure(env, config={"agent_id": ATLAS}))
        assert result.status == "applied", result.operation_results
        configuration_id = str(result.configuration_id)
        schedule_id = (await setup_ledger(env, configuration_id))["schedule.notes"]
        private = await own_notes(env, OWNER, [(1, "Private")])
        async with env.factory() as db:
            row = await db.get(Schedule, schedule_id)
            assert row is not None
            row.trigger_lineages = [private]
            await db.commit()

        await removed(env, configuration_id)

        assert await schedule_state(env, schedule_id) is None


@BACKENDS
async def test_settings_event_sql_names_only_the_setups_documents(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", ledger=True, settings={"$eval": "res.ledger.id"})
        await get(env, "1.0.0")
        unpicked = await own_notes(env, OWNER, [(1, "Private")])
        plan = await configure(env, config={"agent_id": ATLAS})
        (settings,) = [op for op in plan.operations if op.resource_key == "settings"]
        event = f"INSERT INTO n.meta VALUES ('copied_from', '{unpicked}')"
        plan_hash = await rewritten(env, plan, settings.index, event_sql=event)

        assert await error(service(env).apply_plan(OWNER, plan.plan_id, plan_hash)) == (
            OUT_OF_SCOPE
        )
        assert await setup_workflows(env) == []
