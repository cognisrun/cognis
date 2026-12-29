"""Agents publish, install, update and set up packages for the chat's user (B7)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import ValidationReport
from cognis.core.artifact_revisions import ContentActor, write_artifact_document
from cognis.core.packages import releases
from cognis.core.packages.tool_handler import build_package_tool_handlers
from cognis.core.packages.validate import validate_archive
from cognis.core.system_skill_assets import load_system_skill_assets
from cognis.packages.__main__ import _pack_dir
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import PackageAudienceRow
from tests.unit.instance_package_fixtures import PACKAGE_ID, notes_release
from tests.unit.package_env import ATLAS, OWNER, package_env
from tests.unit.test_package_instances import service as make_service

pytestmark = pytest.mark.asyncio
OWNER_CHAT = SimpleNamespace(runtime_metadata={"agent_creation_origin": "owner_delegated"})
TASK_STEP = SimpleNamespace(runtime_metadata={"agent_creation_origin": "agent_composed"})


@pytest.fixture(autouse=True)
def _cold_release_cache() -> None:
    releases._cache.clear()


async def upload_as_agent(env: Any, data: bytes, supersedes: str | None = None) -> str:
    record, _ = await write_artifact_document(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=ContentActor(OWNER, ATLAS, None, None, human=False),
        content=data,
        filename="notes.cognispkg",
        mime_type="application/zip",
        kind="file",
        purpose="user_artifact",
        supersedes=supersedes,
    )
    return str(record.artifact_id)


def handlers_for(env: Any) -> dict[str, Any]:
    access = RuntimeAccessContext(user_email=OWNER, agent_id=ATLAS, agent_owner_email=OWNER)
    return build_package_tool_handlers(lambda: make_service(env), access)


async def test_agent_publishes_installs_sets_up_and_updates_in_the_owners_chat(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        tools = handlers_for(env)
        broken = await upload_as_agent(env, b"not an archive")
        checked = await tools["package_publish"](
            {"archive_artifact_id": broken, "validate_only": True}, OWNER_CHAT
        )
        assert checked["published"] is False
        assert checked["report"]["ok"] is False and checked["report"]["errors"]
        refused = await tools["package_publish"]({"archive_artifact_id": broken}, OWNER_CHAT)
        assert refused["error"] == "validation_failed"
        assert refused["details"]["report"]["errors"] == checked["report"]["errors"]

        first = await upload_as_agent(env, notes_release(tmp_path, "1.0.0"))
        checked = await tools["package_publish"](
            {"archive_artifact_id": first, "validate_only": True}, OWNER_CHAT
        )
        assert (checked["published"], checked["report"]["ok"]) == (False, True)
        published = await tools["package_publish"]({"archive_artifact_id": first}, OWNER_CHAT)
        assert (published["published"], published["package_id"], published["version"]) == (
            True,
            PACKAGE_ID,
            "1.0.0",
        )

        installed = await tools["package_install"](
            {"package_id": PACKAGE_ID, "version": "1.0.0"}, OWNER_CHAT
        )
        assert (installed["package_id"], installed["version"], installed["audience"]) == (
            PACKAGE_ID,
            "1.0.0",
            "user",
        )
        planned = await tools["package_plan"](
            {"package_id": PACKAGE_ID, "action": "configure", "config": {"agent_id": ATLAS}},
            OWNER_CHAT,
        )
        assert planned["package_version"] == "1.0.0"
        applied = await tools["package_apply"](
            {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]}, OWNER_CHAT
        )
        assert applied["status"] == "applied"

        # The app's next version comes from its source: an edited copy is imported.
        second = await upload_as_agent(
            env, notes_release(tmp_path, "1.1.0", hosts=["api.example.org"])
        )
        assert (await tools["package_publish"]({"archive_artifact_id": second}, OWNER_CHAT))[
            "error"
        ] == "source_elsewhere"
        released = await tools["package_release"](
            {"package_id": PACKAGE_ID, "source_artifact_id": second}, OWNER_CHAT
        )
        assert (released["version"], released["waiting_for_ok"], released["plans"]) == (
            "1.1.0",
            True,
            [],
        )
        accepted = await tools["package_update"](
            {
                "package_id": PACKAGE_ID,
                "version": "1.1.0",
                "accept": True,
                "expected": [{"from_version": "1.0.0"}],
            },
            OWNER_CHAT,
        )
        assert [
            (c["version"], c["pending_version"], c["outcome"]) for c in accepted["changes"]
        ] == [("1.1.0", None, "accepted")]

        exported = await tools["package_export"](
            {"package_id": PACKAGE_ID, "version": "1.0.0"}, OWNER_CHAT
        )
        assert exported["artifact_id"].startswith("art_")
        assert (await tools["package_uninstall"]({"package_id": PACKAGE_ID}, OWNER_CHAT))[
            "error"
        ] == "in_use"
        removal = await tools["package_plan"](
            {
                "package_id": PACKAGE_ID,
                "action": "remove",
                "configuration_id": applied["configuration_id"],
            },
            OWNER_CHAT,
        )
        await tools["package_apply"](
            {"plan_id": removal["plan_id"], "plan_hash": removal["plan_hash"]}, OWNER_CHAT
        )
        assert await tools["package_uninstall"]({"package_id": PACKAGE_ID}, OWNER_CHAT) == {
            "package_id": PACKAGE_ID,
            "audience": "user",
            "removed": True,
        }


async def set_up_notes_1_0_0(env: Any, tools: dict[str, Any], tmp_path: Path) -> str:
    """Publish, get and set up notes 1.0.0; returns its configuration ID."""
    first = await upload_as_agent(env, notes_release(tmp_path, "1.0.0"))
    await tools["package_publish"]({"archive_artifact_id": first}, OWNER_CHAT)
    await tools["package_install"]({"package_id": PACKAGE_ID, "version": "1.0.0"}, OWNER_CHAT)
    planned = await tools["package_plan"](
        {"package_id": PACKAGE_ID, "action": "configure", "config": {"agent_id": ATLAS}},
        OWNER_CHAT,
    )
    applied = await tools["package_apply"](
        {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]}, OWNER_CHAT
    )
    assert applied["status"] == "applied", applied
    return str(applied["configuration_id"])


async def test_package_get_of_a_setup_reports_the_release_on_offer(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        tools = handlers_for(env)
        configuration_id = await set_up_notes_1_0_0(env, tools, tmp_path)
        read = {"package_id": PACKAGE_ID, "configuration_id": configuration_id}

        current = await tools["package_get"](read, OWNER_CHAT)
        assert current["update"] == {
            "installed_version": "1.0.0",
            "available": False,
            "offered_version": None,
            "waiting_for_ok": False,
        }

        # A release without new capabilities moves the person's copy; the setup is offered it.
        newer = await upload_as_agent(env, notes_release(tmp_path, "1.1.0", extra_vars={"a": 1}))
        released = await tools["package_release"](
            {"package_id": PACKAGE_ID, "source_artifact_id": newer}, OWNER_CHAT
        )
        assert released["waiting_for_ok"] is False
        offered = await tools["package_get"](read, OWNER_CHAT)
        assert offered["update"] == {
            "installed_version": "1.0.0",
            "available": True,
            "offered_version": "1.1.0",
            "waiting_for_ok": False,
        }

        # New network access needs the person's OK before the audience moves to 1.2.0.
        network = await upload_as_agent(
            env, notes_release(tmp_path, "1.2.0", hosts=["api.example.org"])
        )
        released = await tools["package_release"](
            {"package_id": PACKAGE_ID, "source_artifact_id": network}, OWNER_CHAT
        )
        assert released["waiting_for_ok"] is True
        waiting = await tools["package_get"](read, OWNER_CHAT)
        assert waiting["update"] == {
            "installed_version": "1.0.0",
            "available": True,
            "offered_version": "1.2.0",
            "waiting_for_ok": True,
        }


async def test_package_apply_tells_changed_operations_from_untouched_ones(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        tools = handlers_for(env)
        configuration_id = await set_up_notes_1_0_0(env, tools, tmp_path)
        newer = await upload_as_agent(env, notes_release(tmp_path, "1.1.0", extra_vars={"a": 1}))
        released = await tools["package_release"](
            {"package_id": PACKAGE_ID, "source_artifact_id": newer}, OWNER_CHAT
        )
        assert released["waiting_for_ok"] is False and released["plans"]
        planned = await tools["package_plan"](
            {
                "package_id": PACKAGE_ID,
                "action": "configure",
                "configuration_id": configuration_id,
                "config": {"agent_id": ATLAS},
            },
            OWNER_CHAT,
        )
        assert planned["unchanged"] > 0 and planned["operations"]

        applied = await tools["package_apply"](
            {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]}, OWNER_CHAT
        )

        assert applied["status"] == "applied", applied
        assert applied["unchanged"] == planned["unchanged"]
        assert [
            (item["index"], item["action"], item["status"]) for item in applied["operation_results"]
        ] == [(op["index"], op["action"], "done") for op in planned["operations"]]


async def test_an_agent_composed_turn_cannot_get_or_accept(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        tools = handlers_for(env)
        source = None
        for version, hosts in (("1.0.0", None), ("1.1.0", ["api.example.org"])):
            # The app's source file itself, edited in place.
            source = await upload_as_agent(
                env, notes_release(tmp_path, version, hosts=hosts), supersedes=source
            )
            # Publishing is not a trust decision; it works from any turn.
            assert (await tools["package_publish"]({"archive_artifact_id": source}, TASK_STEP))[
                "published"
            ] is True
        # Importing a file into the app's source is the owner's decision.
        imported = await upload_as_agent(env, notes_release(tmp_path, "1.2.0"))
        refused = await tools["package_release"](
            {"package_id": PACKAGE_ID, "source_artifact_id": imported}, TASK_STEP
        )
        assert refused["error"] == "consent_required"
        assert (await tools["package_publish"]({"archive_artifact_id": imported}, TASK_STEP))[
            "error"
        ] == "source_elsewhere"

        refused = await tools["package_install"](
            {"package_id": PACKAGE_ID, "version": "1.0.0"}, TASK_STEP
        )
        assert refused["error"] == "consent_required"
        async with env.factory() as db:
            assert await db.scalar(sa.select(sa.func.count()).select_from(PackageAudienceRow)) == 0

        await tools["package_install"]({"package_id": PACKAGE_ID, "version": "1.0.0"}, OWNER_CHAT)
        assert (
            await tools["package_update"](
                {"package_id": PACKAGE_ID, "version": "1.1.0", "accept": True}, TASK_STEP
            )
        )["error"] == "consent_required"
        async with env.factory() as db:
            audience = await db.scalar(sa.select(PackageAudienceRow))
        assert audience is not None
        assert (audience.version, audience.pending_version) == ("1.0.0", None)


async def test_the_package_skeleton_packs_and_validates(tmp_path: Path) -> None:
    assets = {
        asset["filename"]: content for asset, content in load_system_skill_assets("cognis-packages")
    }
    prefix = "templates/package-skeleton/"
    skeleton = {
        name.removeprefix(prefix): data for name, data in assets.items() if name.startswith(prefix)
    }
    assert set(skeleton) == {
        "cognis-package.json",
        "README.md",
        "setup.md",
        "CHANGELOG.md",
        "media/icon.svg",
        "skills/notes/skill.yaml",
        "skills/notes/assets/note_record.cognis.py.txt",
    }
    root = tmp_path / "my-app"
    for name, data in skeleton.items():
        # The skill's own assets cannot ship a live tool file; the skill says to rename it.
        target = root / name.removesuffix(".txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    archive = _pack_dir(root)
    report: ValidationReport = validate_archive(archive)
    assert report.errors == [] and report.ok
    # The setup guide is what package_get hands to the agent that sets the app up.
    assert json.loads(skeleton["cognis-package.json"])["agent_brief_asset"] == "setup.md"
    assert (report.package_id, report.version) == ("local.your-name.my-app", "1.0.0")
    assert report.executable is True
    assert {item.code for item in report.capabilities} == {"runs_program_tools"}
    shutil.rmtree(root)
