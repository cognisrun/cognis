"""The LongMemEval harness plans a run without calling anything unless a run is approved."""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parents[2] / "scripts" / "eval" / "longmemeval" / "run.py"


def _harness():
    spec = importlib.util.spec_from_file_location("longmemeval_run", HARNESS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _dataset(tmp_path: Path) -> Path:
    items = [
        {
            "question_id": "q1",
            "question_type": "single-session-user",
            "question": "What is my dog's name?",
            "answer": "Rex",
            "question_date": "2024/05/01",
            "haystack_dates": ["2024/04/01", "2024/04/02"],
            "haystack_sessions": [
                [{"role": "user", "content": "My dog is called Rex."}],
                [
                    {"role": "user", "content": "I like tea."},
                    {"role": "assistant", "content": "Noted."},
                ],
            ],
        },
        {
            "question_id": "q2",
            "question_type": "temporal-reasoning",
            "question": "When did I move?",
            "answer": "March",
            "question_date": "2024/05/01",
            "haystack_dates": ["2024/03/10"],
            "haystack_sessions": [[{"role": "user", "content": "We moved in March."}]],
        },
    ]
    path = tmp_path / "longmemeval.json"
    path.write_text(json.dumps(items), encoding="utf-8")
    return path


def test_dry_run_counts_the_run_and_opens_no_connection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("a dry run must not connect")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    assert _harness().main([str(_dataset(tmp_path))]) == 0
    plan = json.loads(capsys.readouterr().out)
    # Two backends; q1 has 2 sessions + 1 question, q2 has 1 + 1.
    assert plan["dry_run"] is True
    assert plan["agents"] == 4
    assert plan["agent_turns"] == 2 * (3 + 2)
    assert plan["judge_calls"] == 4
    assert plan["question_types"] == {"single-session-user": 1, "temporal-reasoning": 1}


def test_a_real_run_needs_its_instance_and_models(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _harness().main([str(_dataset(tmp_path)), "--approved-run", "r1", "--limit", "1"])
