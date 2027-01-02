"""Model grades, plans, discovery and offers (docs/specs/model-grades.md).

Thin adapters over ``cognis.core.model_plan_management`` and
``cognis.core.model_offers``; the ``manage_routes`` and ``manage_providers``
tools call the same functions.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from cognis.api.common import api_exception, require_current_user
from cognis.api.models import (
    ModelCapabilitiesResponse,
    ModelDiscoveryResponse,
    ModelGradeModeRequest,
    ModelGradesResponse,
    ModelModeRequest,
    ModelOfferAcceptResponse,
    ModelOffersResponse,
    ModelOfferView,
    ModelPlanApplyRequest,
    ModelPlansResponse,
    ModelReconcileResponse,
)
from cognis.core import model_offers, model_plan_management
from cognis.core.management_access import ManagementActor
from cognis.core.model_setup import ModelSetup

router = APIRouter(tags=["models"])


def _context(request: Request) -> tuple[ModelSetup, ManagementActor]:
    user = require_current_user(request)
    setup: ModelSetup | None = getattr(request.app.state, "model_setup", None)
    if setup is None:
        raise api_exception(503, "unavailable", "Model setup is not running")
    return setup, ManagementActor(user.email, user.role)


@router.get("/api/v1/model-plans", response_model=ModelPlansResponse)
async def model_plans_list(request: Request) -> ModelPlansResponse:
    """Plans for the instance's grades and the caller's own, and which grades exist."""
    setup, actor = _context(request)
    return ModelPlansResponse.model_validate(await model_plan_management.list_plans(setup, actor))


@router.post("/api/v1/model-plans/apply", response_model=ModelReconcileResponse)
async def model_plans_apply(
    request: Request, payload: ModelPlanApplyRequest
) -> ModelReconcileResponse:
    """Fill the caller's own or the instance's grades; ``dry_run`` shows what would change."""
    setup, actor = _context(request)
    return ModelReconcileResponse.model_validate(
        await model_plan_management.apply_plan(
            setup, actor, payload.plan_id, scope=payload.scope, dry_run=payload.dry_run
        )
    )


@router.get("/api/v1/model-grades", response_model=ModelGradesResponse)
async def model_grades_get(request: Request) -> ModelGradesResponse:
    """The grades the caller's agents use: their own first, then the instance's."""
    setup, actor = _context(request)
    return ModelGradesResponse.model_validate(await model_plan_management.grades(setup, actor))


@router.post("/api/v1/model-grades/{grade}/mode", response_model=ModelReconcileResponse)
async def model_grade_mode(
    request: Request, grade: str, payload: ModelGradeModeRequest
) -> ModelReconcileResponse:
    """Let Cognis choose a grade's model again, or keep the current one."""
    setup, actor = _context(request)
    return ModelReconcileResponse.model_validate(
        await model_plan_management.set_mode(
            setup,
            actor,
            grade=grade,
            mode=payload.mode,
            version_policy=payload.version_policy,
            scope=payload.scope,
        )
    )


@router.post("/api/v1/model-routing/{role}/mode", response_model=ModelReconcileResponse)
async def model_role_mode(
    request: Request, role: str, payload: ModelModeRequest
) -> ModelReconcileResponse:
    """Let Cognis choose a role's model again, or pin the current one."""
    setup, actor = _context(request)
    return ModelReconcileResponse.model_validate(
        await model_plan_management.set_mode(setup, actor, role=role, mode=payload.mode)
    )


@router.get("/api/v1/model-capabilities", response_model=ModelCapabilitiesResponse)
async def model_capabilities(request: Request) -> ModelCapabilitiesResponse:
    """Which features have a model."""
    setup, _ = _context(request)
    return ModelCapabilitiesResponse.model_validate(await model_plan_management.capabilities(setup))


@router.post("/api/v1/model-discovery/refresh", response_model=ModelDiscoveryResponse)
async def model_discovery_refresh(
    request: Request, provider_id: str | None = None
) -> ModelDiscoveryResponse:
    """Ask providers for their models now and recompute the grades."""
    setup, actor = _context(request)
    return ModelDiscoveryResponse.model_validate(
        await model_plan_management.refresh_discovery(setup, actor, provider_id)
    )


@router.get("/api/v1/model-offers", response_model=ModelOffersResponse)
async def model_offers_list(request: Request, status: str | None = "open") -> ModelOffersResponse:
    """Offers for the caller's subjects and, for administrators, global ones."""
    setup, actor = _context(request)
    return ModelOffersResponse.model_validate(
        await model_offers.list_offers(setup.planner.sessions, actor, status=status or None)
    )


@router.post("/api/v1/model-offers/{offer_id}/accept", response_model=ModelOfferAcceptResponse)
async def model_offer_accept(
    request: Request, offer_id: str, preview: bool = False
) -> ModelOfferAcceptResponse:
    """Move the subject to the offered version."""
    setup, actor = _context(request)
    return ModelOfferAcceptResponse.model_validate(
        await model_offers.accept_offer(setup.planner, actor, offer_id, preview=preview)
    )


@router.post("/api/v1/model-offers/{offer_id}/dismiss", response_model=ModelOfferView)
async def model_offer_dismiss(request: Request, offer_id: str) -> ModelOfferView:
    """Keep the current model; this version is not offered again."""
    setup, actor = _context(request)
    return ModelOfferView.model_validate(
        await model_offers.dismiss_offer(setup.planner, actor, offer_id)
    )
