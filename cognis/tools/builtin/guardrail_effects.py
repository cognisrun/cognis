"""What Cognis's own tools do, as the Rules guardrails are told.

Intaris approves a controller tool without review only when Cognis declares
its effects (``controller_context.call_facts.declaration``); a tool without a
declaration is reviewed like an unknown program. This module is the one place
that declares them, next to the tool definitions, and every Cognis tool that
is not read-only is classified here explicitly (a test fails on any that is
not):

* ``effects``: ``external_send`` for tools that send or share outside the
  person's own work, ``external_agent`` for tools that create or hand work to
  another agent or create and change workflows and tasks (judged like a
  send), ``memory_write`` for the agent's own notes (which a memory never
  records as the person's words), ``delete`` for tools that remove something
  or take access away, and ``write`` for the rest. Runtime limits count sends,
  work handed on and deletes.
* ``governance: "self_permission"`` for tools that change what agents may do
  or how they are checked: agents, guardrail, tool and system settings, hooks,
  credentials, executors, MCP servers, skills, schedules, federation and
  installed packages. Intaris always asks a person; unattended, such a call is
  denied.
* A call the tool's own operations declare a read is ``read_only``.

A tool this module does not classify declares no effects, so Intaris reviews
it like an unknown program. Executor, MCP and skill tools are not Cognis's to
declare.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cognis.core.chat_modes import call_is_read_only
from cognis.models.tool import ToolDefinition, ToolMutationKind
from cognis.tools.introspection import selected_native_operation

_CONTROLLER_SOURCES = frozenset({"builtin", "controller"})

# Change what an agent may do or how it is checked.
GOVERNANCE_TOOLS = frozenset(
    {
        "manage_agents",
        "manage_credentials",
        "change_credential",
        "manage_executors",
        "manage_federation",
        "manage_mcp",
        "manage_providers",
        "manage_routes",
        "manage_schedules",
        "manage_settings",
        "federation_blocks",
        "reconcile_signal_destination_policy",
        "assign_agent_to_project",
        "skill_write",
        "skill_patch",
        "skill_delete",
        "skill_asset_write",
        "skill_asset_delete",
        "skill_import_url",
        "skill_restore_version",
        "skill_share",
        "package_install",
        "package_update",
        "package_apply",
        "package_make_app",
        "package_uninstall",
    }
)

# Send or share outside the person's own work.
SENDING_TOOLS = frozenset(
    {
        "send_channel_message",
        "agent_conversation_create_channel",
        "comment_reply",
        "artifact_share",
        "skill_share",
        "create_project_grant",
        "update_project_grant",
        "assign_knowledgebase_to_project",
        "document_people",
        "incoming_shares",
        "my_profile",
        "external_agents",
        "package_publish",
        "package_release",
    }
)

# Create or hand work to another agent, or create and change workflows and
# tasks: judged like a send.
AGENT_WORK_TOOLS = frozenset(
    {
        "delegate",
        "follow_up_subsession",
        "fork_subsession",
        "retry_subsession",
        "agent_conversation_create",
        "agent_conversation_fork",
        "agent_conversation_send",
        "agent_conversation_send_controller",
        "agent_conversation_set_profile",
        "agent_conversation_retry",
        "create_task",
        "update_task",
        "retry_task",
        "resume_task",
        "request_task_revision",
        "respond_task_input",
        "resolve_task_pause",
        "add_task_context",
        "add_task_note",
        "answer_question",
        "forward_question",
        "create_workflow",
        "update_workflow",
        "duplicate_workflow",
        "compose_and_run_workflow",
        "attach_workflow_to_project",
        "work_start",
        "work_resume",
        "document_work",
        "document_action_run",
        "deliverable_action_run",
    }
)

# The agent's own notes.
MEMORY_WRITING_TOOLS = frozenset(
    {"memory_add", "memory_add_batch", "memory_update", "memory_save_artifact"}
)

# Remove something or take access away, where the tool's operations do not say so.
DELETING_TOOLS = frozenset(
    {
        "delete_project",
        "delete_workflow",
        "detach_workflow_from_project",
        "knowledgebase_delete",
        "knowledgebase_detach_artifact",
        "leave_project",
        "memory_delete",
        "memory_delete_artifact",
        "remove_project_source",
        "revoke_project_grant",
        "unassign_agent_from_project",
        "unassign_knowledgebase_from_project",
        "skill_delete",
        "skill_asset_delete",
    }
)

# Change Cognis's own data, nothing else.
WRITING_TOOLS = frozenset(
    {
        "manage_agents",
        "manage_credentials",
        "change_credential",
        "manage_executors",
        "manage_federation",
        "manage_mcp",
        "manage_providers",
        "manage_routes",
        "manage_schedules",
        "manage_settings",
        "federation_blocks",
        "reconcile_signal_destination_policy",
        "assign_agent_to_project",
        "skill_write",
        "skill_patch",
        "skill_asset_write",
        "skill_import_url",
        "skill_restore_version",
        "package_install",
        "package_update",
        "package_apply",
        "package_make_app",
        "package_uninstall",
        "package_discard",
        # Checks an integration setup and renews its sign-in; calls none of the
        # service's tools and changes no agent's access.
        "package_check",
        "package_export",
        "package_plan",
        "package_status",
        # get, doctor_report and notices are reads its operations declare. update and
        # set_main_assistant change the person's setup; doctor_run spends inference (a
        # model call per grade), runs a tool on each executor and records a report.
        "cognis_setup",
        "add_project_source",
        "update_project_source",
        "create_project",
        "update_project",
        "restore_project",
        "set_conversation_project",
        "set_project_avatar",
        "conversation_update",
        "app_keymap",
        "dashboard_dock",
        "dashboard_notices",
        "artifact_copy",
        "artifact_delete",
        "artifact_get_url",
        "artifact_lifecycle_rule",
        "artifact_restore",
        "artifact_set_labels",
        "artifact_write",
        "attach_artifact",
        "write_deliverable",
        "data_sql",
        "deliverable_custom_preview",
        "document_revise",
        "feedback_submission_record",
        "knowledgebase_attach_artifact",
        "knowledgebase_attach_artifacts",
        "knowledgebase_create",
        "knowledgebase_reindex",
        "knowledgebase_reindex_artifact",
        "knowledgebase_retry_job",
        "knowledgebase_update",
        "agent_conversation_close",
        "agent_conversation_complete",
        "agent_conversation_interrupt",
        "agent_conversation_recover_channel",
        "agent_conversation_take_ownership",
        "cancel_subsession",
        "cancel_task",
        "pause_task",
        "call_tool",
        "loop_next",
        "loop_stop",
        "request_auth_challenge",
        "request_credential",
        "step_complete",
        "step_request_questions",
        "step_todo_write",
        "switch_agent_profile",
        "switch_executor",
        "speech_synthesize",
        "video_analyze",
        "video_edit",
        "video_extend",
        "video_generate",
        "video_job_cancel",
        "video_job_recover",
    }
)

# Every Cognis tool with an effect this module declares.
CLASSIFIED_TOOLS = (
    SENDING_TOOLS | AGENT_WORK_TOOLS | MEMORY_WRITING_TOOLS | DELETING_TOOLS | WRITING_TOOLS
)

# Tools that create a public comment link when asked to.
_COMMENT_LINK_TOOLS = frozenset({"artifact_get_url", "write_deliverable"})


def controller_tool_declaration(
    tool: ToolDefinition, arguments: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Governance and effects of one call of a Cognis tool, else ``None``."""
    if tool.source.type not in _CONTROLLER_SOURCES:
        return None
    if call_is_read_only(tool, dict(arguments)):
        # The operation this call selects is a read; the tool's other
        # operations (write, privileged, destructive) are not this call's.
        return {"read_only": True, "effects": [], "capabilities": ["read"]}
    declaration: dict[str, Any] = {"read_only": False}
    if tool.name in GOVERNANCE_TOOLS:
        declaration["governance"] = "self_permission"
    if tool.name not in CLASSIFIED_TOOLS:
        # Nobody declared what it does: Intaris reviews it like an unknown program.
        return declaration
    effects = set()
    if tool.name in SENDING_TOOLS or (
        tool.name in _COMMENT_LINK_TOOLS and arguments.get("allow_comments") is True
    ):
        effects.add("external_send")
    if tool.name in AGENT_WORK_TOOLS:
        effects.add("external_agent")
    operation = selected_native_operation(tool, dict(arguments)) if tool.native_operations else None
    if tool.name in DELETING_TOOLS or (
        operation is not None and operation.mutation_kind is ToolMutationKind.DELETE
    ):
        effects.add("delete")
    if tool.name in MEMORY_WRITING_TOOLS:
        effects.add("memory_write")
    else:
        effects.add("write")
    declaration["effects"] = sorted(effects)
    return declaration
