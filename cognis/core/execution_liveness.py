"""Which sessions a live controller still works in, read from its leases."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.task_execution import task_lease_key
from cognis.store import queries
from cognis.store.coordination import live_lease_keys_holding_expired
from cognis.store.direct_turns import conversation_lease_key
from cognis.store.models import Session as SessionRow
from cognis.store.schedule_fires import schedule_lease_key


async def sessions_with_live_execution(
    db_session: AsyncSession, sessions: Sequence[SessionRow]
) -> set[str]:
    """Return sessions whose turn, task step or precheck a live controller still owns.

    ``updated_at`` moves only on status changes, so a long run on another
    replica looks stale by age alone. Its owner holds the conversation's
    direct-turn lease, the task's lease or the schedule's fire lease for the
    whole run and stops renewing it when it dies. Expired leases stay locked
    until the caller commits, so a replica that takes one over reads what the
    caller recovered instead of resuming it meanwhile.
    """

    refs = await queries.list_session_execution_refs(db_session, sessions)
    lease_keys: dict[str, set[str]] = {}
    for row in sessions:
        task_ids, task_context_ref = refs[row.session_id]
        keys = {conversation_lease_key(row.conversation_id)}
        keys.update(task_lease_key(task_id) for task_id in task_ids)
        if task_context_ref is not None:
            # A precheck conversation's ref is its schedule; a task's is the
            # task ID, which no schedule lease uses.
            keys.add(schedule_lease_key(task_context_ref))
        lease_keys[row.session_id] = keys
    live_keys = await live_lease_keys_holding_expired(
        db_session, {key for keys in lease_keys.values() for key in keys}
    )
    return {session_id for session_id, keys in lease_keys.items() if keys & live_keys}
