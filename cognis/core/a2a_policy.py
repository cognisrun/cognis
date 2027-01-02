"""What an A2A conversation is, and what a turn in one may do.

The conversation is work of a local agent for a person on another instance. It belongs to
the agent's owner and runs with their executor and credentials (docs/specs/08-federation.md,
section 11.3). Its context names the remote person it serves. The context type, which
nothing changes after creation, decides whether a conversation is one; a binding that is
missing or malformed fails closed instead of making it an ordinary chat of the owner.

The agent's federation profile bounds the tools of every turn, as a hard boundary of level
``federation``. :func:`a2a_tool_allowed` is the floor below it, which no profile can widen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from cognis.core.step_profiles import ResolvedStepProfile, StepProfileRegistry
    from cognis.models.tool import ToolDefinition

A2A_CONTEXT_TYPE: Final = "a2a"
FEDERATION_LEVEL: Final = "federation"
FEDERATION_STEP_PROFILE_ID: Final = "system:federation"
A2A_READ_ONLY = "This conversation takes messages only from the person on the other instance."
# Conversation IDs start with it, so that an event about any other conversation needs no
# database read. It never decides what a conversation is.
A2A_CONVERSATION_PREFIX: Final = "conv_a2a_"

# Return documents and files, when the owner allows that.
RESULT_TOOLS: Final = frozenset({"write_deliverable", "attach_artifact"})
# How an agent of a project uses the project's knowledge bases and skills, for its members here
# and elsewhere. For those elsewhere the tools reach nothing else of the agent's owner
# (``WorkProject.only``, ``KnowledgebaseAccessContext.project_only``). The seed of the default
# profile has them too, for the agent's own knowledge bases and attached skills outside a
# project (``WorkProject.agent_skills_only``); they stay here for an instance whose default
# profile was customized before.
PROJECT_TOOLS: Final = frozenset(
    {
        "builtin:knowledgebase_search",
        "builtin:knowledgebase_read_source_context",
        "builtin:skill_load",
    }
)
# Ask the remote person something, under both names of the tool. Only a caller that can answer
# is asked, and the owner of the agent never answers in their place.
QUESTION_TOOLS: Final = frozenset({"request_user_input", "step_request_questions"})
# What a document for a remote person may be made of. The rest of the tool reaches further
# than the result: other documents, the owner's data and actions, projects, public links.
_RESULT_ARGUMENTS: Final = frozenset({"content", "format", "title", "outputs"})
# What the agent and its owner are made of, beside the routes that manage nothing else.
_MANAGEMENT_TOOLS: Final = frozenset(
    {
        "skill_write",
        "skill_patch",
        "skill_asset_write",
        "skill_asset_delete",
        "skill_delete",
        "skill_import_url",
        "skill_restore_version",
        "skill_share",
    }
)
# A program that uses an access key (``cognis.core.a2a.access_keys``) is a principal as well.
ACCESS_KEY_PREFIX: Final = "fak_"
_PRINCIPAL_ID = re.compile(r"(?:fpr|fak)_[0-9a-f]{32}")


class A2ABindingError(RuntimeError):
    """An A2A conversation does not say which remote person it serves."""


class A2ATurnRefusedError(RuntimeError):
    """A turn of an A2A conversation that must not run. ``code`` is safe to show."""

    def __init__(self, code: str) -> None:
        """``code`` names what ended: the task, its access, or that it was canceled."""
        super().__init__(f"This turn for a remote person must not run: {code}")
        self.code = code


def _context_of(conversation: Any) -> tuple[Any, Any]:
    context = getattr(conversation, "context", None)
    if context is not None:
        return getattr(context, "type", None), getattr(context, "platform_data", None)
    return getattr(conversation, "context_type", None), getattr(conversation, "context_data", None)


def is_access_key(principal_id: str) -> bool:
    """Whether a principal is a program with an access key, and not a person elsewhere."""
    return principal_id.startswith(ACCESS_KEY_PREFIX)


def is_a2a_conversation(conversation: Any) -> bool:
    """Whether a conversation row or model serves a person on another instance."""
    return bool(_context_of(conversation)[0] == A2A_CONTEXT_TYPE)


def is_a2a_project_conversation(conversation: Any) -> bool:
    """Whether it serves somebody who has the agent through a project that they take part in."""
    return is_a2a_conversation(conversation) and bool(getattr(conversation, "project_id", None))


def a2a_principal_id(conversation: Any) -> str | None:
    """The remote person an A2A conversation serves, or None for any other conversation.

    Takes a conversation row or model. Raises ``A2ABindingError`` for an A2A
    conversation without a usable principal.
    """
    kind, data = _context_of(conversation)
    if kind != A2A_CONTEXT_TYPE:
        return None
    binding = data.get(A2A_CONTEXT_TYPE) if isinstance(data, dict) else None
    principal_id = binding.get("principal_id") if isinstance(binding, dict) else None
    if not isinstance(principal_id, str) or _PRINCIPAL_ID.fullmatch(principal_id) is None:
        raise A2ABindingError("A2A conversation has no principal")
    return principal_id


def a2a_context_data(principal_id: str, handle: str) -> dict[str, object]:
    """The context of a new A2A conversation. ``participant`` is what its owner is shown."""
    return {
        "kind": A2A_CONTEXT_TYPE,
        A2A_CONTEXT_TYPE: {"principal_id": principal_id},
        "channel_type": A2A_CONTEXT_TYPE,
        "participant": handle,
    }


# ------------------------------------------------------------------------------ tools


@dataclass(frozen=True, slots=True)
class AgentExposure:
    """What an agent's owner decided about its use by people on other instances."""

    step_profile_id: str = FEDERATION_STEP_PROFILE_ID
    returns_documents: bool = False


