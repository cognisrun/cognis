"""Copying an agent's memories between Mnemory and notes, with real notes stores."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from cognis.providers.memory.migration import copy_mnemory_to_notes, copy_notes_to_mnemory
from cognis.providers.memory.notes.provider import NoteInput, NotesMemoryProvider
from cognis.providers.memory.notes.store import NotesStores
from tests.unit.package_env import ATLAS, OWNER, package_env

pytestmark = pytest.mark.asyncio


class FakeMnemory:
    """Mnemory's browse and add endpoints for one person and agent, in memory.

    Pages hold at most ``page`` memories, fewer than an import asks for, as
    Mnemory's own pages may.
    """

    def __init__(self, memories: list[dict[str, Any]] | None = None, *, page: int = 2) -> None:
        self.memories = list(memories or [])
        self.page = page

    async def browse_memories(self, *, cursor, limit: int, agent_id: str, user_email: str):
        assert (agent_id, user_email) == (ATLAS, OWNER)
        start = int(cursor or 0)
        end = start + min(limit, self.page)
        return self.memories[start:end], str(end) if end < len(self.memories) else None

    async def add_memory_tool(self, arguments: dict[str, Any], *, agent_id: str, user_email: str):
        assert (agent_id, user_email) == (ATLAS, OWNER)
        if arguments["role"] == "assistant" and not arguments["infer"]:
            raise AssertionError("Mnemory refuses verbatim assistant memories")
        self.memories.append(
            {
                "id": f"m{len(self.memories)}",
                "memory": arguments["content"],
                "metadata": {
                    "role": arguments["role"],
                    "memory_type": arguments["memory_type"],
                    "labels": arguments["labels"],
                    "infer": arguments["infer"],
                },
            }
        )


def _memory(mid: str, text: str, role: str, memory_type: str) -> dict[str, Any]:
    return {"id": mid, "memory": text, "metadata": {"role": role, "memory_type": memory_type}}


def _notes(env) -> NotesMemoryProvider:
    return NotesMemoryProvider(NotesStores(session_factory=env.factory, artifact_store=env.store))


async def test_mnemory_memories_become_notes_once(tmp_path: Path) -> None:
    mnemory = FakeMnemory(
        [
            _memory("a1", "Prefers short answers in Czech.", "user", "preference"),
            _memory("a2", "Staging deploys run before production.", "assistant", "procedural"),
            _memory("a3", "Works on the billing migration this month.", "user", "context"),
        ]
    )
    async with package_env(tmp_path) as env:
        notes = _notes(env)
        first = await copy_mnemory_to_notes(
            mnemory, notes, agent_id=ATLAS, user_email=OWNER, run_id="run-1"
        )
        assert first.as_dict() == {"copied": 3, "already_copied": 0, "skipped": {}}

        listed = await notes.list(ATLAS, OWNER, limit=10)
        shown = {row["body"]: (row["about"], row["kind"], row["stated"]) for row in listed}
        assert shown == {
            "Prefers short answers in Czech.": ("person", "preference", False),
            "Staging deploys run before production.": ("agent", "procedure", False),
            "Works on the billing migration this month.": ("person", "project", False),
        }

        # A note merged away since the import is not brought back.
        merged = next(row for row in listed if row["body"].startswith("Prefers"))
        await notes.add(
            ATLAS,
            OWNER,
            [NoteInput("preference", "Answers: short, Czech.", True, "user", False)],
            call_id="merge-1",
        )
        replacement = next(
            row
            for row in await notes.list(ATLAS, OWNER, limit=10)
            if row["body"].startswith("Answers")
        )
        await notes.update(
            ATLAS,
            OWNER,
            merged["id"],
            call_id="merge-2",
            expected_revision=1,
            superseded_by=replacement["id"],
        )
        mnemory.memories.append(_memory("a4", "Has a dog called Rex.", "user", "fact"))
        again = await copy_mnemory_to_notes(
            mnemory, notes, agent_id=ATLAS, user_email=OWNER, run_id="run-2"
        )
        assert again.as_dict() == {"copied": 1, "already_copied": 3, "skipped": {}}
        bodies = [row["body"] for row in await notes.list(ATLAS, OWNER, limit=10)]
        assert "Prefers short answers in Czech." not in bodies
        assert "Has a dog called Rex." in bodies


async def test_an_import_runs_again_after_the_person_deleted_an_imported_note(
    tmp_path: Path,
) -> None:
    mnemory = FakeMnemory(
        [
            _memory("a1", "Prefers short answers in Czech.", "user", "preference"),
            _memory("a2", "Drinks tea, not coffee.", "user", "preference"),
        ]
    )
    async with package_env(tmp_path) as env:
        notes = _notes(env)
        first = await copy_mnemory_to_notes(
            mnemory, notes, agent_id=ATLAS, user_email=OWNER, run_id="run-1"
        )
        assert first.copied == 2
        deleted = next(
            row
            for row in await notes.list(ATLAS, OWNER, limit=10)
            if row["body"].startswith("Prefers")
        )
        await notes.delete(ATLAS, OWNER, deleted["id"], call_id="delete-1")
        mnemory.memories.append(_memory("a3", "Has a dog called Rex.", "user", "fact"))

        again = await copy_mnemory_to_notes(
            mnemory, notes, agent_id=ATLAS, user_email=OWNER, run_id="run-2"
        )
        assert again.as_dict() == {"copied": 2, "already_copied": 1, "skipped": {}}
        assert sorted(row["body"] for row in await notes.list(ATLAS, OWNER, limit=10)) == [
            "Drinks tea, not coffee.",
            "Has a dog called Rex.",
            "Prefers short answers in Czech.",
        ]


async def test_an_import_over_budget_keeps_what_fits(tmp_path: Path) -> None:
    # 60 profile lines of about 200 characters are over the 6000-character budget.
    person = [_memory(f"p{i}", f"Fact number {i}: " + "x" * 190, "user", "fact") for i in range(60)]
    agent = [_memory("g1", "The cluster has three nodes.", "assistant", "fact")]
    async with package_env(tmp_path) as env:
        notes = _notes(env)
        result = await copy_mnemory_to_notes(
            FakeMnemory(person + agent, page=25),
            notes,
            agent_id=ATLAS,
            user_email=OWNER,
            run_id="run-1",
        )
        usage = await notes.usage(ATLAS, OWNER)
        assert result.copied == usage["profile_notes"] + usage["notes"]
        assert usage["notes"] == 1 and 0 < usage["profile_notes"] < 60
        assert result.skipped == {"over_budget": 60 - usage["profile_notes"]}
        assert usage["profile_chars"] <= usage["profile_budget_chars"]


def test_the_owner_imports_mnemory_memories_into_a_notes_agent(monkeypatch, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from cognis.api.app import create_app
    from tests.unit.test_agent_routes_system import _auth_headers, _seed_user

    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_MNEMORY_URL", "http://mnemory.example.org")
    with TestClient(create_app()) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(_seed_user, client.app, "other@example.com")
        memories = [_memory("a1", "Prefers tea.", "user", "preference")]

        async def browse_memories(*, cursor, limit, agent_id, user_email):
            assert (agent_id, user_email) == ("notes-agent", "user@example.com")
            return memories[:limit], None

        monkeypatch.setattr(
            client.app.state.providers.memory.provider("mnemory"),
            "browse_memories",
            browse_memories,
        )
        monkeypatch.setattr(
            client.app.state.providers.memory.provider("mnemory"),
            "replace_bootstrap_identity",
            AsyncMock(),
        )
        headers = _auth_headers(client.app, email="user@example.com")
        for agent_id, backend in (("notes-agent", "notes"), ("mnemory-agent", "mnemory")):
            created = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "agent_id": agent_id,
                    "name": "Agent",
                    "status": "draft",
                    "capabilities": {"memory_backend": backend},
                },
            )
            assert created.status_code == 200, created.text

        url = "/api/v1/agents/notes-agent/memory/import"
        first = client.post(url, headers=headers, json={"source": "mnemory"})
        assert first.status_code == 200, first.text
        assert first.json() == {
            "source": "mnemory",
            "target": "notes",
            "copied": 1,
            "already_copied": 0,
            "skipped": {},
        }
        again = client.post(url, headers=headers, json={"source": "mnemory"})
        assert (again.json()["copied"], again.json()["already_copied"]) == (0, 1)

        # While another import into this agent's memory of the person runs, a
        # second one is refused rather than run beside it.
        # So is one while another agent's import writes the person's shared memory.
        from cognis.providers.memory.migration import import_lease_key, person_import_lease_key
        from cognis.store.coordination import DatabaseLeaseStore

        leases = DatabaseLeaseStore(client.app.state.session_factory)
        for key in (
            import_lease_key("notes-agent", "user@example.com"),
            person_import_lease_key("user@example.com"),
        ):
            held = client.portal.call(lambda key=key: leases.acquire(key, "other", ttl_seconds=60))
            assert held is not None
            busy = client.post(url, headers=headers, json={"source": "mnemory"})
            assert busy.status_code == 409
            assert busy.json()["error"]["code"] == "memory_import_running"
            client.portal.call(leases.release, held)
            assert client.post(url, headers=headers, json={"source": "mnemory"}).status_code == 200

        same = client.post(
            "/api/v1/agents/mnemory-agent/memory/import",
            headers=headers,
            json={"source": "mnemory"},
        )
        assert same.status_code == 409
        assert same.json()["error"]["code"] == "memory_import_unsupported"
        stranger = client.post(
            url,
            headers=_auth_headers(client.app, email="other@example.com"),
            json={"source": "mnemory"},
        )
        assert stranger.status_code in (403, 404)


async def test_notes_go_back_to_mnemory_once_as_written(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        notes = _notes(env)
        await notes.add(
            ATLAS,
            OWNER,
            [NoteInput("preference", "Prefers tea.", True, "user", True, evidence="I like tea")],
            call_id="seed-1",
        )
        await notes.add(
            ATLAS,
            OWNER,
            [NoteInput("procedure", "Run the linter before commits.", False, "agent", False)],
            call_id="seed-2",
        )
        mnemory = FakeMnemory()
        result = await copy_notes_to_mnemory(notes, mnemory, agent_id=ATLAS, user_email=OWNER)
        assert result.as_dict() == {
            "copied": 1,
            "already_copied": 0,
            "skipped": {"agent_notes": 1},
        }
        (copied,) = mnemory.memories
        assert copied["memory"] == "Prefers tea."
        assert copied["metadata"]["memory_type"] == "preference"
        # Stored as written, never through extraction.
        assert copied["metadata"]["infer"] is False
        assert copied["metadata"]["labels"]["origin"].startswith("notes:")

        again = await copy_notes_to_mnemory(notes, mnemory, agent_id=ATLAS, user_email=OWNER)
        assert (again.copied, again.already_copied) == (0, 1)
        assert len(mnemory.memories) == 1
        # The import deletes nothing in the source.
        assert len(await notes.list(ATLAS, OWNER, limit=10)) == 2


async def test_a_note_origin_is_stored_once_per_store(tmp_path: Path) -> None:
    """Two writes of one origin (imports that ran side by side) keep one note."""
    async with package_env(tmp_path) as env:
        notes = _notes(env)
        for call_id in ("import-a", "import-b"):
            await notes.add(
                ATLAS,
                OWNER,
                [
                    NoteInput(
                        "fact",
                        "Has a dog called Rex.",
                        True,
                        "user",
                        False,
                        origin_ref="mnemory:a1",
                    )
                ],
                call_id=call_id,
            )
        listed = await notes.list(ATLAS, OWNER, limit=10)
        assert [row["body"] for row in listed] == ["Has a dog called Rex."]
        found = await notes.search(ATLAS, OWNER, ["dog Rex"])
        assert [row["id"] for row in found] == [listed[0]["id"]]
