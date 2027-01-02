"""Fail-closed capability policy for managed external conversations."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from cognis.core.agent_profiles import (
    agent_switch_eligible_profiles,
    resolve_agent_profile,
    resolve_conversation_agent_profile,
)
from cognis.core.initial_profile_selection import initial_profile_pending
from cognis.models.agent import AgentDefinition
from cognis.models.tool import ToolDefinition, stable_tool_id
from cognis.providers.memory.policy import MemoryRuntimePolicy, resolve_memory_policy

MEMORY_SEARCH_TOOLS = frozenset({"memory_search", "memory_find", "memory_ask"})
MEMORY_MUTATION_TOOLS = frozenset(
    {
        "memory_add",
        "memory_add_batch",
        "memory_update",
        "memory_delete",
        "memory_save_artifact",
        "memory_delete_artifact",
    }
)
# Tools that act for the person on their own account and relations with other instances.
# Only their own agent in their own chats and tasks gets them, so no channel ever does.
PERSONAL_ACCOUNT_TOOLS = frozenset(
    {
        "my_profile",
        "incoming_shares",
        "federation_blocks",
        "document_people",
        "external_agents",
        "cognis_setup",
    }
)


def is_personal_account_tool(tool_name: str, tool: Any | None) -> bool:
    """Whether a tool acts on the person's own account: ``PERSONAL_ACCOUNT_TOOLS`` and
    every tool of their private MCP servers that the controller hosts."""
    source = getattr(tool, "source", None)
    return tool_name in PERSONAL_ACCOUNT_TOOLS or getattr(source, "host", None) == "controller"


MANAGED_CHANNEL_CONTROL_TOOL_IDS = (
    "builtin:agent_conversation_send_controller",
    "builtin:agent_conversation_complete",
)
# Execution-contract controller tools a channel child may be granted. Each one is
# also offered on the child's direct-chat surface, so a grant always exposes it.
MANAGED_CHANNEL_GRANTABLE_CONTROLLER_TOOLS = frozenset({"write_deliverable", "attach_artifact"})


class ChannelToolGrantError(ValueError):
    """A requested channel tool cannot be granted."""


def is_external_memory_floor_excluded(tool_name: str) -> bool:
    """Return whether the external floor removes a memory tool in every channel."""

    return tool_name in MEMORY_MUTATION_TOOLS or (
        tool_name.startswith("memory_") and tool_name not in MEMORY_SEARCH_TOOLS
    )


def resolve_channel_tool_grant(
    candidates: list[ToolDefinition],
    *,
    allowed_tools: list[str],
    profile_selects: Any = None,
) -> list[str]:
    """Resolve a channel's immutable tool allowlist to stable tool IDs.

    ``candidates`` are the tools the controller may hand to the target agent.
    Explicit ``allowed_tools`` entries (names or stable IDs) must each name a
    candidate the external floor would keep. ``profile_selects`` (a predicate
    over candidates, from a step profile's rules) adds every candidate it
    selects, minus floor-excluded memory tools. The result never contains a
    tool outside ``candidates``; the fixed child controls are added by the caller.
    """

    by_reference: dict[str, ToolDefinition] = {}
    for tool in candidates:
        by_reference.setdefault(stable_tool_id(tool), tool)
        by_reference.setdefault(tool.name, tool)
    granted: list[str] = []
    for raw in allowed_tools:
        value = str(raw).strip()
        if value in MANAGED_CHANNEL_CONTROL_TOOL_IDS or value in {
            tool_id.rsplit(":", 1)[-1] for tool_id in MANAGED_CHANNEL_CONTROL_TOOL_IDS
        }:
            continue
        named = by_reference.get(value)
        if not value or named is None:
            raise ChannelToolGrantError(f"Tool is not currently available: {value}")
        if is_personal_account_tool(named.name, named):
            raise ChannelToolGrantError(f"Tool cannot be granted to a managed channel: {value}")
        if is_external_memory_floor_excluded(named.name):
            raise ChannelToolGrantError(
                f"Tool cannot be granted to a managed channel: {value}. "
                "Channels may only search memory."
            )
        granted.append(stable_tool_id(named))
    if profile_selects is not None:
        granted.extend(
            stable_tool_id(tool)
            for tool in candidates
            if profile_selects(tool)
            and not is_personal_account_tool(tool.name, tool)
            and not is_external_memory_floor_excluded(tool.name)
        )
    return list(dict.fromkeys(granted))


def external_managed_policy(context: Any) -> dict[str, Any] | None:
    """Return the immutable external policy snapshot from conversation context."""

    platform_data = getattr(context, "platform_data", None)
    if not isinstance(platform_data, dict):
        return None
    if platform_data.get("managed_conversation_kind") != "channel":
        return None
    policy = platform_data.get("managed_creation_policy_snapshot")
    return policy if isinstance(policy, dict) else {}


def restrict_external_memory_policy(
    policy: MemoryRuntimePolicy,
    context: Any,
) -> MemoryRuntimePolicy:
    """Keep configured bootstrap memory but disable ambient recall and writes."""

    from cognis.core.document_chat_policy import document_chat_binding

    if document_chat_binding(context) is not None:
        # Untrusted document readers must not reach the owner's memories in any form.
        return replace(
            policy,
            enabled=False,
            bootstrap_instructions=False,
            bootstrap_core=False,
            auto_recall=False,
            auto_remember=False,
            tools_enabled=False,
        )
    if external_managed_policy(context) is None:
        return policy
    return replace(policy, auto_recall=False, auto_remember=False)


def resolve_conversation_memory_policy(
    agent: AgentDefinition,
    session: object,
    conversation: object,
    installed: frozenset[str],
) -> MemoryRuntimePolicy:
    """Resolve the memory behavior of an interactive turn in this conversation."""

    return restrict_external_memory_policy(
        resolve_memory_policy(
            agent, resolve_conversation_agent_profile(agent, session, conversation), installed
        ),
        getattr(conversation, "context", None),
    )


def conversation_auto_remembers(
    agent: AgentDefinition,
    session: object,
    conversation: object,
    installed: frozenset[str],
) -> bool:
    """Return whether the next turn writes memory automatically under any profile it may use.

    Startup profile selection runs after the user message is recorded, so while it
    is pending every profile it can select must remember automatically too.
    """

    if not resolve_conversation_memory_policy(
        agent, session, conversation, installed
    ).auto_remember:
        return False
    context = getattr(conversation, "context", None)
    if not initial_profile_pending(getattr(context, "platform_data", None)):
        return True
    return all(
        restrict_external_memory_policy(
            resolve_memory_policy(agent, resolve_agent_profile(agent, profile_id), installed),
            context,
        ).auto_remember
        for profile_id, _ in agent_switch_eligible_profiles(agent)
    )


def external_tool_allowed(
    *,
    tool_name: str,
    tool_id: str,
    context: Any,
    memory_backend_configured: bool,
    tool: Any | None = None,
) -> bool:
    """Apply the creation snapshot, allowlist, and non-bypassable external floor.

    ``tool`` is the tool's definition when known; it tells tools of the person's own
    accounts (``is_personal_account_tool``) apart from others of the same name.
    """

    policy = external_managed_policy(context)
    if policy is None:
        return True
    snapshot = {str(value) for value in policy.get("tool_ids", []) if value}
    allowlist = {str(value) for value in policy.get("explicit_tool_allowlist", []) if value}
    if tool_id not in snapshot and tool_name not in snapshot:
        return False
    if tool_id not in allowlist and tool_name not in allowlist:
        return False
    if is_personal_account_tool(tool_name, tool) or is_external_memory_floor_excluded(tool_name):
        return False
    if tool_name in MEMORY_SEARCH_TOOLS:
        return bool(
            memory_backend_configured and policy.get("memory_search_safety_permitted") is True
        )
    return True


def filter_external_tool_definitions(
    tools: list[ToolDefinition],
    *,
    context: Any,
    memory_backend_configured: bool,
) -> list[ToolDefinition]:
    """Filter runtime definitions without ever adding a tool."""

    return [
        tool
        for tool in tools
        if external_tool_allowed(
            tool_name=tool.name,
            tool_id=stable_tool_id(tool),
            context=context,
            memory_backend_configured=memory_backend_configured,
            tool=tool,
        )
    ]


def filter_external_controller_schemas(
    schemas: list[dict[str, Any]],
    *,
    context: Any,
    memory_backend_configured: bool,
) -> list[dict[str, Any]]:
    """Filter controller schemas by their stable builtin names."""

    filtered: list[dict[str, Any]] = []
    for schema in schemas:
        function = schema.get("function")
        name = function.get("name") if isinstance(function, dict) else None
        if not isinstance(name, str):
            continue
        if external_tool_allowed(
            tool_name=name,
            tool_id=f"builtin:{name}",
            context=context,
            memory_backend_configured=memory_backend_configured,
        ):
            filtered.append(schema)
    return filtered
