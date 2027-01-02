"""Release validation through the public archive reader and offline CLI."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest
import yaml

from cognis.core.packages.files import DirectoryPackageFiles, PackageFileLimitError, ZipPackageFiles
from cognis.core.packages.manifest import ManifestError
from cognis.core.packages.validate import validate_archive

MANIFEST = "cognis-package.json"
SKILL = "skills/notes.cognispkg"
TOOL = "assets/notes_record.cognis.py"
WORKFLOW = "workflows/notes.json"
RICH = "documents/notes.rich.json"
TOOL_HEADER = """# /// cognis-tool
# description = "Record a note."
# network = ["example.org"]
# ///

def main(args):
    return {"recorded": True}
"""


def _archive(entries: dict[str, bytes] | list[tuple[str | ZipInfo, bytes]]) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as archive:
        for path, data in entries.items() if isinstance(entries, dict) else entries:
            archive.writestr(path, data, compress_type=ZIP_DEFLATED)
    return buf.getvalue()


def _json(value: Any) -> bytes:
    return json.dumps(value).encode()


def _skill(**fields: Any) -> bytes:
    return yaml.safe_dump(
        {"schema_version": 1, "name": "Notes", "instructions": "Take a note.", **fields}
    ).encode()


@pytest.fixture
def release() -> dict[str, bytes]:
    return {
        MANIFEST: _json(
            {
                "schema_version": 1,
                "id": "local.alice.notes",
                "publisher": "local.alice",
                "name": "Notes",
                "version": "1.2.0",
                "summary": "Example notes",
                "license": "MIT",
                "description_asset": "README.md",
                "changelog_asset": "CHANGELOG.md",
                "store": {
                    "tagline": "Take a note",
                    "category": "productivity",
                    "icon": "media/icon.svg",
                },
                "config_schema": {
                    "type": "object",
                    "properties": {"title": {"type": "string"}},
                },
                "default_language": "en",
                "skills": ["notes"],
                "resources": [
                    {
                        "key": "workflow.notes",
                        "kind": "workflow",
                        "workflow_id": "notes",
                        "definition": {"$asset": WORKFLOW, "as": "json"},
                    },
                    {
                        "key": "document",
                        "kind": "rich_document",
                        "template": RICH,
                        "execution_agent": None,
                    },
                ],
            }
        ),
        "README.md": b"Notes",
        "CHANGELOG.md": b"## [1.2.0] - 2026-01-01\n\nAdd example notes.\n",
        "media/icon.svg": b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M1 1L4 4"/></svg>',
        SKILL: _archive({"skill.yaml": _skill(), TOOL: TOOL_HEADER.encode()}),
        WORKFLOW: _json({"name": "Notes", "steps": [{"name": "record", "type": "run"}]}),
        RICH: _json({"blocks": [{"type": "markdown", "content": "${t:heading}"}]}),
        "locales/en.json": _json({"heading": "Notes", "store.tagline": "Take a note"}),
    }


def _issues(issues: list[Any]) -> list[tuple[str, str]]:
    return [(issue.path, issue.message) for issue in issues]


def test_catalog_keys_the_default_lacks_are_errors_and_missing_ones_warnings(
    release: dict[str, bytes],
) -> None:
    release["locales/en.json"] = _json({"heading": "Notes", "footer": "End"})
    release["locales/cs.json"] = _json({"heading": "Poznámky", "title": "Nadpis"})

    report = validate_archive(_archive(release))

    assert ("locales/cs.json", "keys the en catalog does not have: title") in _issues(report.errors)
    assert ("locales/cs.json", "falls back to en for: footer") in _issues(report.warnings)


def test_a_template_key_no_catalog_has_is_an_error(release: dict[str, bytes]) -> None:
    release[RICH] = _json({"blocks": [{"type": "markdown", "content": "${t:subtitle}"}]})

    report = validate_archive(_archive(release))

    assert (RICH, "uses keys the en catalog does not have: subtitle") in _issues(report.errors)


def test_a_readme_in_a_language_without_a_catalog_is_an_error(release: dict[str, bytes]) -> None:
    release["README.de.md"] = b"Notizen"

    report = validate_archive(_archive(release))

    assert ("README.de.md", "there is no locales/de.json for this README") in _issues(report.errors)


def test_legacy_labels_warn_and_cannot_be_mixed_with_catalogs(release: dict[str, bytes]) -> None:
    manifest = json.loads(release[MANIFEST])
    manifest["resources"][1] |= {"labels": "documents/labels.json", "language": "en"}
    release[MANIFEST] = _json(manifest)
    release["documents/labels.json"] = _json({"en": {"heading": "Notes"}})

    mixed = validate_archive(_archive(release))

    assert (MANIFEST, "use either locales/ or labels files, not both") in _issues(mixed.errors)

    del manifest["default_language"]
    release[MANIFEST] = _json(manifest)
    del release["locales/en.json"]

    legacy = validate_archive(_archive(release))

    assert legacy.ok, legacy.errors
    assert ("documents/labels.json", "labels files are replaced by locales/ catalogs") in _issues(
        legacy.warnings
    )


def test_archive_report_and_static_capabilities(release: dict[str, bytes]) -> None:
    data = _archive(release)
    report = validate_archive(data, existing_versions={"1.1.9", "0.39.0"}, publisher="local.alice")
    assert report.ok, report.errors
    assert report.executable
    assert (report.package_id, report.version) == ("local.alice.notes", "1.2.0")
    assert report.release_digest == hashlib.sha256(data).hexdigest()
    assert [(cap.code, cap.detail, cap.technical) for cap in report.capabilities] == [
        ("runs_agents", [], []),
        ("creates_documents", [], []),
        ("runs_program_tools", ["Record"], ["notes_record"]),
        ("network", ["example.org"], ["example.org"]),
    ]


@pytest.mark.parametrize("kind", ["none", "rich", "tool_call", "program"])
def test_executable_flag_from_independent_sources(release: dict[str, bytes], kind: str) -> None:
    release[SKILL] = _archive({"skill.yaml": _skill()})
    if kind == "rich":
        release[RICH] = _json(
            {
                "blocks": [{"type": "action", "run": "record"}],
                "actions": {"record": {"label": "Record", "chat": "Record a note."}},
            }
        )
    elif kind in {"tool_call", "program"}:
        configs = {
            "tool_call": {"tool": "get_current_datetime"},
            "program": {
                "description": "Count notes",
                "code": "result = {'count': 0}",
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
                "tools": [],
            },
        }
        release[WORKFLOW] = _json(
            {"name": "Notes", "steps": [{"name": "record", "type": kind, kind: configs[kind]}]}
        )
    report = validate_archive(_archive(release))
    assert report.ok, report.errors
    assert report.executable is (kind != "none")


@pytest.mark.parametrize(
    ("path", "replacement", "message"),
    [
        ("README.md", None, "missing"),
        (WORKFLOW, b'{"name":"Notes","steps":[{"type":"unknown","name":"record"}]}', "workflow"),
        (RICH, b'{"blocks":{}}', "invalid Rich template"),
        ("CHANGELOG.md", b"## [1.1.0]\n\nPast notes.", "section for version 1.2.0"),
        ("media/icon.svg", b"not SVG", "invalid SVG"),
    ],
)
def test_invalid_release_asset(
    release: dict[str, bytes], path: str, replacement: bytes | None, message: str
) -> None:
    if replacement is None:
        del release[path]
    else:
        release[path] = replacement
    report = validate_archive(_archive(release))
    assert not report.ok
    assert any(issue.path == path and message in issue.message for issue in report.errors)


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("auto_load", "turns itself on"),
        ("script", "legacy script or command"),
        ("command", "legacy script or command"),
        ("header", "description"),
        ("credentials", "asks for credentials"),
        ("runtime_id", "cannot start with pkg."),
    ],
)
def test_invalid_skill(release: dict[str, bytes], kind: str, message: str) -> None:
    fields: dict[str, Any] = {}
    source = TOOL_HEADER
    if kind == "auto_load":
        fields["auto_load"] = True
    elif kind in {"script", "command"}:
        fields["tools"] = [{"name": "old", "recipe": {"mode": kind, "entry": "sample"}}]
    elif kind == "header":
        source = source.replace('description = "Record a note."', "description = false")
    elif kind == "credentials":
        source = source.replace(
            '# network = ["example.org"]',
            '# credentials = [{env = "NOTE_TOKEN", id = "test-credential", field = "token"}]',
        )
    else:
        fields["skill_id"] = "pkg.local.alice.notes.notes"
    release[SKILL] = _archive({"skill.yaml": _skill(**fields), TOOL: source.encode()})
    report = validate_archive(_archive(release))
    assert not report.ok
    assert any(issue.path.startswith(SKILL) and message in issue.message for issue in report.errors)


@pytest.mark.parametrize(
    ("publisher", "package_id", "message"),
    [
        ("local.alice", "local.alice", "one package name"),
        ("local.alice", "local.alice.Notes", "pattern"),
        ("local.alice", "local.alice.my_notes", "pattern"),
        ("cognis", "cognis.notes", "reserved"),
    ],
)
def test_package_ids(
    release: dict[str, bytes], publisher: str, package_id: str, message: str
) -> None:
    manifest = json.loads(release[MANIFEST])
    release[MANIFEST] = _json({**manifest, "publisher": publisher, "id": package_id})
    report = validate_archive(_archive(release))
    assert not report.ok
    assert any(issue.path == MANIFEST and message in issue.message for issue in report.errors)


def test_version_and_publisher(release: dict[str, bytes]) -> None:
    data = _archive(release)
    for existing in ["1.2.0", "1.10.0"]:
        report = validate_archive(data, existing_versions=[existing])
        assert not report.ok and "newer" in report.errors[0].message
    report = validate_archive(data, publisher="local.bob")
    assert not report.ok and "does not match" in report.errors[0].message


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("shared", "only bundled workflows"),
        ("adopt", "can't take over existing documents or setups: remove the adopt section"),
        ("schedule", "workflow in this release"),
        ("skill", "cannot start with pkg."),
        ("store", "add a store listing"),
    ],
)
def test_release_only_rules(release: dict[str, bytes], kind: str, message: str) -> None:
    manifest = json.loads(release[MANIFEST])
    if kind == "shared":
        manifest["resources"][0]["shared"] = True
    elif kind == "adopt":
        manifest["adopt"] = {"inputs": {}, "config": {}}
    elif kind == "schedule":
        schedule = {
            "key": "daily",
            "kind": "schedule",
            "workflow_id": {"$eval": "res.workflow.notes.id"},
            "name": "Notes",
            "agent_id": "agent-notes",
            "cron_expr": "0 9 * * *",
            "timezone": "UTC",
            "task_title": "Notes",
            "task_description": "Take a note.",
        }
        manifest["resources"].append(schedule)
        assert validate_archive(_archive({**release, MANIFEST: _json(manifest)})).ok
        schedule["workflow_id"] = "outside-release"
    elif kind == "store":
        del manifest["store"]
    else:
        manifest["skills"].append("pkg.notes")
    release[MANIFEST] = _json(manifest)
    report = validate_archive(_archive(release))
    assert not report.ok
    assert any(issue.path == MANIFEST and message in issue.message for issue in report.errors)


def _with_agent(release: dict[str, bytes], **fields: Any) -> dict[str, bytes]:
    manifest = json.loads(release[MANIFEST])
    manifest["resources"].append({"key": "agent", "kind": "agent", "name": "Notes", **fields})
    return {**release, MANIFEST: _json(manifest)}


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"capabilities": {"maximum_outcome": "allow"}}, "may not set maximum_outcome"),
        ({"capabilities": {"guardrails_backend": "none"}}, "may not set guardrails_backend"),
        (
            {"capabilities": {"approval_mode": {"$eval": "'ask'"}}},
            "approval_mode to a computed value",
        ),
        ({"capabilities": {"guardrails_preset": "cautious"}}, "may not set guardrails_preset"),
        ({"skills": [{"skill_id": "pkg.local.bob.other.tool"}]}, "come with Cognis or"),
        ({"skills": [{"skill_id": "cognis-journal"}]}, "skill with tools"),
    ],
)
def test_a_release_agent_gets_only_allowlisted_settings_and_skills(
    release: dict[str, bytes], fields: dict[str, Any], message: str
) -> None:
    report = validate_archive(_archive(_with_agent(release, **fields)))
    assert any(issue.path == MANIFEST and message in issue.message for issue in report.errors), (
        _issues(report.errors)
    )


def test_a_release_agent_cannot_manage_cognis_even_through_a_form_field(
    release: dict[str, bytes],
) -> None:
    manifest = json.loads(release[MANIFEST])
    manifest["config_schema"].setdefault("properties", {})["manage"] = {
        "type": "boolean",
        "default": False,
    }
    with_field = {**release, MANIFEST: _json(manifest)}
    report = validate_archive(
        _archive(_with_agent(with_field, instance_management={"$eval": "config.manage"}))
    )
    assert any(
        issue.path == MANIFEST and "instance_management" in issue.message for issue in report.errors
    ), _issues(report.errors)


def test_a_release_agent_may_use_its_own_skill_and_allowlisted_settings(
    release: dict[str, bytes],
) -> None:
    report = validate_archive(
        _archive(
            _with_agent(
                release,
                capabilities={
                    "guardrails_backend": "intaris",
                    "approval_mode": "ask",
                    "intaris_evaluation": {"$eval": "'rules'"},
                    "analytics_enabled": False,
                },
                skills=[
                    {"skill_id": "pkg.local.alice.notes.notes"},
                    {"skill_id": "cognis-coding"},
                ],
            )
        )
    )
    assert not [issue for issue in report.errors if "agent" in issue.message], _issues(
        report.errors
    )


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("absolute", "safe relative"),
        ("parent", "safe relative"),
        ("symlink", "symbolic links"),
        ("special", "regular files"),
        ("duplicate", "duplicate path"),
        ("oversize", "5 MiB"),
    ],
)
def test_reject_unsafe_zip_members(
    release: dict[str, bytes], nested: bool, kind: str, message: str
) -> None:
    symlink = ZipInfo("assets/link")
    symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
    fifo = ZipInfo("assets/special")
    fifo.external_attr = (stat.S_IFIFO | 0o644) << 16
    entries: list[tuple[str | ZipInfo, bytes]] = {
        "absolute": [("/assets/sample.txt", b"sample")],
        "parent": [("assets/../sample.txt", b"sample")],
        "symlink": [(symlink, b"sample.txt")],
        "special": [(fifo, b"")],
        "duplicate": [("assets/Sample.txt", b""), ("assets\\.\\sample.txt", b"")],
        "oversize": [("assets/sample.txt", bytes(5 * 1024**2 + 1))],
    }[kind]
    if nested:
        release[SKILL] = _archive([("skill.yaml", b"not valid YAML: ["), *entries])
        data = _archive(release)
    else:
        data = _archive([*release.items(), *entries])
    report = validate_archive(data)
    assert not report.ok
    assert message in report.errors[0].message
    assert report.errors[0].path.startswith(f"{SKILL}!/") is nested


@pytest.mark.parametrize("budget", ["bytes", "entries"])
def test_zip_budget_is_shared_across_archive_layers(release: dict[str, bytes], budget: str) -> None:
    if budget == "bytes":
        sample = bytes(4 * 1024**2)
        release["outer.dat"] = sample
        for name in ("notes", "more"):
            release[f"skills/{name}.cognispkg"] = _archive(
                {"skill.yaml": b"not valid YAML: [", **{f"assets/{i}": sample for i in range(2)}}
            )
        message = "20 MiB"
    else:
        release[SKILL] = _archive(
            {"skill.yaml": b"not valid YAML: [", **{f"assets/{i}": b"" for i in range(495)}}
        )
        message = "500 entries"
    data = _archive(release)
    assert len(data) < 100_000
    report = validate_archive(data)
    assert not report.ok and message in report.errors[0].message


def test_package_files_path_and_read_limits(tmp_path: Path) -> None:
    (tmp_path / "asset.txt").write_text("a file", encoding="utf-8")
    directory = DirectoryPackageFiles(tmp_path)
    zipped = ZipPackageFiles(_archive({"asset.txt": b"a file"}))
    for files in (directory, zipped):
        assert files.list() == ["asset.txt"]
        assert files.exists("asset.txt")
        assert not files.exists("missing")
        assert files.read_text("asset.txt") == "a file"
        assert files.read_bytes("asset.txt", 6) == b"a file"
        with pytest.raises(PackageFileLimitError):
            files.read_bytes("asset.txt", 5)
    with pytest.raises(ManifestError):
        directory.read_text("../asset.txt")


def _cli(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "cognis.packages", *map(str, args)],
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("prepacked", [False, True])
def test_cli_packs_reproducibly_and_validates(
    release: dict[str, bytes], tmp_path: Path, prepacked: bool
) -> None:
    root = tmp_path / "notes"
    packed_skill = release.pop(SKILL)
    if prepacked:
        release[SKILL] = packed_skill
    else:
        release["skills/notes/skill.yaml"] = _skill()
        release[f"skills/notes/{TOOL}"] = TOOL_HEADER.encode()
    for name, data in release.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    first, second = tmp_path / "first.cognispkg", tmp_path / "second.cognispkg"
    result = _cli("pack", root, "-o", first)
    assert result.returncode == 0, result.stderr
    os.utime(root / MANIFEST, (1_500_000_000, 1_500_000_000))
    (root / MANIFEST).chmod(0o600)
    result = _cli("pack", root, "-o", second)
    assert result.returncode == 0, result.stderr
    assert first.read_bytes() == second.read_bytes()
    with ZipFile(first) as archive:
        assert archive.namelist() == sorted(archive.namelist())
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist())
        assert all(stat.S_IMODE(info.external_attr >> 16) == 0o644 for info in archive.infolist())
        if prepacked:
            assert archive.read(SKILL) == packed_skill
        else:
            assert "skills/notes/skill.yaml" not in archive.namelist()
    for source in (root, first):
        result = _cli("validate", source)
        assert result.returncode == 0, result.stdout
        assert json.loads(result.stdout)["executable"]
        assert "Skipped version-order and publisher checks" in result.stderr
    (root / "CHANGELOG.md").unlink()
    result = _cli("validate", root)
    assert result.returncode == 1
    assert not json.loads(result.stdout)["ok"]
