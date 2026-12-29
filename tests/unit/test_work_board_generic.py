"""Work board: the core knows no domain; presets bring one (docs/specs/work-board-v2.md §15).

The core package (everything but `presets/` and the release history) must not name
the work of a domain. A setup without a preset has no kinds, and every bundled
preset is a valid vocabulary for the ledger views that read it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, get_args

import duckdb
import pytest

from cognis.core.work_actions import WORK_ACTION_TARGET_TYPES, LinkRole

PACKAGE = Path(__file__).parents[2] / "cognis/system_skills/work-board"
PRESETS = sorted(p.stem for p in (PACKAGE / "presets").glob("*.json"))
FAMILIES = {"task", "request", "commitment", "thread", "meeting", "signal", "document", "update"}

# Words of one domain (§15.3) and code-host or monitoring vendors. `merge` is the
# sweep's own step and `commit` the data_sql argument, so neither is listed.
DOMAIN = re.compile(
    r"\b(pr|prs|pull requests?|issues?|deploy|deployments?|alerts?|incidents?|tickets?|"
    r"review_request|ci|repos?|repository|github|gitlab|gitea|bitbucket|jira|pagerduty|"
    r"alertmanager|grafana)\b",
    re.IGNORECASE,
)
# What the core may say anyway: a Rich icon symbol, and the 0.1/0.2.0 names the
# upgrade converts.
ALLOWED = {
    "board.rich.json": ['"icon": "alert"'],
    # The 0.2.0 settings the guard tolerates until the upgrade's settings write.
    "guard.sql": ["`tickets` (0.2.0)", "'tickets')", "ticket.* rules (0.2.0)", "'ticket.')"],
}
CONVERTS_OLD_NAMES = {"migrate.json"}
# The skill that teaches an agent to set a board up; it is part of the core.
GUIDE = PACKAGE.parent / "cognis_work_board.md"


def core_files() -> list[Path]:
    return [GUIDE] + sorted(
        path
        for path in PACKAGE.rglob("*")
        if path.is_file()
        and path.suffix in {".json", ".md", ".sql", ".py"}
        and path.relative_to(PACKAGE).parts[0] != "presets"
        and path.name not in {"CHANGELOG.md", *CONVERTS_OLD_NAMES}
    )


def test_the_core_package_names_no_domain() -> None:
    found = []
    for path in core_files():
        text = path.read_text()
        for allowed in ALLOWED.get(path.name, []):
            assert allowed in text, (path.name, allowed)
            text = text.replace(allowed, "")
        for n, line in enumerate(text.splitlines(), 1):
            found += [f"{path.relative_to(PACKAGE.parent)}:{n}: {m}" for m in DOMAIN.findall(line)]
    assert found == []


def settings_rows() -> dict[str, Any]:
    manifest = json.loads((PACKAGE / "cognis-package.json").read_text())
    (settings,) = [r for r in manifest["resources"] if r["key"] == "settings"]
    return settings["rows"]


def preset_rows() -> dict[str, str]:
    """The presets' settings rows, as the setup writes them from the package files."""
    return {
        key: (PACKAGE / value["$asset"]).read_text()
        for key, value in settings_rows().items()
        if key.startswith("preset_")
    }


def ledger(meta: dict[str, Any]) -> duckdb.DuckDBPyConnection:
    """The vocabulary views over a ledger's settings, as the setup writes them."""
    db = duckdb.connect()
    db.execute("ATTACH ':memory:' AS w")
    db.execute("USE w")
    db.execute("CREATE TABLE meta (key VARCHAR PRIMARY KEY, value VARCHAR)")
    rows = {
        "sources": "[]",
        "kinds": "[]",
        "lanes": "[]",
        "areas": "null",
        **preset_rows(),
        **meta,
    }
    for key, value in rows.items():
        db.execute("INSERT INTO meta VALUES (?, ?)", [key, value])
    db.execute((PACKAGE / "lanes.sql").read_text())
    return db


def rows(db: duckdb.DuckDBPyConnection, query: str) -> list[tuple[Any, ...]]:
    return db.execute(query).fetchall()


