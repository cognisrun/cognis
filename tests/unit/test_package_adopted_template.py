"""An app made from a document changes that document through its template.

The app's source keeps the adopted document's payload as a template; a release with an
edited template updates the same document, as its next revision, through the plan its
owner applies. A document changed outside the app is never replaced unasked, apps made
before templates take theirs with a release that changes nothing, and nothing but the
app's applier writes the document. Every test runs on SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import copy
import json
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from PIL import Image

from cognis.api.package_models import PackagePlanRequest, PackageReleaseRequest
from cognis.core.artifact_revisions import ContentActor, write_artifact_document
from cognis.core.deliverable_writes import publish_human_rich_document
from cognis.core.packages.applier import Applier
from cognis.core.packages.sources import archive_files, release_package
from cognis.core.rich_data import RichDataService
from cognis.models.deliverable import DeliverableRevisionError
from cognis.store.models import ArtifactRecordRow, DeliverableRow, PackageLedgerRow
from tests.unit.package_env import (
    ATLAS,
    OWNER,
    PackageEnv,
    as_before_apps_owned_their_resources,
    package_env,
)
from tests.unit.test_package_instances import service
from tests.unit.test_package_make_app import (
    apply,
    coffee_document,
    make,
    personal_release,
    refusal,
    write_file,
)

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
APP = "local.alice.kava"
TEMPLATE = "documents/kava.rich.json"
BAGS = "SELECT len(bags) AS value FROM coffee"


def shelf(data: str) -> dict[str, Any]:
    """A document whose live data counts the bags in its data file."""
    document = coffee_document(data)
    document["blocks"] = [{"type": "metric", "label": "Bags", "value": {"query": BAGS}}]
    return document


async def publish(env: PackageEnv, payload: dict[str, Any], ident: str, **extra: Any) -> str:
    row = await publish_human_rich_document(
        session_factory=env.factory,
        artifact_store=env.store,
        owner_email=OWNER,
        execution_agent_id=ATLAS,
        payload=payload,
        deliverable_id="dlv_" + ident * 32,
        **extra,
    )
    return str(row.deliverable_id)


async def head_of(env: PackageEnv, lineage: str) -> DeliverableRow:
    from cognis.store.deliverable_storage import hydrate_deliverable_payload
    from cognis.store.queries import get_deliverable_lineage_head

    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, lineage)
    assert head is not None
    await hydrate_deliverable_payload(head, env.store)
    return head


async def revisions(env: PackageEnv, lineage: str) -> list[str]:
    async with env.factory() as db:
        return sorted(
            await db.scalars(
                sa.select(DeliverableRow.deliverable_id).where(
                    sa.or_(
                        DeliverableRow.lineage_id == lineage,
                        DeliverableRow.deliverable_id == lineage,
                    )
                )
            )
        )


async def ledger_row(env: PackageEnv, configuration_id: str) -> PackageLedgerRow:
    async with env.factory() as db:
        row = await db.get(PackageLedgerRow, (configuration_id, "document"))
    assert row is not None
    return row


async def source_of(env: PackageEnv, artifact_id: str) -> dict[str, bytes]:
    async with env.factory() as db:
        record = await db.get(ArtifactRecordRow, artifact_id)
    assert record is not None
    data, _ = await env.store.async_load(record.namespace, record.object_id, record.filename)
    return archive_files(data)


async def bags(env: PackageEnv, lineage: str) -> Any:
    """What the document's live data shows now: the count of bags in its data file."""
    head = await head_of(env, lineage)
    service = RichDataService(env.factory, env.store, env.runtime)
    try:
        shown = await service.evaluate(head, {}, strict=True)
    finally:
        await service.close()
    return shown.model_dump()["blocks"]["$.blocks[0]"]["fields"]["value"]


async def made_app(env: PackageEnv, *, picture: str | None = None) -> tuple[str, str, str]:
    """A document with its data (and a custom view showing ``picture``), made into an app
    and applied: the document's lineage, the setup and the app's source file."""
    data = await write_file(env, b'{"bags": [250, 500]}', "coffee.json")
    payload = shelf(data)
    if picture is not None:
        payload["blocks"].append(
            {"type": "custom", "title": "Shelf", "source": "<p>x</p>", "assets": {"bean": picture}}
        )
    document = await publish(
        env, payload, "1", own_files=frozenset({picture} if picture else set())
    )
    made = await make(env, document)
    result = await apply(env, made.plan)
    assert result.status == "applied", result
    return document, str(result.configuration_id), made.source_artifact_id


