"""A controller that works for a program with an access key is killed, and another one goes on.

The tests are those for people on other instances (``test_a2a_crashes``).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

import cognis.core.a2a.tasks as tasks_module
from tests.unit.a2a_env import Instance, KeyController, fast_takeover, instance
from tests.unit.test_a2a_crashes import (
    test_a_message_is_answered_once_whenever_its_controller_dies,
    test_a_message_that_was_not_accepted_leaves_no_task,
    test_an_accepted_message_is_answered_without_a_repetition,
)

__all__ = [
    "test_a_message_is_answered_once_whenever_its_controller_dies",
    "test_a_message_that_was_not_accepted_leaves_no_task",
    "test_an_accepted_message_is_answered_without_a_repetition",
]


@pytest.fixture(params=["sqlite", "postgres"])
def here(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Instance]:
    fast_takeover(monkeypatch)
    monkeypatch.setattr(tasks_module, "_GRACE", timedelta(0))
    with instance(request.param, tmp_path, monkeypatch, controller=KeyController) as running:
        yield running
