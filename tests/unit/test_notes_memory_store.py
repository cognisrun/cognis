"""Notes memory stores: real artifacts, real evaluation worker, real DuckDB."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa

from cognis.providers.memory.notes.provider import NoteInput, NotesMemoryProvider
from cognis.providers.memory.notes.store import NotesStoreError, NotesStores, StoreKey
from cognis.runtime_context import scoped_runtime_context
from cognis.store.models import ArtifactRecordRow
from tests.unit.package_env import ATLAS, BROOK, OWNER, package_env

pytestmark = pytest.mark.asyncio

PROFILE = [
    NoteInput("fact", "Manželka se jmenuje Eva a pracuje v Praze.", True, "user", True),
    NoteInput("fact", "Dcera chodí do školky v Brně.", True, "user", True),
]
AGENT = [
    NoteInput(
        "procedure", "Deploy rollout goes through the staging cluster first.", False, "agent", False
    ),
    NoteInput("fact", "The Kubernetes cluster runs on three nodes.", False, "agent", False),
    NoteInput(
        "decision",
        "New agents get the notes memory backend by default.",
        False,
        "agent",
        False,
        aliases=("default memory",),
    ),
]


def _provider(env) -> NotesMemoryProvider:
    return NotesMemoryProvider(NotesStores(session_factory=env.factory, artifact_store=env.store))


async def _rows(env, purpose: str) -> list[ArtifactRecordRow]:
    async with env.factory() as db:
        result = await db.execute(
            sa.select(ArtifactRecordRow)
            .where(ArtifactRecordRow.purpose == purpose)
            .order_by(ArtifactRecordRow.revision)
        )
        return list(result.scalars())


async def test_search_ranks_inflected_czech_and_english_queries(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        saved = [
            *await memory.add(ATLAS, OWNER, PROFILE, call_id="call-1"),
            *await memory.add(ATLAS, OWNER, AGENT, call_id="call-2"),
        ]
        ids = [note["id"] for note in saved]
        wife, daughter, deploy, kubernetes, default = ids

        async def top(query: str) -> str:
            found = await memory.search(ATLAS, OWNER, [query])
            return found[0]["id"]

        assert await top("manželce") == wife
        assert await top("Prahy") == wife
        assert await top("školce dcery") == daughter
        assert await top("deploy rollout") == deploy
        assert await top("kubernetes cluster") == kubernetes
        assert await top("default memory") == default
        assert await memory.search(ATLAS, OWNER, ["xylofon"]) == []

        # The person's notes live in the profile, readable by every notes agent.
        brook_view = await memory.search(BROOK, OWNER, ["manželka"])
        assert [note["id"] for note in brook_view] == [wife]
        assert await memory.search(BROOK, OWNER, ["kubernetes"]) == []


async def test_each_store_is_one_owned_lineage_of_duckdb_revisions(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        await memory.add(ATLAS, OWNER, [AGENT[0]], call_id="call-1")
        (person,) = await memory.add(ATLAS, OWNER, [PROFILE[0]], call_id="call-2")
        await memory.add(ATLAS, OWNER, [AGENT[1]], call_id="call-3")
        assert person["about"] == "person"
        await memory.delete(ATLAS, OWNER, person["id"], call_id="call-4")

        agent_rows = await _rows(env, "memory_notes")
        assert [row.revision for row in agent_rows] == [1, 2, 3]
        assert {row.filename for row in agent_rows} == {"dataset.duckdb"}
        assert len({row.lineage_id or row.artifact_id for row in agent_rows}) == 1
        assert {(row.owner_email, row.owner_agent_id) for row in agent_rows} == {(OWNER, ATLAS)}
        profile_rows = await _rows(env, "memory_profile")
        assert [row.revision for row in profile_rows] == [1, 2, 3]
        assert {row.filename for row in profile_rows} == {"dataset.duckdb"}
        assert {row.owner_email for row in profile_rows} == {OWNER}
        assert {row.owner_agent_id for row in profile_rows} == {None}


async def test_write_over_budget_publishes_nothing(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        # Each index line is '- <10-char id> (fact) (inferred) "<87 chars>"': 120
        # characters, so the 12,000-character index holds exactly 100 of these notes.
        batch = [
            NoteInput("fact", "Long note " + "x" * 77, False, "agent", False) for _ in range(20)
        ]
        for index in range(5):
            await memory.add(ATLAS, OWNER, batch, call_id=f"fill-{index}")
        usage = await memory.usage(ATLAS, OWNER)
        assert (usage["notes"], usage["index_chars"]) == (100, 12000)
        # Usage also tells the idle pass when the notes were first written and
        # last consolidated.
        assert usage["last_consolidated"] is None
        assert usage["first_written"].startswith(str(datetime.now(UTC).year))
        await memory.mark_consolidated(ATLAS, OWNER, call_id="consolidate-1")
        assert (await memory.usage(ATLAS, OWNER))["last_consolidated"] is not None
        before = await _rows(env, "memory_notes")

        with pytest.raises(NotesStoreError) as refused:
            await memory.add(ATLAS, OWNER, [AGENT[0]], call_id="one-more")
        assert refused.value.code == "memory_budget_exceeded"
        assert "Consolidate" in refused.value.message
        assert [row.artifact_id for row in await _rows(env, "memory_notes")] == [
            row.artifact_id for row in before
        ]
        assert (await memory.usage(ATLAS, OWNER))["notes"] == 100


async def test_update_keeps_history_and_refuses_a_stale_revision(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        (note,) = await memory.add(ATLAS, OWNER, [AGENT[1]], call_id="call-1")
        updated = await memory.update(
            ATLAS,
            OWNER,
            note["id"],
            call_id="call-2",
            expected_revision=1,
            body="The Kubernetes cluster runs on five nodes.",
            reason="scaled up",
        )
        assert updated["revision"] == 2
        assert updated["body"] == "The Kubernetes cluster runs on five nodes."
        found = await memory.search(ATLAS, OWNER, ["five nodes"])
        assert [row["id"] for row in found] == [note["id"]]

        with pytest.raises(NotesStoreError) as stale:
            await memory.update(
                ATLAS,
                OWNER,
                note["id"],
                call_id="call-3",
                expected_revision=1,
                body="Stale edit.",
            )
        assert stale.value.code == "memory_revision_conflict"
        with pytest.raises(NotesStoreError) as missing:
            await memory.delete(ATLAS, OWNER, "n000000000", call_id="call-4")
        assert missing.value.code == "memory_not_found"


async def test_a_batch_for_both_stores_is_refused_before_anything_is_written(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        with pytest.raises(NotesStoreError) as mixed:
            await memory.add(ATLAS, OWNER, [PROFILE[0], AGENT[0]], call_id="call-1")
        assert mixed.value.code == "memory_mixed_stores"
        assert await _rows(env, "memory_profile") == []
        assert await _rows(env, "memory_notes") == []


async def test_project_notes_expire_after_30_days_unless_the_person_said_otherwise(
    tmp_path: Path,
) -> None:
    def days_left(note: dict) -> int:
        return (datetime.fromisoformat(str(note["expires"])) - datetime.now(UTC)).days

    async with package_env(tmp_path) as env:
        memory = _provider(env)
        inferred, fact = await memory.add(
            ATLAS,
            OWNER,
            [
                NoteInput(
                    "project",
                    "Migration runs this quarter.",
                    False,
                    "agent",
                    False,
                    expires_days=365,
                ),
                NoteInput("fact", "The staging cluster is in Brno.", False, "agent", False),
            ],
            call_id="call-1",
        )
        (stated,) = await memory.add(
            ATLAS,
            OWNER,
            [
                NoteInput(
                    "project",
                    "Kitchen rebuild lasts until autumn.",
                    True,
                    "user",
                    True,
                    expires_days=200,
                )
            ],
            call_id="call-2",
        )
        by_id = {n["id"]: n for n in await memory.get(ATLAS, OWNER, [inferred["id"], fact["id"]])}
        assert days_left(by_id[inferred["id"]]) in (29, 30)
        assert by_id[fact["id"]]["expires"] is None
        assert days_left((await memory.get(ATLAS, OWNER, [stated["id"]]))[0]) in (199, 200)

        # A fact that becomes a project note gets the project expiry, and an
        # unverified update cannot extend it.
        changed = await memory.update(
            ATLAS, OWNER, fact["id"], call_id="call-3", expected_revision=1, kind="project"
        )
        assert days_left(changed) in (29, 30)
        extended = await memory.update(
            ATLAS, OWNER, fact["id"], call_id="call-4", expected_revision=2, expires_days=365
        )
        assert days_left(extended) in (29, 30)


async def test_deleting_a_note_removes_its_history(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        (note,) = await memory.add(ATLAS, OWNER, [AGENT[1]], call_id="call-1")
        await memory.update(
            ATLAS,
            OWNER,
            note["id"],
            call_id="call-2",
            expected_revision=1,
            body="The Kubernetes cluster runs on five nodes.",
        )
        agent_key, _ = memory.keys(ATLAS, OWNER)
        history = "SELECT count(*) AS n FROM s.note_history"
        assert (await memory.stores.read(agent_key, history))[0]["n"] == 1
        await memory.delete(ATLAS, OWNER, note["id"], call_id="call-3")
        assert (await memory.stores.read(agent_key, history))[0]["n"] == 0
        assert await memory.search(ATLAS, OWNER, ["kubernetes"]) == []


async def test_consolidation_purges_notes_decayed_for_90_days(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        old, recent, live = await memory.add(
            ATLAS,
            OWNER,
            [
                NoteInput("fact", "Old decayed fact.", False, "agent", False),
                NoteInput("fact", "Recently decayed fact.", False, "agent", False),
                NoteInput("fact", "Live fact.", False, "agent", False),
            ],
            call_id="call-1",
        )
        agent_key, _ = memory.keys(ATLAS, OWNER)
        await memory.stores.write(
            agent_key,
            [
                "UPDATE s.notes SET expires = now() - to_days(91) WHERE id = $old",
                "UPDATE s.notes SET expires = now() - to_days(10) WHERE id = $recent",
            ],
            {"old": old["id"], "recent": recent["id"]},
            call_id="age",
            commit="test: age notes",
        )
        await memory.mark_consolidated(ATLAS, OWNER, call_id="consolidate-1")
        remaining = await memory.list(ATLAS, OWNER, include_decayed=True)
        assert sorted(n["id"] for n in remaining) == sorted([recent["id"], live["id"]])


async def test_a_read_that_must_be_complete_fails_when_cut_short(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        await memory.add(ATLAS, OWNER, [AGENT[0]], call_id="call-1")
        agent_key, _ = memory.keys(ATLAS, OWNER)
        # Far more than the SQL worker returns in one result.
        large = "SELECT repeat('x', 1000) AS pad FROM range(100)"
        with pytest.raises(NotesStoreError) as cut:
            await memory.stores.read(agent_key, large)
        assert cut.value.code == "memory_result_too_large"
        assert len(await memory.stores.read(agent_key, large, partial=True)) < 100


async def test_long_words_add_no_trigram_terms(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        token = "a1b2c3d4" * 8  # one 64-character word
        await memory.add(
            ATLAS,
            OWNER,
            [NoteInput("fact", f"Build hash {token}.", False, "agent", False)],
            call_id="call-1",
        )
        agent_key, _ = memory.keys(ATLAS, OWNER)
        terms = await memory.stores.read(
            agent_key, "SELECT field, count(*) AS n FROM s.note_terms GROUP BY field ORDER BY field"
        )
        # "  b", " bu", ..., "ld ": six trigrams of "build", five of "hash"; the
        # 64-character word only as a word.
        assert {row["field"]: row["n"] for row in terms} == {"t": 11, "w": 3}
        assert [n["body"] for n in await memory.search(ATLAS, OWNER, [token])] == [
            f"Build hash {token}."
        ]


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_concurrent_adds_keep_every_note(tmp_path: Path, backend: str) -> None:
    """Concurrent first writes create one store and lose no saved note."""
    async with package_env(tmp_path, backend) as env:
        memory = _provider(env)
        results = await asyncio.gather(
            *(
                memory.add(
                    ATLAS,
                    OWNER,
                    [NoteInput("fact", f"Parallel fact {i}.", False, "agent", False)],
                    call_id=f"call-{i}",
                )
                for i in range(3)
            ),
            return_exceptions=True,
        )
        saved = [r for r in results if not isinstance(r, BaseException)]
        busy = [r for r in results if isinstance(r, BaseException)]
        assert all(isinstance(e, NotesStoreError) and e.code == "memory_store_busy" for e in busy)
        listed = await memory.list(ATLAS, OWNER)
        assert sorted(n["body"] for n in listed) == sorted(
            f"Parallel fact {i}." for i, r in enumerate(results) if not isinstance(r, BaseException)
        )
        assert len(saved) >= 2
        # The empty store, then one revision per saved call.
        assert len(await _rows(env, "memory_notes")) == 1 + len(saved)


async def test_prompt_sections_render_both_stores(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        memory = _provider(env)
        with scoped_runtime_context(user_email=OWNER, agent_id=ATLAS):
            assert await memory.load_session_identity() == {"core_memories": None}
        await memory.add(ATLAS, OWNER, [PROFILE[0]], call_id="call-1")
        saved = [None, *await memory.add(ATLAS, OWNER, [AGENT[0]], call_id="call-2")]
        with scoped_runtime_context(user_email=OWNER, agent_id=ATLAS):
            identity = await memory.load_session_identity()
        assert identity["core_memories"] == (
            "## About the person\n"
            '- The person said: "Manželka se jmenuje Eva a pracuje v Praze."\n\n'
            "## Memory index\n"
            "One line per note. Read a note in full with memory_search or memory_list.\n"
            f"- {saved[1]['id']} (procedure) (inferred) "
            '"Deploy rollout goes through the staging cluster first."'
        )
        assert StoreKey(OWNER, None).profile


async def test_the_library_names_the_stores_after_whose_memory_they_hold(tmp_path: Path) -> None:
    from cognis.core.library import LibraryFilters, browse

    async with package_env(tmp_path) as env:
        await _provider(env).add(ATLAS, OWNER, [PROFILE[0]], call_id="call-1")
        await _provider(env).add(ATLAS, OWNER, [AGENT[0]], call_id="call-2")
        async with env.factory() as db:
            page = await browse(db, OWNER, LibraryFilters(kind="artifact"))
            found = await browse(db, OWNER, LibraryFilters(kind="artifact", q="memory"))
        assert sorted((item.title, item.origin) for item in page.items) == [
            ("About you", "memory"),
            (f"Memory · {ATLAS}", "memory"),
        ]
        assert [item.title for item in found.items] == [f"Memory · {ATLAS}"]