async def storable_profile(registry: StepProfileRegistry, step_profile_id: str) -> str | None:
    """Check a profile that an owner chose. Returns what to store: None for the default.

    Raises ``StepProfileUnavailableError`` unless it exists and is hard, and is either the
    default or one that a user created: other system profiles are made for other surfaces (a
    document's chat, for example) and say nothing sensible about work for others. Values stored
    before this rule stay readable and keep working.
    """
    from cognis.core.step_profiles import StepProfileUnavailableError

    await registry.ensure_current()
    definition = registry.require_definition(step_profile_id, FEDERATION_LEVEL, hard=True)
    if definition.is_system and step_profile_id != FEDERATION_STEP_PROFILE_ID:
        raise StepProfileUnavailableError(
            step_profile_id,
            FEDERATION_LEVEL,
            message=(
                f"Step profile {step_profile_id!r} cannot bound the work for people on other "
                f"instances or for programs with a key. Choose {FEDERATION_STEP_PROFILE_ID} or a "
                "hard profile that a user created."
            ),
        )
    return None if step_profile_id == FEDERATION_STEP_PROFILE_ID else step_profile_id


async def read_exposure(
    session: AsyncSession, agent_id: str, principal_id: str | None = None
) -> AgentExposure | None:
    """Read the owner's current decision; None when the agent, or the access key, is gone.

    It is the same for all people elsewhere. An access key has its own.
    """
    from sqlalchemy import select

    from cognis.store.federation_models import AgentAccessKeyRow
    from cognis.store.models import Agent

    if principal_id is not None and is_access_key(principal_id):
        key = (
            await session.execute(
                select(
                    AgentAccessKeyRow.step_profile_id, AgentAccessKeyRow.returns_documents
                ).where(
                    AgentAccessKeyRow.access_key_id == principal_id,
                    AgentAccessKeyRow.agent_id == agent_id,
                )
            )
        ).one_or_none()
        return None if key is None else AgentExposure(key[0] or FEDERATION_STEP_PROFILE_ID, key[1])
    row = (
        await session.execute(
            select(Agent.federation_step_profile_id, Agent.federation_returns_documents).where(
                Agent.agent_id == agent_id
            )
        )
    ).one_or_none()
    if row is None:
        return None
    return AgentExposure(row[0] or FEDERATION_STEP_PROFILE_ID, row[1])


