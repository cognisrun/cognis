"""Whose memories a turn for a person on another instance reads and writes.

Every test looks at the requests that reach Mnemory: the real provider signs real
tokens, only the HTTP transport is replaced.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from jose import jwt
from sqlalchemy import select

from cognis.bootstrap import ensure_jwt_keypair
from cognis.config import CognisConfig
from cognis.core.context import ContextAssembler
from cognis.core.memory_subject import memory_subject_payload
from cognis.core.remember_queue import RememberRetryQueue
from cognis.core.tool_router import ToolRouter
from cognis.core.trusted_evidence import (
    TRUSTED_EVIDENCE_ADMISSION_KEY,
    build_evidence_admission,
    build_evidence_event_binding,
    build_marker,
    event_hash,
)
from cognis.models.agent import AgentDefinition, AgentLLMConfig
from cognis.models.session import ConversationContext, ConversationModel, SessionModel
from cognis.models.tool import ToolCall
from cognis.providers.auth.jwt import JWTAuthProvider
from cognis.providers.memory.backends import MemoryBackends
from cognis.providers.memory.mnemory import MnemoryProvider
from cognis.runtime_context import scoped_runtime_context
from cognis.store.database import create_session_factory
from cognis.store.models import Agent, Base, Conversation, RememberQueueRow, Session, User
from tests.unit.federation_env import database
from tests.unit.test_context_assembler import _LLM, _Guardrails, _SessionCache, _SessionManager
from tests.unit.test_tool_router import _Guardrails as _RouterGuardrails
from tests.unit.test_tool_router import _readonly_registry

OWNER = "owner@example.com"
PRINCIPAL = "fpr_" + "ab" * 16
PERSON = f"{PRINCIPAL}@federated.invalid"
EVIDENCE_KEY = b"synthetic-evidence-key"
BACKENDS = ["sqlite", "postgres"]


class Mnemory:
    """The Mnemory service as its requests see it: who asks, whose agent, and for what."""

    def __init__(self, tmp_path: Path) -> None:
        keys = SimpleNamespace(
            jwt_private_key_path=tmp_path / "private.pem",
            jwt_public_key_path=tmp_path / "public.pem",
            require_external_crypto=False,
        )
        ensure_jwt_keypair(cast(CognisConfig, keys))
        auth = JWTAuthProvider(keys.jwt_private_key_path, keys.jwt_public_key_path)
        self.requests: list[tuple[str, str, str]] = []
        self.bodies: list[dict[str, Any]] = []
        self.failures = 0
        self.provider = MnemoryProvider("https://mnemory.example.org", auth)
        self.provider.client = httpx.AsyncClient(
            base_url="https://mnemory.example.org", transport=httpx.MockTransport(self._answer)
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        claims = jwt.get_unverified_claims(request.headers["Authorization"].split()[1])
        # The token names the agent's owner only when it is not the subject.
        owner = claims.get("aow", claims["sub"])
        self.requests.append((request.url.path, claims["sub"], owner))
        body = json.loads(request.content or b"{}")
        self.bodies.append(body)
        if self.failures:
            self.failures -= 1
            return httpx.Response(503)
        if request.url.path == "/api/recall":
            return httpx.Response(
                200,
                json={
                    "session_id": body.get("session_id") or "mem-1",
                    "instructions": "Use memory.",
                    "core_memories": "A core memory",
                    "search_results": [],
                },
            )
        return httpx.Response(200, json={"status": "accepted", "results": []})

    @property
    def subjects(self) -> set[tuple[str, str]]:
        return {(subject, owner) for _, subject, owner in self.requests}


@pytest.fixture
def mnemory(tmp_path: Path) -> Mnemory:
    return Mnemory(tmp_path)


def _agent() -> AgentDefinition:
    return AgentDefinition(
        agent_id="agent-1",
        owner_email=OWNER,
        name="Agent",
        system_prompt="You are helpful.",
        llm_config=AgentLLMConfig(model="test-model", max_tokens=128),
    )


def _context(kind: str) -> ConversationContext:
    data = {"a2a": {"principal_id": PRINCIPAL}} if kind == "a2a" else {}
    return ConversationContext(type=kind, platform_data=data)


def _conversation(kind: str) -> ConversationModel:
    return ConversationModel(
        conversation_id="conv-1", user_email=OWNER, agent_id="agent-1", context=_context(kind)
    )


def _session() -> SessionModel:
    return SessionModel(
        session_id="session-1",
        conversation_id="conv-1",
        user_email=OWNER,
        agent_id="agent-1",
        intaris_session_id="intaris-1",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "subject"), [("web", OWNER), ("a2a", PERSON)])
async def test_context_assembly_reads_the_memories_of_the_person_it_serves(
    mnemory: Mnemory, kind: str, subject: str
) -> None:
    assembler = ContextAssembler(
        memory=MemoryBackends({"mnemory": mnemory.provider}),
        guardrails=_Guardrails(),
        llm=_LLM(),
        session_cache=_SessionCache(),
        session_manager=_SessionManager(),
    )
    # No turn scope around it: a preview or a background pass assembles like this.
    await assembler.assemble(
        session=_session(),
        conversation=_conversation(kind),
        agent=_agent(),
        user_message="Where do we go?",
    )
    assert [path for path, _, _ in mnemory.requests] == ["/api/recall", "/api/recall"]
    assert mnemory.subjects == {(subject, OWNER)}


@pytest.mark.asyncio
async def test_a_conversation_that_lost_its_person_reads_no_memories(mnemory: Mnemory) -> None:
    conversation = _conversation("a2a")
    conversation.context.platform_data = {}
    assembler = ContextAssembler(
        memory=MemoryBackends({"mnemory": mnemory.provider}),
        guardrails=_Guardrails(),
        llm=_LLM(),
        session_cache=_SessionCache(),
        session_manager=_SessionManager(),
    )
    with pytest.raises(RuntimeError, match="no principal"):
        await assembler.assemble(
            session=_session(), conversation=conversation, agent=_agent(), user_message="Hello"
        )
    assert mnemory.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("subject", "expected"), [(None, OWNER), (PERSON, PERSON)])
async def test_memory_tools_search_the_memories_of_the_turn(
    mnemory: Mnemory, subject: str | None, expected: str
) -> None:
    router = ToolRouter(
        guardrails=_RouterGuardrails(), memory=MemoryBackends({"mnemory": mnemory.provider})
    )
    call = ToolCall(
        call_id="call-1",
        name="memory_search",
        arguments={"query": "favourite places"},
        runtime_metadata={"memory_policy_enabled": True},
    )
    with (
        scoped_runtime_context(
            user_email=OWNER, agent_id="agent-1", agent_owner_email=OWNER, memory_subject=subject
        ),
        # Code below the turn names the acting user again; the subject stays.
        scoped_runtime_context(user_email=OWNER, agent_id="agent-1"),
    ):
        await router.execute(call, _session(), _agent(), _readonly_registry(), object())
    assert mnemory.subjects == {(expected, OWNER)}


@pytest.mark.asyncio
async def test_naming_the_owner_in_a_remote_persons_turn_is_refused(mnemory: Mnemory) -> None:
    with (
        scoped_runtime_context(
            user_email=OWNER, agent_id="agent-1", agent_owner_email=OWNER, memory_subject=PERSON
        ),
        pytest.raises(RuntimeError, match="memory subject"),
    ):
        await mnemory.provider.search_memories_tool({"query": "x"}, user_email=OWNER)
    assert mnemory.requests == []


@pytest.mark.asyncio
async def test_a_turn_started_inside_a_remote_persons_turn_has_its_own_memories(
    mnemory: Mnemory,
) -> None:
    with scoped_runtime_context(user_email=OWNER, agent_id="agent-1", memory_subject=PERSON):
        with scoped_runtime_context(user_email=OWNER, memory_subject=None):
            await mnemory.provider.recall("mine")
        await mnemory.provider.recall("theirs")
    assert [subject for _, subject, _ in mnemory.requests] == [OWNER, PERSON]


# ---------------------------------------------------------------------- remember queue


class Intaris:
    """The recorded events of the conversation's session."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events

    async def read_events(self, *, seqs: list[int] | None = None, **_: Any) -> Any:
        return SimpleNamespace(
            events=[event for event in self.events if seqs is None or event["seq"] in seqs]
        )


