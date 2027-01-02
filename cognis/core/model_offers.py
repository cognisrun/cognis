"""List, accept and dismiss model offers (docs/specs/model-grades.md, "Updates")."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from cognis.api.common import api_exception
from cognis.core.management_access import ManagementActor
from cognis.core.model_discovery import retired_models
from cognis.core.model_planner import (
    ModelPlanner,
    PinnedSubject,
    StagedNotices,
    _offerings,
    pinned_subjects,
    resolve_offer_notices,
)
from cognis.core.routing_management import bump_routing_revision
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.model_identity import identify
from cognis.providers.llm.model_plans import Offering
from cognis.providers.llm.route_store import write_route
from cognis.store.local_models import lock_local_model_dispatch_guard
from cognis.store.models import Agent, ModelOffer, ModelRouting, SystemAgentOverride


def offer_result(row: ModelOffer) -> dict[str, Any]:
    """The typed view of an offer that people, agents and notices use."""
    return {
        "offer_id": row.offer_id,
        "kind": row.kind,
        "status": row.status,
        "subject_type": row.subject_type,
        "subject_ref": row.subject_ref,
        "subject_label": row.subject_label,
        "from_model": row.from_model,
        "to_model": row.to_model,
        "owner_scope": "global" if row.owner_email == SYSTEM_USER_EMAIL else "user",
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _visible_owners(actor: ManagementActor) -> set[str]:
    return {actor.email, SYSTEM_USER_EMAIL} if actor.role == "admin" else {actor.email}


async def list_offers(
    session_factory: Any, actor: ManagementActor, *, status: str | None = "open"
) -> dict[str, Any]:
    """Offers for the actor's own subjects and, for administrators, global ones."""
    async with session_factory() as session:
        query = select(ModelOffer).where(ModelOffer.owner_email.in_(_visible_owners(actor)))
        if status is not None:
            query = query.where(ModelOffer.status == status)
        rows = await session.scalars(query.order_by(ModelOffer.created_at.desc()).limit(200))
        return {"offers": [offer_result(row) for row in rows]}


async def _offer_for(session: Any, actor: ManagementActor, offer_id: str) -> ModelOffer:
    row: ModelOffer | None = await session.get(ModelOffer, offer_id)
    if row is None or row.owner_email not in _visible_owners(actor):
        raise api_exception(404, "not_found", "Model offer not found")
    actor.require_owner(row.owner_email)
    if row.status not in {"open", "unresolved"}:
        raise api_exception(409, "offer_closed", f"The offer is already {row.status}")
    return row


async def dismiss_offer(
    planner: ModelPlanner, actor: ManagementActor, offer_id: str, *, preview: bool = False
) -> dict[str, Any]:
    """Keep the current model; the same version is not offered again."""
    actor.require_mutation()
    async with planner.sessions() as session:
        row = await _offer_for(session, actor, offer_id)
        if preview:
            return {**offer_result(row), "preview": True}
        row.status = "dismissed"
        row.resolved_at = datetime.now(UTC)
        resolved = await resolve_offer_notices(session, offer_id)
        await session.commit()
        result = offer_result(row)
    await planner.publish(StagedNotices(resolved_for=resolved))
    return result


def _moved(
    targets: list[tuple[str, str]], to_model: str, offerings: list[Offering]
) -> list[tuple[str, str]] | None:
    """The subject's targets on ``to_model``; ``None`` unless every provider offers it."""
    family = to_model.partition("@")[0]
    result = []
    for provider_id, model in targets:
        # Targets of another model (a mixed route) stay as they are.
        if identify(model).family_key != family:
            result.append((provider_id, model))
            continue
        moved = next(
            (
                item.model_id
                for item in offerings
                if item.provider_id == provider_id and item.identity.key == to_model
            ),
            None,
        )
        if moved is None:
            return None
        result.append((provider_id, moved))
    return result


