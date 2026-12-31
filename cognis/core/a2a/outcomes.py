"""What a controlling agent hears when nobody knows what an external agent did (spec 11.5).

An uncertain action is never repeated blindly in Cognis, and an agent that reads "failed, you can
retry" would do that. So such a turn is an uncertain tool result, in the shape that every other
one has, and a notice that does not offer a retry.
"""

from __future__ import annotations

import json
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.a2a.reasons import OUTCOME_UNKNOWN, ExternalReason
from cognis.models.tool import ToolCall, ToolResult
from cognis.store.federation_models import A2ARemoteTaskRow

_ADVICE: Final = (
    "It is not known whether the external agent did this work. Do not send the message or a "
    "similar one again by yourself, because the work can then be done a second time. Check the "
    "effect if you can, or tell the person and let them decide."
)
NOTICE_TITLE: Final = "Outcome of external agent work unknown"
NOTICE_DESCRIPTION: Final = f"A managed work turn of an external agent ended. {_ADVICE}"


async def outcome_is_unknown(
    session: AsyncSession, conversation_id: str, turn_id: str | None
) -> bool:
    """Whether this turn went to an external agent and nobody can say what was done."""
    code = await session.scalar(
        select(A2ARemoteTaskRow.error_code).where(
            A2ARemoteTaskRow.local_conversation_id == conversation_id,
            A2ARemoteTaskRow.turn_id == turn_id,
            A2ARemoteTaskRow.external_agent_id.is_not(None),
        )
    )
    return code in OUTCOME_UNKNOWN


def uncertain_result(call: ToolCall, payload: dict[str, Any]) -> ToolResult:
    """Return the result of a tool that waited for such a turn."""
    error = payload.get("error") or {}
    return ToolResult(
        output=json.dumps(
            {
                **payload,
                "status": "outcome_unknown",
                "message": _ADVICE,
                # Whoever joined a turn on another controller got a general code.
                "error": {
                    **error,
                    "code": ExternalReason.OUTCOME_UNKNOWN.value,
                    "recoverable": False,
                },
            },
            default=str,
        ),
        is_error=True,
        metadata={
            "code": "tool_outcome_ambiguous",
            "ambiguity": {
                "tool_name": call.name,
                "call_id": call.call_id,
                "reconcile_outcome": "external_agent_outcome_unknown",
            },
            "retryable": False,
            "uncertain": True,
        },
    )
