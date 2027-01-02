"""Setup (re-runnable first-run flow) and Doctor endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from cognis.api.common import api_exception, forbid_mutation_for_viewer, require_current_user
from cognis.core.doctor import DoctorReport, latest_doctor_report, run_doctor
from cognis.core.setup import (
    SetupAction,
    SetupChat,
    SetupError,
    SetupView,
    apply_setup_action,
    setup_view,
    start_setup_chat,
)

router = APIRouter(tags=["setup"])


@router.get("/api/v1/setup", response_model=SetupView)
async def get_setup(request: Request) -> SetupView:
    """Setup as the current person sees it: steps, progress, main assistant."""
    user = require_current_user(request)
    return await setup_view(request.app.state.session_factory, user_email=user.email)


@router.put("/api/v1/setup", response_model=SetupView)
async def update_setup(request: Request, payload: SetupAction) -> SetupView:
    """Start or re-run Setup, move between steps, finish or dismiss it."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    try:
        return await apply_setup_action(
            request.app.state.session_factory, user_email=user.email, action=payload
        )
    except SetupError as exc:
        raise api_exception(exc.status_code, exc.code, str(exc)) from exc


@router.post("/api/v1/setup/chat", response_model=SetupChat)
async def start_setup_chat_route(request: Request) -> SetupChat:
    """Open the first chat of the running setup with the main assistant."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    sessions = request.app.state.session_manager

    async def main_chat(user_email: str, agent_id: str) -> str:
        conversation = await sessions.get_or_create_agent_direct_conversation(
            user_email=user_email, agent_id=agent_id
        )
        return str(conversation.conversation_id)

    try:
        conversation_id = await start_setup_chat(
            request.app.state.session_factory,
            request.app.state.turn_scheduler,
            user_email=user.email,
            main_chat=main_chat,
        )
    except SetupError as exc:
        raise api_exception(exc.status_code, exc.code, str(exc)) from exc
    return SetupChat(conversation_id=conversation_id)


@router.get("/api/v1/doctor", response_model=DoctorReport)
async def get_doctor_report(request: Request) -> DoctorReport:
    """The person's last Doctor report."""
    user = require_current_user(request)
    report = await latest_doctor_report(request.app.state.session_factory, user.email)
    if report is None:
        raise HTTPException(status_code=404, detail="Doctor has not run yet")
    return report


@router.post("/api/v1/doctor/run", response_model=DoctorReport)
async def run_doctor_route(request: Request) -> DoctorReport:
    """Run every check now; failures open notices with Fix it, passes resolve them.

    The answer holds check results only; GET /api/v1/doctor links the notices.
    """
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    return await run_doctor(request.app.state.providers.doctor, user_email=user.email)
