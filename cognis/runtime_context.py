"""Request-scoped runtime context using context variables."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class RuntimeAccessContext:
    """Security-relevant execution context for controller-side tools."""

    user_email: str | None = None
    agent_id: str | None = None
    agent_owner_email: str | None = None
    agent_type: str = "primary"
    session_id: str | None = None
    conversation_id: str | None = None
    task_id: str | None = None
    step_name: str | None = None
    step_run_id: str | None = None
    parent_session_id: str | None = None
    delegation_mode: str | None = None
    workflow_step: bool = False
    interaction_mode: str | None = None
    # The task's own explicit interaction mode; it outranks the agent approval mode.
    interaction_mode_override: str | None = None
    session_policy: dict[str, Any] | None = None
    control_surface: str | None = None

    @property
    def is_root_owner_primary_chat(self) -> bool:
        return (
            bool(self.user_email)
            and bool(self.agent_id)
            and self.user_email == self.agent_owner_email
            and self.agent_type == "primary"
            and self.parent_session_id is None
            and not self.delegation_mode
            and not self.workflow_step
        )

    @property
    def runs_own_agent(self) -> bool:
        """Whether the acting user's own primary agent runs, in a chat or a task of theirs.

        Whoever takes part in the conversation is another question (see
        ``cognis.core.external_managed_policy`` for channels).
        """

        return (
            bool(self.user_email)
            and self.user_email == self.agent_owner_email
            and self.agent_type == "primary"
            and self.parent_session_id is None
            and not self.delegation_mode
        )

    @property
    def is_interactive_root_chat(self) -> bool:
        """Return true when controller-only tools may manage peer conversations."""

        return (
            bool(self.user_email)
            and bool(self.agent_id)
            and self.parent_session_id is None
            and not self.delegation_mode
            and not self.workflow_step
            and not self.task_id
        )


current_user_email: ContextVar[str | None] = ContextVar("current_user_email", default=None)
current_agent_id: ContextVar[str | None] = ContextVar("current_agent_id", default=None)
current_agent_owner_email: ContextVar[str | None] = ContextVar(
    "current_agent_owner_email", default=None
)
current_workspace_root: ContextVar[str | None] = ContextVar("current_workspace_root", default=None)
current_effective_working_directory: ContextVar[str | None] = ContextVar(
    "current_effective_working_directory", default=None
)
current_executor_environment: ContextVar[object | None] = ContextVar(
    "current_executor_environment", default=None
)
current_runtime_access_context: ContextVar[RuntimeAccessContext | None] = ContextVar(
    "current_runtime_access_context", default=None
)
# The Mnemory user when it is not ``current_user_email`` (see core/memory_subject.py).
current_memory_subject: ContextVar[str | None] = ContextVar("current_memory_subject", default=None)


class _Inherit:
    """Marks an argument that was not given, where None has a meaning."""


_INHERIT = _Inherit()


@contextmanager
def scoped_runtime_context(
    *,
    user_email: str | None = None,
    agent_id: str | None = None,
    agent_owner_email: str | None = None,
    workspace_root: str | None = None,
    effective_working_directory: str | None = None,
    executor_environment: object | None = None,
    access_context: RuntimeAccessContext | None = None,
    memory_subject: str | None | _Inherit = _INHERIT,
) -> Iterator[None]:
    """Temporarily override request-scoped runtime context variables.

    An omitted ``memory_subject`` keeps the surrounding one, also when ``user_email``
    is given: scopes nested in a turn name its acting user only. None says that the
    memories belong to the acting user; a turn's entry point always passes one of both.
    """

    user_token = current_user_email.set(user_email) if user_email is not None else None
    agent_token = current_agent_id.set(agent_id) if agent_id is not None else None
    owner_token = (
        current_agent_owner_email.set(agent_owner_email) if agent_owner_email is not None else None
    )
    workspace_token = (
        current_workspace_root.set(workspace_root) if workspace_root is not None else None
    )
    cwd_token = (
        current_effective_working_directory.set(effective_working_directory)
        if effective_working_directory is not None
        else None
    )
    executor_env_token = (
        current_executor_environment.set(executor_environment)
        if executor_environment is not None
        else None
    )
    access_token = (
        current_runtime_access_context.set(access_context) if access_context is not None else None
    )
    subject_token = (
        None if isinstance(memory_subject, _Inherit) else current_memory_subject.set(memory_subject)
    )
    try:
        yield
    finally:
        if subject_token is not None:
            current_memory_subject.reset(subject_token)
        if access_token is not None:
            current_runtime_access_context.reset(access_token)
        if executor_env_token is not None:
            current_executor_environment.reset(executor_env_token)
        if cwd_token is not None:
            current_effective_working_directory.reset(cwd_token)
        if workspace_token is not None:
            current_workspace_root.reset(workspace_token)
        if owner_token is not None:
            current_agent_owner_email.reset(owner_token)
        if agent_token is not None:
            current_agent_id.reset(agent_token)
        if user_token is not None:
            current_user_email.reset(user_token)
