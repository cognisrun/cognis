"""Several managed Cognis app channels toward one participant.

Runs ``agent_conversation_create_channel`` and the recipient reply path through
the production application wiring (see ``test_managed_channel_tool_grant``).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from cognis.channels.target_refs import ChannelTargetRef, ChannelTargetRefCodec
from cognis.core.agent_loop import CONTROLLER_TOOL_SURFACE_DIRECT_CHAT
from cognis.models.tool import ToolCall
from cognis.store import queries
from cognis.store.app_channels import app_channel_id
from cognis.store.models import (
    ChannelAccountRow,
    ChannelInboundLedgerRow,
    Conversation,
    ManagedChannelBinding,
)
from tests.unit.test_agent_loop import _background_work_ctx
from tests.unit.test_managed_channel_tool_grant import OWNER, channel_app  # noqa: F401
from tests.unit.test_step_profile_enforcement import IN_PROFILE, READ_NOTES, _registry

RECIPIENT = "recipient@example.com"
APP_ACCOUNT = app_channel_id(OWNER, "target")


async def _app_target_ref(env: Any) -> str:
    async with env.factory() as session:
        await queries.create_user(session, RECIPIENT, "Recipient", "hash")
        assert await session.get(ChannelAccountRow, APP_ACCOUNT) is not None
        await queries.upsert_channel_observed_target(
            session,
            user_email=OWNER,
            account_id=APP_ACCOUNT,
            channel_type="web",
            chat_id=RECIPIENT,
            sender_id=RECIPIENT,
            chat_kind="direct",
            display_name="Recipient",
        )
        await session.commit()
    return ChannelTargetRefCodec(
        env.app.state.agent_loop.providers.channel_target_ref_secret
    ).encode(
        ChannelTargetRef(
            kind="target",
            user_email=OWNER,
            account_id=APP_ACCOUNT,
            channel_type="web",
            chat_id=RECIPIENT,
            chat_kind="direct",
            sender_id=RECIPIENT,
        )
    )


async def _active_session(env: Any, conversation_id: str) -> str:
    """Give a controller chat the live session a managed final is fenced to."""
    async with env.factory() as session:
        conversation = await queries.get_conversation(session, conversation_id)
        if conversation.active_session_id:
            return conversation.active_session_id
        row = await queries.create_session(session, conversation_id, OWNER, "controller")
        await queries.update_conversation_active_session(session, conversation_id, row.session_id)
        await session.commit()
        return row.session_id


async def _create_from(env: Any, controller_conversation_id: str, target_ref: str) -> dict:
    ctx = _background_work_ctx(
        controller_conversation_id,
        session_id=await _active_session(env, controller_conversation_id),
    )
    ctx.session.user_email = OWNER
    ctx.agent.agent_id = "controller"
    ctx.agent.owner_email = OWNER
    ctx.controller_tool_surface = CONTROLLER_TOOL_SURFACE_DIRECT_CHAT
    ctx.tool_registry = _registry(READ_NOTES)
    result = await env.app.state.agent_loop._handle_managed_conversation_tool(
        ToolCall(
            call_id=f"create-{controller_conversation_id}",
            name="agent_conversation_create_channel",
            arguments={
                "target_ref": target_ref,
                "agent_id": "target",
                "title": "Topic",
                "objective": "Ask the participant one question.",
                "initial_message": "Greet the participant.",
                "allowed_tools": [IN_PROFILE],
                "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            },
        ),
        ctx=ctx,
    )
    return json.loads(result.output)


async def _bindings(env: Any) -> dict[str, ManagedChannelBinding]:
    async with env.factory() as session:
        rows = (
            await session.execute(
                select(ManagedChannelBinding).where(ManagedChannelBinding.channel_type == "web")
            )
        ).scalars()
        return {row.link_id: row for row in rows}


async def _wait_idle(env: Any, link_ids: list[str]) -> dict[str, ManagedChannelBinding]:
    bindings: dict[str, ManagedChannelBinding] = {}
    try:
        async with asyncio.timeout(20):
            while True:
                bindings = await _bindings(env)
                if all(bindings[link_id].state == "waiting_external" for link_id in link_ids):
                    return bindings
                await asyncio.sleep(0.05)
    except TimeoutError:
        raise AssertionError([(row.state, row.last_error) for row in bindings.values()]) from None


@pytest.mark.asyncio
async def test_app_channels_to_one_participant_run_side_by_side(channel_app):  # noqa: F811
    env = channel_app
    target_ref = await _app_target_ref(env)
    async with env.factory() as session:
        other_controller = await queries.create_conversation(session, OWNER, "controller", "web")
        await session.commit()

    first = await _create_from(env, env.controller.conversation_id, target_ref)
    same_controller = await _create_from(env, env.controller.conversation_id, target_ref)
    other = await _create_from(env, other_controller.conversation_id, target_ref)

    assert [first["status"], same_controller["status"], other["status"]] == ["created"] * 3, (
        first,
        same_controller,
        other,
    )
    link_ids = [payload["conversation"]["link_id"] for payload in (first, same_controller, other)]
    assert len(set(link_ids)) == 3

    bindings = await _wait_idle(env, link_ids)
    assert len({binding.active_route_key for binding in bindings.values()}) == 3
    contacts = env.app.state.app_contact_service
    for index, link_id in enumerate(link_ids):
        binding_id = bindings[link_id].binding_id
        assert (
            await contacts.reply(binding_id, RECIPIENT, f"Answer {index}", f"reply-{index}")
            == "accepted"
        )
    async with env.factory() as session:
        ledger = (
            await session.execute(
                select(ChannelInboundLedgerRow.binding_id, ChannelInboundLedgerRow.content)
            )
        ).all()
    assert sorted(ledger) == sorted(
        (bindings[link_id].binding_id, f"Answer {index}") for index, link_id in enumerate(link_ids)
    )
    # Each topic is its own participant chat, never the main or one-shot contact chat.
    binding_ids = [bindings[link_id].binding_id for link_id in link_ids]
    async with env.factory() as session:
        topic_chats = (
            await session.execute(
                select(Conversation.context_ref).where(
                    Conversation.user_email == RECIPIENT,
                    Conversation.context_type == "web",
                )
            )
        ).scalars()
        assert sorted(ref for ref in topic_chats if ref) == sorted(binding_ids)
    # Each reply reaches only its own conversation's view.
    for index, link_id in enumerate(link_ids):
        view = await contacts.view(bindings[link_id].binding_id, RECIPIENT)
        replies = [m.content for m in view.messages if m.content.startswith("Answer")]
        assert replies == [f"Answer {index}"]


@pytest.mark.asyncio
async def test_external_route_still_allows_one_managed_conversation(channel_app):  # noqa: F811
    env = channel_app
    first = await _create_from(env, env.controller.conversation_id, env.target_ref)
    second = await _create_from(env, env.controller.conversation_id, env.target_ref)

    assert first["status"] == "created", first
    assert second["code"] == "managed_channel_route_active", second
