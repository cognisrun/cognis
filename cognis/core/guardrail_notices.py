"""Tell the person when the rules guardrail stopped an unattended action.

An unattended rules session has nobody to ask, so Intaris denies what it cannot
approve (a rule, a runtime limit, effects it cannot count, no Judge). The work
then fails or goes on without that action, and the person would only find out
later. One ``guardrail.denied_unattended`` notice per (Intaris session, rule)
says so: a loop of the same denial refreshes one open notice. The notice is
content-free: tool name, rule ID and reason code, the task or conversation and
the agent, never arguments or reasoning. Fix it sends the person's main
assistant a request built from these facts (``core/failure_fixes``).
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.inbox import NoticeSubject, SystemNotice, publish_notification, stage_system_notice
from cognis.models.tool import EvaluationResult

logger = logging.getLogger(__name__)

_LIMIT = 200


def denied_unattended_notice(
    evaluation: EvaluationResult,
    *,
    user_email: str,
    session_id: str,
    agent_id: str,
    tool_name: str,
    task_id: str | None,
    conversation_id: str | None,
) -> SystemNotice | None:
    """The notice for a rules denial in an unattended session, else ``None``."""
    rules = evaluation.rules
    if (
        evaluation.decision != "deny"
        or rules is None
        or not rules.unattended
        or not rules.rule_id
        or len(rules.rule_id) > _LIMIT
    ):
        return None
    rule_id = rules.rule_id
    code = rules.reason_code if rules.reason_code and len(rules.reason_code) <= _LIMIT else None
    tool = tool_name[:_LIMIT]
    work = f"task {task_id}" if task_id else f"conversation {conversation_id}"
    body = (
        f"Nobody attends this work, so the rules guardrail denied {tool} under rule {rule_id}"
        + (f" ({code})" if code else "")
        + f" in {work} instead of asking. The agent was told the action is denied. "
        "Further denials of this rule in the same session count as this notice."
    )
    digest = hashlib.sha256(f"{session_id}\x00{rule_id}".encode()).hexdigest()[:40]
    return SystemNotice(
        user_email=user_email,
        kind="guardrail.denied_unattended",
        severity="warning",
        dedupe_key=f"guardrail-deny:{digest}",
        title="Guardrails stopped an unattended action",
        body=body[:2000],
        href=f"/tasks/{task_id}" if task_id else f"/chat/{conversation_id}",
        subject=NoticeSubject(
            agent_id=agent_id[:_LIMIT],
            task_id=task_id[:_LIMIT] if task_id else None,
            conversation_id=None if task_id or not conversation_id else conversation_id[:_LIMIT],
            tool_name=tool,
            rule_id=rule_id,
            code=code,
        ),
    )


async def record_unattended_denial(
    session_factory: async_sessionmaker[AsyncSession],
    event_bus: Any | None,
    notice: SystemNotice,
) -> None:
    """Open or refresh the notice, then push it once per new occurrence.

    A failure is logged and dropped: the denial stands either way, and the
    notice must never decide what the tool call does.
    """
    try:
        async with session_factory() as session:
            row = await stage_system_notice(session, notice)
            await session.commit()
        await publish_notification(event_bus, row)
    except Exception:
        logger.exception(
            "guardrail notice: staging failed kind=%s rule_id=%s",
            notice.kind,
            notice.subject.rule_id,
        )
