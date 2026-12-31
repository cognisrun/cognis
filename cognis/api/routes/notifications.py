"""Unified notification endpoints for escalations, gates, and step questions."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from cognis.api.attention_actions import (
    attention_action_expires_at,
    get_attention_row,
    project_attention_detail,
)
from cognis.api.common import forbid_mutation_for_viewer, require_current_user
from cognis.api.models import (
    AttentionActionDetail,
    CredentialUpsertRequest,
    QuestionSetAnswer,
)
from cognis.api.validation_routes import SanitizedValidationRoute
from cognis.core.credential_request import CredentialRequestSite, credential_request_sites
from cognis.core.gate_drafts import GateDraftConflict, GateDraftError, draft_resolution_data
from cognis.core.management import resolve_task_pause_action, respond_task_input
from cognis.core.notification_resolution import (
    CREDENTIAL_NOTIFICATION_TYPES,
    resolve_credential_notification,
)
from cognis.core.notifications import (
    Notification,
    NotificationService,
    writes_credentials_on_approval,
)
from cognis.core.question_sets import plain_text_reply_for_questions, validate_reply_for_questions
from cognis.core.work_items import TaskWorkContext, task_work_contexts
from cognis.models.workflow import GATE_DRAFT_MAX_LENGTH
from cognis.providers.guardrails.resolution_errors import ResolutionRejected

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])
attention_router = APIRouter(prefix="/api/v1/attention-actions", tags=["attention-actions"])


class NotificationResponse(BaseModel):
    """API response for a notification."""

    notification_id: str
    notification_type: str
    conversation_id: str
    task_id: str | None = None
    step_name: str | None = None
    step_run_id: str | None = None
    session_id: str | None = None
    payload: dict[str, object] = Field(default_factory=dict)
    status: str = "pending"
    resolution: dict[str, object] | None = None
    created_at: str | None = None
    resolved_at: str | None = None
    #: The task the request belongs to, by title and origin, for a task request.
    work: TaskWorkContext | None = None
    #: The site a requested credential will be bound to, and the one it is taken from.
    credential_site: CredentialRequestSite | None = None


class ResolveRequest(BaseModel):
    """Request body for resolving any notification type."""

    decision: str
    note: str | None = None
    response: str | None = None
    feedback: str | None = None
    response_payload: dict[str, object] | None = None
    credential: CredentialUpsertRequest | None = None
    #: Edited gate draft, for a gate option with ``edit: true``.
    draft_text: str | None = Field(default=None, max_length=GATE_DRAFT_MAX_LENGTH)
    #: SHA-256 of the draft shown; required with ``draft_text``.
    draft_sha256: str | None = Field(default=None, max_length=64)


class AttentionActionResolveRequest(BaseModel):
    """Revision-bound input for one focused dashboard action."""

    expected_revision: int = Field(ge=1)
    submission_id: str = Field(min_length=8, max_length=128)
    action: str = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=500)
    feedback: str | None = Field(default=None, max_length=4_000)
    answers: list[QuestionSetAnswer] | None = None
    response_fields: dict[str, str] | None = None
    credential: CredentialUpsertRequest | None = None
    draft_text: str | None = Field(default=None, max_length=GATE_DRAFT_MAX_LENGTH)
    draft_sha256: str | None = Field(default=None, max_length=64)


class AttentionActionResolveResponse(BaseModel):
    action_id: str
    status: str
    decision: str | None = None
    revision: int
    convergence_id: str


async def _to_responses(
    request: Request, owner_email: str, notifications: list[Notification]
) -> list[NotificationResponse]:
    async with request.app.state.session_factory() as db:
        work = await task_work_contexts(
            db, owner_email, (n.task_id for n in notifications if n.task_id)
        )
        sites = await credential_request_sites(
            db,
            owner_email,
            {
                n.notification_id: n.payload
                for n in notifications
                if n.notification_type == "credential_request" and n.status != "resolved"
            },
        )
    return [
        _to_response(n, work.get(n.task_id or ""), sites.get(n.notification_id))
        for n in notifications
    ]


def _to_response(
    n: Notification, work: TaskWorkContext | None, credential_site: CredentialRequestSite | None
) -> NotificationResponse:
    return NotificationResponse(
        work=work,
        credential_site=credential_site,
        notification_id=n.notification_id,
        notification_type=n.notification_type,
        conversation_id=n.conversation_id,
        task_id=n.task_id,
        step_name=n.step_name,
        step_run_id=n.step_run_id,
        session_id=n.session_id,
        payload=n.payload,
        status=n.status,
        resolution=n.resolution,
        created_at=n.created_at.isoformat() if n.created_at else None,
        resolved_at=n.resolved_at.isoformat() if n.resolved_at else None,
    )


def _get_service(request: Request) -> NotificationService:
    svc: NotificationService | None = getattr(request.app.state, "notification_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="Notification service not available")
    return svc


@router.get("", response_model=list[NotificationResponse])
async def list_notifications(
    request: Request,
    conversation_id: str | None = None,
    task_id: str | None = None,
    session_id: str | None = None,
) -> list[NotificationResponse]:
    """List pending notifications for the current user."""
    user = require_current_user(request)
    svc = _get_service(request)
    notifications = await svc.list_pending(
        user.email,
        conversation_id=conversation_id,
        task_id=task_id,
        session_id=session_id,
    )
    return await _to_responses(request, user.email, notifications)


@router.get("/{notification_id}", response_model=NotificationResponse)
async def get_notification(
    request: Request,
    notification_id: str,
) -> NotificationResponse:
    """Get a single notification by ID."""
    user = require_current_user(request)
    svc = _get_service(request)
    notification = await svc.get(notification_id)
    if (
        notification is None
        or notification.user_email != user.email
        or notification.notification_type == "agent_question"
    ):
        raise HTTPException(status_code=404, detail="Notification not found")
    return (await _to_responses(request, user.email, [notification]))[0]


async def resolve_notification(
    request: Request,
    notification_id: str,
    payload: ResolveRequest,
) -> dict[str, object]:
    """Resolve any notification type (escalation, gate, step question).

    For escalations: ``decision`` is ``approve`` or ``deny``, ``note`` is optional.
    For gates: ``decision`` is ``continue`` or ``cancel``, ``feedback`` is optional.
    For step questions: ``decision`` is ``continue`` or ``cancel``, ``response`` is the answer.
    """
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    svc = _get_service(request)

    # Verify ownership before resolving
    notification = await svc.get(notification_id)
    if (
        notification is None
        or notification.user_email != user.email
        or notification.notification_type == "agent_question"
    ):
        raise HTTPException(status_code=404, detail="Notification not found")
    if (
        notification.notification_type == "auth_challenge"
        and isinstance(notification.payload, dict)
        and notification.payload.get("kind") == "oauth_authorization"
        and payload.decision not in {"cancel", "deny"}
    ):
        raise HTTPException(
            status_code=400,
            detail="OAuth authorization challenges are completed by the provider authorization flow",
        )

    if notification.notification_type == "credential_request" and payload.decision not in {
        "approve",
        "cancel",
        "deny",
    }:
        raise HTTPException(status_code=400, detail="Invalid credential request decision")
    if notification.notification_type == "auth_challenge" and payload.decision not in {
        "approve",
        "continue",
        "completed",
        "cancel",
        "deny",
    }:
        raise HTTPException(status_code=400, detail="Invalid auth challenge decision")

    if notification.notification_type in CREDENTIAL_NOTIFICATION_TYPES:
        # The credential input must never reach notification data: only the
        # shared owner sees it, inside its claim-owned write.
        safe_data: dict[str, object] = {}
        if payload.note:
            safe_data["note"] = payload.note
        if payload.feedback:
            safe_data["feedback"] = payload.feedback
        try:
            resolved = await resolve_credential_notification(
                service=svc,
                notification=notification,
                decision=payload.decision,
                user_email=user.email,
                credentials_provider=request.app.state.providers.credentials,
                secrets_provider=request.app.state.providers.secrets,
                response=payload.response,
                response_payload=payload.response_payload,
                credential=payload.credential,
                base_data=safe_data,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ResolutionRejected as exc:
            raise HTTPException(status_code=exc.status, detail=exc.api_detail()) from None
        if not resolved:
            raise HTTPException(
                status_code=409,
                detail="Notification already resolved, being resolved, or not found",
            )
        return {"ok": True, "notification_id": notification_id, "decision": payload.decision}

    # Build resolution data from the request
    data: dict[str, object] = {}
    if payload.note:
        data["note"] = payload.note
    if payload.response is not None:
        data["response"] = payload.response
    if payload.feedback:
        data["feedback"] = payload.feedback
    if payload.response_payload:
        data["response_payload"] = payload.response_payload
    if payload.draft_text is not None or payload.draft_sha256 is not None:
        if notification.notification_type != "gate":
            raise HTTPException(status_code=422, detail="Only a gate takes an edited draft.")
        gate_payload = notification.payload if isinstance(notification.payload, dict) else {}
        options = gate_payload.get("options")
        try:
            data.update(
                draft_resolution_data(
                    gate_payload,
                    options if isinstance(options, list) else [],
                    payload.decision,
                    payload.draft_text,
                    payload.draft_sha256,
                )
            )
        except GateDraftConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GateDraftError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if notification.notification_type == "step_question" and payload.decision not in {
        "cancel",
        "deny",
    }:
        raw_questions = (
            (notification.payload or {}).get("questions")
            if isinstance(notification.payload, dict)
            else []
        )
        questions = (
            [item for item in raw_questions if isinstance(item, dict)]
            if isinstance(raw_questions, list)
            else []
        )
        try:
            if payload.response_payload is not None:
                data = validate_reply_for_questions(dict(payload.response_payload), questions)
                answers = data.get("answers")
                if data.get("mode") == "plain_text" and not (
                    isinstance(answers, list)
                    and any(
                        str(answer.get("custom_answer") or "").strip()
                        for answer in answers
                        if isinstance(answer, dict)
                    )
                ):
                    raise ValueError("Question response is required")
            elif isinstance(payload.response, str) and payload.response.strip():
                data = plain_text_reply_for_questions(payload.response, questions)
            else:
                raise ValueError("Question response is required")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        ok = await svc.resolve(
            notification_id,
            payload.decision,
            data,
            user_email=user.email,
            human_answer=notification.notification_type == "step_question",
        )
    except ResolutionRejected as exc:
        raise HTTPException(status_code=exc.status, detail=exc.api_detail()) from None
    if not ok:
        current = await svc.get(notification_id)
        if current is not None and current.status in {"pending", "resolving"}:
            raise HTTPException(
                status_code=503,
                detail="Unable to confirm the approval with Intaris. Please try again.",
            )
        raise HTTPException(
            status_code=409,
            detail="Notification already resolved or not found",
        )
    return {"ok": True, "notification_id": notification_id, "decision": payload.decision}


def _terminal_action_response(notification: Notification) -> AttentionActionResolveResponse:
    resolution = notification.resolution if isinstance(notification.resolution, dict) else {}
    return AttentionActionResolveResponse(
        action_id=notification.notification_id,
        status=notification.status,
        decision=(
            str(resolution.get("decision")) if resolution.get("decision") is not None else None
        ),
        revision=notification.revision,
        convergence_id=f"{notification.notification_id}:{notification.revision}",
    )


async def _owned_attention_notification(request: Request, action_id: str) -> Notification:
    user = require_current_user(request)
    notification = await _get_service(request).get(action_id)
    if notification is None or notification.user_email != user.email:
        raise HTTPException(status_code=404, detail="Attention action not found")
    return notification


@attention_router.get("/{action_id}", response_model=AttentionActionDetail)
async def get_attention_action(request: Request, action_id: str) -> AttentionActionDetail:
    """Return an owner-authorized, allowlisted focused action detail."""

    user = require_current_user(request)
    async with request.app.state.session_factory() as session:
        row = await get_attention_row(session, owner_email=user.email, action_id=action_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Attention action not found")
        work = await task_work_contexts(session, user.email, [row.task_id]) if row.task_id else {}
        sites = (
            await credential_request_sites(
                session, user.email, {row.notification_id: row.payload or {}}
            )
            if row.notification_type == "credential_request" and row.status != "resolved"
            else {}
        )
        return project_attention_detail(
            row,
            can_mutate=user.role != "viewer",
            work=work.get(row.task_id or ""),
            credential_site=sites.get(row.notification_id),
        )


async def resolve_attention_action(
    request: Request,
    action_id: str,
    payload: AttentionActionResolveRequest,
) -> AttentionActionResolveResponse:
    """Resolve one owner action against its exact server revision."""

    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    service = _get_service(request)
    notification = await _owned_attention_notification(request, action_id)
    persisted_resolution = (
        notification.resolution if isinstance(notification.resolution, dict) else {}
    )
    if notification.status == "resolved":
        same_decision = (
            str(persisted_resolution.get("decision") or "") == payload.action
            # A replay reports success only for the exact text the workflow got.
            and persisted_resolution.get("draft_text") == payload.draft_text
        )
        if same_decision and (
            persisted_resolution.get("submission_id") == payload.submission_id
            or (
                writes_credentials_on_approval(notification.notification_type, notification.payload)
                and persisted_resolution.get("state") == "resolved"
            )
        ):
            return _terminal_action_response(notification)
        raise HTTPException(status_code=409, detail="Attention action is already resolved")

    async with request.app.state.session_factory() as session:
        row = await get_attention_row(session, owner_email=user.email, action_id=action_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Attention action not found")
        detail = project_attention_detail(row, can_mutate=True)
        expires_at = attention_action_expires_at(row)
    if detail.status == "expired":
        if notification.notification_type == "escalation":
            await service.resolve_timeout(action_id)
        else:
            await service.mark_orphaned(action_id, reason="timeout")
        raise HTTPException(status_code=409, detail="Attention action expired")

    same_inflight_submission = (
        notification.status == "resolving"
        and persisted_resolution.get("submission_id") == payload.submission_id
        and str(persisted_resolution.get("decision") or "") == payload.action
    )
    if not same_inflight_submission and notification.revision != payload.expected_revision:
        raise HTTPException(status_code=409, detail="Attention action revision changed")
    allowed = {choice.action for choice in detail.allowed_actions}
    if not same_inflight_submission and payload.action not in allowed:
        raise HTTPException(status_code=409, detail="Attention action is not currently resolvable")
    if expires_at is not None and datetime.now(UTC) >= expires_at:
        raise HTTPException(status_code=409, detail="Attention action expired")

    base_data: dict[str, object] = {"submission_id": payload.submission_id}
    if payload.note:
        base_data["note"] = payload.note
    if payload.feedback:
        base_data["feedback"] = payload.feedback

    if detail.kind in {"gate", "step_question"} and notification.task_id:
        from cognis.api.routes.tasks import _row_to_task
        from cognis.store.queries import get_task

        async with request.app.state.session_factory() as session:
            task_row = await get_task(session, notification.task_id)
        if task_row is None or task_row.created_by != user.email:
            raise HTTPException(status_code=404, detail="Task not found")
        task = _row_to_task(task_row)
        try:
            if detail.kind == "gate":
                await resolve_task_pause_action(
                    task=task,
                    requested_action=payload.action,
                    note=(payload.feedback or payload.note or "").strip(),
                    pause_waiter=request.app.state.pause_waiter,
                    notification_service=service,
                    task_queue=request.app.state.task_queue,
                    session_factory=request.app.state.session_factory,
                    user_email=user.email,
                    notification_id=action_id,
                    expected_revision=payload.expected_revision,
                    submission_id=payload.submission_id,
                    draft_text=payload.draft_text,
                    draft_sha256=payload.draft_sha256,
                )
            elif payload.action == "cancel":
                ok = await service.resolve(
                    action_id,
                    "cancel",
                    base_data,
                    user_email=user.email,
                    expected_revision=payload.expected_revision,
                )
                if not ok:
                    raise RuntimeError("Step question has already been resolved")
            else:
                if payload.answers is None:
                    raise HTTPException(status_code=400, detail="Question answers are required")
                await respond_task_input(
                    task=task,
                    reply={
                        "mode": "structured",
                        "answers": [answer.model_dump(mode="json") for answer in payload.answers],
                    },
                    pause_waiter=request.app.state.pause_waiter,
                    notification_service=service,
                    task_queue=request.app.state.task_queue,
                    session_factory=request.app.state.session_factory,
                    user_email=user.email,
                    notification_id=action_id,
                    expected_revision=payload.expected_revision,
                    submission_id=payload.submission_id,
                    human_answer=True,
                )
        except GateDraftConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GateDraftError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    elif detail.kind in CREDENTIAL_NOTIFICATION_TYPES:
        # base_data holds the submission ID and notes only; the credential input
        # goes to the shared owner and never into notification data.
        try:
            resolved = await resolve_credential_notification(
                service=service,
                notification=notification,
                decision=payload.action,
                user_email=user.email,
                credentials_provider=request.app.state.providers.credentials,
                secrets_provider=request.app.state.providers.secrets,
                response_payload=(
                    dict(payload.response_fields) if payload.response_fields is not None else None
                ),
                credential=payload.credential,
                base_data=base_data,
                expected_revision=payload.expected_revision,
            )
        except ResolutionRejected as exc:
            raise HTTPException(status_code=exc.status, detail=exc.api_detail()) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not resolved:
            raise HTTPException(status_code=409, detail="Attention action changed")
    else:
        if detail.kind == "step_question" and payload.action != "cancel":
            if payload.answers is None:
                raise HTTPException(status_code=400, detail="Question answers are required")
            try:
                base_data.update(
                    validate_reply_for_questions(
                        {
                            "mode": "structured",
                            "answers": [
                                answer.model_dump(mode="json") for answer in payload.answers
                            ],
                        },
                        [question.model_dump(mode="json") for question in detail.display.questions],
                    )
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            ok = await service.resolve(
                action_id,
                payload.action,
                base_data,
                user_email=user.email,
                expected_revision=payload.expected_revision,
                human_answer=detail.kind == "step_question",
            )
        except ResolutionRejected as exc:
            raise HTTPException(status_code=exc.status, detail=exc.api_detail()) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=409, detail="Attention action changed")

    terminal = await _owned_attention_notification(request, action_id)
    if terminal.status != "resolved":
        raise HTTPException(status_code=409, detail="Attention action is still resolving")
    return _terminal_action_response(terminal)


# Registered explicitly because the decorators cannot select a route class.
router.add_api_route(
    "/{notification_id}/resolve",
    resolve_notification,
    methods=["POST"],
    response_model=dict,
    route_class_override=SanitizedValidationRoute,
)
attention_router.add_api_route(
    "/{action_id}/resolve",
    resolve_attention_action,
    methods=["POST"],
    response_model=AttentionActionResolveResponse,
    route_class_override=SanitizedValidationRoute,
)
