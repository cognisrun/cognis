"""Packages API: catalog, configurations, plans and their apply.

Authenticated like other management routes (a session or an API key); a viewer
account cannot plan, apply or discard. Plans are the caller's own; configurations
are the caller's own and, to read, those of projects they belong to; there is no admin bypass. Agents use the same
service through the package tools.
"""

from __future__ import annotations

from collections.abc import Awaitable

from fastapi import APIRouter, Request

from cognis.api.common import api_exception, forbid_mutation_for_viewer, require_current_user
from cognis.api.package_models import (
    PackageCheckOutcome,
    PackageConfigurationDetail,
    PackageConfigurationSummary,
    PackageDetail,
    PackageMakeAppPreview,
    PackageMakeAppRequest,
    PackageMakeAppResult,
    PackagePlan,
    PackagePlanApplyRequest,
    PackagePlanRequest,
    PackagePlanResult,
    PackageReleaseRequest,
    PackageReleaseResult,
    PackageSummary,
)
from cognis.core.packages.make_app import make_app, preview_app
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageService
from cognis.core.packages.sources import release_package
from cognis.core.share_targets import ShareTarget, share_targets

router = APIRouter(prefix="/api/v1", tags=["packages"])


def _service(request: Request) -> PackageService:
    service: PackageService = request.app.state.package_service
    return service


async def _call[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except PackageError as exc:
        raise api_exception(exc.status, exc.code, exc.message, details=exc.details) from exc


@router.get("/packages", response_model=list[PackageSummary])
async def list_packages(request: Request) -> list[PackageSummary]:
    """The installed packages and the caller's configuration counts."""
    user = require_current_user(request)
    return await _call(_service(request).list_packages(user.email))


@router.get("/packages/{package_id}", response_model=PackageDetail)
async def get_package(
    request: Request, package_id: str, project_id: str | None = None
) -> PackageDetail:
    """A package with its config schema, adopt inputs and the caller's configurations.

    ``project_id`` names the project a setup is planned for: an instance package is
    described by the release that setup would use.
    """
    user = require_current_user(request)
    return await _call(_service(request).get_package(user.email, package_id, project_id))


@router.get("/package-configurations", response_model=list[PackageConfigurationSummary])
async def list_configurations(
    request: Request, project_id: str | None = None
) -> list[PackageConfigurationSummary]:
    """The caller's own configurations and the project configurations they can read.

    ``project_id`` limits the list to that project's configurations.
    """
    user = require_current_user(request)
    return await _call(_service(request).list_configurations(user.email, project_id))


@router.get("/package-configurations/{configuration_id}", response_model=PackageConfigurationDetail)
async def get_configuration(request: Request, configuration_id: str) -> PackageConfigurationDetail:
    """One configuration the caller can read, with its resources."""
    user = require_current_user(request)
    return await _call(_service(request).get_configuration(user.email, configuration_id))


@router.post(
    "/package-configurations/{configuration_id}/checks",
    response_model=list[PackageCheckOutcome],
)
async def run_checks(request: Request, configuration_id: str) -> list[PackageCheckOutcome]:
    """Run the system checks of one of the caller's integration setups now."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    results = await _call(_service(request).run_checks(user.email, configuration_id))
    return [
        PackageCheckOutcome(
            key=item.key,
            status=item.status,
            error_code=item.error_code,
            duration_ms=item.duration_ms,
        )
        for item in results
    ]


@router.post("/package-plans", response_model=PackagePlan)
async def create_plan(request: Request, body: PackagePlanRequest) -> PackagePlan:
    """Compute and persist a plan; nothing else changes."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    return await _call(_service(request).create_plan(user.email, body))


@router.get("/package-plans/{plan_id}", response_model=PackagePlan)
async def get_plan(request: Request, plan_id: str) -> PackagePlan:
    """One of the caller's plans."""
    user = require_current_user(request)
    return await _call(_service(request).get_plan(user.email, plan_id))


@router.post("/package-plans/{plan_id}/apply", response_model=PackagePlanResult)
async def apply_plan(
    request: Request, plan_id: str, body: PackagePlanApplyRequest
) -> PackagePlanResult:
    """Apply one of the caller's plans as the person, exactly as reviewed."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    return await _call(_service(request).apply_plan(user.email, plan_id, body.plan_hash))


@router.get("/package-share-targets", response_model=list[ShareTarget])
async def list_share_targets(request: Request) -> list[ShareTarget]:
    """The caller's apps whose entry takes shared content through an intake action."""
    user = require_current_user(request)
    actions = request.app.state.rich_actions
    return await _call(share_targets(_service(request), actions.factory, actions.store, user.email))


@router.get("/package-apps/preview", response_model=PackageMakeAppPreview)
async def preview_make_app(request: Request, document_id: str) -> PackageMakeAppPreview:
    """What making an app from one of the caller's Rich documents would adopt; reads only."""
    user = require_current_user(request)
    return await _call(preview_app(_service(request), user.email, document_id))


@router.post("/package-apps", response_model=PackageMakeAppResult)
async def post_make_app(request: Request, body: PackageMakeAppRequest) -> PackageMakeAppResult:
    """Make an app from one of the caller's Rich documents and plan its setup for review."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    return await _call(make_app(_service(request), user.email, body))


@router.post("/package-plans/{plan_id}/discard", response_model=PackagePlan)
async def discard_plan(request: Request, plan_id: str) -> PackagePlan:
    """Mark a pending plan discarded."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    return await _call(_service(request).discard_plan(user.email, plan_id))


@router.post("/package-releases", response_model=PackageReleaseResult)
async def post_release(request: Request, body: PackageReleaseRequest) -> PackageReleaseResult:
    """Release the next version of one of the caller's own apps from its source (an
    imported archive or files over the current source) and plan each setup's update;
    nothing is applied."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    return await _call(release_package(_service(request), user.email, body))
