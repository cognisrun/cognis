"""Ownership and shared-resource helpers."""

from __future__ import annotations

from typing import Literal

SYSTEM_USER_EMAIL = "system@cognis.local"
ExecutorScope = Literal["owner_executor", "grantee_executor"]


def is_shared_owner_email(owner_email: str | None) -> bool:
    """Return True when a resource owner denotes shared system ownership."""

    return owner_email in {None, SYSTEM_USER_EMAIL}


def acting_owner(user_email: str, agent_owner_email: str | None) -> str:
    """On whose behalf work of an agent for ``user_email`` runs: whose models serve it.

    A person's agent works for its owner, whoever talks to it (a shared agent's
    guest, an app contact). A shared (system) agent has no person of its own and
    works for ``user_email``; a system agent that another agent's turn starts is
    asked about the agent that started it.
    """

    if agent_owner_email is None or is_shared_owner_email(agent_owner_email):
        return user_email
    return agent_owner_email


def canonical_shared_owner_email() -> str:
    """Return the canonical owner email used for shared system resources."""

    return SYSTEM_USER_EMAIL


def normalize_executor_scope(value: str | None) -> ExecutorScope:
    """Return a normalized executor scope with a safe fallback."""

    return "grantee_executor" if value == "grantee_executor" else "owner_executor"
