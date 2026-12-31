"""Whose memories a turn reads and writes, when that is not the user it runs as.

A turn normally remembers for its own user, and ``memory_subject_for`` is None. A
turn for a person on another instance runs as the agent's owner, but its memories
belong to that person (docs/specs/08-federation.md, section 11.3).

Everything that names a Mnemory user takes it from here: the turn entry point sets
``current_memory_subject`` for provider and tool calls, and code that acts for a
conversation without its turn (context assembly, evidence markers, the remember
queue) derives it from the conversation again. Executor, credentials, guardrails and
usage stay with the acting user.
"""

from __future__ import annotations

from typing import Any

from cognis.core.a2a_policy import a2a_principal_id

# ``.invalid`` is reserved (RFC 2606), so no account can ever have such an address.
_FEDERATED_SUBJECT_DOMAIN = "federated.invalid"
# Remember-queue payload field; absent when the memories belong to ``user_email``.
MEMORY_SUBJECT_KEY = "memory_subject"


def memory_subject_for(conversation: Any) -> str | None:
    """The Mnemory user of a conversation's memories, or None for its own user.

    Takes a conversation row or model. Raises when the conversation serves a remote
    person it does not name, so its memories never fall back to the owner's.
    """
    principal_id = a2a_principal_id(conversation)
    return None if principal_id is None else f"{principal_id}@{_FEDERATED_SUBJECT_DOMAIN}"


def memory_subject_payload(conversation: Any) -> dict[str, str]:
    """The remember-queue payload field for a conversation; empty for ordinary ones."""
    subject = memory_subject_for(conversation)
    return {} if subject is None else {MEMORY_SUBJECT_KEY: subject}
