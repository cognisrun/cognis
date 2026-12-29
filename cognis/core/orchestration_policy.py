"""Conversation-surface orchestration policy helpers.

The policy is intentionally small and centralized so routing behavior can be
fine-tuned later without scattering context-type string checks through the
agent loop, prompt assembly, and tool exposure code.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from cognis.core.long_lived_chat import is_channel_context_type, is_web_main_chat_context
from cognis.models.session import ConversationContext
from cognis.tools.builtin.orchestration import OrchestrationMode

_TASK_STEP_LIFECYCLE_TOOLS = frozenset(
    {
        "update_task",
        "cancel_task",
        "retry_task",
        "pause_task",
        "resume_task",
        "resolve_task_pause",
        "add_task_note",
        "add_task_context",
        "request_task_revision",
        "respond_task_input",
    }
)
_TASK_STEP_WORKFLOW_TOOLS = frozenset(
    {"create_workflow", "update_workflow", "delete_workflow", "duplicate_workflow"}
)
_TASK_STEP_MANAGEMENT_TOOLS = (
    _TASK_STEP_LIFECYCLE_TOOLS | _TASK_STEP_WORKFLOW_TOOLS | {"create_task"}
)

_AGENT_BRIEFING_GUIDANCE = """\
## Agent briefs

Delegate when a specialist or a separate context clearly helps; do small,
well-understood work yourself.

Brief the agent like a capable colleague who has not seen this conversation. A
fresh child does not inherit the parent conversation or prior decisions. State
the outcome you need and why, with the relevant facts, exact references,
decisions, and real constraints, and mark assumptions as assumptions. Reference
source material rather than copying the parent transcript. Never include
secrets or hidden reasoning.

Scale the brief to the work. A simple lookup needs a question and the expected
answer. An investigation needs the question and known facts, not steps built on
an unverified hypothesis. Implementation needs a coherent write scope, expected
behavior, authority, and completion checks; let the implementer choose the
approach. Start an initial independent review in a fresh child, and give the
reviewer the original objective and acceptance criteria, the exact diff or
artifact, verification evidence, and relevant invariants, never an
implementation reasoning transcript. <ownership> Describe a required method positively, for example "collect the
data with nested calls inside python_execute"; do not forbid a tool the method
still uses, because policy review applies the prohibition to nested calls too.

