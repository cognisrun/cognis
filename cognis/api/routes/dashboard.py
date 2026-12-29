"""Dashboard-specific lightweight API routes."""

import contextlib

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from cognis.api.common import api_exception, forbid_mutation_for_viewer, require_current_user
from cognis.api.compression import accepts_gzip
from cognis.api.dashboard_issues import collect_dashboard_issues, dismiss_app_issue
from cognis.api.models import (
    DashboardIssueDismissRequest,
    DashboardIssuesResponse,
    NavigationSummaryResponse,
)
from cognis.api.navigation_summary import collect_navigation_summary
from cognis.api.routes.conversations import (
    _active_background_shells,
    sidebar_active_conversation_ids,
)
from cognis.api.startup_reads import (
    StartupReadItem,
    StartupReadsRequest,
    gzip_lines,
    stream_startup_reads,
)
from cognis.core.user_preferences import UserPreferencesService

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])


@router.get("/navigation-summary", response_model=NavigationSummaryResponse)
async def navigation_summary(request: Request) -> NavigationSummaryResponse:
    user = require_current_user(request)
    background_shells = await _active_background_shells(request, user_email=user.email)
    service: UserPreferencesService = request.app.state.user_preferences
    dismissed = await service.dismissed_notices(user.email)
    async with request.app.state.session_factory() as session:

        async def resolve_active_ids(conversation_ids: list[str]) -> set[str]:
            return await sidebar_active_conversation_ids(
                request,
                session,
                user_email=user.email,
                conversation_ids=conversation_ids,
                background_shells=background_shells,
            )

        return await collect_navigation_summary(
            session,
            user_email=user.email,
            resolve_active_ids=resolve_active_ids,
            dismissed=dismissed,
        )


@router.post(
    "/startup-reads",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "One JSON StartupReadItem per line, in completion order.",
            "content": {"application/x-ndjson": {"schema": StartupReadItem.model_json_schema()}},
        }
    },
)
async def startup_reads(request: Request, payload: StartupReadsRequest) -> StreamingResponse:
    """Answer several read paths at once, each exactly as its own GET would."""
    require_current_user(request)
    lines = stream_startup_reads(request, payload.paths)
    if not accepts_gzip(request.headers.get("accept-encoding", "")):
        return StreamingResponse(lines, media_type="application/x-ndjson")
    return StreamingResponse(
        gzip_lines(lines),
        media_type="application/x-ndjson",
        headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
    )


@router.get("/issues", response_model=DashboardIssuesResponse)
async def dashboard_issues(request: Request) -> DashboardIssuesResponse:
    """The caller's issues, without the notices they dismissed or snoozed."""
    user = require_current_user(request)
    service: UserPreferencesService = request.app.state.user_preferences
    dismissed = await service.dismissed_notices(user.email)
    stale: list[str] = []
    async with request.app.state.session_factory() as session:
        response = await collect_dashboard_issues(
            session, user_email=user.email, dismissed=dismissed, stale_keys=stale
        )
    if stale:
        # A notice that went away ended its incident; one that comes back must show again.
        # A viewer cannot change preferences; the stale entries are harmless.
        with contextlib.suppress(PermissionError):
            await service.forget_notices(user.email, {key: dismissed[key] for key in stale})
    return response


@router.post("/issues/schedules/{schedule_id}/dismiss", response_model=dict)
async def dismiss_schedule_issue(
    request: Request,
    schedule_id: str,
    payload: DashboardIssueDismissRequest,
) -> dict[str, bool]:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    result = await request.app.state.notification_service.dismiss_schedule_action(
        schedule_id,
        user_email=user.email,
        incident_token=payload.incident_token,
    )
    if result == "not_found":
        raise api_exception(404, "not_found", "Schedule issue not found")
    if result == "stale":
        raise api_exception(409, "stale_incident", "Schedule issue changed; refresh and try again")
    return {"ok": True}


@router.post("/issues/apps/{configuration_id}/dismiss", response_model=dict)
async def dismiss_app_issue_route(
    request: Request,
    configuration_id: str,
    payload: DashboardIssueDismissRequest,
) -> dict[str, bool]:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    async with request.app.state.session_factory() as session:
        result = await dismiss_app_issue(
            session,
            user_email=user.email,
            configuration_id=configuration_id,
            incident=payload.incident_token,
        )
    if result == "not_found":
        raise api_exception(404, "not_found", "App issue not found")
    if result == "stale":
        raise api_exception(409, "stale_incident", "App issue changed; refresh and try again")
    return {"ok": True}