def _marked_message(kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """An admitted user message with its evidence marker, and the sealed admission."""
    content = "I am allergic to nuts"
    bound: dict[str, Any] = {
        "intaris_session_id": "intaris-1",
        "cognis_session_id": "session-1",
        "conversation_id": "conv-1",
        "turn_id": "turn-1",
        "user_id": PERSON if kind == "a2a" else OWNER,
        "owner_id": OWNER,
        "source": "user_input",
        "role": "user",
        "prompt_visibility": "user_visible",
        "prompt_provenance": {"kind": "user_authored"},
        "attachment_refs_value": [],
    }
    admission = build_evidence_admission(
        key=EVIDENCE_KEY,
        admitted=True,
        owner_id=OWNER,
        policy_fingerprint="0123456789abcdef",
        event_binding=build_evidence_event_binding(
            **bound, content_hash=hashlib.sha256(content.encode()).hexdigest()
        ),
        max_attempts=8,
        max_age_seconds=3600,
    )
    marker = build_marker(content=content, **bound, admission=admission, admission_key=EVIDENCE_KEY)
    event = {
        "seq": 1,
        "type": "user_message",
        "data": {
            "content": content,
            "source": "user_input",
            "role": "user",
            "prompt_visibility": "user_visible",
            "prompt_provenance": {"kind": "user_authored"},
            "user_visible_content": content,
            "attachments": [],
            "turn_id": "turn-1",
            "trusted_evidence": marker,
        },
    }
    return event, marker[TRUSTED_EVIDENCE_ADMISSION_KEY]


async def _seed(factory: Any, kind: str) -> None:
    context = _context(kind)
    async with factory() as db:
        db.add(User(email=OWNER, name="Owner", username="owner"))
        await db.flush()
        db.add(Agent(agent_id="agent-1", owner_email=OWNER, name="Agent"))
        await db.flush()
        db.add(
            Conversation(
                conversation_id="conv-1",
                user_email=OWNER,
                agent_id="agent-1",
                context_type=context.type,
                context_data=context.platform_data,
            )
        )
        await db.flush()
        db.add(
            Session(
                session_id="session-1",
                conversation_id="conv-1",
                user_email=OWNER,
                agent_id="agent-1",
                intaris_session_id="intaris-1",
                mnemory_session_id="mem-1",
            )
        )
        await db.commit()


def _queue(mnemory: Mnemory, factory: Any, events: list[dict[str, Any]]) -> RememberRetryQueue:
    queue = RememberRetryQueue(
        mnemory.provider,
        session_factory=factory,
        event_reader=Intaris(events),
        recovery_interval_seconds=0.02,
        trusted_evidence_enabled=True,
        trusted_evidence_owner_allowlist=(OWNER,),
        trusted_evidence_admission_key=EVIDENCE_KEY,
    )
    queue.backoff_max = 0.01
    return queue


async def _until(factory: Any, reached: Callable[[list[RememberQueueRow]], bool]) -> None:
    for _ in range(500):
        async with factory() as db:
            rows = list((await db.scalars(select(RememberQueueRow))).all())
        if reached(rows):
            return
        await asyncio.sleep(0.02)
    raise AssertionError([(row.item_id, row.status, row.last_error) for row in rows])


def _turn_payload(kind: str) -> dict[str, Any]:
    return {
        "session_id": "mem-1",
        "cognis_session_id": "session-1",
        "intaris_session_id": "intaris-1",
        "include_user_message": True,
        "user_event_seq": 1,
        "assistant_event_seq": 2,
        "user_email": OWNER,
        "owner_email": OWNER,
        "agent_id": "agent-1",
        "agent_owner_email": OWNER,
        **memory_subject_payload(_conversation(kind)),
    }


ANSWER = {"seq": 2, "type": "assistant_message", "data": {"content": "Noted."}}


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(("kind", "subject"), [("web", OWNER), ("a2a", PERSON)])
async def test_remembering_survives_a_restart_with_its_subject(
    mnemory: Mnemory, tmp_path: Path, backend: str, kind: str, subject: str
) -> None:
    async with database(backend, tmp_path, tables=tuple(Base.metadata.tables)) as opened:
        factory = create_session_factory(opened.open())
        await _seed(factory, kind)
        events = [_marked_message("web")[0], ANSWER]
        mnemory.failures = 1
        first = _queue(mnemory, factory, events)
        await first.enqueue(_turn_payload(kind))
        await first.start()
        await _until(factory, lambda rows: rows[0].attempts == 1)
        await first.stop()

        # Another controller, which has nothing but the row, sends it again.
        second = _queue(mnemory, create_session_factory(opened.open()), events)
        await second.start()
        await _until(factory, lambda rows: rows == [])
        await second.stop()
    assert len(mnemory.requests) >= 2
    assert mnemory.subjects == {(subject, OWNER)}
    assert "I am allergic to nuts" in json.dumps(mnemory.bodies[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    "stored", [{}, {"memory_subject": "fpr_" + "cd" * 16 + "@federated.invalid"}]
)
async def test_a_queued_item_never_decides_whose_memories_are_written(
    mnemory: Mnemory, tmp_path: Path, backend: str, stored: dict[str, str]
) -> None:
    """The subject is lost or another person's: nothing is sent, and it is not retried."""
    async with database(backend, tmp_path, tables=tuple(Base.metadata.tables)) as opened:
        factory = create_session_factory(opened.open())
        await _seed(factory, "a2a")
        queue = _queue(mnemory, factory, [_marked_message("web")[0], ANSWER])
        await queue.enqueue({**_turn_payload("web"), **stored})
        await queue.start()
        await _until(factory, lambda rows: rows[0].status == "failed" and rows[0].attempts == 1)
        await queue.stop()
    assert mnemory.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(("kind", "subject"), [("web", OWNER), ("a2a", PERSON)])
async def test_trusted_evidence_names_the_person_who_spoke(
    mnemory: Mnemory, tmp_path: Path, backend: str, kind: str, subject: str
) -> None:
    async with database(backend, tmp_path, tables=tuple(Base.metadata.tables)) as opened:
        factory = create_session_factory(opened.open())
        await _seed(factory, kind)
        event, admission = _marked_message(kind)
        queue = _queue(mnemory, factory, [event])
        await queue.enqueue_after_user_append(
            session=_session().model_copy(update={"mnemory_session_id": "mem-1"}),
            agent=_agent(),
            conversation_id="conv-1",
            turn_id="turn-1",
            event_seq=1,
            event_hash_value=event_hash("intaris-1", 1, event),
            owner_email=OWNER,
            marker_admitted_at=admission["admitted_at"],
            evidence_admission=admission,
        )
        await queue.start()
        await _until(
            factory, lambda rows: {row.status for row in rows} == {"accepted", "completed"}
        )
        await queue.stop()
    assert len(mnemory.requests) == 2
    assert mnemory.subjects == {(subject, OWNER)}
    assert {body["actor"]["user_id"] for body in mnemory.bodies} == {subject}