async def release(env: PackageEnv, files: dict[str, str | None]) -> Any:
    released = await release_package(
        service(env), OWNER, PackageReleaseRequest(package_id=APP, files=files)
    )
    (planned,) = released.plans
    assert planned.plan is not None, planned
    return planned.plan


def operations(plan: Any) -> dict[str, tuple[str, str | None]]:
    return {op.resource_key: (op.action, op.detail) for op in plan.operations}


@BACKENDS
async def test_making_an_app_keeps_its_document_as_the_template(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        document, configuration_id, source = await made_app(env)

        files = await source_of(env, source)
        manifest = json.loads(files["cognis-package.json"])
        assert manifest["resources"][0] == {
            "key": "document",
            "kind": "rich_document",
            "adopt": document,
            "template": TEMPLATE,
        }
        head = await head_of(env, document)
        stored = {name: value for name, value in head.rich_payload.items()}
        stored.pop("media_manifest", None)
        assert json.loads(files[TEMPLATE]) == stored
        # Adopting wrote nothing to the document and recorded the revision it adopted.
        assert await revisions(env, document) == [head.deliverable_id]
        recorded = await ledger_row(env, configuration_id)
        assert (recorded.detail, recorded.observed_revision) == (
            {"in_place": True},
            head.deliverable_id,
        )
        # A new version made from the unchanged document plans no change to it.
        again = await make(env, document)
        assert operations(again.plan)["document"] == ("noop", "in_place")


@BACKENDS
async def test_a_changed_template_updates_the_same_document_and_its_live_data(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        document, configuration_id, source = await made_app(env)
        first = (await head_of(env, document)).deliverable_id
        template = json.loads((await source_of(env, source))[TEMPLATE])
        edited = copy.deepcopy(template)
        edited["blocks"][0]["label"] = "Bags on the shelf"

        plan = await release(env, {TEMPLATE: json.dumps(edited, ensure_ascii=False)})

        # Only the document changes; its data stays adopted as it is.
        (update,) = [op for op in plan.operations if op.action != "noop"]
        assert (update.resource_key, update.action, update.detail) == ("document", "update", None)
        assert update.resource_id == document
        assert [(entry.path, entry.from_, entry.to) for entry in update.diff or []] == [
            ("/blocks/0/label", "Bags", "Bags on the shelf")
        ]
        assert plan.warnings == []
        # Planned, not applied.
        assert await revisions(env, document) == [first]

        result = await apply(env, plan)

        assert result.status == "applied", result
        head = await head_of(env, document)
        # The next revision of the same document: same lineage, superseding the old head.
        assert (head.lineage_id, head.supersedes_deliverable_id) == (document, first)
        assert sorted(await revisions(env, document)) == sorted([first, head.deliverable_id])
        assert head.rich_payload["blocks"][0]["label"] == "Bags on the shelf"
        # Still the app's adopted document, its live data read as before.
        recorded = await ledger_row(env, configuration_id)
        assert (recorded.detail, recorded.observed_revision) == (
            {"in_place": True},
            head.deliverable_id,
        )
        assert await bags(env, document) == 2
        assert await service(env).entry_configuration_id(OWNER, document) == configuration_id
        # Planning the same version again changes nothing.
        again = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=APP, action="configure", config={}, configuration_id=configuration_id
            ),
        )
        assert {op.action for op in again.operations} == {"noop"}


