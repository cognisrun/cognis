"""Authenticated informational inbox endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from cognis.api.common import forbid_mutation_for_viewer, require_current_user
from cognis.api.models import TaskAgentFix
from cognis.core.failure_fixes import notice_fix_status, request_notice_fix
from cognis.core.inbox import InboxPage, InboxService
from cognis.models.rich_actions import AgentFixRequest

router = APIRouter(prefix="/api/v1/inbox", tags=["inbox"])


class InboxReadRequest(BaseModel):
    notification_ids: list[str] = Field(min_length=1, max_length=100)


class NoticeFixRequest(AgentFixRequest):
    """Fix it for the occurrence of the notice the person was shown."""

    occurrence: int = Field(ge=1)


@router.get("", response_model=InboxPage)
async def list_inbox(
    request: Request,
    cursor: str | None = None,
    unread: bool = False,
    limit: int = Query(default=30, ge=1, le=100),
) -> InboxPage:
    """List only the authenticated recipient's inbox."""
    user = require_current_user(request)
    service: InboxService = request.app.state.inbox_service
    try:
        return await service.list_page(user.email, cursor=cursor, unread=unread, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid inbox cursor") from exc


@router.post("/read", response_model=dict[str, bool])
async def read_inbox(request: Request, payload: InboxReadRequest) -> dict[str, bool]:
    """Acknowledgement is personal state, allowed even for read-only users."""
    user = require_current_user(request)
    await request.app.state.inbox_service.mark_read(user.email, payload.notification_ids)
    return {"ok": True}


@router.get("/{notification_id}/fix", response_model=TaskAgentFix)
async def notice_fix(
    request: Request, notification_id: str, occurrence: int = Query(ge=1)
) -> TaskAgentFix:
    """Which assistant would get a request about this occurrence, and how far one got."""
    user = require_current_user(request)
    async with request.app.state.session_factory() as db:
        target = await notice_fix_status(
            db, user_email=user.email, notification_id=notification_id, occurrence=occurrence
        )
    if target is None:
        raise HTTPException(status_code=404, detail="Nothing to fix for this notification")
    return TaskAgentFix(
        agent_id=target.agent_id,
        agent_name=target.agent_name,
        conversation_id=target.conversation_id,
        state=target.state,
    )


@router.post("/{notification_id}/fix", response_model=TaskAgentFix)
async def request_fix(
    request: Request, notification_id: str, payload: NoticeFixRequest
) -> TaskAgentFix:
    """Ask the person's main assistant to fix the problem a system notice reports."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    sessions = request.app.state.session_manager

    async def main_chat(user_email: str, agent_id: str) -> str:
        conversation = await sessions.get_or_create_agent_direct_conversation(
            user_email=user_email, agent_id=agent_id
        )
        return str(conversation.conversation_id)

    target = await request_notice_fix(
        request.app.state.session_factory,
        request.app.state.turn_scheduler,
        user_email=user.email,
        notification_id=notification_id,
        occurrence=payload.occurrence,
        body=payload.body,
        main_chat=main_chat,
    )
    return TaskAgentFix(
        agent_id=target.agent_id,
        agent_name=target.agent_name,
        conversation_id=target.conversation_id,
        state=target.state,
    )