Write briefs in normal sentences and short paragraphs separated by blank lines,
with short Markdown headings only for multi-part handoffs. Preserve identifiers,
numbers, paths, quoted text, and restrictions exactly. Ask for the result, its
evidence, and any blocker, not a report form. Check consequential claims before
building on them, and do not expand the assignment into unrelated work."""


_PARENT_KEEPS_DIAGNOSIS = "You keep complex diagnosis, trade-offs, and\nfinal decisions."
# Main and channel chats hand substantive diagnosis to a worker.
_PARENT_KEEPS_DECISIONS = (
    "Hand substantive diagnosis to the worker; you keep triage, verification, "
    "trade-offs, and final decisions."
)


class OrchestrationSurface(StrEnum):
    """High-level conversation surface for orchestration routing."""

    MANAGED_AGENT_CONVERSATION = "managed_agent_conversation"
    CHANNEL = "channel"
    WEB_MAIN_CHAT = "web_main_chat"
    WEB_TOPIC = "web_topic"
    TASK = "task"
    OTHER = "other"


@dataclass(frozen=True)
class OrchestrationSurfacePolicy:
    """Tool exposure and runtime policy for one conversation surface."""

    surface: OrchestrationSurface
    allow_delegate_wait_false: bool
    expose_delegate_wait_option: bool
    expose_managed_conversation_tools: bool
    allow_managed_conversation_wait_false: bool
    expose_managed_conversation_wait_option: bool
    managed_conversation_wait_default: bool
    expose_task_tools: bool = True
    expose_workflow_tools: bool = True
    expose_compose_workflow_tool: bool = True


_MANAGED_AGENT_CONTEXT_VALUES = frozenset({"agent_work", "managed_agent_conversation"})


def is_managed_agent_conversation_context(context: ConversationContext | None) -> bool:
    """Return whether *context* belongs to a managed agent-work conversation."""

    if context is None:
        return False
    context_type = _normalized_string(getattr(context, "type", None))
    platform_data = getattr(context, "platform_data", None) or {}
    kind = _normalized_string(platform_data.get("kind"))
    return context_type in _MANAGED_AGENT_CONTEXT_VALUES or kind in _MANAGED_AGENT_CONTEXT_VALUES


def classify_orchestration_surface(context: ConversationContext | None) -> OrchestrationSurface:
    """Classify a conversation context for orchestration policy decisions."""

    if context is None:
        return OrchestrationSurface.OTHER
    if is_managed_agent_conversation_context(context):
        return OrchestrationSurface.MANAGED_AGENT_CONVERSATION

    context_type = _normalized_string(getattr(context, "type", None))
    if context_type == "task":
        return OrchestrationSurface.TASK
    if is_web_main_chat_context(context):
        return OrchestrationSurface.WEB_MAIN_CHAT
    if context_type == "web":
        return OrchestrationSurface.WEB_TOPIC
    if is_channel_context_type(context_type):
        return OrchestrationSurface.CHANNEL
    return OrchestrationSurface.OTHER


def orchestration_surface_policy(
    context: ConversationContext | None,
) -> OrchestrationSurfacePolicy:
    """Return context-specific orchestration affordances.

    Managed agent conversations intentionally expose only joined child work.
    They are controlled by a caller agent; detached child sessions break that
    flow because the managed turn can complete before the child result exists.
    """

    surface = classify_orchestration_surface(context)
    if surface == OrchestrationSurface.MANAGED_AGENT_CONVERSATION:
        return OrchestrationSurfacePolicy(
            surface=surface,
            allow_delegate_wait_false=False,
            expose_delegate_wait_option=False,
            # Target filtering removes create/fork at the inherited depth
            # boundary while preserving control of existing links.
            expose_managed_conversation_tools=True,
            allow_managed_conversation_wait_false=False,
            expose_managed_conversation_wait_option=False,
            managed_conversation_wait_default=True,
            expose_task_tools=False,
            expose_workflow_tools=False,
            expose_compose_workflow_tool=False,
        )
    if surface == OrchestrationSurface.TASK:
        return OrchestrationSurfacePolicy(
            surface=surface,
            allow_delegate_wait_false=False,
            expose_delegate_wait_option=False,
            expose_managed_conversation_tools=False,
            allow_managed_conversation_wait_false=False,
            expose_managed_conversation_wait_option=False,
            managed_conversation_wait_default=True,
            expose_task_tools=False,
            expose_workflow_tools=False,
            expose_compose_workflow_tool=False,
        )
    if surface == OrchestrationSurface.WEB_TOPIC:
        return OrchestrationSurfacePolicy(
            surface=surface,
            allow_delegate_wait_false=False,
            expose_delegate_wait_option=False,
            expose_managed_conversation_tools=True,
            allow_managed_conversation_wait_false=True,
            expose_managed_conversation_wait_option=True,
            managed_conversation_wait_default=True,
        )
    if surface in {OrchestrationSurface.WEB_MAIN_CHAT, OrchestrationSurface.CHANNEL}:
        return OrchestrationSurfacePolicy(
            surface=surface,
            allow_delegate_wait_false=True,
            expose_delegate_wait_option=True,
            expose_managed_conversation_tools=True,
            allow_managed_conversation_wait_false=True,
            expose_managed_conversation_wait_option=True,
            managed_conversation_wait_default=False,
        )
    return OrchestrationSurfacePolicy(
        surface=surface,
        allow_delegate_wait_false=False,
        expose_delegate_wait_option=False,
        expose_managed_conversation_tools=True,
        allow_managed_conversation_wait_false=False,
        expose_managed_conversation_wait_option=False,
        managed_conversation_wait_default=True,
    )


def build_orchestration_capability_guidance(
    *,
    policy: OrchestrationSurfacePolicy,
    orchestration_mode: OrchestrationMode,
    visible_tool_names: set[str] | frozenset[str],
    async_delegate_visible: bool = False,
    async_managed_visible: bool = False,
    searchable_tool_names: set[str] | frozenset[str] = frozenset(),
    background_work_status_shown: bool = False,
) -> str | None:
    """Describe only orchestration actions exposed for the current model call.

    ``searchable_tool_names`` are authorized controller tools reachable through
    tool search; only primary task steps describe them.
    ``background_work_status_shown`` is set where the agent loop adds the
    background work status reminder whenever this chat has such work.
    """

    if orchestration_mode is OrchestrationMode.NONE:
        return None

    has_delegate = "delegate" in visible_tool_names
    has_managed = bool(
        {"agent_conversation_create", "agent_conversation_send"} & visible_tool_names
    )
    has_create_task = "create_task" in visible_tool_names
    has_workflows = bool({"create_workflow", "compose_and_run_workflow"} & visible_tool_names)
    step_tools = (
        frozenset(visible_tool_names) | frozenset(searchable_tool_names)
        if orchestration_mode is OrchestrationMode.TASK_PRIMARY
        else frozenset()
    )
    task_step_management = bool(step_tools & _TASK_STEP_MANAGEMENT_TOOLS)
    if not any((has_delegate, has_managed, has_create_task, has_workflows, task_step_management)):
        return None

    lines = [
        "Current orchestration capabilities (use only actions exposed by the current tool schemas):"
    ]
    lines.extend(
        _capability_lines(
            policy=policy,
            orchestration_mode=orchestration_mode,
            has_delegate=has_delegate,
            has_managed=has_managed,
            has_create_task=has_create_task,
            has_workflows=has_workflows,
            step_tools=step_tools,
            async_delegate_visible=async_delegate_visible,
            async_managed_visible=async_managed_visible,
        )
    )
    hands_off = False
    if orchestration_mode is OrchestrationMode.FULL and policy.surface in {
        OrchestrationSurface.WEB_MAIN_CHAT,
        OrchestrationSurface.CHANNEL,
    }:
        handoff_lines = _main_chat_handoff_lines(
            frozenset(visible_tool_names),
            async_delegate_visible=has_delegate and async_delegate_visible,
            async_managed_visible=has_managed and async_managed_visible,
        )
        hands_off = bool(handoff_lines)
        lines.extend(handoff_lines)
    if background_work_status_shown and (has_delegate or has_managed):
        lines.append(_background_work_status_line(frozenset(visible_tool_names)))
    if has_delegate or has_managed:
        ownership = _PARENT_KEEPS_DECISIONS if hands_off else _PARENT_KEEPS_DIAGNOSIS
        lines.extend(["", _AGENT_BRIEFING_GUIDANCE.replace("<ownership>", ownership)])
    return "\n".join(lines)


def _background_work_status_line(visible: frozenset[str]) -> str:
    """Say where existing children are listed, so no listing call precedes each handoff."""

    line = (
        "- Each turn, the background work status lists this chat's running, failed, and "
        "reusable open managed conversations and its running or failed sub-sessions; "
        "when it is absent, there are none. Finished sub-sessions are not listed."
    )
    listing = [name for name in ("agent_conversation_list", "list_subsessions") if name in visible]
    if listing:
        line += (
            f" Call {' or '.join(listing)} only for items it omits or when the user asks "
            "for an inventory."
        )
    return line


def _main_chat_handoff_lines(
    visible: frozenset[str], *, async_delegate_visible: bool, async_managed_visible: bool
) -> list[str]:
    """Name the asynchronous handoffs a main or channel chat coordinates through."""

    lines: list[str] = []
    if async_managed_visible:
        handoffs = []
        if "agent_conversation_create" in visible:
            handoffs.append("start a topic's worker with agent_conversation_create(wait=false)")
        if "agent_conversation_send" in visible:
            # The per-turn background work status already lists this chat's
            # workers; a listing call would only repeat it.
            handoffs.append(
                "continue that topic's existing worker, as listed in the background work "
                "status, with agent_conversation_send(wait=false)"
            )
        if handoffs:
            lines.append(f"- Hand off work to primary agents: {', and '.join(handoffs)}.")
    if async_delegate_visible:
        lines.append(
            "- Use delegate(wait=false) for a bounded one-shot lookup, research, or review "
            "that needs no back-and-forth."
        )
    if lines:
        lines.append(
            "- A worker started with wait=false resumes this chat with its result; do not "
            "wait for it, poll it, or repeat its work meanwhile."
        )
    return lines


def _capability_lines(
    *,
    policy: OrchestrationSurfacePolicy,
    orchestration_mode: OrchestrationMode,
    has_delegate: bool,
    has_managed: bool,
    has_create_task: bool,
    has_workflows: bool,
    step_tools: frozenset[str],
    async_delegate_visible: bool,
    async_managed_visible: bool,
) -> list[str]:
    lines: list[str] = []
    if orchestration_mode is OrchestrationMode.DELEGATE_SYNC_ONLY:
        if has_delegate:
            lines.append(
                "- This workflow step may use only joined specialist delegation; "
                "the step remains workflow-driven."
            )
        return lines
    if orchestration_mode is OrchestrationMode.TASK_PRIMARY:
        if has_delegate:
            lines.append("- Joined specialist delegation is available for bounded support work.")
        if has_managed:
            lines.append(
                "- Task-owned managed conversations are available for primary-agent "
                "workstreams. Keep children linked to this step and join required results."
            )
        # These tools are search-only in task steps; find them with search_tools.
        if "create_task" in step_tools:
            lines.append(
                "- create_task (via search_tools) starts separate durable work for the owner, "
                "such as follow-up work this step found can start now; do this step's own "
                "work here. The task reports to the owner's preferred channel unless you name "
                "a specific conversation the owner owns."
            )
        if step_tools & _TASK_STEP_LIFECYCLE_TOOLS:
            lines.append(
                "- The owner's other tasks can be inspected and managed with the task tools "
                "(via search_tools); this step's own task finishes only through the step "
                "contract."
            )
        if step_tools & _TASK_STEP_WORKFLOW_TOOLS:
            lines.append(
                "- The owner's workflows can be read and changed with the workflow tools "
                "(via search_tools)."
            )
        lines.append("- Profile changes and unrelated conversation control are unavailable.")
        return lines

    if policy.surface is OrchestrationSurface.MANAGED_AGENT_CONVERSATION:
        if has_managed:
            lines.append(
                "- Joined nested managed conversations are available for one bounded "
                "primary-agent workstream; asynchronous nested work is unavailable."
            )
        else:
            lines.append(
                "- This is the maximum managed depth. Nested managed "
                "conversations, tasks, and workflows are unavailable in this execution context."
            )
        if has_delegate:
            lines.append("- Joined specialist delegation is available for bounded support work.")
        return lines

    if has_managed:
        mode = "asynchronously or joined" if async_managed_visible else "joined"
        lines.append(
            "- Managed conversations are available for interactive parallel workstreams "
            f"with primary or user agents ({mode})."
        )
    if has_delegate:
        mode = "asynchronously or joined" if async_delegate_visible else "joined"
        lines.append(
            "- Specialist delegation is available for bounded exploration, research, or "
            f"review with secondary/system agents ({mode})."
        )
    if has_create_task:
        lines.append(
            "- Create a task only when the user explicitly asks or the work is clearly "
            "durable, asynchronous, or workflow-shaped. Bound each task to one agent and "
            "use workflow dependencies only when the visible tools support them."
        )
    if has_workflows:
        lines.append(
            "- Workflow authoring is available when explicit process structure is needed; "
            "do not claim cross-task dependencies that the visible tools do not expose."
        )
    return lines


def _normalized_string(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().lower()
