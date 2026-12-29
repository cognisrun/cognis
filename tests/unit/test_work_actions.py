"""The Work board action registry and its generated TypeScript (contract §2)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from cognis.core.work_actions import WORK_ACTION_PARAMS, WorkActionKind

ROOT = Path(__file__).resolve().parents[2]


def test_the_generated_typescript_is_current() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/generate_work_action_types.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_version_2_holds_the_contract_kinds() -> None:
    assert [kind.value for kind in WorkActionKind] == [
        "item.create",
        "item.update",
        "item.link",
        "item.plan",
        "pipeline.start",
        "promise.add",
        "watch.add",
        "record.create",
        "record.update",
        "source.action",
        "note.write",
        "message.draft",
        "message.send",
        "journal.capture",
    ]
    assert set(WORK_ACTION_PARAMS) == set(WorkActionKind)


def test_params_refuse_unknown_fields_and_plain_http_links() -> None:
    plan = WORK_ACTION_PARAMS[WorkActionKind.ITEM_PLAN]
    assert plan.model_validate({"item_id": "a", "plan_day": "2026-12-24"}).plan_day.day == 24
    with pytest.raises(ValidationError):
        plan.model_validate({"item_id": "a", "plan_day": "2026-12-24", "extra": 1})
    with pytest.raises(ValidationError):
        WORK_ACTION_PARAMS[WorkActionKind.ITEM_LINK].model_validate(
            {"item_id": "a", "link": {"system": "x", "kind": "task", "key": "k", "url": "http://x"}}
        )


def test_a_source_action_names_a_verb_and_the_objects_it_acts_on() -> None:
    params = WORK_ACTION_PARAMS[WorkActionKind.SOURCE_ACTION]
    valid = params.model_validate(
        {"verb": "acknowledge", "keys": ["mon:1"], "params": {"hours": 2}}
    )
    assert (valid.verb, valid.keys) == ("acknowledge", ["mon:1"])
    for invalid in (
        {"verb": "acknowledge", "keys": []},
        {"verb": "Acknowledge now", "keys": ["mon:1"]},
        {"verb": "silence", "keys": ["mon:1"], "params": {"until": {"nested": 1}}},
    ):
        with pytest.raises(ValidationError):
            params.model_validate(invalid)
