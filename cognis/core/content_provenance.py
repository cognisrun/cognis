"""Which delivered content was written outside the session.

Intaris's ``rules`` profile reviews sends and outside changes once text written
by someone other than the owner or the agent reached the model (``content_trust:
untrusted``; Intaris keeps the mark for the rest of its session). This module
decides what counts as such a delivery and defines the content-free lifecycle
event that records it, so the mark survives recovery, later turns and session
rotation without a Cognis DB column (``SessionCache`` reconstructs it from the
session's canonical events).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cognis.core.skill_program_tools import skill_program_recipe
from cognis.models.session import SessionEvent
from cognis.models.tool import ToolDefinition, ToolResult, brings_external_content

UNTRUSTED_CONTENT_EVENT = "untrusted_content_delivered"

# Controller tools that return text other people or other sessions wrote, or
# stored documents whose origin Cognis does not record (unknown provenance).
_OUTSIDE_CONTENT_TOOLS = frozenset(
    {
        "read_conversation_messages",
        "search_conversations",
        "read_channel_messages",
        "get_subsession",
        "agent_conversation_get",
        "artifact_read",
        "artifact_get_content",
        "incoming_shares",
        "knowledgebase_search",
        "knowledgebase_read_source_context",
    }
)

# Results that say the call never ran: nothing outside reached the model.
_NOT_RUN_CODES = frozenset({"executor_not_assigned"})
_REFUSED_DECISIONS = frozenset({"deny", "escalate"})


def untrusted_content_event(source: str) -> SessionEvent:
    """The content-free record that outside-written content was delivered."""
    return SessionEvent(
        type="lifecycle",
        data={"event": UNTRUSTED_CONTENT_EVENT, "source": source},
    )


def is_untrusted_content_event(event_type: str, data: Mapping[str, Any]) -> bool:
    """Whether a canonical event records an outside-content delivery."""
    return event_type == "lifecycle" and data.get("event") == UNTRUSTED_CONTENT_EVENT


def _declares_network(definition: ToolDefinition) -> bool:
    recipe = skill_program_recipe(definition)
    return bool(recipe is not None and recipe.program is not None and recipe.program.network)


def result_ran(result: ToolResult) -> bool:
    """Whether a result comes from a call that ran, not from Cognis refusing it.

    Errors of calls that ran count: a failing fetch, MCP call or child agent
    repeats what the other side said.
    """
    metadata = result.metadata if isinstance(result.metadata, Mapping) else {}
    if metadata.get("code") in _NOT_RUN_CODES:
        return False
    evaluation = metadata.get("evaluation")
    return not (
        result.is_error
        and isinstance(evaluation, Mapping)
        and evaluation.get("decision") in _REFUSED_DECISIONS
    )


def result_brings_outside_content(definition: ToolDefinition, result: ToolResult) -> bool:
    """Whether a tool result hands the model text written outside the session.

    Program tools that declare network hosts count as outside, whatever they
    return; calls Cognis refused bring nothing.
    """
    return result_ran(result) and (
        definition.name in _OUTSIDE_CONTENT_TOOLS
        or brings_external_content(definition)
        or _declares_network(definition)
    )


def recovered_result_brings_outside_content(
    tool_name: str, definition: ToolDefinition | None, result: ToolResult
) -> bool:
    """Whether a result settled by task recovery hands the model outside text.

    The same rule as the live delivery: an outside-content tool's result, or
    the result of a child agent or managed conversation that ran.
    """
    from cognis.tools.builtin.orchestration import (
        is_managed_conversation_tool,
        is_subsession_tool,
    )

    if definition is not None and result_brings_outside_content(definition, result):
        return True
    return result_ran(result) and (
        is_subsession_tool(tool_name) or is_managed_conversation_tool(tool_name)
    )


def message_is_outside_authored(metadata: Mapping[str, Any] | None) -> bool:
    """Whether a user message was written by someone other than the owner.

    Inbound channel, contact, document-chat and A2A messages from other people
    carry ``untrusted`` in their message metadata.
    """
    return bool(metadata) and metadata.get("untrusted") is True  # type: ignore[union-attr]


def context_is_outside_authored(contextual_messages: Any) -> bool:
    """Whether a turn's contextual messages include one someone else wrote.

    Group context, fresh-thread context and held participant messages render
    before the user message and carry ``untrusted`` in their metadata.
    """
    return isinstance(contextual_messages, list) and any(
        isinstance(item, Mapping) and message_is_outside_authored(item.get("message_metadata"))
        for item in contextual_messages
    )


def absorbed_item_is_outside_authored(item: Mapping[str, Any]) -> bool:
    """Whether an absorbed queued message was written by someone other than the owner.

    Queued messages keep only ``intention_eligible``: the owner's own messages
    are eligible, other people's are not.
    """
    return not item.get("system_initiated") and item.get("intention_eligible") is False
