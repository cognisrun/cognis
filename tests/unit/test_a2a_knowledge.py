"""Work for others uses the agent's own knowledge and skills and nothing else of its owner.

The default profile of people on other instances and of programs with a key
(``system:federation``) includes the knowledge base tools and ``skill_load`` (spec 08,
section 11.2). They reach the knowledge bases assigned to the agent and the skills attached
to it, never another one of its owner, nor the skills attached to all agents.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

import cognis.knowledgebase.vector as vector_module
from cognis.knowledgebase.vector import VectorSearchHit
from cognis.store.models import (
    KnowledgebaseArtifactRow,
    KnowledgebaseChunkRow,
    KnowledgebaseRow,
)
from cognis.store.queries import (
    assign_knowledgebase_to_agent,
    create_skill,
    get_agent,
    update_agent,
    upsert_model_routing,
)
from tests.unit.a2a_client_env import (
    GARDENER_PROMPT,
    Chat,
    add_agent,
    keep_file,
    share_gardener,
    usable_agent,
)
from tests.unit.a2a_env import World, call, say
from tests.unit.external_agents_env import Program, Setup, outside
from tests.unit.test_a2a_access_keys import issue
from tests.unit.test_federation_two_instances import (  # noqa: F401
    Application,
    authority,
    clock,
    pair,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
OWN_FACT = "Ferns like the shade of the north bed."
OTHER_FACT = "PRIVATE diary of alice"


class _Vectors:
    """Finds every chunk; the service keeps those of the knowledge base that was asked."""

    def __init__(self, **_: object) -> None:
        pass

    async def health(self) -> dict[str, object]:
        return {"ok": True}

    async def close(self) -> None:
        pass

    async def search(self, *_: object, **__: object) -> list[VectorSearchHit]:
        return [
            VectorSearchHit(point_id=f"v-{kb}", score=0.9, payload={"chunk_id": f"chunk_{kb}"})
            for kb in ("kb_own", "kb_other")
        ]


class _Embeddings:
    async def embed(self, texts: list[str], **_: object) -> list[list[float]]:
        return [[1.0, 0.5] for _ in texts]


@pytest.fixture(autouse=True)
def vectors(monkeypatch: pytest.MonkeyPatch) -> None:
    """A vector store that the applications find healthy when they start."""
    monkeypatch.setenv("COGNIS_KNOWLEDGEBASE_VECTOR_BACKEND", "qdrant")
    monkeypatch.setattr(vector_module, "QdrantVectorBackend", _Vectors)


async def knowledge(app: Application, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give alice two knowledge bases and assign only ``kb_own`` to the gardener."""
    service = app.app.state.knowledgebase_service
    assert service.enabled
    # Embeddings of the scripted model, which the test model does not make.
    monkeypatch.setattr(service, "_llm", _Embeddings())
    for kb, text in (("kb_own", OWN_FACT), ("kb_other", OTHER_FACT)):
        artifact_id = await keep_file(app, f"{kb}.txt", text.encode(), "gardener")
        async with app.app.state.session_factory() as session:
            session.add(KnowledgebaseRow(knowledgebase_id=kb, owner_email=app.email, name=kb))
            await session.flush()
            session.add(
                KnowledgebaseArtifactRow(
                    kb_artifact_id=f"kba_{kb}",
                    knowledgebase_id=kb,
                    artifact_id=artifact_id,
                    status="indexed",
                    active_generation=1,
                )
            )
            await session.flush()
            session.add(
                KnowledgebaseChunkRow(
                    chunk_id=f"chunk_{kb}",
                    knowledgebase_id=kb,
                    kb_artifact_id=f"kba_{kb}",
                    artifact_id=artifact_id,
                    generation=1,
                    chunk_index=0,
                    text=text,
                    text_hash=f"hash-{kb}",
                    locator={
                        "artifact_id": artifact_id,
                        "chunk_id": f"chunk_{kb}",
                        "chunk_index": 0,
                        "extraction_method": "text",
                    },
                    metadata_json={},
                    vector_id=f"v-{kb}",
                )
            )
            await session.commit()
    async with app.app.state.session_factory() as session:
        await assign_knowledgebase_to_agent(
            session, owner_email=app.email, knowledgebase_id="kb_own", agent_id="gardener"
        )
        await upsert_model_routing(session, task_type="embedding", provider_id=None, model="e")
        await session.commit()


def script(world: World) -> None:
    """The gardener searches and reads both knowledge bases, one call after the other."""
    calls = [
        call("knowledgebase_search", knowledgebase_id="kb_own", query="ferns"),
        call(
            "knowledgebase_read_source_context", knowledgebase_id="kb_own", chunk_id="chunk_kb_own"
        ),
        call("knowledgebase_search", knowledgebase_id="kb_other", query="diary"),
        call(
            "knowledgebase_read_source_context",
            knowledgebase_id="kb_other",
            chunk_id="chunk_kb_other",
        ),
    ]

    def answer(request: Any) -> Any:
        done = len(request.tool_results)
        return [calls[done]] if done < len(calls) else [say("Done.")]

    world.model.answer = answer


