"""Detect whether this executor runs in a pod, a container or on a host."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from cognis.models.executor_isolation import (
    ISOLATION_OVERRIDE_ENV,
    ExecutorIsolation,
    parse_isolation,
)

_CONTAINER_CGROUP_MARKERS = ("docker", "containerd", "kubepods", "libpod", "lxc", "crio")


def detect_isolation(
    environ: Mapping[str, str] | None = None, root: Path = Path("/")
) -> ExecutorIsolation:
    """Return the executor's isolation, honouring an administrator override.

    An override that is not a known value reports ``unknown`` rather than a
    guess, so a typo never makes a personal machine look isolated.
    """
    env = os.environ if environ is None else environ
    override = env.get(ISOLATION_OVERRIDE_ENV, "").strip()
    if override:
        return parse_isolation(override)
    if env.get("KUBERNETES_SERVICE_HOST"):
        return "kubernetes_pod"
    if (root / ".dockerenv").exists() or (root / "run/.containerenv").exists():
        return "container"
    try:
        cgroup = (root / "proc/1/cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "unknown"
    if any(marker in cgroup for marker in _CONTAINER_CGROUP_MARKERS):
        return "container"
    return "host"