@BACKENDS
async def test_a_template_may_declare_a_chat_but_not_one_that_revises_the_document(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        document, _configuration_id, source = await made_app(env)
        first = (await head_of(env, document)).deliverable_id
        template = json.loads((await source_of(env, source))[TEMPLATE])
        chat = {"greeting": "Ask about the shelf."}

        revising = {**template, "chat": {**chat, "allow_revisions": True}}
        released = await release_package(
            service(env),
            OWNER,
            PackageReleaseRequest(package_id=APP, files={TEMPLATE: json.dumps(revising)}),
        )
        assert [(plan.plan, plan.error) for plan in released.plans] == [
            (None, "invalid_manifest_value")
        ]
        assert await revisions(env, document) == [first]

        plan = await release(env, {TEMPLATE: json.dumps({**template, "chat": chat})})
        assert (await apply(env, plan)).status == "applied"
        head = await head_of(env, document)
        assert head.rich_payload["chat"]["greeting"] == "Ask about the shelf."
        assert head.render_metadata["chat_step_profile"] == "system:document-chat"
        # A later release changes the document that has a chat like any other.
        template = json.loads((await source_of(env, source))[TEMPLATE])
        template["title"] = "The shelf"
        assert (await apply(env, await release(env, {TEMPLATE: json.dumps(template)}))).status == (
            "applied"
        )
        assert (await head_of(env, document)).title == "The shelf"


@BACKENDS
async def test_a_document_changed_outside_the_app_is_replaced_only_when_the_owner_applies(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        document, configuration_id, source = await made_app(env)
        first = await head_of(env, document)
        local = copy.deepcopy(first.rich_payload)
        local.pop("media_manifest", None)
        local["blocks"][0]["label"] = "Edited by hand"
        with as_before_apps_owned_their_resources():
            changed = await publish(env, local, "2", supersedes=first.deliverable_id)

        # A release that leaves the template as it was leaves the document alone.
        unchanged = await release(env, {"README.md": "# Káva\n\nNotes.\n"})
        assert operations(unchanged)["document"] == ("noop", "in_place")
        assert (await apply(env, unchanged)).status == "applied"
        assert (await head_of(env, document)).deliverable_id == changed

        template = json.loads((await source_of(env, source))[TEMPLATE])
        template["title"] = "Káva doma"
        plan = await release(env, {TEMPLATE: json.dumps(template, ensure_ascii=False)})

        # The plan says the document changed outside the app, and what applying replaces.
        assert operations(plan)["document"] == ("update", "changed_locally")
        (update,) = [op for op in plan.operations if op.resource_key == "document"]
        assert sorted((entry.path, entry.from_, entry.to) for entry in update.diff or []) == [
            ("/blocks/0/label", "Edited by hand", "Bags"),
            ("/title", "Káva", "Káva doma"),
        ]
        assert len(plan.warnings) == 1 and "changed outside the app" in plan.warnings[0]
        assert (await head_of(env, document)).deliverable_id == changed

        # Changed again after the review: applying replaces nothing.
        newer = copy.deepcopy(local)
        newer["blocks"][0]["label"] = "Edited again"
        with as_before_apps_owned_their_resources():
            latest = await publish(env, newer, "3", supersedes=changed)
        assert await refusal(apply(env, plan)) == (409, "plan_stale")
        assert (await head_of(env, document)).deliverable_id == latest

        # Reviewed again and applied: the app's version replaces the change.
        replan = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=APP, action="configure", config={}, configuration_id=configuration_id
            ),
        )
        assert operations(replan)["document"] == ("update", "changed_locally")
        assert (await apply(env, replan)).status == "applied"
        head = await head_of(env, document)
        assert (head.supersedes_deliverable_id, head.rich_payload["title"]) == (latest, "Káva doma")
        assert head.rich_payload["blocks"][0]["label"] == "Bags"


