"""Plans, grades, role modes and discovery as people and agents use them.

Transport-neutral: the HTTP routes and the ``manage_routes``/``manage_providers``
tools both call these functions (docs/specs/model-grades.md).
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Literal

from sqlalchemy import select

from cognis.core.management_access import ManagementActor
from cognis.core.model_planner import (
    AUTO_ROLES,
    ReconcileReport,
    _offerings,
    clear_role_selection,
)
from cognis.core.model_setup import ModelSetup
from cognis.core.routing_management import bump_routing_revision
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.model_plans import (
    GRADES,
    catalog,
    compute_plan,
    plan_ids,
    recommended_plan,
)
from cognis.providers.llm.route_store import write_route
from cognis.store.local_models import lock_local_model_dispatch_guard
from cognis.store.models import InferenceRoute, LLMProvider, ModelRouting

Scope = Literal["global", "user"]


def report_result(report: ReconcileReport) -> dict[str, Any]:
    """The typed view of a reconciliation."""
    return {
        "plan": report.plan,
        "dry_run": report.dry_run,
        "companions_required": report.companions_required,
        "changes": [
            {
                "kind": change.kind,
                "subject": change.subject,
                "before": change.before,
                "after": change.after,
            }
            for change in report.changes
        ],
        "grades": [asdict(view) for view in report.grades],
        "capabilities": report.capabilities,
    }


async def _plans_for(session: Any, owner: str) -> dict[str, Any]:
    """What every plan would fill from ``owner``'s own providers (the instance's for system)."""
    offerings = await _offerings(session, {owner}, exclude_provider=None, retired=set())
    presets = {
        provider_id: (config or {}).get("preset")
        for provider_id, config in await session.execute(
            select(LLMProvider.provider_id, LLMProvider.config).where(
                LLMProvider.owner_email == owner, LLMProvider.status == "active"
            )
        )
    }
    plans = []
    for plan_id in plan_ids():
        definition = catalog()["plans"][plan_id]
        grades = compute_plan(plan_id, offerings)
        plans.append(
            {
                "plan_id": plan_id,
                "label": definition["label"],
                "description": definition["description"],
                "presets": definition["presets"],
                "available": bool(grades),
                "grades": [
                    {
                        "grade": grade,
                        "identity": grades[grade].identity.key if grade in grades else None,
                        "targets": [
                            {"provider_id": provider_id, "model": model}
                            for provider_id, model in (
                                grades[grade].targets if grade in grades else ()
                            )
                        ],
                    }
                    for grade in GRADES
                ],
            }
        )
    return {
        "plans": plans,
        "recommended": recommended_plan(offerings),
        "provider_presets": sorted({preset for preset in presets.values() if preset}),
    }


async def list_plans(setup: ModelSetup, actor: ManagementActor) -> dict[str, Any]:
    """The instance's plans and grades, and the plans the actor's own providers fill.

    ``plans`` come from the shared providers and fill the instance's grades
    (``current``); ``system_grades`` names the grades the instance has, so a person
    can choose between them and their own subscription. ``personal_plans`` come
    from the actor's own providers and fill only their grades
    (``personal_current``).
    """
    async with setup.planner.sessions() as session:
        instance = await _plans_for(session, SYSTEM_USER_EMAIL)
        current = await setup.planner.grade_views(session)
        personal = await _plans_for(session, actor.email)
        own = [
            view
            for view in await setup.planner.grade_views(session, actor.email)
            if view.owner_scope == "user"
        ]
    return {
        **instance,
        "current": [asdict(view) for view in current],
        "system_grades": [view.grade for view in current if view.route_id is not None],
        "personal_plans": personal["plans"],
        "personal_recommended": personal["recommended"],
        "personal_provider_presets": personal["provider_presets"],
        "personal_current": [asdict(view) for view in own],
    }


async def apply_plan(
    setup: ModelSetup,
    actor: ManagementActor,
    plan_id: str,
    *,
    scope: Scope = "global",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Make grades follow ``plan_id``; ``dry_run`` shows the changes only.

    ``global`` fills the instance's grades from the shared providers
    (administrators only). ``user`` fills only the actor's own grades from their own
    providers and writes nothing else. The planner refuses a plan the scope's
    providers cannot fill before changing anything.
    """
    if scope == "global":
        actor.require_admin()
        owner = SYSTEM_USER_EMAIL
    else:
        actor.require_mutation()
        owner = actor.email
    if plan_id not in plan_ids():
        raise ValueError(f"Unknown plan {plan_id!r}; choose one of {', '.join(plan_ids())}")
    return report_result(
        await setup.planner.reconcile(owner=owner, plan_id=plan_id, dry_run=dry_run)
    )


async def reconcile(
    setup: ModelSetup, actor: ManagementActor, *, dry_run: bool = False
) -> dict[str, Any]:
    """Recompute grades and automatic roles now."""
    actor.require_admin()
    return report_result(await setup.planner.reconcile(dry_run=dry_run))