def federation_profile(
    registry: StepProfileRegistry,
    exposure: AgentExposure,
    resolved: ResolvedStepProfile,
    *,
    in_project: bool = False,
) -> ResolvedStepProfile:
    """Bound a turn by the agent's federation profile, which also chooses what is exposed.

    ``in_project`` adds the tools for what the project has to the built-in profile. Whoever
    chose another one decided about these too.

    ``resolved`` is what the turn would have otherwise; its hard limits stay. Raises
    ``StepProfileUnavailableError`` when the profile is gone or no longer hard.
    """
    from cognis.models.workflow import StepProfileMode

    registry.require_definition(exposure.step_profile_id, FEDERATION_LEVEL, hard=True)
    profile = registry.resolve_reference(exposure.step_profile_id, FEDERATION_LEVEL)
    overrides = profile.config.tool_overrides
    result_tools = {f"builtin:{name}" for name in RESULT_TOOLS}
    # The owner's choice about results decides these two, whatever the profile says.
    include = [entry for entry in overrides.include if entry not in RESULT_TOOLS | result_tools]
    if exposure.returns_documents:
        include.extend(sorted(result_tools))
    if in_project and exposure.step_profile_id == FEDERATION_STEP_PROFILE_ID:
        include.extend(sorted(PROJECT_TOOLS.difference(include)))
    profile = replace(
        profile,
        config=profile.config.model_copy(
            update={
                "tool_overrides": overrides.model_copy(update={"include": include}),
                # Discovery could reach what the boundary would have to refuse, and a hard
                # profile shows everything it admits anyway.
                "allow_tool_search": False,
            }
        ),
    )
    enclosing = (
        replace(level, boundaries=())
        for level in (resolved, *resolved.boundaries)
        if level.mode == StepProfileMode.HARD
    )
    return replace(profile, boundaries=(profile, *enclosing))


def a2a_tool_allowed(
    tool_name: str,
    tool: ToolDefinition | None,
    profile: ResolvedStepProfile | None,
    *,
    takes_questions: bool = False,
) -> bool:
    """Whether a turn for a remote person may use a tool, before Intaris is asked.

    ``tool`` is the classified inventory definition. A tool of the controller itself has
    none and is refused: credentials, orchestration, discovery and switching profile or
    executor belong to somebody who may decide about the owner's agent. Todos are refused
    too, because closing them would put a tool call behind the answer. Questions go to the
    remote person, if ``takes_questions``.
    """
    from cognis.core.external_managed_policy import (
        is_external_memory_floor_excluded,
        is_personal_account_tool,
    )
    from cognis.core.step_profiles import channel_grant_admission, step_profile_scope_admits
    from cognis.core.tool_router import (
        CREDENTIAL_SAVING_TOOL,
        ToolRoute,
        controller_capability_tool_definitions,
        controller_tool_route,
    )
    from cognis.tools.builtin.agent_management import is_agent_management_tool
    from cognis.tools.builtin.mcp_management import is_mcp_management_tool
    from cognis.tools.builtin.system_management import SYSTEM_MANAGEMENT_TOOLS

    if profile is None or all(level.level != FEDERATION_LEVEL for level in profile.boundaries):
        return False
    if tool_name in RESULT_TOOLS:
        return channel_grant_admission(tool_name, profile) is True
    if tool_name in QUESTION_TOOLS:
        return takes_questions
    if tool is None:
        return False
    if (
        # Including the owner's private MCP servers the controller hosts.
        is_personal_account_tool(tool_name, tool)
        or is_external_memory_floor_excluded(tool_name)
        or tool_name in controller_capability_tool_definitions()
        or tool_name == CREDENTIAL_SAVING_TOOL
        or controller_tool_route(tool_name) in {ToolRoute.ORCHESTRATION, ToolRoute.SCHEDULE}
        or tool_name in SYSTEM_MANAGEMENT_TOOLS
        or is_agent_management_tool(tool_name)
        or is_mcp_management_tool(tool_name)
        or tool_name in _MANAGEMENT_TOOLS
        or tool_name.startswith("package_")
    ):
        return False
    return step_profile_scope_admits(tool, profile)


def a2a_arguments_allowed(tool_name: str, arguments: dict[str, Any]) -> bool:
    """Whether an allowed result tool is used for a result only."""
    return tool_name != "write_deliverable" or not any(
        value for name, value in arguments.items() if name not in _RESULT_ARGUMENTS
    )
