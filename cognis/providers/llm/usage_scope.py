"""Execution-owned accounting metadata, never a tool authorization context."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace


@dataclass(frozen=True, slots=True)
class UsageExecutionBinding:
    """Trusted attribution snapshot inherited only by related child executions."""

    actor: str
    session_id: str
    conversation_id: str
    agent_id: str
    agent_profile_id: str | None = None
    """The resolved runtime profile the execution's requests run on."""
    project_id: str | None = None
    task_id: str | None = None
    step_run_id: str | None = None
    initiating_actor: str | None = None
    purpose: str | None = None
    """Overrides the caller's purpose for every request of this execution."""

    def request_values(self) -> dict[str, str]:
        """Return resource fields without fabricating absent identifiers."""
        return {
            name: value
            for name in (
                "session_id",
                "conversation_id",
                "agent_id",
                "agent_profile_id",
                "project_id",
                "task_id",
                "step_run_id",
            )
            if (value := getattr(self, name)) is not None
        }


current_usage_execution: ContextVar[UsageExecutionBinding | None] = ContextVar(
    "usage_execution", default=None
)


@contextmanager
def started_by(
    person: str,
    *,
    actor: str,
    session_id: str,
    conversation_id: str,
    agent_id: str,
    agent_profile_id: str | None = None,
) -> Iterator[None]:
    """Record ``person`` as who started the requests that run for ``actor`` here.

    For inference outside a turn (a detached compaction, renewal, handoff or recap)
    of a conversation whose agent works for someone else: usage stays ``actor``'s,
    and ``person`` is its initiator. ``agent_profile_id`` attributes the requests to
    the runtime profile they were prepared for, also when ``person`` is ``actor``.
    An execution that already binds ``actor`` in this conversation (a running turn)
    keeps its own record.
    """
    current = current_usage_execution.get()
    if (person == actor and agent_profile_id is None) or (
        current is not None
        and current.actor == actor
        and current.conversation_id == conversation_id
    ):
        yield
        return
    token = current_usage_execution.set(
        UsageExecutionBinding(
            actor=actor,
            session_id=session_id,
            conversation_id=conversation_id,
            agent_id=agent_id,
            agent_profile_id=agent_profile_id,
            initiating_actor=person if person != actor else None,
        )
    )
    try:
        yield
    finally:
        current_usage_execution.reset(token)


def bind_usage_agent_profile(profile_id: str) -> None:
    """Attribute the current execution's following requests to ``profile_id``.

    A turn resolves its profile before each model request; a profile switch
    inside the turn applies from the next request on. Without an execution
    binding there is nothing to attribute.
    """
    binding = current_usage_execution.get()
    if binding is not None and binding.agent_profile_id != profile_id:
        current_usage_execution.set(replace(binding, agent_profile_id=profile_id))