async def grades(setup: ModelSetup, actor: ManagementActor) -> dict[str, Any]:
    """The grades the actor's own agents resolve: their own first, then the instance's."""
    async with setup.planner.sessions() as session:
        views = await setup.planner.grade_views(session, actor.email)
    return {"grades": [asdict(view) for view in views]}


async def capabilities(setup: ModelSetup) -> dict[str, Any]:
    """Which roles have a model, for features that hide without one.

    The planner keeps a row for every role it can serve, so the rows are the answer.
    """
    async with setup.planner.sessions() as session:
        rows = set(
            await session.scalars(
                select(ModelRouting.task_type).where(ModelRouting.owner_email == SYSTEM_USER_EMAIL)
            )
        )
        required = await setup.planner.companions_required(session)
    available = {role: role in rows for role in AUTO_ROLES}
    return {
        "capabilities": {
            "chat": available["default"],
            "image_generation": available["image_generation"],
            "text_to_speech": available["text_to_speech"],
            "speech_to_text": available["speech_to_text"],
            "video_generation": available["video_generation"],
            "embedding": available["embedding"],
            "attachment_analysis": available["attachment_analysis"],
        },
        "roles": available,
        "companions_required": required,
    }


async def set_mode(
    setup: ModelSetup,
    actor: ManagementActor,
    *,
    role: str | None = None,
    grade: str | None = None,
    mode: Literal["auto", "pinned"],
    version_policy: Literal["latest", "pinned"] | None = None,
    scope: Scope = "global",
    preview: bool = False,
) -> dict[str, Any]:
    """Return a role or grade to automatic choice, or pin its current value.

    ``scope`` ``user`` names the actor's own grade (roles are the instance's).
    ``preview`` runs every check the change runs, then writes nothing.
    """
    if (role is None) == (grade is None):
        raise ValueError("Name exactly one role or grade")
    if scope == "global":
        actor.require_admin()
        owner = SYSTEM_USER_EMAIL
    elif role is not None:
        raise ValueError("Roles belong to the instance; use scope global")
    else:
        actor.require_mutation()
        owner = actor.email
    async with setup.planner.sessions() as session:
        await lock_local_model_dispatch_guard(session)
        if role is not None:
            if role not in AUTO_ROLES:
                raise ValueError(
                    f"{role!r} inherits its model; Cognis chooses only {', '.join(AUTO_ROLES)}"
                )
            row = (
                await session.scalars(
                    select(ModelRouting).where(
                        ModelRouting.owner_email == SYSTEM_USER_EMAIL,
                        ModelRouting.task_type == role,
                    )
                )
            ).one_or_none()
            if mode == "auto":
                await clear_role_selection(session, role)
            elif row is None:
                raise ValueError(f"{role!r} has no model to pin")
            else:
                row.selection = None
            await bump_routing_revision(session, actor.email)
        else:
            if grade not in GRADES:
                raise ValueError(f"Unknown grade {grade!r}")
            route = (
                await session.scalars(
                    select(InferenceRoute).where(
                        InferenceRoute.owner_email == owner,
                        InferenceRoute.name == grade,
                    )
                )
            ).one_or_none()
            if route is None:
                raise ValueError(f"cognis/{grade} does not exist yet; apply a plan first")
            if mode == "auto" and (route.selection or {}).get("kind") != "grade":
                # A person's route named like a grade is their own; a plan replaces it
                # only when they apply one.
                raise ValueError(f"cognis/{grade} is your own route; apply a plan first")
            selection = dict(route.selection or {"kind": "grade", "grade": grade})
            selection["mode"] = mode
            if version_policy is not None:
                selection["version_policy"] = version_policy
            if not await write_route(
                session,
                route_id=route.route_id,
                owner=route.owner_email,
                revision=route.revision,
                values={"selection": selection},
            ):
                raise ValueError(f"cognis/{grade} changed meanwhile; read it again")
        if preview:
            await session.rollback()
            return {
                "preview": True,
                "role": role,
                "grade": grade,
                "mode": mode,
                "version_policy": version_policy,
            }
        await session.commit()
    # Replan only the scope that changed: a person's grades follow the plan stored on
    # them, and nothing of the instance is planned on their behalf.
    return report_result(await setup.planner.reconcile(owner=owner))


async def refresh_discovery(
    setup: ModelSetup, actor: ManagementActor, provider_id: str | None = None
) -> dict[str, Any]:
    """Discover models now (one provider, or every active one) and replan."""
    actor.require_admin()
    if provider_id is None:
        results = await setup.discovery.run_all()
    else:
        result = await setup.discovery.run_provider(provider_id, force=True)
        results = [result] if result is not None else []
        await setup.planner.reconcile()
    return {
        "results": [
            {
                "provider_id": result.provider_id,
                "ok": result.ok,
                "added": result.added,
                "retired": result.retired,
                "error": result.error,
            }
            for result in results
        ]
    }
