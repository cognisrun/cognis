"""cognis-journal is a bundled system skill whose packaged files are its assets."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognis.core import system_skill_assets
from cognis.core.system_skill_assets import load_system_skill_assets
from cognis.core.system_skills import get_system_skill_default
from tests.unit.journal_skill_support import SKILL_DIR


def test_journal_skill_is_bundled_with_packaged_assets_except_store_media() -> None:
    skill = get_system_skill_default("cognis-journal")
    assets = {
        asset["filename"]: content for asset, content in load_system_skill_assets("cognis-journal")
    }
    on_disk = {
        str(path.relative_to(SKILL_DIR)): path.read_bytes()
        for path in SKILL_DIR.rglob("*")
        if path.is_file() and path.relative_to(SKILL_DIR).parts[0] != "media"
    }

    assert skill is not None and skill["name"] == "Cognis Journal"
    linked_tool_ids = skill["linked_tool_ids"]
    assert isinstance(linked_tool_ids, list) and "builtin:data_sql" in linked_tool_ids
    assert assets == on_disk
    assert {
        "schema/v2.sql",
        "schema/migrations/1_to_2.sql",
        "recipes.json",
        "programs/collect.py",
        "workflows/journal-handler.json",
        "locales/en.json",
        "locales/cs.json",
        "cognis-package.json",
        "setup.md",
        "tools/journal_add_check.cognis.py",
    } <= set(assets)
    assert "tools/journal_setup.cognis.py" not in assets


def test_skill_assets_skip_store_media_without_validating_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cognis-package.json").write_text("{}")
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "new.webp").write_bytes(b"synthetic Store media")
    (tmp_path / "README.md").write_text("Skill documentation.")
    monkeypatch.setitem(
        system_skill_assets.SYSTEM_SKILL_ASSET_DIRECTORIES, "cognis-journal", tmp_path
    )
    assert {asset["filename"] for asset, _ in load_system_skill_assets("cognis-journal")} == {
        "README.md",
        "cognis-package.json",
    }
