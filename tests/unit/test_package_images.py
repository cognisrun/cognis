"""Package images: pictures a package ships for its documents and its app icon.

Setup saves each declared image as a file of the owner and resolves ``pkg:<name>`` media
references in templates to that file's exact revision. Runs on SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from PIL import Image, ImageFile

from cognis.api.package_models import PackagePlanRequest
from cognis.core.content_lifecycle import ContentInUseError
from cognis.core.deliverable_media import resolve_deliverable_media
from cognis.core.packages import releases
from cognis.core.packages.planner import resolve_package_images
from cognis.core.packages.validate import validate_archive
from cognis.models.deliverable import RichPayloadValidationError
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import ArtifactRecordRow, PackageLedgerRow
from cognis.store.queries import get_deliverable_lineage_head
from tests.unit.content_trash_env import person
from tests.unit.instance_package_fixtures import PACKAGE_ID, notes_release
from tests.unit.package_env import ATLAS, OWNER, PackageEnv, package_env
from tests.unit.test_package_instances import apply, configure, get, lifecycle, publish, service


def BACKENDS(test: Any) -> Any:  # noqa: N802 - reads like the other package tests
    """An async test on both databases."""
    return pytest.mark.asyncio(pytest.mark.parametrize("backend", ["sqlite", "postgres"])(test))


ICON_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><circle cx="4" cy="4" r="3"/></svg>'
)
HERO_BLOCK = {"type": "figure", "media": {"ref": "pkg:hero", "alt": "A V60 dripper"}}


@pytest.fixture(autouse=True)
def _cold_release_cache() -> None:
    releases._cache.clear()


def png(color: str = "red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (6, 4), color).save(out, format="PNG")
    return out.getvalue()


def webp() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (6, 4), "blue").save(out, format="WEBP")
    return out.getvalue()


def release(tmp_path: Path, version: str = "1.0.0", **package: Any) -> bytes:
    package.setdefault("images", {"hero": ("hero.png", png()), "mark": ("mark.svg", ICON_SVG)})
    package.setdefault("app_icon", "mark")
    package.setdefault("blocks", [HERO_BLOCK])
    return notes_release(tmp_path, version, skill=False, config_actions=True, **package)


def errors(data: bytes) -> list[str]:
    return [f"{issue.path}: {issue.message}" for issue in validate_archive(data).errors]


# -- validation -------------------------------------------------------------------------


def test_a_release_with_images_and_an_svg_icon_validates(tmp_path: Path) -> None:
    assert errors(release(tmp_path)) == []


def test_an_image_is_checked_by_its_content_not_its_name(tmp_path: Path) -> None:
    # A WebP saved as .png is still a picture; markup saved as .png is not.
    assert (
        errors(release(tmp_path / "a", images={"hero": ("hero.png", webp())}, app_icon=None)) == []
    )
    found = errors(
        release(tmp_path / "b", images={"hero": ("hero.png", b"<html>hi</html>")}, app_icon=None)
    )
    assert any(
        "images/hero.png" in item and "not a complete PNG, JPEG or WebP" in item for item in found
    )


def test_an_svg_is_only_the_app_icon(tmp_path: Path) -> None:
    found = errors(release(tmp_path, images={"hero": ("hero.svg", ICON_SVG)}, app_icon=None))
    assert any("images/hero.svg" in item for item in found), found
    # The SVG icon cannot be shown in a document either.
    shown = errors(
        release(
            tmp_path / "b",
            blocks=[{"type": "figure", "media": {"ref": "pkg:mark", "alt": "Mark"}}],
        )
    )
    assert any("only the header icon" in item for item in shown), shown
    # Also when the JSON spells the name with escapes.
    release(
        tmp_path / "c",
        blocks=[{"type": "custom", "title": "V", "source": "<p></p>", "assets": {"a": "X"}}],
    )
    template = tmp_path / "c" / f"{PACKAGE_ID}-1.0.0" / "documents" / "notes.json"
    template.write_text(template.read_text().replace('"X"', '"pkg:m\\u0061rk"'))
    from cognis.packages.__main__ import _pack_dir

    escaped = errors(_pack_dir(template.parent.parent))
    assert any("only the header icon" in item for item in escaped), escaped


def test_the_app_icon_needs_a_usable_accessible_name(tmp_path: Path) -> None:
    from cognis.packages.__main__ import _pack_dir

    release(tmp_path)
    source = tmp_path / f"{PACKAGE_ID}-1.0.0"
    manifest = json.loads((source / "cognis-package.json").read_text())
    for alt, name in ((" ", " "), ("x" * 65, "Notes")):
        manifest["name"] = name
        next(image for image in manifest["images"] if image["name"] == "mark")["alt"] = alt
        (source / "cognis-package.json").write_text(json.dumps(manifest))
        found = errors(_pack_dir(source))
        assert any("1 to 64 characters" in item for item in found), (alt, found)


@pytest.mark.parametrize("load_truncated", [False, True])
def test_every_frame_of_an_animated_image_must_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load_truncated: bool
) -> None:
    # WeasyPrint sets this process-global flag; validation must not depend on it.
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", load_truncated)
    out = io.BytesIO()
    first, second = Image.new("RGB", (6, 4), "red"), Image.new("RGB", (6, 4), "blue")
    first.save(out, format="PNG", save_all=True, append_images=[second])
    animated = out.getvalue()
    animated_hero = {"hero": ("hero.png", animated)}
    assert errors(release(tmp_path / "a", images=animated_hero, app_icon=None)) == []
    # Corrupt the compressed data of the last frame (fdAT) only; frame one still decodes.
    at = animated.rindex(b"fdAT") + 12
    broken = animated[:at] + bytes(b ^ 0xFF for b in animated[at : at + 6]) + animated[at + 6 :]
    found = errors(release(tmp_path / "b", images={"hero": ("hero.png", broken)}, app_icon=None))
    assert any("not a complete PNG, JPEG or WebP" in item for item in found), found


@pytest.mark.parametrize("size", [(16_385, 1), (8_001, 8_001)], ids=["side", "pixels"])
def test_an_image_larger_than_rich_media_allows_is_refused(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    # Rich media publication refuses above 16384 px a side or 64 million pixels; the
    # release must not validate and then fail while setup saves it.
    out = io.BytesIO()
    Image.new("1", size).save(out, format="PNG", optimize=True)
    found = errors(release(tmp_path, images={"hero": ("hero.png", out.getvalue())}, app_icon=None))
    assert any("images/hero.png" in item or "'hero'" in item for item in found), found
    assert any(f"{size[0]}x{size[1]} px is larger" in item for item in found), found


def test_a_template_names_only_images_the_package_declares(tmp_path: Path) -> None:
    found = errors(
        release(tmp_path, blocks=[{"type": "figure", "media": {"ref": "pkg:other", "alt": "x"}}])
    )
    assert any("does not have: 'other'" in item for item in found), found


@pytest.mark.parametrize(
    "block",
    [
        {"type": "markdown", "content": "pkg:hero"},
        {"type": "figure", "media": {"ref": "pkg:hero", "alt": "pkg:hero"}},
        {"type": "figure", "media": {"ref": "pkg:hero", "source_url": "pkg:hero"}},
    ],
    ids=["text", "alt", "source_url"],
)
def test_a_package_image_reference_goes_only_in_a_media_reference(
    tmp_path: Path, block: dict[str, Any]
) -> None:
    found = errors(release(tmp_path, blocks=[HERO_BLOCK, block]))
    assert any("pkg: image references go only in media references" in item for item in found), found


def test_a_package_image_reference_in_an_action_argument_is_refused(tmp_path: Path) -> None:
    found = errors(
        release(
            tmp_path,
            rich={
                "actions": {
                    "record": {
                        "label": "Record",
                        "kind": "workflow",
                        "workflow_id": "notes",
                        "input": {"picture": "pkg:hero"},
                    }
                }
            },
        )
    )
    assert any("pkg: image references go only in media references" in item for item in found), found


def test_a_package_image_reference_in_a_patch_is_refused(tmp_path: Path) -> None:
    # Patches never resolve images, so a reference there would stay a dead string.
    def patched(caption: str, where: Path) -> list[str]:
        patch = {"op": "add", "path": "/blocks/1/caption", "value": caption}
        return errors(release(where, patches=[patch]))

    assert patched("A V60 at dawn", tmp_path / "plain") == []
    found = patched("pkg:hero", tmp_path / "ref")
    assert any("pkg: image references go only in media references" in item for item in found), found


def test_a_template_may_leave_to_its_patches_what_they_fill() -> None:
    # Pages and fields a patch fills are still missing or null in the template as written.
    hero = "art_" + "1" * 32
    figure = {"type": "figure", "media": {"ref": "pkg:hero"}}
    table = {"type": "data_table", "columns": None, "rows": None}
    document = {
        "pages": [
            {"id": "today", "title": "Today", "blocks": [table, figure]},
            {"id": "later", "title": "Later"},
        ]
    }
    resolved = resolve_package_images(document, {"hero": hero})
    assert resolved["pages"][0]["blocks"] == [table, {"type": "figure", "media": {"ref": hero}}]
    assert resolved["pages"][1] == {"id": "later", "title": "Later"}


def test_text_that_mentions_pkg_is_left_alone(tmp_path: Path) -> None:
    note = {"type": "markdown", "content": "Install with pkg:hero and more."}
    assert errors(release(tmp_path, blocks=[HERO_BLOCK, note])) == []


def test_every_media_position_resolves_a_package_image() -> None:
    hero, mark = "art_" + "1" * 32, "art_" + "2" * 32
    document = {
        "metadata": {"viewer_identity": {"icon": {"ref": "pkg:mark", "alt": "Mark"}}},
        "blocks": [
            {"type": "hero", "title": "T", "media": {"ref": "pkg:hero"}},
            {"type": "figure", "media": {"ref": "pkg:hero"}},
            {"type": "card_grid", "blocks": [{"type": "card", "media": {"ref": "pkg:hero"}}]},
            {
                "type": "custom",
                "media": {"ref": "pkg:hero"},
                "assets": {"stage": "pkg:hero"},
            },
            {
                "type": "gallery",
                "items": {"query": "SELECT 1"},
                "fallback_image": {"ref": "pkg:hero", "alt": "Cup"},
            },
        ],
    }
    resolved = resolve_package_images(document, {"hero": hero, "mark": mark}, header_only="mark")
    hero_block, figure, grid, custom, gallery = resolved["blocks"]
    assert resolved["metadata"]["viewer_identity"]["icon"]["ref"] == mark
    assert [hero_block["media"]["ref"], figure["media"]["ref"]] == [hero, hero]
    assert grid["blocks"][0]["media"]["ref"] == hero
    assert (custom["media"]["ref"], custom["assets"]) == (hero, {"stage": hero})
    assert gallery["fallback_image"] == {"ref": hero, "alt": "Cup"}


def test_an_image_outside_images_is_refused(tmp_path: Path) -> None:
    data = release(tmp_path)
    # Rewrite the manifest of the packed directory to point at a store media file.
    directory = tmp_path / f"{PACKAGE_ID}-1.0.0"
    manifest = (directory / "cognis-package.json").read_text()
    (directory / "cognis-package.json").write_text(
        manifest.replace("images/hero.png", "media/icon.svg")
    )
    from cognis.packages.__main__ import _pack_dir

    assert data != (moved := _pack_dir(directory))
    assert any("must be a file directly inside images/" in item for item in errors(moved))


def test_an_icon_must_name_a_declared_image(tmp_path: Path) -> None:
    found = errors(release(tmp_path, app_icon="missing"))
    assert any("app.icon.image must name one of the package's images" in item for item in found), (
        found
    )


# -- setup --------------------------------------------------------------------------------


async def ledger(env: PackageEnv, configuration_id: str) -> dict[str, PackageLedgerRow]:
    async with env.factory() as db:
        rows = await db.scalars(
            sa.select(PackageLedgerRow).where(PackageLedgerRow.configuration_id == configuration_id)
        )
        return {row.resource_key: row for row in rows}


async def entry_document(env: PackageEnv, configuration_id: str) -> Any:
    rows = await ledger(env, configuration_id)
    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, rows["document.notes"].resource_id)
    assert head is not None
    await hydrate_deliverable_payload(head, env.store)
    return head


async def artifact(env: PackageEnv, artifact_id: str) -> ArtifactRecordRow:
    async with env.factory() as db:
        row = await db.get(ArtifactRecordRow, artifact_id)
    assert row is not None
    return row


async def shown_bytes(env: PackageEnv, document: Any, key: str) -> bytes | None:
    async with env.factory() as db:
        resolved = await resolve_deliverable_media(db, env.store, document, key)
    return None if resolved is None else resolved[0]


async def configured(env: PackageEnv, tmp_path: Path, **package: Any) -> str:
    data = release(tmp_path, **package)
    result = await releases.publish(
        env.factory, env.store, OWNER, await _upload(env, data), "everyone", []
    )
    assert result.published, result.report.errors
    await get(env, "1.0.0")
    applied = await apply(env, await configure(env, config={"agent_id": ATLAS, "actions": {}}))
    assert applied.status == "applied", [
        (item.index, item.error_code, item.error) for item in applied.operation_results
    ]
    return str(applied.configuration_id)


async def _upload(env: PackageEnv, data: bytes) -> str:
    from tests.unit.test_package_instances import upload

    return await upload(env, data)


@BACKENDS
async def test_setup_saves_the_images_and_the_document_shows_them(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id = await configured(env, tmp_path)
        rows = await ledger(env, configuration_id)
        hero, mark = rows["image.hero"], rows["image.mark"]
        assert (hero.kind, mark.kind) == ("package_image", "package_image")
        hero_file = await artifact(env, str(hero.observed_revision))
        assert (hero_file.owner_email, hero_file.mime_type) == (OWNER, "image/png")
        assert hero_file.purpose == "local__alice__notes__package_images"
        icon_file = await artifact(env, str(mark.observed_revision))
        assert icon_file.mime_type == "image/svg+xml"

        document = await entry_document(env, configuration_id)
        payload = document.rich_payload
        manifest = payload["media_manifest"]
        refs = {item["artifact_ref"]: key for key, item in manifest.items()}
        # The figure and the header icon name the exact saved revisions.
        assert set(refs) == {hero_file.artifact_id, icon_file.artifact_id}
        figure = next(block for block in payload["blocks"] if block.get("type") == "figure")
        assert figure["media"]["key"] == refs[hero_file.artifact_id]
        icon = payload["metadata"]["viewer_identity"]["icon"]
        assert icon["key"] == refs[icon_file.artifact_id]
        # What a viewer of the document loads: the package's own bytes.
        assert await shown_bytes(env, document, refs[hero_file.artifact_id]) == png()


@BACKENDS
async def test_a_custom_block_shows_a_package_image(tmp_path: Path, backend: str) -> None:
    from cognis.core.rich_custom import document_custom_asset

    custom = {
        "type": "custom",
        "title": "Brew stage",
        "source": "<div id='stage'></div>",
        "assets": {"hero": "pkg:hero"},
    }
    async with package_env(tmp_path, backend) as env:
        configuration_id = await configured(env, tmp_path, blocks=[custom])
        hero = str((await ledger(env, configuration_id))["image.hero"].observed_revision)
        document = await entry_document(env, configuration_id)
        block = next(item for item in document.rich_payload["blocks"] if item["type"] == "custom")
        assert block["assets"] == {"hero": hero}
        # The frame's bridge serves the bytes it declares (as a blob: URL in the frame).
        kind, content = await document_custom_asset(env.factory, env.store, document, hero)
        assert (kind, content) == ("image/png", png())


@BACKENDS
async def test_a_template_icon_wins_over_the_app_icon(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id = await configured(
            env,
            tmp_path,
            rich={"metadata": {"viewer_identity": {"icon": {"name": "check", "alt": "Done"}}}},
        )
        document = await entry_document(env, configuration_id)
        assert document.rich_payload["metadata"]["viewer_identity"]["icon"]["name"] == "check"


@BACKENDS
async def test_custom_source_asset_update(tmp_path: Path, backend: str) -> None:
    options = {
        "blocks": [{"type": " custom ", "title": "Notes"}],
        "patches": [
            {
                "op": "add",
                "path": "/blocks/1/source",
                "value": {"$asset": "documents/view.html", "as": "text"},
            }
        ],
    }

    def view(root: Path, version: str, text: str) -> None:
        directory = root / f"{PACKAGE_ID}-{version}" / "documents"
        directory.mkdir(parents=True)
        (directory / "view.html").write_text(text)

    async with package_env(tmp_path, backend) as env:
        view(tmp_path, "1.0.0", "<p>Original</p>")
        cid = await configured(env, tmp_path, **options)
        view(tmp_path / "v2", "1.1.0", "<p>Revised</p>")
        await publish(env, tmp_path / "v2", "1.1.0", **{**_release_kwargs(png()), **options})
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        config = {"agent_id": ATLAS, "actions": {}}
        plan = await configure(env, config=config, configuration_id=cid)
        assert [(o.resource_key, o.action) for o in plan.operations if o.action != "noop"] == [
            ("document.notes", "update")
        ]
        assert (await apply(env, plan)).status == "applied"
        document = await entry_document(env, cid)
        assert document.rich_payload["blocks"][1]["source"] == "<p>Revised</p>"
        again = await configure(env, config=config, configuration_id=cid)
        assert all(o.action == "noop" for o in again.operations)


@BACKENDS
async def test_an_unchanged_image_is_left_alone_and_a_changed_one_is_a_new_revision(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id = await configured(env, tmp_path)
        first = str((await ledger(env, configuration_id))["image.hero"].observed_revision)

        again = await configure(
            env, config={"agent_id": ATLAS, "actions": {}}, configuration_id=configuration_id
        )
        assert {
            op.resource_key: (op.action, op.diff) for op in again.operations if op.action != "noop"
        } == {}

        await publish(env, tmp_path / "v2", "1.1.0", **_release_kwargs(hero=png("green")))
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.outcome == "updated"
        update = await configure(
            env, config={"agent_id": ATLAS, "actions": {}}, configuration_id=configuration_id
        )
        actions = {op.resource_key: op.action for op in update.operations}
        assert (actions["image.hero"], actions["image.mark"]) == ("update", "noop")
        assert actions["document.notes"] == "update"
        assert (await apply(env, update)).status == "applied"

        row = (await ledger(env, configuration_id))["image.hero"]
        second = str(row.observed_revision)
        assert second != first
        assert (await artifact(env, second)).lineage_id == row.resource_id
        assert row.detail["revisions"] == [first, second]
        document = await entry_document(env, configuration_id)
        refs = {item["artifact_ref"] for item in document.rich_payload["media_manifest"].values()}
        assert second in refs and first not in refs


@BACKENDS
async def test_choosing_another_app_icon_changes_the_header(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        images = {"hero": ("hero.png", png()), "mark": ("mark.png", png("blue"))}
        configuration_id = await configured(env, tmp_path, images=images)
        hero = str((await ledger(env, configuration_id))["image.hero"].observed_revision)
        # Same files and template; only the icon choice changes.
        await publish(
            env,
            tmp_path / "v2",
            "1.1.0",
            **{**_release_kwargs(png()), "images": images, "app_icon": "hero"},
        )
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        update = await configure(
            env, config={"agent_id": ATLAS, "actions": {}}, configuration_id=configuration_id
        )
        assert {op.resource_key: op.action for op in update.operations}["document.notes"] == (
            "update"
        )
        assert (await apply(env, update)).status == "applied"
        document = await entry_document(env, configuration_id)
        icon = document.rich_payload["metadata"]["viewer_identity"]["icon"]
        assert document.rich_payload["media_manifest"][icon["key"]]["artifact_ref"] == hero

        # A release without an app icon or pictures: the header icon goes with them.
        await publish(env, tmp_path / "v3", "1.2.0", skill=False, config_actions=True)
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.2.0")
        update = await configure(
            env, config={"agent_id": ATLAS, "actions": {}}, configuration_id=configuration_id
        )
        assert (await apply(env, update)).status == "applied"
        document = await entry_document(env, configuration_id)
        assert "icon" not in document.rich_payload["metadata"].get("viewer_identity", {})
        assert not document.rich_payload.get("media_manifest")


def _release_kwargs(hero: bytes) -> dict[str, Any]:
    return {
        "skill": False,
        "config_actions": True,
        "images": {"hero": ("hero.png", hero), "mark": ("mark.svg", ICON_SVG)},
        "app_icon": "mark",
        "blocks": [HERO_BLOCK],
    }


@BACKENDS
async def test_an_image_a_document_shows_cannot_be_deleted(tmp_path: Path, backend: str) -> None:
    from cognis.core.content_lifecycle import ContentLifecycleService

    async with package_env(tmp_path, backend) as env:
        configuration_id = await configured(env, tmp_path)
        hero = str((await ledger(env, configuration_id))["image.hero"].observed_revision)
        lifecycle = ContentLifecycleService(session_factory=env.factory, artifact_store=env.store)
        await lifecycle.run_once()  # index the document's references
        with pytest.raises(ContentInUseError):
            await lifecycle.trash(person(OWNER), "artifact", hero)


@BACKENDS
@pytest.mark.parametrize("where", ["media", "custom_asset"])
async def test_an_app_document_shows_only_the_apps_own_pictures(
    tmp_path: Path, backend: str, where: str
) -> None:
    # Another file of the owner (one an agent could pass in as a pick) is refused.
    from cognis.core.artifact_revisions import ContentActor, write_artifact_document
    from cognis.core.deliverable_writes import publish_human_rich_document

    async with package_env(tmp_path, backend) as env:
        private, _ = await write_artifact_document(
            session_factory=env.factory,
            artifact_store=env.store,
            actor=ContentActor(OWNER, None, None, None, human=True),
            content=png("green"),
            filename="private.png",
            mime_type="image/png",
            kind="image",
            purpose="user_artifact",
        )
        ref = str(private.artifact_id)
        block = (
            {"type": "figure", "media": {"ref": ref, "alt": "Private"}}
            if where == "media"
            else {"type": "custom", "title": "View", "source": "<p></p>", "assets": {"a": ref}}
        )

        async def publish(own_files: frozenset[str], number: int) -> Any:
            return await publish_human_rich_document(
                session_factory=env.factory,
                artifact_store=env.store,
                owner_email=OWNER,
                execution_agent_id=ATLAS,
                payload={"title": "Notes", "blocks": [block]},
                deliverable_id=f"dlv_{number:032x}",
                own_files=own_files,
            )

        with pytest.raises(RichPayloadValidationError, match="unavailable|not_accessible"):
            await publish(frozenset(), 1)
        assert (await publish(frozenset({ref}), 2)).deliverable_id == f"dlv_{2:032x}"


@BACKENDS
async def test_one_setup_cannot_show_another_setups_images(tmp_path: Path, backend: str) -> None:
    # The template may label its image column with the package's own image label; that
    # label must not reach the images of a second setup of the same app.
    table = {
        "type": "data_table",
        "row_key": "id",
        "columns": [
            {"key": "id", "label": "ID"},
            {
                "key": "photo",
                "label": "Photo",
                "format": "image",
                "image_purpose": "local__alice__notes__package_images",
            },
        ],
        "rows": [],
    }
    async with package_env(tmp_path, backend) as env:
        first = await configured(env, tmp_path, blocks=[HERO_BLOCK, table])
        applied = await apply(env, await configure(env, config={"agent_id": ATLAS, "actions": {}}))
        assert applied.status == "applied"
        second = str(applied.configuration_id)
        theirs = str((await ledger(env, second))["image.hero"].observed_revision)
        ours = str((await ledger(env, first))["image.hero"].observed_revision)
        assert theirs != ours

        document = await entry_document(env, first)
        keys = {
            item["artifact_ref"]: key
            for key, item in document.rich_payload["media_manifest"].items()
        }
        assert await shown_bytes(env, document, keys[ours]) == png()
        # The key a viewer would ask for to reach the other setup's revision.
        assert await shown_bytes(env, document, "media_" + theirs.removeprefix("art_")) is None


@BACKENDS
async def test_an_old_revision_keeps_its_picture_after_an_update_and_uninstall(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id = await configured(env, tmp_path)
        old = await entry_document(env, configuration_id)
        figure = next(block for block in old.rich_payload["blocks"] if block["type"] == "figure")
        old_key = figure["media"]["key"]

        await publish(env, tmp_path / "v2", "1.1.0", **_release_kwargs(hero=png("green")))
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        update = await configure(
            env, config={"agent_id": ATLAS, "actions": {}}, configuration_id=configuration_id
        )
        assert (await apply(env, update)).status == "applied"
        new = await entry_document(env, configuration_id)
        assert new.deliverable_id != old.deliverable_id
        new_figure = next(
            block for block in new.rich_payload["blocks"] if block["type"] == "figure"
        )
        new_key = new_figure["media"]["key"]
        assert await shown_bytes(env, old, old_key) == png()
        assert await shown_bytes(env, new, new_key) == png("green")

        removal = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID, action="remove", configuration_id=configuration_id
            ),
        )
        assert (await apply(env, removal)).status == "applied"
        # Uninstalling leaves the pictures in the Library, like the app's documents.
        assert await shown_bytes(env, old, old_key) == png()
        assert await shown_bytes(env, new, new_key) == png("green")


@BACKENDS
async def test_removing_the_setup_keeps_its_images(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id = await configured(env, tmp_path)
        hero = str((await ledger(env, configuration_id))["image.hero"].observed_revision)
        removal = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID, action="remove", configuration_id=configuration_id
            ),
        )
        assert {op.resource_key: op.action for op in removal.operations}["image.hero"] == "kept"
        assert (await apply(env, removal)).status == "applied"
        row = await artifact(env, hero)
        assert row.deleted_at is None