@BACKENDS
async def test_an_app_made_before_templates_takes_its_document_without_changing_it(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        data = await write_file(env, b'{"bags": [250]}', "coffee.json")
        document = await publish(env, shelf(data), "1")
        # Made as apps were before: the document adopted without a template.
        package_id = await personal_release(
            env, [("rich_document", document), ("data_artifact", data)], name="kava"
        )
        assert package_id == APP
        first = await service(env).create_plan(
            OWNER, PackagePlanRequest(package_id=APP, action="configure", config={})
        )
        result = await apply(env, first)
        assert result.status == "applied", result
        configuration_id = str(result.configuration_id)
        assert (await ledger_row(env, configuration_id)).observed_revision is None
        head = await head_of(env, document)

        # The one-time migration: the document as it is becomes the template.
        payload = {name: value for name, value in head.rich_payload.items()}
        payload.pop("media_manifest", None)
        exported, _ = await service(env).store.export(OWNER, APP, None)
        manifest = json.loads((await source_of(env, exported))["cognis-package.json"])
        manifest["resources"][0]["template"] = TEMPLATE
        migration = await release(
            env,
            {
                "cognis-package.json": json.dumps(manifest),
                TEMPLATE: json.dumps(payload, ensure_ascii=False),
            },
        )

        assert {op.action for op in migration.operations} == {"noop"}
        assert (await apply(env, migration)).status == "applied"
        assert await revisions(env, document) == [head.deliverable_id]
        assert (await ledger_row(env, configuration_id)).observed_revision == head.deliverable_id

        # From then on a change of the template is an update of exactly that change.
        payload["blocks"][0]["label"] = "Bags at home"
        change = await release(env, {TEMPLATE: json.dumps(payload, ensure_ascii=False)})
        (update,) = [op for op in change.operations if op.action != "noop"]
        assert (update.resource_key, update.action, update.detail) == ("document", "update", None)
        assert [(entry.path, entry.from_, entry.to) for entry in update.diff or []] == [
            ("/blocks/0/label", "Bags", "Bags at home")
        ]
        assert (await apply(env, change)).status == "applied"
        assert await bags(env, document) == 1


@BACKENDS
async def test_a_document_with_a_new_key_is_adopted_and_migrated_but_never_rewritten(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        data = await write_file(env, b'{"bags": [250]}', "coffee.json")
        payload = shelf(data)
        # Valid Rich content that looks like what apply fills in for created resources.
        payload["metadata"]["note"] = {"$new": "as written"}

        # Made into an app now: adopted as it is.
        made = await make(env, await publish(env, payload, "1"))
        assert (await apply(env, made.plan)).status == "applied"

        # Made as apps were before (no template), then migrated: nothing changes.
        other = await write_file(env, b'{"bags": []}', "beans.json")
        legacy = await publish(
            env, {**payload, "data_sources": {"coffee": {"artifact": other}}}, "2"
        )
        package_id = await personal_release(
            env, [("rich_document", legacy), ("data_artifact", other)], name="beans"
        )
        first = await service(env).create_plan(
            OWNER, PackagePlanRequest(package_id=package_id, action="configure", config={})
        )
        assert (await apply(env, first)).status == "applied"
        head = await head_of(env, legacy)
        template = {name: value for name, value in head.rich_payload.items()}
        template.pop("media_manifest", None)
        exported, _ = await service(env).store.export(OWNER, package_id, None)
        manifest = json.loads((await source_of(env, exported))["cognis-package.json"])
        manifest["resources"][0]["template"] = "documents/beans.rich.json"
        migrated = await release_package(
            service(env),
            OWNER,
            PackageReleaseRequest(
                package_id=package_id,
                files={
                    "cognis-package.json": json.dumps(manifest),
                    "documents/beans.rich.json": json.dumps(template, ensure_ascii=False),
                },
            ),
        )
        (planned,) = migrated.plans
        assert planned.plan is not None, planned
        assert {op.action for op in planned.plan.operations} == {"noop"}
        assert (await apply(env, planned.plan)).status == "applied"

        # A version that would write it is refused before anything is written.
        template["title"] = "Beans"
        changed = await release_package(
            service(env),
            OWNER,
            PackageReleaseRequest(
                package_id=package_id,
                files={"documents/beans.rich.json": json.dumps(template, ensure_ascii=False)},
            ),
        )
        (refused,) = changed.plans
        assert (refused.plan, refused.error) == (None, "invalid_manifest_value")
        assert await revisions(env, legacy) == [head.deliverable_id]


@BACKENDS
async def test_only_the_apps_applier_writes_its_document(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        document, _, source = await made_app(env)
        head = await head_of(env, document)
        payload = json.loads((await source_of(env, source))[TEMPLATE])
        payload["title"] = "Written past the app"

        with pytest.raises(DeliverableRevisionError) as refused:
            await publish(env, payload, "2", supersedes=head.deliverable_id)

        assert refused.value.code == "resource_owned_by_app"
        assert str(refused.value) == (
            "This belongs to app Káva. Change the app instead: export its source, edit it "
            "(a document's template is in documents/), and release a new version for its "
            "owner to approve."
        )
        assert await revisions(env, document) == [head.deliverable_id]


@BACKENDS
async def test_a_picture_the_document_shows_stays_through_an_update(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        image = BytesIO()
        Image.new("RGB", (16, 16), (90, 60, 30)).save(image, format="PNG")
        record, _ = await write_artifact_document(
            session_factory=env.factory,
            artifact_store=env.store,
            actor=ContentActor(OWNER, None, None, None, human=True),
            content=image.getvalue(),
            filename="bean.png",
            mime_type="image/png",
            kind="image",
            purpose="user_artifact",
        )
        document, _, source = await made_app(env, picture=record.artifact_id)
        template = json.loads((await source_of(env, source))[TEMPLATE])
        template["title"] = "Káva doma"

        result = await apply(
            env, await release(env, {TEMPLATE: json.dumps(template, ensure_ascii=False)})
        )

        assert result.status == "applied", result
        head = await head_of(env, document)
        assert head.rich_payload["title"] == "Káva doma"
        assert head.rich_payload["blocks"][1]["assets"] == {"bean": record.artifact_id}


@BACKENDS
async def test_a_template_showing_another_file_is_refused_when_planned(
    tmp_path: Path, backend: str
) -> None:
    """Apply lets an adopted document show only the files its reviewed head shows and the
    app's own pictures. A template naming any other file of the owner's (which the owner's
    agents could publish in a draft) is refused when planned, not after review."""
    async with package_env(tmp_path, backend) as env:
        pictures = []
        for color in ((90, 60, 30), (30, 60, 90)):
            image = BytesIO()
            Image.new("RGB", (16, 16), color).save(image, format="PNG")
            record, _ = await write_artifact_document(
                session_factory=env.factory,
                artifact_store=env.store,
                actor=ContentActor(OWNER, None, None, None, human=True),
                content=image.getvalue(),
                filename="bean.png",
                mime_type="image/png",
                kind="image",
                purpose="user_artifact",
            )
            pictures.append(record.artifact_id)
        document, _, source = await made_app(env, picture=pictures[0])
        first = (await head_of(env, document)).deliverable_id
        template = json.loads((await source_of(env, source))[TEMPLATE])
        template["blocks"][1]["assets"]["roast"] = pictures[1]

        released = await release_package(
            service(env),
            OWNER,
            PackageReleaseRequest(
                package_id=APP, files={TEMPLATE: json.dumps(template, ensure_ascii=False)}
            ),
        )

        (planned,) = released.plans
        assert (planned.plan, planned.error) == (None, "invalid_manifest_value")
        assert planned.message is not None and "images/" in planned.message
        assert await revisions(env, document) == [first]


@BACKENDS
async def test_an_update_cut_off_after_its_revision_is_recorded_by_recovery(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        document, configuration_id, source = await made_app(env)
        template = json.loads((await source_of(env, source))[TEMPLATE])
        template["title"] = "Káva doma"
        plan = await release(env, {TEMPLATE: json.dumps(template, ensure_ascii=False)})
        original = Applier._apply

        async def written_then_lost(self: Applier, op: dict[str, Any]) -> Any:
            outcome = await original(self, op)
            if op["resource_key"] == "document":
                # The controller dies after the revision committed, before its ledger row.
                await service(env).recover(dead_owners={"controller:t"})
            return outcome

        monkeypatch.setattr(Applier, "_apply", written_then_lost)
        assert (await apply(env, plan)).status == "interrupted"
        monkeypatch.undo()

        head = await head_of(env, document)
        assert head.rich_payload["title"] == "Káva doma"
        # Recovery recorded the revision the app wrote, so it is not taken for a change
        # made outside the app.
        recorded = await ledger_row(env, configuration_id)
        assert (recorded.detail, recorded.observed_revision) == (
            {"in_place": True},
            head.deliverable_id,
        )
        again = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=APP, action="configure", config={}, configuration_id=configuration_id
            ),
        )
        assert operations(again)["document"] == ("noop", "in_place")
