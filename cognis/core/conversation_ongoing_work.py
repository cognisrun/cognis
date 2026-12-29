"""Whether work started by a conversation is still running after its turn."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from cognis.logging import get_logger
from cognis.store.models import MANAGED_BUSY_TURN_STATES
from cognis.store.queries import (
    list_active_delegation_sessions,
    list_active_tasks_by_source_conversation,
    list_open_managed_conversation_links,
)

logger = get_logger(__name__)
_LINK_PAGE = 501
# Bounds executor discovery and every status read together.
_SHELL_STATUS_TIMEOUT_SECONDS = 3.0


@dataclass(frozen=True)
class BackgroundShellSnapshot:
    """Background shell jobs of every connected executor, read at one time."""

    shells: tuple[dict[str, Any], ...]
    executor_ids: frozenset[str]

    def for_conversation(self, *, user_email: str, conversation_id: str) -> list[dict[str, Any]]:
        """Return the shells a conversation of this user started."""
        return [
            shell
            for shell in self.shells
            if shell.get("user_email") == user_email
            and shell.get("conversation_id") == conversation_id
        ]


async def read_background_shells(providers: Any) -> BackgroundShellSnapshot | None:
    """Read the background shell jobs of all connected executors.

    Shell jobs can survive their turn and controller session, so callers match
    them by owner and conversation, not session. Returns ``None`` when any
    executor could not be read in time: running work cannot be ruled out then.
    """

    async def read_all() -> BackgroundShellSnapshot | None:
        handles = await providers.executor.list_active()

        async def read(handle: Any) -> tuple[str, list[dict[str, Any]]] | None:
            executor_id = str(getattr(handle, "executor_id", "") or "")
            connection = await providers.executor.get_executor(handle)
            payload = await connection.background_shell_status(include_completed=False)
            if not isinstance(payload, dict) or not isinstance(payload.get("shells"), list):
                return None
            return executor_id, [
                {**shell, "executor_id": executor_id}
                for shell in payload["shells"]
                if isinstance(shell, dict)
            ]

        groups = await asyncio.gather(*(read(handle) for handle in handles))
        if any(group is None for group in groups):
            return None
        return BackgroundShellSnapshot(
            shells=tuple(shell for group in groups if group is not None for shell in group[1]),
            executor_ids=frozenset(group[0] for group in groups if group is not None),
        )

    try:
        return await asyncio.wait_for(read_all(), timeout=_SHELL_STATUS_TIMEOUT_SECONDS)
    except Exception:
        logger.debug("Background shell status unavailable", exc_info=True)
        return None


def running_background_shells(shells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the shells that have not finished yet."""
    return [shell for shell in shells if shell.get("status", "running") in {"running", "queued"}]


async def has_ongoing_work(
    *,
    session_factory: Any,
    providers: Any,
    scheduler: Any,
    conversation_id: str,
    user_email: str,
) -> bool:
    """Return True while delegated, managed, task or shell work is still running.

    Unknown background state counts as ongoing, so callers that would act on an
    idle conversation (automatic recap, goal evaluation) defer instead.
    """
    async with session_factory() as db:
        if await list_active_delegation_sessions(
            db,
            user_email=user_email,
            controller_conversation_id=conversation_id,
            limit=1,
        ) or await list_active_tasks_by_source_conversation(
            db,
            created_by=user_email,
            controller_conversation_id=conversation_id,
            limit=1,
        ):
            return True
        links = await list_open_managed_conversation_links(
            db,
            user_email=user_email,
            controller_conversation_id=conversation_id,
            limit=_LINK_PAGE,
        )
    # A full bounded page cannot prove that the remainder is idle.
    if len(links) == _LINK_PAGE:
        return True
    for link in links:
        if (
            link.turn_state in MANAGED_BUSY_TURN_STATES
            or await scheduler.durable_running_turn_state(link.target_conversation_id) is not None
            or await scheduler.get_queued_messages(link.target_conversation_id)
        ):
            return True
    snapshot = await read_background_shells(providers)
    return snapshot is None or bool(
        running_background_shells(
            snapshot.for_conversation(user_email=user_email, conversation_id=conversation_id)
        )
    )