async def _write(session: Any, subject: PinnedSubject, targets: list[tuple[str, str]]) -> bool:
    """Write the move only while the owner's subject still has the offered revision."""
    row = subject.row
    model = targets[0][1]
    statement: Any
    if subject.type == "named_route":
        config = dict(row.config)
        config["targets"] = [
            {**item, "model": targets[index][1]} for index, item in enumerate(row.config["targets"])
        ]
        return await write_route(
            session,
            route_id=row.route_id,
            owner=subject.owner,
            revision=row.revision,
            values={"config": config},
        )
    if subject.type == "role":
        statement = (
            update(ModelRouting)
            .where(
                ModelRouting.route_id == row.route_id,
                ModelRouting.owner_email == subject.owner,
                ModelRouting.updated_at == row.updated_at,
            )
            .values(model=model)
        )
    elif subject.type in {"agent", "agent_profile"}:
        _, _, profile_id = subject.ref.partition(":")
        if profile_id:
            profiles = dict(row.agent_profiles or {})
            profiles[profile_id] = {**profiles[profile_id], "model": model}
            values: dict[str, Any] = {"agent_profiles": profiles}
        else:
            values = {"llm_config": {**(row.llm_config or {}), "model": model}}
        statement = (
            update(Agent)
            .where(
                Agent.agent_id == row.agent_id,
                Agent.owner_email == subject.owner,
                Agent.updated_at == row.updated_at,
            )
            .values(**values)
        )
    else:
        statement = (
            update(SystemAgentOverride)
            .where(
                SystemAgentOverride.override_id == row.override_id,
                SystemAgentOverride.owner_email == subject.owner,
                SystemAgentOverride.updated_at == row.updated_at,
            )
            .values(llm_config_override={**(row.llm_config_override or {}), "model": model})
        )
    written = await session.execute(statement.execution_options(synchronize_session=False))
    return getattr(written, "rowcount", 0) == 1


async def accept_offer(
    planner: ModelPlanner,
    actor: ManagementActor,
    offer_id: str,
    *,
    preview: bool = False,
) -> dict[str, Any]:
    """Move the subject to the offered version on each of its providers.

    The offer applies only to the subject revision it was made for and only while
    every provider still offers the version and it is not retired. Otherwise the
    offer is superseded (not on preview) and ``offer_stale`` is raised. Either way a
    closed offer's notices are resolved in the same transaction.
    """
    actor.require_mutation()
    async with planner.sessions() as session:
        await lock_local_model_dispatch_guard(session)
        row = await _offer_for(session, actor, offer_id)
        if row.kind != "update" or not row.to_model:
            raise api_exception(409, "offer_closed", "Only update offers can be accepted")
        view = offer_result(row)
        subject = next(
            (
                item
                for item in await pinned_subjects(session)
                # The offer's own subject: same owner, type and stable ID.
                if (item.owner, item.type, item.ref)
                == (row.owner_email, row.subject_type, row.subject_ref)
            ),
            None,
        )
        reason: str | None = None
        targets: list[tuple[str, str]] | None = None
        if subject is None or subject.revision != row.subject_revision:
            reason = "The subject changed after the offer was made"
        else:
            # The same offerings an offer for this subject is made from: every
            # provider's non-retired models, for a plan's grade only what the plan uses.
            offerings = await _offerings(
                session, None, exclude_provider=None, retired=await retired_models(session)
            )
            targets = _moved(subject.targets, row.to_model, subject.usable(offerings))
            if targets is None:
                reason = f"Not every provider of the subject still offers {row.to_model}"
        changes = _changes(subject, targets) if subject and targets else {}
        if (
            reason is None
            and subject is not None
            and targets is not None
            and not preview
            and not await _write(session, subject, targets)
        ):
            reason = "The subject changed while the offer was being accepted"
        if preview:
            if reason is not None:
                raise api_exception(409, "offer_stale", f"{reason}; the offer no longer applies")
            return {"preview": True, "offer": view, "changes": changes}
        if reason is None:
            if row.subject_type == "role":
                await bump_routing_revision(session, actor.email)
            row.status = "accepted"
        else:
            # Nothing was written; only the offer closes.
            row.status = "superseded"
        row.resolved_at = datetime.now(UTC)
        resolved = await resolve_offer_notices(session, offer_id)
        await session.commit()
    await planner.publish(StagedNotices(resolved_for=resolved))
    if reason is not None:
        raise api_exception(409, "offer_stale", f"{reason}; the offer no longer applies")
    return {"offer": {**view, "status": "accepted"}, "changes": changes}


def _changes(subject: PinnedSubject, targets: list[tuple[str, str]]) -> dict[str, Any]:
    row = subject.row
    model = targets[0][1]
    if subject.type == "named_route":
        return {
            "route": subject.label,
            "targets": [
                {**item, "model": targets[index][1]}
                for index, item in enumerate(row.config["targets"])
            ],
        }
    if subject.type == "role":
        return {"role": row.task_type, "model": f"{row.provider_id}/{model}"}
    if subject.type in {"agent", "agent_profile"}:
        profile_id = subject.ref.partition(":")[2]
        return {"agent_id": row.agent_id, "profile_id": profile_id or None, "model": model}
    return {"system_agent": row.agent_id, "model": model}
