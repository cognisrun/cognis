"""A controller's process role decides which lease-owned background loops it runs."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import cognis.api.app as app_module
from cognis.config import load_config
from cognis.store.coordination import DatabaseLeaseStore

# The cluster-wide singleton loops that worker processes take over.
BACKGROUND_LEASES = frozenset(
    {
        "maintenance:artifacts",
        "maintenance:storage-inventory",
        "maintenance:content-lifecycle",
        "maintenance:content-lifecycle-rules",
        "maintenance:tool-outputs",
        "deliverable-audio-jobs",
        "harness-sessions",
        "recording-transcriptions",
        "video-provider-jobs",
        "binary-transfer-cleanup",
        "untitled-conversation-titles",
        "provider-monitor-scheduler",
        "cognis:observability:v2",
        "conversation-recap-scan",
    }
)


@pytest.mark.parametrize(("role", "expected"), [("all", BACKGROUND_LEASES), ("api", frozenset())])
def test_api_role_never_acquires_a_background_lease(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, role: str, expected: frozenset[str]
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_INTARIS_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("COGNIS_MNEMORY_URL", "http://127.0.0.1:1")
    # Roles other than "all" require HA infrastructure (PostgreSQL, S3). What the
    # lifespan starts depends on the role alone, so a simple config carries it here.
    config = dataclasses.replace(load_config(), process_role=role)
    monkeypatch.setattr(app_module, "load_config", lambda: config)
    acquired: set[str] = set()
    acquire = DatabaseLeaseStore.acquire

    async def recording_acquire(
        self: DatabaseLeaseStore, resource_key: str, *args: Any, **kwargs: Any
    ) -> Any:
        acquired.add(resource_key)
        return await acquire(self, resource_key, *args, **kwargs)

    monkeypatch.setattr(DatabaseLeaseStore, "acquire", recording_acquire)

    with TestClient(app_module.create_app()) as client:
        assert client.portal is not None
        # A background loop asks for its lease as soon as it starts. An api process
        # gets two seconds to (wrongly) do the same.
        deadline = time.monotonic() + (15 if expected else 2)
        while time.monotonic() < deadline and not (expected and acquired >= expected):
            client.portal.call(asyncio.sleep, 0.1)

    assert acquired & BACKGROUND_LEASES == expected
