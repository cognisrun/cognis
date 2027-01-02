"""How an executor is isolated from the machine it runs on.

Intaris's ``rules`` profile allows more on an isolated executor than on a
personal machine. Only an administrator decides that: the value Intaris gets is
the ``isolation`` key of the executor's controller-owned configuration
(``executors.config``), ``unknown`` until an administrator sets it. What the
executor reports about itself is telemetry for the UI, never policy.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, cast, get_args

ExecutorIsolation = Literal["kubernetes_pod", "container", "host", "unknown"]

#: Executor environment variable an administrator sets to override detection.
ISOLATION_OVERRIDE_ENV = "COGNIS_EXECUTOR_ISOLATION"

#: Key of the administrator's value in the executor's stored configuration.
ISOLATION_CONFIG_KEY = "isolation"

ISOLATION_VALUES = frozenset(get_args(ExecutorIsolation))


def parse_isolation(value: object) -> ExecutorIsolation:
    """Return a known isolation value; anything else is ``unknown``."""
    text = str(value).strip().lower() if value is not None else ""
    return cast(ExecutorIsolation, text) if text in ISOLATION_VALUES else "unknown"


def configured_isolation(config: Mapping[str, Any] | None) -> ExecutorIsolation:
    """The isolation an administrator set on the executor record."""
    return parse_isolation((config or {}).get(ISOLATION_CONFIG_KEY))
