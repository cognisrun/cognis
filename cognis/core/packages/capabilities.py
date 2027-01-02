"""Capabilities: what an integration provides and what apps, agents and skills require.

A capability is a vendor-neutral job (``calendar``, ``email``) with named operations
(``calendar.list_events``). An integration package binds each operation it provides to a
tool of its own MCP server; whoever requires the operation asks the person's integrations
which tool serves it instead of matching server or tool names.

The core vocabulary below is closed so that two integrations of one job agree on the names.
A publisher may add its own capability under its publisher name (``acme.invoices``); such an
integration declares the operations, and only packages that name it can require it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# A publisher's own capability: ``<publisher>.<name>``.
CUSTOM_CAPABILITY = re.compile(r"^(?:local\.)?[a-z0-9-]+\.[a-z][a-z0-9_]*$")
CAPABILITY_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
OPERATION_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class Operation:
    """One thing a capability can do; ``read_only`` operations may serve as health checks."""

    title: str
    read_only: bool


@dataclass(frozen=True)
class Capability:
    """A job an integration can do for the person."""

    title: str
    operations: dict[str, Operation]


def _ops(**operations: tuple[str, bool]) -> dict[str, Operation]:
    return {name: Operation(title, read_only) for name, (title, read_only) in operations.items()}


CAPABILITIES: dict[str, Capability] = {
    "calendar": Capability(
        "Calendar",
        _ops(
            list_calendars=("List calendars", True),
            list_events=("List events", True),
            get_event=("Read an event", True),
            create_event=("Create an event", False),
            update_event=("Change an event", False),
            delete_event=("Delete an event", False),
        ),
    ),
    "email": Capability(
        "Email",
        _ops(
            search_messages=("Search messages", True),
            read_message=("Read a message", True),
            list_labels=("List labels or folders", True),
            draft_message=("Draft a message", False),
            send_message=("Send a message", False),
        ),
    ),
    "drive": Capability(
        "Files",
        _ops(
            search_files=("Search files", True),
            read_file=("Read a file", True),
            create_file=("Create a file", False),
            update_file=("Change a file", False),
        ),
    ),
    "docs": Capability(
        "Notes and documents",
        _ops(
            search_documents=("Search documents", True),
            read_document=("Read a document", True),
            create_document=("Create a document", False),
            update_document=("Change a document", False),
        ),
    ),
    "tasks": Capability(
        "Tasks",
        _ops(
            list_tasks=("List tasks", True),
            list_projects=("List task lists or projects", True),
            create_task=("Create a task", False),
            update_task=("Change a task", False),
            complete_task=("Complete a task", False),
        ),
    ),
    "contacts": Capability(
        "Contacts",
        _ops(
            search_contacts=("Search contacts", True),
            read_contact=("Read a contact", True),
        ),
    ),
    "issues": Capability(
        "Issue tracking",
        _ops(
            search_issues=("Search issues", True),
            read_issue=("Read an issue", True),
            create_issue=("Create an issue", False),
            update_issue=("Change an issue", False),
            comment_issue=("Comment on an issue", False),
        ),
    ),
    "code_hosting": Capability(
        "Code hosting",
        _ops(
            whoami=("Read the signed-in account", True),
            list_repositories=("List repositories", True),
            search_code=("Search code", True),
            list_pull_requests=("List pull requests", True),
            read_pull_request=("Read a pull request", True),
            create_issue=("Create an issue", False),
            comment=("Comment on an issue or pull request", False),
        ),
    ),
    "smart_home": Capability(
        "Smart home",
        _ops(
            read_state=("Read devices and their state", True),
            control_device=("Control a device", False),
        ),
    ),
    # A chat channel the person talks to their agents through (a channel account).
    "messaging": Capability(
        "Messaging",
        _ops(
            receive=("Receive messages", True),
            send=("Send messages", False),
        ),
    ),
}


def core_capability(name: str) -> Capability | None:
    """The core capability with this name, if it is one."""
    return CAPABILITIES.get(name)


def is_custom(name: str) -> bool:
    """Whether ``name`` is a publisher's own capability (``<publisher>.<name>``)."""
    return "." in name and bool(CUSTOM_CAPABILITY.fullmatch(name))
