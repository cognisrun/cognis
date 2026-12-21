"""Make this an app: a personal package that adopts a document, its data and writers in place.

The synthetic fixture is shaped like a legacy app document: a Rich document with a
viewer identity, a JSON data file its live data reads, an action that patches that file,
a workflow whose fixed step writes it and a schedule that runs the workflow, beside
workflows and schedules that only mention the file. Every test runs on SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from PIL import Image

from cognis.api.package_models import PackageMakeAppRequest, PackagePlanRequest
from cognis.core.artifact_revisions import ContentActor, write_artifact_document
from cognis.core.deliverable_writes import publish_human_rich_document
from cognis.core.packages import releases
from cognis.core.packages.files import pack_archive
from cognis.core.packages.make_app import make_app, preview_app
from cognis.core.packages.planner import PackageError, sha256_12
from cognis.core.workflow_management import workflow_definition_digest
from cognis.store.models import (
    ArtifactGrantRow,
    ArtifactRecordRow,
    DeliverableRow,
    PackageLedgerRow,
    PackageVersionRow,
    Schedule,
    WorkflowRow,
)
from tests.unit.package_env import ATLAS, OTHER, OWNER, STRANGER, PackageEnv, package_env
from tests.unit.test_package_instances import service

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
OWNER_CHAT = SimpleNamespace(runtime_metadata={"agent_creation_origin": "owner_delegated"})
TASK_STEP = SimpleNamespace(runtime_metadata={"agent_creation_origin": "agent_composed"})


@pytest.fixture(autouse=True)
def _cold_release_cache() -> None:
    releases._cache.clear()


@dataclass
class LegacyApp:
    """The IDs of a synthetic legacy app document and what keeps its data current."""

    document: str
    data: str
    restock: str
    restock_schedule: str
    notes: str
    notes_schedule: str
    watch_schedule: str
    unrelated: str


async def write_file(
    env: PackageEnv,
    content: bytes,
    filename: str,
    *,
    owner: str = OWNER,
    agent: str | None = ATLAS,
    project_id: str | None = None,
) -> str:
    record, _ = await write_artifact_document(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=ContentActor(owner, agent, None, None, human=agent is None),
        content=content,
        filename=filename,
        mime_type="application/json",
        kind="file",
        purpose="user_artifact",
        project_id=project_id,
    )
    return str(record.artifact_id)


async def workflow(env: PackageEnv, workflow_id: str, steps: list[dict[str, Any]]) -> str:
    from cognis.core.workflow_management import create_user_workflow

    await create_user_workflow(
        session_factory=env.factory,
        owner_email=OWNER,
        payload={"workflow_id": workflow_id, "name": workflow_id.title(), "steps": steps},
    )
    return workflow_id


async def schedule(
    env: PackageEnv,
    workflow_id: str,
    name: str,
    *,
    description: str = "Keep things current.",
    trigger_lineages: list[str] | None = None,
    owner: str = OWNER,
    agent: str = ATLAS,
    project_id: str | None = None,
) -> str:
    from cognis.core.schedule_management import create_user_schedule
    from cognis.core.workflow_registry import WorkflowRegistry

    row = await create_user_schedule(
        session_factory=env.factory,
        scheduler=None,
        workflow_registry=WorkflowRegistry(env.factory),
        owner_email=owner,
        payload={
            "name": name,
            "schedule_type": "cron",
            "cron_expr": "30 9 * * *",
            "timezone": "Europe/Prague",
            "agent_id": agent,
            "workflow_id": workflow_id,
            "task_template": {"title": name, "description": description, "vars": {}},
            "enabled": True,
            # Triggers request the schedule's precheck.
            "precheck": bool(trigger_lineages),
            "trigger_lineages": trigger_lineages or [],
        },
        creation_origin="agent_composed",
        configured_by_agent_id=agent,
        project_id=project_id,
    )
    return str(row.schedule_id)


def write_step(artifact: str) -> dict[str, Any]:
    """A fixed step that writes the data file, as a legacy refresh workflow does."""
    return {
        "name": "write",
        "type": "tool_call",
        "tool_call": {
            "tool": "artifact_write",
            "allow_side_effects": True,
            "args": {
                "supersedes": artifact,
                "patch": [{"op": "add", "path": "/bags/-", "value": 1}],
            },
        },
    }


def coffee_document(data: str) -> dict[str, Any]:
    return {
        "type": "report",
        "title": "Káva",
        "metadata": {
            "viewer_identity": {"label": "Káva", "icon": {"name": "flag"}, "accent": "amber"}
        },
        "data_sources": {"coffee": {"artifact": data}},
        "actions": {
            "add_bag": {
                "label": "I bought coffee",
                "inputs": {"grams": {"type": "number", "min": 50, "max": 2000, "default": 250}},
                "workflow": {
                    "steps": [
                        {
                            "name": "append",
                            "type": "tool_call",
                            "tool_call": {
                                "tool": "artifact_write",
                                "allow_side_effects": True,
                                "args": {
                                    "supersedes": "{{ sources.coffee }}",
                                    "patch": [
                                        {
                                            "op": "add",
                                            "path": "/bags/-",
                                            "value": "{{ inputs.grams }}",
                                        }
                                    ],
                                },
                            },
                        }
                    ]
                },
            }
        },
        "blocks": [{"type": "markdown", "content": "Coffee on the shelf."}],
    }


async def publish_document(
    env: PackageEnv,
    payload: dict[str, Any],
    ident: str,
    *,
    owner: str = OWNER,
    agent: str = ATLAS,
    project_id: str | None = None,
    own_files: frozenset[str] = frozenset(),
) -> str:
    row = await publish_human_rich_document(
        session_factory=env.factory,
        artifact_store=env.store,
        owner_email=owner,
        execution_agent_id=agent,
        payload=payload,
        deliverable_id="dlv_" + ident * 32,
        project_id=project_id,
        own_files=own_files,
    )
    return str(row.lineage_id or row.deliverable_id)


async def legacy_app(env: PackageEnv, project_id: str | None = None) -> LegacyApp:
    data = await write_file(env, b'{"bags": []}', "coffee.json", project_id=project_id)
    restock = await workflow(env, "wf_restock", [write_step(data)])
    notes = await workflow(
        env,
        "wf_notes",
        [{"name": "note", "type": "run", "prompt": f"Read {data} and summarise it."}],
    )
    unrelated = await workflow(env, "wf_unrelated", [write_step("art_" + "9" * 32)])
    return LegacyApp(
        document=await publish_document(env, coffee_document(data), "1", project_id=project_id),
        data=data,
        restock=restock,
        restock_schedule=await schedule(env, restock, "Daily coffee", project_id=project_id),
        notes=notes,
        notes_schedule=await schedule(env, notes, "Coffee notes", project_id=project_id),
        watch_schedule=await schedule(
            env, unrelated, "Watch the coffee", trigger_lineages=[data], project_id=project_id
        ),
        unrelated=unrelated,
    )


async def state(env: PackageEnv, app: LegacyApp) -> dict[str, Any]:
    """Everything adopting must leave as it is, read straight from the store."""
    async with env.factory() as db:
        documents = [
            (row.deliverable_id, row.owner_email, row.owner_agent_id, row.project_id, row.status)
            for row in await db.scalars(
                sa.select(DeliverableRow).order_by(DeliverableRow.deliverable_id)
            )
        ]
        files = [
            (row.artifact_id, row.owner_email, row.owner_agent_id, row.purpose, row.project_id)
            for row in await db.scalars(
                sa.select(ArtifactRecordRow)
                .where(ArtifactRecordRow.filename == "coffee.json")
                .order_by(ArtifactRecordRow.artifact_id)
            )
        ]
        grants = sorted(
            (row.content_ref, row.agent_id, row.permission, row.source)
            for row in await db.scalars(sa.select(ArtifactGrantRow))
        )
        schedules = sorted(
            (row.schedule_id, row.name, row.enabled, row.creation_origin, row.workflow_id)
            for row in await db.scalars(sa.select(Schedule))
        )
        workflows = sorted(
            (row.workflow_id, workflow_definition_digest(dict(row.definition or {})))
            for row in await db.scalars(
                sa.select(WorkflowRow).where(WorkflowRow.is_system.is_(False))
            )
        )
    return {
        "documents": documents,
        "files": files,
        "grants": grants,
        "schedules": schedules,
        "workflows": workflows,
    }


async def ledger(env: PackageEnv, configuration_id: str) -> dict[str, tuple[str, str, Any]]:
    async with env.factory() as db:
        rows = await db.scalars(
            sa.select(PackageLedgerRow).where(PackageLedgerRow.configuration_id == configuration_id)
        )
        return {row.resource_key: (row.kind, row.resource_id, row.detail) for row in rows}


async def apply(env: PackageEnv, plan: Any, owner: str = OWNER) -> Any:
    return await service(env).apply_plan(owner, plan.plan_id, plan.plan_hash)


def adopted(plan: Any) -> list[tuple[str, str, str]]:
    return [(op.kind, op.resource_id, op.action) for op in plan.operations]


@BACKENDS
async def test_the_preview_lists_the_document_its_data_and_writers(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        before = await state(env, app)

        preview = await preview_app(service(env), OWNER, app.document)

        assert (preview.name, preview.package_id, preview.version) == (
            "Káva",
            "local.alice.kava",
            "1.0.0",
        )
        assert [(item.kind, item.id) for item in preview.adopts] == [
            ("rich_document", app.document),
            ("data_artifact", app.data),
            ("workflow", app.restock),
            ("schedule", app.restock_schedule),
        ]
        assert [(item.kind, item.id) for item in preview.optional] == [
            ("workflow", app.notes),
            ("schedule", app.notes_schedule),
            ("schedule", app.watch_schedule),
        ]
        assert [item.reason for item in preview.optional] == [
            "Mentions coffee.json in its instructions.",
            "Runs Wf_Notes, which mentions coffee.json in its instructions.",
            "Runs when coffee.json changes.",
        ]
        assert preview.summary == (
            "Káva becomes an app. It keeps your document, its data (coffee.json), 1 workflow "
            "and 1 schedule. Nothing is copied or deleted."
        )
        # Previewing writes nothing: no release, no file.
        assert await state(env, app) == before
        async with env.factory() as db:
            assert not list(
                await db.scalars(
                    sa.select(PackageVersionRow.package_id).where(
                        PackageVersionRow.source == "instance"
                    )
                )
            )


async def make(env: PackageEnv, document: str, owner: str = OWNER, **choice: Any) -> Any:
    return await make_app(
        service(env), owner, PackageMakeAppRequest(document_id=document, **choice)
    )


@BACKENDS
async def test_an_app_made_from_a_document_adopts_it_in_place_and_lets_it_go(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        made = await make(env, app.document, include=[app.notes_schedule])
        plan = made.plan

        # The plan lists every adopted object, and only adopts.
        assert adopted(plan) == [
            ("rich_document", app.document, "adopt"),
            ("data_artifact", app.data, "adopt"),
            ("workflow", app.restock, "adopt"),
            ("schedule", app.restock_schedule, "adopt"),
            ("schedule", app.notes_schedule, "adopt"),
        ]
        assert {op.detail for op in plan.operations} == {"in_place"}
        assert [op.title for op in plan.operations] == [
            "Káva",
            "coffee.json",
            "Wf_Restock",
            "Daily coffee",
            "Coffee notes",
        ]
        assert made.summary == (
            "Káva becomes an app. It keeps your document, its data (coffee.json), 1 workflow "
            "and 2 schedules. Nothing is copied or deleted."
        )
        # The release is the owner's own and private, made from the source file it links.
        async with env.factory() as db:
            release = await db.get(PackageVersionRow, ("local.alice.kava", "1.0.0"))
            source = await db.get(ArtifactRecordRow, made.source_artifact_id)
        assert release is not None and source is not None
        assert (release.source, release.published_by, release.visibility) == (
            "instance",
            OWNER,
            "private",
        )
        assert release.source_artifact_id == made.source_artifact_id
        assert (source.owner_email, source.filename) == (OWNER, "local.alice.kava.cognispkg")
        assert [item["adopt"] for item in release.manifest["resources"]] == [
            app.document,
            app.data,
            app.restock,
            app.restock_schedule,
            app.notes_schedule,
        ]
        before = await state(env, app)

        result = await apply(env, plan)

        assert result.status == "applied", result
        # Nothing it adopted changed: same documents, files, owners, grants, schedules.
        assert await state(env, app) == before
        configuration_id = str(result.configuration_id)
        assert await ledger(env, configuration_id) == {
            "document": ("rich_document", app.document, {"in_place": True}),
            f"data.f{app.data[4:16]}": ("data_artifact", app.data, {"in_place": True}),
            f"workflow.w{sha256_12(app.restock)}": ("workflow", app.restock, {"in_place": True}),
            f"schedule.s{app.restock_schedule[6:18]}": (
                "schedule",
                app.restock_schedule,
                {"in_place": True},
            ),
            f"schedule.s{app.notes_schedule[6:18]}": (
                "schedule",
                app.notes_schedule,
                {"in_place": True},
            ),
        }
        # It is an app: in the dock (with its entry document) and in Library Apps.
        (summary,) = await service(env).read_configurations(OWNER)
        assert (summary.id, summary.package_id, summary.entry and summary.entry.id) == (
            configuration_id,
            "local.alice.kava",
            app.document,
        )
        assert summary.icon_url is not None
        assert await service(env).entry_configuration_id(OWNER, app.document) == configuration_id
        detail = await service(env).get_configuration(OWNER, configuration_id)
        assert {(item.kind, item.resource_id, item.title) for item in detail.resources} == {
            ("rich_document", app.document, "Káva"),
            ("data_artifact", app.data, "coffee.json"),
            ("workflow", app.restock, "Wf_Restock"),
            ("schedule", app.restock_schedule, "Daily coffee"),
            ("schedule", app.notes_schedule, "Coffee notes"),
        }
        # Agent-made schedules keep their own approval: the app reports no issue for them.
        assert detail.health.status == "ok", detail.health
        # Its document and data stay shareable: public links keep working.
        from cognis.core.packages.privacy import public_ref_allowed

        async with env.factory() as db:
            assert await public_ref_allowed(db, app.document)
            assert await public_ref_allowed(db, app.data)

        removal = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id="local.alice.kava", action="remove", configuration_id=configuration_id
            ),
        )
        assert {(op.action, op.detail) for op in removal.operations} == {("kept", "detached")}
        assert (await apply(env, removal)).status == "applied"

        # Removing the app lets everything go exactly as it was.
        assert await ledger(env, configuration_id) == {}
        assert await state(env, app) == before


@BACKENDS
async def test_an_app_shows_the_picture_its_document_has_as_icon(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        picture = Image.new("RGBA", (512, 512), (120, 70, 30, 255))
        picture.paste((250, 240, 220, 255), (128, 128, 384, 384))
        png = BytesIO()
        picture.save(png, format="PNG")
        record, _ = await write_artifact_document(
            session_factory=env.factory,
            artifact_store=env.store,
            actor=ContentActor(OWNER, None, None, None, human=True),
            content=png.getvalue(),
            filename="bean.png",
            mime_type="image/png",
            kind="image",
            purpose="user_artifact",
        )
        data = await write_file(env, b'{"bags": []}', "coffee.json")
        payload = coffee_document(data)
        payload["metadata"]["viewer_identity"]["icon"] = {
            "ref": record.artifact_id,
            "alt": "Coffee bean",
        }
        document = await publish_document(
            env, payload, "3", own_files=frozenset({record.artifact_id})
        )

        made = await make(env, document)
        result = await apply(env, made.plan)

        assert result.status == "applied", result
        (summary,) = await service(env).read_configurations(OWNER)
        assert summary.app is not None and summary.app.icon["image"] == "icon"
        assert summary.icon_url == (
            "/api/v1/store/packages/local.alice.kava/versions/1.0.0/media/media/icon.png"
        )
        async with env.factory() as db:
            source = await db.get(ArtifactRecordRow, made.source_artifact_id)
        assert source is not None
        archive, _ = await env.store.async_load(source.namespace, source.object_id, source.filename)
        with zipfile.ZipFile(BytesIO(archive)) as package:
            manifest = json.loads(package.read("cognis-package.json"))
            shipped = {name: package.read(name) for name in ("images/icon.png", "media/icon.png")}
        assert manifest["images"] == [
            {"name": "icon", "path": "images/icon.png", "alt": "Coffee bean"}
        ]
        for content in shipped.values():
            with Image.open(BytesIO(content)) as image:
                assert image.convert("RGBA").tobytes() == picture.tobytes()


@BACKENDS
async def test_a_new_version_can_give_the_app_an_icon_without_touching_the_document(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        data = await write_file(env, b'{"bags": []}', "coffee.json")
        document = await publish_document(env, coffee_document(data), "3")
        first = await make(env, document)
        assert (await apply(env, first.plan)).status == "applied"
        (installed,) = await service(env).read_configurations(OWNER)
        configuration_id = installed.id
        adopted_before = await ledger(env, configuration_id)
        async with env.factory() as db:
            revisions_before = set(await db.scalars(sa.select(DeliverableRow.deliverable_id)))

        picture = Image.new("RGBA", (300, 200), (20, 120, 60, 255))
        png = BytesIO()
        picture.save(png, format="PNG")
        record, _ = await write_artifact_document(
            session_factory=env.factory,
            artifact_store=env.store,
            actor=ContentActor(OWNER, None, None, None, human=True),
            content=png.getvalue(),
            filename="ledger.png",
            mime_type="image/png",
            kind="image",
            purpose="user_artifact",
        )
        broken, _ = await write_artifact_document(
            session_factory=env.factory,
            artifact_store=env.store,
            actor=ContentActor(OWNER, None, None, None, human=True),
            content=png.getvalue()[:200],
            filename="broken.png",
            mime_type="image/png",
            kind="image",
            purpose="user_artifact",
        )
        assert await refusal(make(env, document, icon=broken.artifact_id)) == (
            422,
            "invalid_request",
        )

        second = await make(env, document, icon=record.artifact_id)
        result = await apply(env, second.plan)

        assert result.status == "applied", result
        (summary,) = await service(env).read_configurations(OWNER)
        assert (summary.id, summary.package_version) == (configuration_id, "1.0.1")
        assert summary.app is not None and summary.app.icon["image"] == "icon"
        assert summary.icon_url == (
            "/api/v1/store/packages/local.alice.kava/versions/1.0.1/media/media/icon.png"
        )
        # The picture, centred on a transparent 512 px square.
        async with env.factory() as db:
            source = await db.get(ArtifactRecordRow, second.source_artifact_id)
            revisions_after = set(await db.scalars(sa.select(DeliverableRow.deliverable_id)))
        assert source is not None
        archive, _ = await env.store.async_load(source.namespace, source.object_id, source.filename)
        with zipfile.ZipFile(BytesIO(archive)) as package:
            shipped = package.read("images/icon.png")
        with Image.open(BytesIO(shipped)) as image:
            icon = image.convert("RGBA")
        assert icon.size == (512, 512)
        assert icon.getpixel((256, 256)) == (20, 120, 60, 255)
        assert icon.getpixel((256, 10)) == (0, 0, 0, 0)
        # Only the app changed: the document and everything adopted stay as they were.
        assert revisions_after == revisions_before
        after = await ledger(env, configuration_id)
        assert {key: value for key, value in after.items() if key != "image.icon"} == (
            adopted_before
        )


# -- the trust boundary --------------------------------------------------------------------


def adopting_archive(
    package_id: str,
    adopts: list[tuple[str, str]],
    version: str = "1.0.0",
    managed: list[dict[str, Any]] | None = None,
) -> bytes:
    """A hand-written personal package adopting ``adopts`` ((kind, ID) pairs) in place,
    under the keys ``document``, ``item1``, ..., and declaring ``managed`` resources."""
    resources = [
        {"key": "document" if index == 0 else f"item{index}", "kind": kind, "adopt": ref}
        for index, (kind, ref) in enumerate(adopts)
    ] + list(managed or [])
    manifest = {
        "schema_version": 1,
        "id": package_id,
        "name": "Adopter",
        "version": version,
        "publisher": package_id.rpartition(".")[0],
        "license": "Proprietary",
        "summary": "Adopts things.",
        "description_asset": "README.md",
        "changelog_asset": "CHANGELOG.md",
        "app": {
            "icon": {"name": "flag"},
            "accent": "blue",
            "category": "productivity",
            "entry": "document",
        },
        "store": {"tagline": "Adopts", "category": "productivity", "icon": "media/icon.svg"},
        "config_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "resources": resources,
    }
    return pack_archive(
        {
            "cognis-package.json": json.dumps(manifest).encode(),
            "README.md": b"# Adopter\n",
            "CHANGELOG.md": f"# Changelog\n\n## [{version}] - 2026-12-17\n\n- First.\n".encode(),
            "media/icon.svg": b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8"/></svg>',
        }
    )


async def personal_release(
    env: PackageEnv,
    adopts: list[tuple[str, str]],
    *,
    version: str = "1.0.0",
    visibility: str = "private",
    get: bool = True,
    name: str = "adopter",
    managed: list[dict[str, Any]] | None = None,
) -> str:
    """Publish a hand-written personal package of the owner and get it for them."""
    from tests.unit.test_package_instances import publish_personal

    package_id = f"local.alice.{name}"
    targets = [] if visibility in {"private", "everyone"} else [OTHER]
    await publish_personal(
        env,
        adopting_archive(package_id, adopts, version, managed),
        owner=OWNER,
        visibility=visibility,
        targets=targets,
    )
    if get and version == "1.0.0":
        await service(env).store.install(OWNER, package_id, version, "user")
    elif get:
        changes = await service(env).store.update(OWNER, package_id, version)
        if any(change.outcome == "pending" for change in changes):
            # The owner's OK for what the version newly declares.
            await service(env).store.update(OWNER, package_id, version, accept=True)
    return package_id


async def plan_adopting(env: PackageEnv, package_id: str, **extra: Any) -> Any:
    return await service(env).create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": package_id, "action": "configure", "config": {}, **extra}
        ),
    )


async def refusal(call: Any) -> tuple[int, str]:
    with pytest.raises(PackageError) as caught:
        await call
    return caught.value.status, caught.value.code


async def others_things(env: PackageEnv) -> dict[str, str]:
    """A document, a data file, a workflow and a schedule of another person, the document
    and file shared with the owner."""
    from cognis.core.document_people import PersonGrantRequest, set_person
    from cognis.core.schedule_management import create_user_schedule
    from cognis.core.workflow_management import create_user_workflow
    from cognis.core.workflow_registry import WorkflowRegistry

    data = await write_file(env, b'{"bags": []}', "theirs.json", owner=OTHER, agent=STRANGER)
    document = await publish_document(env, coffee_document(data), "2", owner=OTHER, agent=STRANGER)
    await create_user_workflow(
        session_factory=env.factory,
        owner_email=OTHER,
        payload={"workflow_id": "wf_theirs", "name": "Theirs", "steps": [write_step(data)]},
    )
    row = await create_user_schedule(
        session_factory=env.factory,
        scheduler=None,
        workflow_registry=WorkflowRegistry(env.factory),
        owner_email=OTHER,
        payload={
            "name": "Their coffee",
            "schedule_type": "cron",
            "cron_expr": "0 7 * * *",
            "timezone": "Europe/Prague",
            "agent_id": STRANGER,
            "workflow_id": "wf_theirs",
            "task_template": {"title": "Theirs", "description": "Theirs.", "vars": {}},
            "enabled": True,
            "precheck": False,
            "trigger_lineages": [],
        },
        creation_origin="owner_configured",
        configured_by_agent_id=None,
    )
    async with env.factory() as db:
        for kind, ref in (("deliverable", document), ("artifact", data)):
            await set_person(
                db, OTHER, kind, ref, PersonGrantRequest(principal_email=OWNER, expected_version=0)
            )
        await db.commit()
    return {
        "rich_document": document,
        "data_artifact": data,
        "workflow": "wf_theirs",
        "schedule": str(row.schedule_id),
    }


@BACKENDS
async def test_an_app_adopts_nothing_of_another_person(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        theirs = await others_things(env)

        # Their document, even shared with the owner, is not the owner's to make an app of.
        assert await refusal(make(env, theirs["rich_document"])) == (404, "document_not_found")
        assert await refusal(preview_app(service(env), OWNER, theirs["rich_document"])) == (
            404,
            "document_not_found",
        )
        # A personal package naming any of their things (shared or not) plans nothing.
        package_id = await personal_release(env, [("rich_document", app.document)])
        for version, (kind, ref) in enumerate(theirs.items(), start=1):
            await personal_release(
                env, [("rich_document", app.document), (kind, ref)], version=f"1.0.{version}"
            )
            assert await refusal(plan_adopting(env, package_id)) == (422, "adopt_invalid"), kind
        async with env.factory() as db:
            assert not list(await db.scalars(sa.select(PackageLedgerRow.resource_id)))
        # Their agent cannot make an app for the owner, and cannot apply one.
        assert await refusal(
            make_app(
                service(env),
                OWNER,
                PackageMakeAppRequest(document_id=app.document),
                agent_id=STRANGER,
            )
        ) == (403, "forbidden")
        made = await make_app(
            service(env),
            OWNER,
            PackageMakeAppRequest(document_id=app.document),
            agent_id=ATLAS,
            creation_origin="owner_delegated",
        )
        assert await refusal(
            service(env).apply_plan(
                OWNER,
                made.plan.plan_id,
                made.plan.plan_hash,
                agent_id=STRANGER,
                creation_origin="owner_delegated",
            )
        ) == (403, "forbidden")
        applied = await service(env).apply_plan(
            OWNER,
            made.plan.plan_id,
            made.plan.plan_hash,
            agent_id=ATLAS,
            creation_origin="owner_delegated",
        )
        assert applied.status == "applied"


@BACKENDS
async def test_only_an_owner_only_personal_release_adopts(tmp_path: Path, backend: str) -> None:
    from cognis.core.packages.validate import validate_archive

    # Offline: only a local.* publisher adopts.
    store_app = validate_archive(
        adopting_archive("acme.coffee", [("rich_document", "dlv_" + "1" * 32)])
    )
    assert not store_app.ok
    assert any("only your own personal apps" in issue.message for issue in store_app.errors)
    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        adopts = [("rich_document", app.document), ("schedule", app.restock_schedule)]
        # An adopting release stays private: it can't be published to, or shared with,
        # anyone else.
        for name, visibility in (("everyone", "everyone"), ("people", "people")):
            assert await refusal(
                personal_release(env, adopts, visibility=visibility, name=name)
            ) == (422, "invalid_visibility")
        package_id = await personal_release(env, adopts, name="mine")
        assert await refusal(
            service(env).store.set_visibility(OWNER, package_id, "everyone", [], version="1.0.0")
        ) == (422, "invalid_visibility")

        async def shared(package_id: str, **values: Any) -> None:
            """What a release of another kind, or one shared by an older Cognis, looks like."""
            async with env.factory() as db:
                await db.execute(
                    sa.update(PackageVersionRow)
                    .where(PackageVersionRow.package_id == package_id)
                    .values(**values)
                )
                await db.commit()

        # Shared, or not the owner's own instance release: it adopts nothing.
        for name, values in (
            ("everyone", {"visibility": "everyone"}),
            ("people", {"visibility": "people", "visibility_targets": [OTHER]}),
            ("store-copy", {"source": "store"}),
            ("theirs", {"published_by": OTHER}),
        ):
            package_id = await personal_release(env, adopts, name=name)
            await shared(package_id, **values)
            assert await refusal(plan_adopting(env, package_id)) == (
                422,
                "adopt_unsupported",
            ), name
        # A private personal release the owner got only for themselves adopts.
        planned = await plan_adopting(env, "local.alice.mine")
        assert [op.action for op in planned.operations] == ["adopt", "adopt"]
        # Shared after the review: apply refuses under the package fence.
        await shared("local.alice.mine", visibility="everyone")
        assert await refusal(apply(env, planned)) == (409, "plan_stale")
        assert await ledger_rows(env) == []


@BACKENDS
async def test_a_package_that_adopts_is_never_made_public_in_part(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.instance_package_fixtures import notes_release
    from tests.unit.test_package_instances import publish_personal

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        package_id = await personal_release(env, [("rich_document", app.document)], name="parts")
        # A newer version that adopts nothing, private too, made from the app's source.
        await publish_personal(
            env,
            notes_release(tmp_path, "1.1.0", package_id=package_id),
            owner=OWNER,
            visibility="private",
        )

        async def shown() -> dict[str, str]:
            async with env.factory() as db:
                rows = await db.execute(
                    sa.select(PackageVersionRow.version, PackageVersionRow.visibility).where(
                        PackageVersionRow.package_id == package_id
                    )
                )
                return {str(version): str(visibility) for version, visibility in rows}

        # Every version at once: refused for the one that adopts, so none changes.
        assert await refusal(
            service(env).store.set_visibility(OWNER, package_id, "everyone", [])
        ) == (422, "invalid_visibility")
        assert await shown() == {"1.0.0": "private", "1.1.0": "private"}
        # The version that adopts nothing may be shared on its own.
        await service(env).store.set_visibility(OWNER, package_id, "everyone", [], version="1.1.0")
        assert await shown() == {"1.0.0": "private", "1.1.0": "everyone"}


@BACKENDS
async def test_a_version_published_during_a_visibility_change_is_not_missed(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages import releases as release_module
    from tests.unit.instance_package_fixtures import notes_release

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        package_id = "local.alice.later"
        record, _ = await write_artifact_document(
            session_factory=env.factory,
            artifact_store=env.store,
            actor=ContentActor(OWNER, None, None, None, human=True),
            content=notes_release(tmp_path, "1.0.0", package_id=package_id),
            filename="later.cognispkg",
            mime_type="application/zip",
            kind="file",
            purpose="user_artifact",
        )
        await service(env).store.publish(OWNER, record.artifact_id, "private", [])
        locking = release_module.lock_package
        published: list[bool] = []

        async def publish_first(db: Any, locked: str) -> None:
            # A version that adopts is published while the change waits for the fence.
            if not published:
                published.append(True)
                await personal_release(
                    env, [("rich_document", app.document)], name="later", version="1.1.0", get=False
                )
            await locking(db, locked)

        monkeypatch.setattr(release_module, "lock_package", publish_first)
        assert await refusal(
            service(env).store.set_visibility(OWNER, package_id, "everyone", [])
        ) == (422, "invalid_visibility")
        async with env.factory() as db:
            shown = {
                str(version): str(visibility)
                for version, visibility in await db.execute(
                    sa.select(PackageVersionRow.version, PackageVersionRow.visibility).where(
                        PackageVersionRow.package_id == package_id
                    )
                )
            }
        assert shown == {"1.0.0": "private", "1.1.0": "private"}


@BACKENDS
async def test_a_release_shared_while_apply_runs_adopts_nothing(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.applier import Applier

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        made = await make(env, app.document)
        checked = Applier.stale_operations

        async def then_shared(self: Any, *args: Any, **kwargs: Any) -> Any:
            # After the claim checked the release, before any adoption is recorded.
            stale = await checked(self, *args, **kwargs)
            async with env.factory() as db:
                await db.execute(
                    sa.update(PackageVersionRow)
                    .where(PackageVersionRow.package_id == made.package_id)
                    .values(visibility="everyone")
                )
                await db.commit()
            return stale

        monkeypatch.setattr(Applier, "stale_operations", then_shared)
        result = await apply(env, made.plan)

        assert result.status == "failed"
        assert [
            item.error_code for item in result.operation_results if item.status == "failed"
        ] == ["changed_since_review"]
        assert await ledger_rows(env) == []


@BACKENDS
async def test_an_app_adopts_only_from_its_own_project(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.service import PackageService
    from tests.unit.test_project_apps import PROJECT, seed_project

    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        app = await legacy_app(env)
        project_data = await write_file(env, b"{}", "shared.json", project_id=PROJECT)
        project_schedule = await schedule(env, app.notes, "Project notes", project_id=PROJECT)
        # A personal app never takes in what belongs to a project.
        for kind, ref in (("data_artifact", project_data), ("schedule", project_schedule)):
            package_id = await personal_release(
                env, [("rich_document", app.document), (kind, ref)], name=kind.replace("_", "-")
            )
            assert await refusal(plan_adopting(env, package_id)) == (422, "adopt_invalid"), kind
        # A project document becomes a project app with the project's data, and the
        # owner's personal file it also reads.
        payload = {
            **coffee_document(project_data),
            "title": "Team coffee",
            "data_sources": {
                "coffee": {"artifact": project_data},
                "mine": {"artifact": app.data},
            },
        }
        document = await publish_document(env, payload, "3", project_id=PROJECT)
        preview = await preview_app(service(env), OWNER, document)
        assert preview.project_id == PROJECT
        # The owner's own refresh workflow and schedule keep the personal file current.
        assert [(item.kind, item.id) for item in preview.adopts] == [
            ("rich_document", document),
            ("data_artifact", project_data),
            ("data_artifact", app.data),
            ("workflow", app.restock),
            ("schedule", app.restock_schedule),
        ]
        # The project's own schedule only mentions the file: adopted when named.
        assert project_schedule in {item.id for item in preview.optional}
        made = await make(env, document, include=[project_schedule])
        assert made.plan.project_id == PROJECT
        applied = await apply(env, made.plan)
        assert applied.status == "applied"
        configuration_id = str(applied.configuration_id)

        # A project member sees the app and its project document and data, never the
        # owner's personal file or any workflow or schedule (their names or IDs).
        detail = await service(env).get_configuration(OTHER, configuration_id)
        assert {(item.kind, item.resource_id) for item in detail.resources} == {
            ("rich_document", document),
            ("data_artifact", project_data),
        }
        (listed,) = await service(env).read_configurations(OTHER, PROJECT)
        assert listed.entry is not None and listed.entry.id == document
        mine = await service(env).get_configuration(OWNER, configuration_id)
        assert {(item.kind, item.resource_id) for item in mine.resources} == {
            (item.kind, item.id) for item in preview.adopts
        } | {("schedule", project_schedule)}
        # What the member may read is the Library's rule, not the project's: once the owner
        # shares the personal file with them, they see it in the app too.
        from cognis.core.document_people import PersonGrantRequest, set_person

        async with env.factory() as db:
            await set_person(
                db,
                OWNER,
                "artifact",
                app.data,
                PersonGrantRequest(principal_email=OTHER, expected_version=0),
            )
            await db.commit()
        detail = await service(env).get_configuration(OTHER, configuration_id)
        assert ("data_artifact", app.data, "coffee.json") in {
            (item.kind, item.resource_id, item.title) for item in detail.resources
        }

        # The share is revoked and the file renamed while the member's read runs: the name
        # shown is the one of the revision they were found to read.
        titles = PackageService._resource_titles

        async def then_renamed(self: Any, *args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(PackageService, "_resource_titles", titles)
            async with env.factory() as db:
                await set_person(
                    db,
                    OWNER,
                    "artifact",
                    app.data,
                    PersonGrantRequest(principal_email=OTHER, expected_version=1, revoked=True),
                )
            await write_artifact_document(
                session_factory=env.factory,
                artifact_store=env.store,
                actor=ContentActor(OWNER, ATLAS, None, None, human=False),
                content=b'{"bags": [1]}',
                filename="salary-review.json",
                mime_type="application/json",
                kind="file",
                purpose="user_artifact",
                supersedes=app.data,
            )
            return await titles(self, *args, **kwargs)

        monkeypatch.setattr(PackageService, "_resource_titles", then_renamed)
        detail = await service(env).get_configuration(OTHER, configuration_id)
        assert "salary-review.json" not in {item.title for item in detail.resources}
        assert ("data_artifact", app.data, "coffee.json") in {
            (item.kind, item.resource_id, item.title) for item in detail.resources
        }
        # Read again, the file is no longer theirs to see.
        detail = await service(env).get_configuration(OTHER, configuration_id)
        assert app.data not in {item.resource_id for item in detail.resources}


@BACKENDS
async def test_a_project_app_is_made_only_from_a_document_the_project_opens(
    tmp_path: Path, backend: str
) -> None:
    from cognis.store.models import Conversation, ManagedConversationLink
    from tests.unit.test_project_apps import PROJECT, seed_project

    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        app = await legacy_app(env)
        document = await publish_document(
            env, {**coffee_document(app.data), "title": "Board notes"}, "6", project_id=PROJECT
        )
        # The document is a managed conversation's own output: its project's members
        # can't open it, so its name must not become the name of an app they see.
        async with env.factory() as db:
            db.add_all(
                [
                    Conversation(
                        conversation_id="conv_controller",
                        user_email=OWNER,
                        agent_id=ATLAS,
                        context_type="web",
                    ),
                    Conversation(
                        conversation_id="conv_managed",
                        user_email=OWNER,
                        agent_id=ATLAS,
                        context_type="agent_work",
                    ),
                ]
            )
            await db.flush()
            db.add(
                ManagedConversationLink(
                    link_id="mconv_board",
                    user_email=OWNER,
                    controller_agent_id=ATLAS,
                    controller_conversation_id="conv_controller",
                    target_agent_id=ATLAS,
                    target_conversation_id="conv_managed",
                    conversation_state="open",
                    turn_state="idle",
                    notify_on_completion=False,
                )
            )
            await db.execute(
                sa.update(DeliverableRow)
                .where(DeliverableRow.deliverable_id == document)
                .values(conversation_id="conv_managed")
            )
            await db.commit()

        assert await refusal(preview_app(service(env), OWNER, document)) == (422, "adopt_invalid")
        assert await refusal(make(env, document)) == (422, "adopt_invalid")
        async with env.factory() as db:
            assert not list(
                await db.scalars(
                    sa.select(PackageVersionRow.package_id).where(
                        PackageVersionRow.source == "instance"
                    )
                )
            )


@BACKENDS
async def test_an_adopted_key_stays_what_it_is(tmp_path: Path, backend: str) -> None:
    from tests.unit.instance_package_fixtures import _ledger_resource

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        package_id = await personal_release(
            env, [("rich_document", app.document), ("data_artifact", app.data)], name="keys"
        )
        applied = await apply(env, await plan_adopting(env, package_id))
        assert applied.status == "applied"
        configuration_id = str(applied.configuration_id)
        other = await write_file(env, b"{}", "other.json")
        before = await state(env, app)

        # The next version makes a data file of its own under the adopted file's key: the
        # adopted file is never rendered over, deleted or hidden by the app.
        managed = {**_ledger_resource(), "key": "item1"}
        await personal_release(
            env, [("rich_document", app.document)], name="keys", version="1.0.1", managed=[managed]
        )
        assert await refusal(plan_adopting(env, package_id, configuration_id=configuration_id)) == (
            422,
            "adopt_invalid",
        )
        # Nor does another of the owner's files take the key over unlisted.
        await personal_release(
            env,
            [("rich_document", app.document), ("data_artifact", other)],
            name="keys",
            version="1.0.2",
        )
        assert await refusal(plan_adopting(env, package_id, configuration_id=configuration_id)) == (
            422,
            "adopt_invalid",
        )
        assert await state(env, app) == before
        assert await ledger(env, configuration_id) == {
            "document": ("rich_document", app.document, {"in_place": True}),
            "item1": ("data_artifact", app.data, {"in_place": True}),
        }


@BACKENDS
async def test_an_adopted_document_keeps_its_access_under_any_release(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.document_people import PersonGrantRequest, set_person
    from cognis.core.packages.privacy import public_ref_allowed
    from cognis.store.document_people import person_may_read_document

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        async with env.factory() as db:
            await set_person(
                db,
                OWNER,
                "deliverable",
                app.document,
                PersonGrantRequest(principal_email=OTHER, expected_version=0),
            )
            await db.commit()
        made = await make(env, app.document)
        assert (await apply(env, made.plan)).status == "applied"
        # The setup pinned to a release that keeps its documents to its owner, as a
        # setup half way through an upgrade from one can be.
        async with env.factory() as db:
            release = await db.get(PackageVersionRow, (made.package_id, made.version))
            assert release is not None
            release.manifest = {
                **release.manifest,
                "app": {**release.manifest["app"], "personal_only": True},
            }
            await db.commit()

        async with env.factory() as db:
            document = await db.get(DeliverableRow, app.document)
            assert document is not None
            # The person it was shared with still reads it; links can still be made.
            assert await person_may_read_document(db, document, OTHER)
            assert await public_ref_allowed(db, app.document)
            assert await public_ref_allowed(db, app.data)


@pytest.mark.parametrize("backend", ["postgres"])
async def test_binding_a_workflow_to_a_project_waits_for_its_adoption(
    tmp_path: Path, backend: str
) -> None:
    """Only PostgreSQL holds row locks; SQLite serializes every write anyway."""
    import asyncio

    from cognis.core.packages.adoption import adoptable
    from cognis.store.queries import attach_project_workflow
    from tests.unit.test_project_apps import PROJECT, seed_project

    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        app = await legacy_app(env)

        async def bind() -> None:
            async with env.factory() as db:
                await attach_project_workflow(db, PROJECT, app.restock)
                await db.commit()

        async with env.factory() as db:
            # Apply holds the workflow while it checks it and records the adoption.
            found = await adoptable(
                db, OWNER, "workflow", app.restock, project_id=None, configuration_id="", lock=True
            )
            assert found.projects == frozenset()
            binding = asyncio.create_task(bind())
            await asyncio.sleep(0.5)
            assert not binding.done()
            await db.commit()
        await asyncio.wait_for(binding, timeout=5)


@BACKENDS
async def test_a_link_to_a_personal_app_previews_nothing(tmp_path: Path, backend: str) -> None:
    from cognis.core.link_previews import document_page_head

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        made = await make(env, app.document)
        assert (await apply(env, made.plan)).status == "applied"

        # Its name is the document's title: a logged-out visitor gets the plain page.
        head = await document_page_head(
            env.factory, service(env), f"/d/{app.document}", "https://cognis.example.org"
        )
        assert head is None


async def ledger_rows(env: PackageEnv) -> list[str]:
    async with env.factory() as db:
        return list(await db.scalars(sa.select(PackageLedgerRow.resource_id)))


@BACKENDS
async def test_apply_checks_ownership_again(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.content_lifecycle import ContentLifecycleService, LifecycleActor
    from cognis.core.packages.applier import Applier

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)

        async def give_away(schedule_id: str) -> None:
            async with env.factory() as db:
                await db.execute(
                    sa.update(Schedule)
                    .where(Schedule.schedule_id == schedule_id)
                    .values(created_by=OTHER)
                )
                await db.commit()

        # Changed between the review and apply: the plan is stale and nothing is adopted.
        made = await make(env, app.document)
        await give_away(app.restock_schedule)
        assert await refusal(apply(env, made.plan)) == (409, "plan_stale")
        assert await ledger_rows(env) == []

        # Changed after apply checked the plan, before the object is recorded: the
        # operation fails under the object's lock and records nothing of it.
        own = await schedule(env, app.restock, "Second coffee")
        made = await make(env, app.document)
        assert own in {op.resource_id for op in made.plan.operations}
        checked = Applier.stale_operations

        async def then_given_away(self: Any, *args: Any, **kwargs: Any) -> Any:
            stale = await checked(self, *args, **kwargs)
            await give_away(own)
            return stale

        monkeypatch.setattr(Applier, "stale_operations", then_given_away)
        result = await apply(env, made.plan)
        monkeypatch.setattr(Applier, "stale_operations", checked)
        assert result.status == "failed"
        failed = [
            (made.plan.operations[item.index].resource_id, item.error_code)
            for item in result.operation_results
            if item.status == "failed"
        ]
        assert failed == [(own, "changed_since_review")]
        assert own not in await ledger_rows(env)

        # In Trash before apply: stale, nothing adopted.
        document = await publish_document(env, coffee_document(app.data), "4")
        planned = await make(env, document)
        await ContentLifecycleService(session_factory=env.factory, artifact_store=env.store).trash(
            LifecycleActor(kind="person", email=OWNER), "deliverable", document
        )
        assert await refusal(apply(env, planned.plan)) == (409, "plan_stale")
        assert document not in await ledger_rows(env)


@BACKENDS
async def test_apply_adopts_only_what_the_release_names(tmp_path: Path, backend: str) -> None:
    from cognis.core.packages.planner import canonical_hash
    from cognis.store.models import PackagePlanRow

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        made = await make(env, app.document)
        # A plan adopting another of the owner's schedules than the release names, as a
        # planner bug could make it: apply refuses it before reading or writing anything.
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, made.plan.plan_id)
            assert row is not None
            operations = [dict(op) for op in row.operations]
            index = next(op["index"] for op in operations if op["kind"] == "schedule")
            operations[index] = {
                **operations[index],
                "resource_id": app.notes_schedule,
                "payload": {"adopt": app.notes_schedule},
            }
            row.operations = operations
            row.plan_hash = canonical_hash(
                {
                    "package_version": row.package_version,
                    "config": row.config,
                    "operations": operations,
                    "release_digest": row.release_digest,
                }
            )
            await db.commit()
            plan_hash = row.plan_hash
        with pytest.raises(PackageError) as caught:
            await service(env).apply_plan(OWNER, made.plan.plan_id, plan_hash)
        assert (caught.value.status, caught.value.code) == (422, "out_of_scope")
        assert await ledger_rows(env) == []


@BACKENDS
async def test_two_apps_cannot_adopt_the_same_object(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.applier import Applier

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        made = await make(env, app.document)
        other = await publish_document(env, {**coffee_document(app.data), "title": "Other"}, "5")
        package_id = await personal_release(
            env, [("rich_document", other), ("schedule", app.restock_schedule)], name="rival"
        )
        rival = await plan_adopting(env, package_id)
        checked = Applier.stale_operations
        applied: list[Any] = []

        async def first_the_app(self: Any, *args: Any, **kwargs: Any) -> Any:
            stale = await checked(self, *args, **kwargs)
            if not applied:
                monkeypatch.setattr(Applier, "stale_operations", checked)
                applied.append(await apply(env, made.plan))
            return stale

        # The rival passed its check; the app adopts the schedule before the rival records it.
        monkeypatch.setattr(Applier, "stale_operations", first_the_app)
        result = await apply(env, rival)
        assert applied[0].status == "applied"
        assert result.status == "failed"
        async with env.factory() as db:
            holders = list(
                await db.scalars(
                    sa.select(PackageLedgerRow.configuration_id).where(
                        PackageLedgerRow.resource_id == app.restock_schedule
                    )
                )
            )
        assert holders == [applied[0].configuration_id]
        # The failure the rival keeps names nothing: other project members may read it.
        (failed,) = [item for item in result.operation_results if item.status == "failed"]
        assert failed.error == "This changed since your review."
        # Planned again, the rival is refused outright.
        assert await refusal(plan_adopting(env, package_id)) == (422, "adopt_invalid")


@BACKENDS
async def test_an_agent_makes_and_removes_an_app_through_its_tools(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.test_package_tools import tools_for

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        before = await state(env, app)
        tools = tools_for(service(env))
        make_tool = tools["package_make_app"]

        # A task step may look, but getting an app is the owner's decision.
        shown = await make_tool({"document_id": app.document, "preview": True}, TASK_STEP)
        assert [item["id"] for item in shown["optional"]] == [
            app.notes,
            app.notes_schedule,
            app.watch_schedule,
        ]
        refused = await make_tool({"document_id": app.document}, TASK_STEP)
        assert refused["error"] == "consent_required"
        # Wrong IDs in include are named back.
        wrong = await make_tool({"document_id": app.document, "include": [app.restock]}, OWNER_CHAT)
        assert (wrong["error"], wrong["details"]) == ("invalid_request", {"unknown": [app.restock]})
        async with env.factory() as db:
            assert not list(
                await db.scalars(
                    sa.select(PackageVersionRow.package_id).where(
                        PackageVersionRow.source == "instance"
                    )
                )
            )

        made = await make_tool(
            {"document_id": app.document, "include": [app.notes_schedule]}, OWNER_CHAT
        )
        assert [(item["kind"], item["id"], item["title"]) for item in made["adopts"]] == [
            ("rich_document", app.document, "Káva"),
            ("data_artifact", app.data, "coffee.json"),
            ("workflow", app.restock, "Wf_Restock"),
            ("schedule", app.restock_schedule, "Daily coffee"),
            ("schedule", app.notes_schedule, "Coffee notes"),
        ]
        assert made["review"] == f"/apps/review/{made['plan_id']}"
        applied = await tools["package_apply"](
            {"plan_id": made["plan_id"], "plan_hash": made["plan_hash"]}, OWNER_CHAT
        )
        assert applied["status"] == "applied", applied
        configuration_id = applied["configuration_id"]
        assert await state(env, app) == before

        # Made again, it is the same app's next version, from the next source revision.
        again = await make_tool({"document_id": app.document}, OWNER_CHAT)
        assert (again["package_id"], again["version"], again["configuration_id"]) == (
            "local.alice.kava",
            "1.0.1",
            configuration_id,
        )
        async with env.factory() as db:
            first = await db.get(ArtifactRecordRow, made["source_artifact_id"])
            second = await db.get(ArtifactRecordRow, again["source_artifact_id"])
        assert first is not None and second is not None
        assert second.lineage_id == (first.lineage_id or first.artifact_id)
        # Without the notes schedule, the new version lets it go.
        changed = {
            (op["kind"], op["action"])
            for op in again["plan"]["operations"]
            if op["action"] != "noop"
        }
        assert changed == {("schedule", "kept")}
        await tools["package_discard"]({"plan_id": again["plan_id"]}, OWNER_CHAT)

        removal = await tools["package_plan"](
            {
                "package_id": "local.alice.kava",
                "action": "remove",
                "configuration_id": configuration_id,
            },
            OWNER_CHAT,
        )
        removed = await tools["package_apply"](
            {"plan_id": removal["plan_id"], "plan_hash": removal["plan_hash"]}, OWNER_CHAT
        )
        assert removed["status"] == "applied"
        uninstalled = await tools["package_uninstall"](
            {"package_id": "local.alice.kava"}, OWNER_CHAT
        )
        assert "error" not in uninstalled, uninstalled
        assert await ledger_rows(env) == []
        assert await state(env, app) == before