def results(world: World) -> tuple[list[str], set[str]]:
    """The tool results of the gardener's last turn, and the tools it was offered."""
    [last] = [r for r in world.model.requests if GARDENER_PROMPT in r.text][-1:]
    return [str(result) for result in last.tool_results], last.tools


def assert_only_its_own(world: World) -> None:
    found, tools = results(world)
    assert {"knowledgebase_search", "knowledgebase_read_source_context"} <= tools
    own_search, own_source, other_search, other_source = found
    assert "chunk_kb_own" in own_search and OWN_FACT in own_source
    everything = json.dumps(found)
    for denied in (other_search, other_source):
        assert "knowledgebase_not_found_or_unavailable" in denied
    assert OTHER_FACT not in everything and "chunk_kb_other" not in own_search + other_search


OWN_SKILL = "Turn the compost heap every week."
EVERY_AGENT_SKILL = "PRIVATE routine of every agent"
OTHER_SKILL = "PRIVATE recipe of alice"


async def skills(app: Application) -> dict[str, str]:
    """Give alice three skills, and attach only ``composting`` to the gardener."""
    async with app.app.state.session_factory() as session:
        made = {
            name: await create_skill(
                session,
                name=name,
                instructions=text,
                owner_email=app.email,
                auto_load=name == "everyday",
            )
            for name, text in (
                ("composting", OWN_SKILL),
                ("everyday", EVERY_AGENT_SKILL),
                ("recipes", OTHER_SKILL),
            )
        }
        agent = await get_agent(session, "gardener")
        assert agent is not None
        attached = [{"skill_id": made["composting"].skill_id, "enabled": True}]
        await update_agent(
            session, "gardener", updates={"skills": {**(agent.skills or {}), "items": attached}}
        )
        await session.commit()
    return {name: row.skill_id for name, row in made.items()}


def load_each(world: World, ids: dict[str, str]) -> list[str]:
    """The gardener loads every skill by its ID and by its name, one call after the other."""
    names = ["composting", "everyday", "recipes"]
    asked = [ids[name] for name in names] + names

    def answer(request: Any) -> Any:
        done = len(request.tool_results)
        return [call("skill_load", skill_id=asked[done])] if done < len(asked) else [say("Done.")]

    world.model.answer = answer
    return asked


def assert_only_its_own_skills(world: World, asked: list[str]) -> None:
    found, tools = results(world)
    assert "skill_load" in tools
    loaded = dict(zip(asked, found, strict=True))
    everything = json.dumps([r.messages for r in world.model.requests], default=str)
    # Its own skill loads by ID and by name; its instructions reach the model.
    for own in asked[0], asked[3]:
        assert "not found" not in loaded[own]
    assert OWN_SKILL in everything
    # Nothing else of alice's loads, nor does it show up anywhere.
    for other in asked[1], asked[2], asked[4], asked[5]:
        assert f"Skill '{other}' not found" in loaded[other]
    assert EVERY_AGENT_SKILL not in everything and OTHER_SKILL not in everything
    # Before the calls named them, nothing told the model that they exist.
    first = next(r for r in world.model.requests if GARDENER_PROMPT in r.text)
    assert "composting" in first.text
    assert "recipes" not in first.text and "everyday" not in first.text


@pytest.fixture
async def setup(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Setup]:
    async with outside(backend, tmp_path, monkeypatch) as running:
        await add_agent(running.app, "gardener", GARDENER_PROMPT, display_name="Gardener")
        yield running


@both_databases
async def test_a_program_uses_only_the_agents_own_knowledge(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await knowledge(setup.app, monkeypatch)
    planner = Program(setup.app, "gardener", (await issue(setup))[1])
    script(setup.world)
    [answer] = await planner.say("What grows in the shade?")
    assert answer.task.status.message.parts[0].text == "Done."
    assert_only_its_own(setup.world)


@both_databases
async def test_a_program_loads_only_the_skills_attached_to_the_agent(setup: Setup) -> None:
    ids = await skills(setup.app)
    planner = Program(setup.app, "gardener", (await issue(setup))[1])
    asked = load_each(setup.world, ids)
    [answer] = await planner.say("How do I compost?")
    assert answer.task.status.message.parts[0].text == "Done."
    assert_only_its_own_skills(setup.world, asked)


@pytest.fixture(autouse=False)
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    world = World()
    world.install(monkeypatch)
    return world


@both_databases
async def test_a_person_elsewhere_uses_only_the_agents_own_knowledge(
    world: World,
    pair: tuple[Application, Application],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = pair
    await share_gardener(a, b)
    await knowledge(a, monkeypatch)
    chat = await Chat.start(b, await usable_agent(b))
    script(world)
    await chat.send("What grows in the shade?")
    assert (await chat.idle()).status == "completed"
    assert_only_its_own(world)


@both_databases
async def test_a_person_elsewhere_loads_only_the_skills_attached_to_the_agent(
    world: World,
    pair: tuple[Application, Application],  # noqa: F811
) -> None:
    a, b = pair
    await share_gardener(a, b)
    ids = await skills(a)
    chat = await Chat.start(b, await usable_agent(b))
    asked = load_each(world, ids)
    await chat.send("How do I compost?")
    assert (await chat.idle()).status == "completed"
    assert_only_its_own_skills(world, asked)