@pytest.mark.parametrize("presets", ["[]", "null"])
def test_a_setup_without_a_preset_has_no_kinds(presets: str) -> None:
    db = ledger({"presets": presets})
    assert rows(db, "SELECT * FROM kind_defs") == []
    assert rows(db, "SELECT * FROM lane_map") == []
    assert rows(db, "SELECT * FROM source_verbs") == []
    # Its own kinds are the whole vocabulary, with the statuses only the merge writes.
    own = [
        {"kind": "chore", "family": "task", "statuses": [{"status": "open", "lane": "needs_you"}]}
    ]
    db.execute("UPDATE meta SET value = ? WHERE key = 'kinds'", [json.dumps(own)])
    assert rows(db, "SELECT kind, family FROM kind_defs") == [("chore", "task")]
    assert rows(db, "SELECT kind, status, lane FROM lane_map ORDER BY status") == [
        ("chore", "expired", "done"),
        ("chore", "gone", "done"),
        ("chore", "open", "needs_you"),
        ("chore", "unknown", "watch"),
    ]
    # A setup that has one of those statuses itself keeps its own lane, once.
    own[0]["statuses"].append({"status": "expired", "lane": "watch"})
    db.execute("UPDATE meta SET value = ? WHERE key = 'kinds'", [json.dumps(own)])
    assert rows(db, "SELECT lane FROM lane_map WHERE status = 'expired'") == [("watch",)]


def test_a_later_preset_and_the_setup_override_an_earlier_one() -> None:
    db = ledger(
        {
            "presets": json.dumps(PRESETS),
            "kinds": json.dumps([{"kind": "request", "family": "task"}]),
            "lanes": json.dumps([{"kind": "request", "status": "unanswered", "lane": "watch"}]),
        }
    )
    assert rows(db, "SELECT family FROM kind_defs WHERE kind = 'request'") == [("task",)]
    assert rows(
        db, "SELECT lane FROM lane_map WHERE kind = 'request' AND status = 'unanswered'"
    ) == [("watch",)]


@pytest.mark.parametrize("preset", PRESETS)
def test_every_preset_is_a_valid_vocabulary(preset: str) -> None:
    data = json.loads((PACKAGE / f"presets/{preset}.json").read_text())
    assert data["id"] == preset
    db = ledger({"presets": json.dumps([preset])})
    kinds = dict(rows(db, "SELECT kind, family FROM kind_defs"))
    assert kinds and set(kinds.values()) <= FAMILIES
    files = [
        json.loads(text)
        for key, text in preset_rows().items()
        if key == f"preset_{preset}" or key.startswith(f"preset_{preset}/")
    ]
    assert len(kinds) == len({k["kind"] for part in files for k in part.get("kinds", [])})
    # Every kind's statuses have a lane, a label and a definition; severities are closed.
    lanes = rows(db, "SELECT kind, status, lane, label, definition, severity FROM lane_map")
    assert {kind for kind, *_ in lanes} == set(kinds)
    for kind, status, lane, label, definition, severity in lanes:
        assert lane in {"needs_you", "waiting", "watch", "done"}, (kind, status)
        assert definition, (kind, status)
        assert status == "unknown" or json.loads(label)["en"], (kind, status)
        assert severity in {None, "high", "medium", "low"}, (kind, status)
    roles = dict(rows(db, "SELECT kind, role FROM link_roles"))
    assert set(roles) == set(kinds)
    assert set(roles.values()) <= set(get_args(LinkRole))
    for area in data.get("areas", []):
        assert re.fullmatch(r"[a-z][a-z0-9_]{0,31}", area["id"]) and area["id"] != "other"
        assert set(area["match"].get("families", [])) <= FAMILIES
        assert set(area["match"].get("kinds", [])) <= set(kinds)
    assert len(data.get("areas", [])) <= 6
    for action in data.get("source_actions", []):
        assert set(action["kinds"]) <= set(kinds), action


def test_every_settings_value_reads_back_within_the_data_result_cap() -> None:
    # The setup reads its settings back one row per page of a data result, which a
    # 24,000-byte cap cuts; a package value has to leave room for that to grow.
    for key, value in settings_rows().items():
        if isinstance(value, dict) and "$asset" in value:
            text = (PACKAGE / value["$asset"]).read_text()
            row = json.dumps({"k": key, "v": text}, separators=(",", ":"))
            assert len(row.encode()) <= 12_000, key


def test_the_policy_knows_every_action_kind_and_target_type() -> None:
    policy = (PACKAGE / "policy.sql").read_text()
    for kind, types in WORK_ACTION_TARGET_TYPES.items():
        assert f"('{kind.value}', [{', '.join(repr(t) for t in types)}])" in policy, kind
