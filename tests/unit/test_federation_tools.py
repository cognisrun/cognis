"""The person's own tools: profile, incoming shares and blocks, and where they work."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cognis.api.runtime_support import select_static_tools, static_tool_definitions
from cognis.core.a2a.external_agents import ExternalAgents
from cognis.core.a2a.external_credentials import ExternalCredentials
from cognis.core.external_managed_policy import (
    PERSONAL_ACCOUNT_TOOLS,
    ChannelToolGrantError,
    external_tool_allowed,
    resolve_channel_tool_grant,
)
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.tool_arguments import validate_tool_arguments
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import Base, Conversation
from cognis.store.queries import create_agent, create_conversation, disable_user
from cognis.tools.builtin.personal import build_personal_tool_handlers, personal_tools
from tests.unit.federation_env import (
    ALICE,
    Clock,
    Cluster,
    Network,
    add_person,
    config,
    database,
)
from tests.unit.federation_sharing_env import Elsewhere, Side, change, metadata, profile


@pytest.fixture
async def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Cluster]:
    Clock(monkeypatch)
    async with database("sqlite", tmp_path, tables=tuple(Base.metadata.tables)) as db:
        opened = Cluster(db, config(monkeypatch, tmp_path), Network(), monkeypatch)
        yield opened
        await opened.close()


@pytest.fixture
async def here(cluster: Cluster, tmp_path: Path) -> Side:
    side = Side(await cluster.replica(), tmp_path)
    await add_person(side.factory, ALICE, "alice", name="Alice")
    async with side.factory() as session:
        await create_agent(session, agent_id="helper", owner_email=ALICE, name="Helper")
        await session.commit()
    return side


def access(**overrides: Any) -> RuntimeAccessContext:
    return RuntimeAccessContext(
        **{"user_email": ALICE, "agent_id": "helper", "agent_owner_email": ALICE, **overrides}
    )


def caller(side: Side, context: RuntimeAccessContext | None) -> Any:
    external = ExternalAgents(
        side.factory,
        side.sharing.federation,
        ExternalCredentials(
            side.factory, secrets=None, credentials=None, federation=side.sharing.federation
        ),
    )
    handlers = build_personal_tool_handlers(
        side.factory, side.sharing, side.store, context, external
    )
    schemas = {tool.name: tool.descriptor.input_schema for tool in personal_tools()}

    async def call(name: str, action: str, **arguments: Any) -> Any:
        arguments = {"action": action, **arguments}
        assert validate_tool_arguments(name, arguments, schema=schemas[name]) is None
        runtime = {"agent_id": "helper", "conversation_id": None}
        return await handlers[name](
            arguments, SimpleNamespace(runtime_metadata=runtime, shared_runtime_metadata=None)
        )

    return call


async def test_an_agent_keeps_its_persons_profile(here: Side) -> None:
    call = caller(here, access())
    assert await call("my_profile", "get") == {
        "email": ALICE,
        "name": "Alice",
        "username": "alice",
        "username_locked": False,
        "handle": "@alice@here.example.org",
        "bio": None,
        "has_avatar": False,
        "federation_discoverable": True,
        "federation_listed": False,
        "short_handle": None,
    }
    changed = await call(
        "my_profile", "update", username="al", bio=" Likes tea ", federation_discoverable=False
    )
    assert (changed["handle"], changed["bio"], changed["name"]) == (
        "@al@here.example.org",
        "Likes tea",
        "Alice",
    )
    assert changed["federation_discoverable"] is False
    assert (await call("my_profile", "update", bio=""))["bio"] is None
    with pytest.raises(ValueError, match="reserved"):
        await call("my_profile", "update", username="admin")
    with pytest.raises(ValueError, match="at least one"):
        await call("my_profile", "update")
    with pytest.raises(ValueError, match="not found"):
        await call("my_profile", "update", avatar_ref="img_of_somebody")
    schema = personal_tools()[0].descriptor.input_schema
    too_long = {"action": "update", "bio": "x" * 281}
    assert validate_tool_arguments("my_profile", too_long, schema=schema) is not None


async def test_an_agent_sets_up_a_short_handle_and_the_listing(
    here: Side, cluster: Cluster
) -> None:
    domain = Elsewhere(cluster.network, canonicalize_origin("https://example.org"))
    call = caller(here, access())
    assert await call("my_profile", "check_short_handle") == {"short_handle": None}
    changed = await call(
        "my_profile", "update", short_handle=" @Alice@Example.org ", federation_listed=True
    )
    assert (changed["short_handle"], changed["federation_listed"], changed["username_locked"]) == (
        "@alice@example.org",
        True,
        True,
    )
    check = await call("my_profile", "check_short_handle")
    assert (check["state"], check["forward_to"]) == (
        "not_found",
        "https://here.example.org/.well-known/webfinger",
    )
    # What the tool says to serve is what makes it work.
    domain.accounts["acct:alice@example.org"] = check["answer"]
    assert (await call("my_profile", "check_short_handle"))["state"] == "works"
    with pytest.raises(ValueError, match="another domain"):
        await call("my_profile", "update", short_handle="@alice@here.example.org")
    assert (await call("my_profile", "update", short_handle=""))["short_handle"] is None


async def test_an_agent_answers_shares_and_keeps_blocks(here: Side, cluster: Cluster) -> None:
    there = Elsewhere(cluster.network)
    there.resources["g-1"] = metadata(2, title="Newer")
    there.profiles["bob"] = profile()
    first = str(await here.deliver(await change(here, "g-1")))
    second = str(await here.deliver(await change(here, "g-2")))
    call = caller(here, access(workflow_step=True, task_id="task_1"))
    listed = await call("incoming_shares", "list", statuses=["pending"], limit=1)
    assert (len(listed["items"]), listed["pending_count"]) == (1, 2)
    # An agent that looks through what waits tells the senders nothing.
    assert (await call("incoming_shares", "get", item_id=first))["title"] == "Trip plan"
    assert there.asked == []
    assert (await call("incoming_shares", "accept", item_id=first))["status"] == "accepted"
    assert (await call("incoming_shares", "get", item_id=first))["title"] == "Newer"
    with pytest.raises(ValueError, match="Accept this first"):
        await call("incoming_shares", "star", item_id=second, starred=True)
    for starred in (True, False):
        await call("incoming_shares", "star", item_id=first, starred=starred)
        found = await call("incoming_shares", "list", starred=True, query="NEW")
        assert [item["item_id"] for item in found["items"]] == [first] * starred
    # The characters of a pattern are only characters.
    assert (await call("incoming_shares", "list", query="N_w%"))["items"] == []
    declined = await call("incoming_shares", "decline", item_id=second, block="person")
    assert declined["status"] == "declined"
    assert (await call("incoming_shares", "list"))["items"] == []
    [block] = (await call("federation_blocks", "list"))["blocks"]
    assert block["person"]["handle"] == "@bob@a.example.org"
    assert await call("federation_blocks", "unblock", block_id=block["block_id"]) == {"ok": True}
    whole = await call("federation_blocks", "block", target="a.example.org")
    assert (whole["person"], whole["instance"]) == (None, "a.example.org")
    for name, arguments in (
        ("incoming_shares", {"action": "accept", "item_id": "fit_unknown"}),
        ("federation_blocks", {"action": "unblock", "block_id": "fbl_unknown"}),
    ):
        with pytest.raises(ValueError, match="does not exist"):
            await call(name, **arguments)


async def test_the_tools_work_only_where_the_persons_own_agent_runs(here: Side) -> None:
    async def conversation(**context: Any) -> str:
        async with here.factory() as session:
            row: Conversation = await create_conversation(
                session, ALICE, "helper", "web", context_data=context
            )
            await session.commit()
        return row.conversation_id

    own = await conversation()
    assert await caller(here, access(conversation_id=own))("federation_blocks", "list")
    refused = [
        None,
        access(user_email=None),
        # Somebody uses an agent that alice shared, in a chat or a task of theirs.
        access(user_email="carol@example.com"),
        access(user_email="carol@example.com", task_id="task_1", workflow_step=True),
        # Alice uses somebody else's.
        access(agent_owner_email="carol@example.com"),
        access(agent_type="secondary"),
        access(delegation_mode="fork", parent_session_id="ses_1"),
        access(conversation_id=await conversation(managed_conversation_kind="channel")),
        access(conversation_id=await conversation(kind="document_chat")),
    ]
    for context in refused:
        for name, action in (
            ("my_profile", "get"),
            ("incoming_shares", "list"),
            ("federation_blocks", "list"),
            ("external_agents", "list"),
        ):
            with pytest.raises(ValueError, match="own agent"):
                await caller(here, context)(name, action)
    async with here.factory() as session:
        await disable_user(session, ALICE, "admin@example.com")
        await session.commit()
    with pytest.raises(ValueError, match="own agent"):
        await caller(here, access())("my_profile", "get")


def test_other_agents_and_channels_are_not_offered_the_tools() -> None:
    agent = SimpleNamespace(
        tools={}, agent_type="primary", capabilities=None, skills=None, agent_id="helper"
    )

    def offered(context: RuntimeAccessContext | None) -> set[str]:
        return {
            tool.name
            for tool in select_static_tools(
                agent, memory_installed=frozenset(), access_context=context
            )
        } & set(PERSONAL_ACCOUNT_TOOLS)

    assert {tool.name for tool in personal_tools()} == PERSONAL_ACCOUNT_TOOLS - {"cognis_setup"}
    assert offered(access()) == PERSONAL_ACCOUNT_TOOLS
    assert offered(access(workflow_step=True, task_id="task_1")) == PERSONAL_ACCOUNT_TOOLS
    for context in (
        access(user_email="carol@example.com"),
        access(delegation_mode="fork"),
        access(agent_type="secondary"),
    ):
        assert offered(context) == set()

    candidates = static_tool_definitions()
    for name in PERSONAL_ACCOUNT_TOOLS:
        with pytest.raises(ChannelToolGrantError):
            resolve_channel_tool_grant(candidates, allowed_tools=[name])
        snapshot = {"tool_ids": [f"builtin:{name}"], "explicit_tool_allowlist": [name]}
        channel = SimpleNamespace(
            platform_data={
                "managed_conversation_kind": "channel",
                "managed_creation_policy_snapshot": snapshot,
            }
        )
        assert not external_tool_allowed(
            tool_name=name,
            tool_id=f"builtin:{name}",
            context=channel,
            memory_backend_configured=True,
        )
    granted = resolve_channel_tool_grant(
        candidates, allowed_tools=[], profile_selects=lambda tool: tool.category == "system"
    )
    assert granted
    assert not {f"builtin:{name}" for name in PERSONAL_ACCOUNT_TOOLS} & set(granted)
