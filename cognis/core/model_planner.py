"""Keep grades, automatic roles and model offers current (docs/specs/model-grades.md).

``ModelPlanner.reconcile`` is the one writer of automatic model choices. It runs in one
transaction under the routing write guard that person edits also take, reads only
saved provider models and never calls a provider, so it is safe after every provider
change and on every discovery run. Person edits pin what they change; the planner
never rewrites a pinned value except to replace a retired model.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.inbox import (
    NoticeSubject,
    SystemNotice,
    admin_recipients,
    resolve_system_notice,
    stage_system_notice,
)
from cognis.core.model_discovery import retired_models
from cognis.core.routing_management import bump_routing_revision, route_model_is_eligible
from cognis.models.agent import AgentCapabilities
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.discovered_models import current_observations
from cognis.providers.llm.model_identity import ModelIdentity, identify
from cognis.providers.llm.model_plans import (
    GRADE_ROLES,
    GRADES,
    Grade,
    GradeChoice,
    Offering,
    catalog,
    choice_for,
    compute_plan,
    is_retired_in_catalog,
    newest_on_all,
    plan_ids,
    plan_offerings,
    preferred,
    recommended_plan,
    retirement_successor_on_all,
)
from cognis.providers.llm.recovery_policy import NamedRouteConfig, RouteTarget
from cognis.providers.llm.route_store import InferenceRouteStore, delete_route, write_route
from cognis.store.local_models import lock_local_model_dispatch_guard
from cognis.store.models import (
    Agent,
    InboxNotificationRow,
    InferenceRoute,
    LLMProvider,
    ModelOffer,
    ModelRouting,
    SystemAgentOverride,
)

if TYPE_CHECKING:
    from cognis.core.inbox import InboxService

logger = logging.getLogger(__name__)

_ROUTING_HREF = "/settings?tab=routing"
# System notices this module owns. Problems carry these dedupe-key prefixes and are
# resolved when the problem is gone; change reports are informational.
_OFFER_NOTICE = "model-offer:"
_COMPANIONS_NOTICE = "model-capability:companions"
_PROBLEM_KINDS = ("model.update_available", "model.retired_unresolved", "capability.missing")

COMPANION_GRADE_ROLES: dict[str, Grade] = {"companion_lite": "fast", "companion_smart": "standard"}
COMPANION_ROLES = (*COMPANION_GRADE_ROLES, "companion_embedding")
CAPABILITY_ROLES = (
    "image_generation",
    "text_to_speech",
    "speech_to_text",
    "video_generation",
    "embedding",
)
# Roles whose model Cognis chooses unless pinned; the others inherit (``route_chain``).
AUTO_ROLES = (
    *GRADE_ROLES,
    "attachment_analysis",
    *CAPABILITY_ROLES,
    *COMPANION_GRADE_ROLES,
    "companion_embedding",
)
OfferStatus = Literal["open", "accepted", "dismissed", "superseded", "applied_auto", "unresolved"]


def companions_required(
    agent_capabilities: Iterable[Mapping[str, Any] | None], *, mnemory_installed: bool = True
) -> bool:
    """Whether any agent uses an installed Mnemory or full Intaris evaluation.

    The literals belong to the memory and guardrails settings: ``memory_backend``
    ``"mnemory"``, and ``guardrails_backend`` ``"intaris"`` with an
    ``intaris_evaluation`` other than ``"rules"``. A missing value has the meaning of
    the ``AgentCapabilities`` default.
    """
    fields = AgentCapabilities.model_fields
    for raw in agent_capabilities:
        capabilities = raw or {}
        memory = capabilities.get("memory_backend", fields["memory_backend"].default)
        guardrails = capabilities.get("guardrails_backend", fields["guardrails_backend"].default)
        evaluation = capabilities.get("intaris_evaluation", fields["intaris_evaluation"].default)
        if (memory == "mnemory" and mnemory_installed) or (
            guardrails == "intaris" and evaluation != "rules"
        ):
            return True
    return False


class _Info:
    """A saved model entry read like ``ModelInfo`` for eligibility checks."""

    def __init__(self, entry: Mapping[str, Any]) -> None:
        self._entry = entry

    def __getattr__(self, name: str) -> Any:
        return self._entry.get(name)


def eligible(role: str, offering: Offering) -> bool:
    """The same modality rule as person-made bindings."""
    return route_model_is_eligible(
        role, model_id=offering.model_id, model_info=_Info(offering.entry)
    )


@dataclass
class Change:
    """One thing reconciliation changed, for notices and tool results."""

    kind: Literal[
        "grade_set",
        "grade_switched",
        "role_set",
        "role_cleared",
        "retired_migrated",
        "capability_added",
        "offer",
    ]
    subject: str
    before: str | None = None
    after: str | None = None
    # Who is told: the owner of the changed subject (global subjects: administrators).
    owner: str = SYSTEM_USER_EMAIL
    # The plan that filled a grade.
    plan: str | None = None
    # Whether no grade of its owner had a value before this one.
    first_setup: bool = False


@dataclass
class GradeView:
    """A grade as people and agents see it: the instance's or the person's own."""

    grade: Grade
    route_id: str | None
    mode: Literal["auto", "pinned"] | None
    identity: str | None
    version_policy: Literal["latest", "pinned"] | None
    plan: str | None
    targets: list[dict[str, str]]
    owner_scope: Literal["global", "user"] = "global"


@dataclass
class StagedNotices:
    """System notices a transaction opened or resolved; delivered after it commits."""

    opened: list[InboxNotificationRow] = field(default_factory=list)
    resolved_for: set[str] = field(default_factory=set)


def offer_notice(
    recipient: str, offer: ModelOffer, *, audience: Literal["admins"] | None
) -> SystemNotice:
    """The notice of an open or unresolved offer, for one person who decides it."""
    label = offer.subject_label
    if offer.status == "unresolved":
        kind: Literal["model.retired_unresolved", "model.update_available"] = (
            "model.retired_unresolved"
        )
        title = f"{label}: {offer.from_model} is no longer offered"
        body = "No provider offers a replacement. Choose another model in Routing."
    else:
        kind = "model.update_available"
        title = f"{label}: {offer.to_model} is available"
        body = f"It now uses {offer.from_model}. Accept it or keep the current model in Routing."
    return SystemNotice(
        user_email=recipient,
        kind=kind,
        severity="warning" if kind == "model.retired_unresolved" else "info",
        dedupe_key=f"{_OFFER_NOTICE}{offer.offer_id}",
        title=title[:200],
        body=body[:2000],
        href=f"{_ROUTING_HREF}&offer={quote(offer.offer_id, safe='')}",
        # The offer ID is what manage_routes offer_accept and offer_dismiss take.
        subject=NoticeSubject(code=offer.offer_id),
        audience=audience,
    )


async def resolve_offer_notices(session: AsyncSession, offer_id: str) -> set[str]:
    """Resolve every open notice of a decided or closed offer; returns their recipients."""
    key = f"{_OFFER_NOTICE}{offer_id}"
    recipients = set(
        await session.scalars(
            select(InboxNotificationRow.user_email).where(
                InboxNotificationRow.dedupe_key == key,
                InboxNotificationRow.resolved_at.is_(None),
            )
        )
    )
    for recipient in recipients:
        await resolve_system_notice(session, user_email=recipient, dedupe_key=key)
    return recipients


@dataclass
class ReconcileReport:
    """Outcome of one reconciliation."""

    plan: str | None
    changes: list[Change] = field(default_factory=list)
    grades: list[GradeView] = field(default_factory=list)
    capabilities: dict[str, bool] = field(default_factory=dict)
    companions_required: bool = False
    dry_run: bool = False


def _now() -> datetime:
    return datetime.now(UTC)


def _dedupe(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def _reference(provider_id: str | None, model: str) -> str:
    return f"{provider_id}/{model}" if provider_id else model


async def _offerings(
    session: AsyncSession,
    owners: set[str] | None,
    *,
    exclude_provider: str | None,
    retired: set[tuple[str, str]],
) -> list[Offering]:
    """Models of active providers of ``owners`` (every owner for ``None``).

    The person's saved models, then what discovery offers for models they have not
    saved, as observed under each provider's current configuration.
    """
    query = select(LLMProvider).where(LLMProvider.status == "active")
    if owners is not None:
        query = query.where(LLMProvider.owner_email.in_(owners))
    rows = list(await session.scalars(query))
    discovered: dict[str, list[dict[str, Any]]] = {}
    for (provider_id, _), entry in (await current_observations(session, rows)).items():
        discovered.setdefault(provider_id, []).append(entry)
    result = []
    for provider in rows:
        if provider.provider_id == exclude_provider:
            continue
        config = provider.config or {}
        saved = [entry for entry in config.get("models") or [] if isinstance(entry, dict)]
        saved_ids = {entry.get("model_id") for entry in saved}
        offered = [
            entry
            for entry in discovered.get(provider.provider_id, [])
            if isinstance(entry, dict) and entry.get("model_id") not in saved_ids
        ]
        for entry in [*saved, *offered]:
            if not isinstance(entry.get("model_id"), str):
                continue
            offering = Offering(
                provider.provider_id, config.get("preset"), entry["model_id"], entry
            )
            if (provider.provider_id, offering.model_id) in retired or is_retired_in_catalog(
                offering.identity
            ):
                continue
            result.append(offering)
    return result


@dataclass(frozen=True)
class PinnedSubject:
    """A route, role, agent model or override pinned to concrete models."""

    owner: str
    type: str
    ref: str
    label: str
    targets: list[tuple[str, str]]
    # The row's ``revision`` (routes) or ``updated_at``: what a write must still find.
    version: int | datetime
    row: Any
    # The plan that manages a grade; its versions come only from what that plan may use.
    plan: str | None = None

    def usable(self, offerings: list[Offering]) -> list[Offering]:
        """The offerings an update of this subject may move it to.

        A plan's grade takes only what the plan itself would choose
        (``plan_offerings``: presets, tools, tier); anything else a person pinned may
        take any non-retired offering.
        """
        return plan_offerings(self.plan, offerings) if self.plan else offerings

    @property
    def revision(self) -> str:
        """``version`` as stored on an offer."""
        if isinstance(self.version, datetime):
            value = self.version
            return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
        return str(self.version)


async def pinned_subjects(session: AsyncSession) -> list[PinnedSubject]:
    """Everything whose model a person chose, the subjects of update offers."""
    subjects = []
    for row in await session.scalars(select(InferenceRoute)):
        selection = row.selection or {}
        if selection.get("mode") == "auto" and selection.get("version_policy") != "pinned":
            continue
        subjects.append(
            PinnedSubject(
                row.owner_email,
                "named_route",
                row.route_id,
                f"cognis/{row.name}",
                _targets(row.config),
                row.revision,
                row,
                plan=selection.get("plan")
                if selection.get("kind") == "grade" and selection.get("plan") in plan_ids()
                else None,
            )
        )
    for role_row in await session.scalars(select(ModelRouting)):
        if (role_row.selection or {}).get("mode") == "auto" or not role_row.provider_id:
            continue
        subjects.append(
            PinnedSubject(
                role_row.owner_email,
                "role",
                # The row is the subject; its task type is only the label, so a role
                # deleted and set again is a new subject for offers and retirements.
                role_row.route_id,
                role_row.task_type,
                [(role_row.provider_id, role_row.model)],
                role_row.updated_at,
                role_row,
            )
        )
    for agent in await session.scalars(select(Agent).where(Agent.status == "active")):
        label = agent.display_name or agent.name
        llm = agent.llm_config or {}
        if llm.get("provider_id") and llm.get("model"):
            subjects.append(
                PinnedSubject(
                    agent.owner_email,
                    "agent",
                    agent.agent_id,
                    label,
                    [(llm["provider_id"], llm["model"])],
                    agent.updated_at,
                    agent,
                )
            )
        for profile_id, profile in (agent.agent_profiles or {}).items():
            if not isinstance(profile, dict):
                continue
            provider_id = profile.get("provider_id") or profile.get("provider")
            if provider_id and profile.get("model"):
                subjects.append(
                    PinnedSubject(
                        agent.owner_email,
                        "agent_profile",
                        f"{agent.agent_id}:{profile_id}",
                        f"{label} · {profile_id}",
                        [(provider_id, profile["model"])],
                        agent.updated_at,
                        agent,
                    )
                )
    for override in await session.scalars(select(SystemAgentOverride)):
        llm = override.llm_config_override or {}
        if llm.get("provider_id") and llm.get("model"):
            subjects.append(
                PinnedSubject(
                    override.owner_email,
                    "system_agent_override",
                    override.override_id,
                    override.agent_id,
                    [(llm["provider_id"], llm["model"])],
                    override.updated_at,
                    override,
                )
            )
    return [
        subject
        for subject in subjects
        if subject.targets and not any(model.startswith("cognis/") for _, model in subject.targets)
    ]


def _route_config(name: str, choice: GradeChoice) -> NamedRouteConfig:
    return NamedRouteConfig(
        name=name,
        targets=[
            RouteTarget(provider_id=provider_id, model=model, priority=index * 10)
            for index, (provider_id, model) in enumerate(choice.targets)
        ],
    )


def _targets(config: Mapping[str, Any]) -> list[tuple[str, str]]:
    return [(target["provider_id"], target["model"]) for target in config.get("targets") or []]


def _single_identity(targets: Sequence[tuple[str, str]]) -> ModelIdentity | None:
    identities = {identify(model) for _, model in targets}
    return next(iter(identities)) if len(identities) == 1 else None


class ModelPlanner:
    """Owner of automatic grades, roles, model updates and retirements."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        inbox: InboxService | None = None,
        mnemory_installed: bool = True,
    ) -> None:
        self.sessions = session_factory
        self.mnemory_installed = mnemory_installed
        self.inbox = inbox

    async def reconcile(
        self,
        *,
        owner: str = SYSTEM_USER_EMAIL,
        plan_id: str | None = None,
        exclude_provider: str | None = None,
        dry_run: bool = False,
    ) -> ReconcileReport:
        """Recompute grades, automatic roles, retirements and offers (see ``reconcile_in``).

        ``plan_id`` applies a plan to ``owner``'s grades.
        """
        async with self.sessions() as session:
            report, notices = await self.reconcile_in(
                session,
                owner=owner,
                plan_id=plan_id,
                exclude_provider=exclude_provider,
                dry_run=dry_run,
            )
            if dry_run:
                await session.rollback()
                return report
            await session.commit()
        await self.publish(notices)
        return report

    async def publish(self, notices: StagedNotices) -> None:
        """Deliver what a committed transaction opened or resolved."""
        if self.inbox is None:
            return
        for row in notices.opened:
            await self.inbox.publish(row)
        for recipient in sorted(notices.resolved_for):
            await self.inbox.notify_changed(recipient)

    async def reconcile_in(
        self,
        session: AsyncSession,
        *,
        owner: str = SYSTEM_USER_EMAIL,
        plan_id: str | None = None,
        exclude_provider: str | None = None,
        dry_run: bool = False,
    ) -> tuple[ReconcileReport, StagedNotices]:
        """Reconcile inside the caller's transaction; publish the notices after commit.

        For the system user this is the maintenance pass: the instance's grades and
        roles, the upkeep of each person's planned grades from their own providers,
        and for every owner the retirements and offers of what they pinned. For a
        person it applies or previews their own plan: only their private grade
        routes are read and written, from only their own providers.
        """
        if plan_id is not None and plan_id not in plan_ids():
            raise ValueError(f"Unknown plan {plan_id!r}")
        if owner == SYSTEM_USER_EMAIL:
            report, notices = await self._maintain(session, plan_id, exclude_provider, dry_run)
        else:
            report, notices = await self._personal(session, owner, plan_id, dry_run)
        # Each owner was told about their own changes through the notices above. The
        # report goes back to whoever asked, so it keeps only the requested scope;
        # what the pass did for other owners is logged by ID and count only.
        by_owner: dict[str, int] = {}
        for change in report.changes:
            by_owner[change.owner] = by_owner.get(change.owner, 0) + 1
        for other, count in sorted(by_owner.items()):
            if other != owner:
                logger.info("Model maintenance changed owner=%s changes=%d", other, count)
        report.changes = [change for change in report.changes if change.owner == owner]
        if report.changes:
            logger.info(
                "Model plan reconciled scope=%s plan=%s changes=%d",
                "global" if owner == SYSTEM_USER_EMAIL else "user",
                report.plan,
                len(report.changes),
            )
        return report, notices

    async def _personal(
        self, session: AsyncSession, owner: str, plan_id: str | None, dry_run: bool
    ) -> tuple[ReconcileReport, StagedNotices]:
        await lock_local_model_dispatch_guard(session)
        retired = await retired_models(session)
        # A person's grades come from their own providers only: a subscription must
        # not serve anybody else, and the instance's providers have the instance's.
        offerings = await _offerings(session, {owner}, exclude_provider=None, retired=retired)
        self._require_plan(plan_id, offerings)
        report = ReconcileReport(plan=None, dry_run=dry_run)
        await self._grades(session, owner, plan_id, offerings, report)
        report.grades = [
            view for view in await self.grade_views(session, owner) if view.owner_scope == "user"
        ]
        notices = StagedNotices()
        if not dry_run:
            await self._change_notices(session, report, notices)
        return report, notices

    @staticmethod
    def _require_plan(plan_id: str | None, offerings: list[Offering]) -> None:
        """Refuse a plan the scope's providers cannot fill, before anything changes."""
        if plan_id is not None and not compute_plan(plan_id, offerings):
            raise ValueError(f"No provider offers models for the plan {plan_id!r}")

    async def _maintain(
        self,
        session: AsyncSession,
        plan_id: str | None,
        exclude_provider: str | None,
        dry_run: bool,
    ) -> tuple[ReconcileReport, StagedNotices]:
        await lock_local_model_dispatch_guard(session)
        retired = await retired_models(session)
        every = await _offerings(session, None, exclude_provider=exclude_provider, retired=retired)
        owner_of = {
            provider_id: provider_owner
            for provider_id, provider_owner in await session.execute(
                select(LLMProvider.provider_id, LLMProvider.owner_email)
            )
        }

        def owned_by(owner: str) -> list[Offering]:
            return [item for item in every if owner_of.get(item.provider_id) == owner]

        # The instance's grades and roles take only the instance's providers: a
        # person's own provider (a subscription) never serves anybody else.
        global_offerings = owned_by(SYSTEM_USER_EMAIL)
        self._require_plan(plan_id, global_offerings)
        report = ReconcileReport(plan=None, dry_run=dry_run)
        await self._grades(session, SYSTEM_USER_EMAIL, plan_id, global_offerings, report)
        for person in await self._planned_owners(session):
            # Upkeep of each person's own plan from their own providers.
            await self._grades(session, person, None, owned_by(person), report, record_plan=False)
        await self._roles(session, global_offerings, report)
        # Pinned subjects belong to every owner; each may use any provider it can see,
        # and an offer needs the newer version on all of the subject's own providers.
        await self._retire_pinned(session, every, retired, report)
        await self._offers(session, every, report)
        report.grades = await self.grade_views(session)
        notices = StagedNotices()
        if not dry_run:
            await self._change_notices(session, report, notices)
            await self._problem_notices(session, report, notices)
        return report, notices

    # Grades -----------------------------------------------------------------

    @staticmethod
    async def _grade_rows(
        session: AsyncSession, owner: str = SYSTEM_USER_EMAIL
    ) -> dict[str, InferenceRoute]:
        """``owner``'s routes named like a grade, the instance's for the system user."""
        rows = await session.scalars(
            select(InferenceRoute).where(
                InferenceRoute.owner_email == owner, InferenceRoute.name.in_(GRADES)
            )
        )
        return {row.name: row for row in rows}

    @staticmethod
    async def _planned_owners(session: AsyncSession) -> list[str]:
        """People whose grades a plan of theirs made; a route they named so is theirs."""
        rows = await session.execute(
            select(InferenceRoute.owner_email, InferenceRoute.selection).where(
                InferenceRoute.owner_email != SYSTEM_USER_EMAIL,
                InferenceRoute.name.in_(GRADES),
            )
        )
        return sorted(
            {
                owner
                for owner, selection in rows
                if isinstance(selection, dict) and selection.get("kind") == "grade"
            }
        )

    async def _grades(
        self,
        session: AsyncSession,
        owner: str,
        plan_id: str | None,
        offerings: list[Offering],
        report: ReconcileReport,
        *,
        record_plan: bool = True,
    ) -> None:
        rows = await self._grade_rows(session, owner)
        stored_plan = next(
            (
                row.selection.get("plan")
                for row in rows.values()
                if row.selection and row.selection.get("mode") == "auto"
            ),
            None,
        )
        if owner != SYSTEM_USER_EMAIL and plan_id is None and stored_plan is None:
            # A person's grades follow a plan only once they applied one; routes they
            # named like grades, and grades they pinned, are theirs alone.
            return
        chosen_plan = plan_id or stored_plan or recommended_plan(offerings)
        planned = compute_plan(chosen_plan, offerings) if chosen_plan else {}
        if not planned and plan_id is None and chosen_plan is not None:
            # The stored plan's provider is gone: follow what the scope still has.
            chosen_plan = recommended_plan(offerings)
            planned = compute_plan(chosen_plan, offerings) if chosen_plan else {}
        if record_plan:
            report.plan = chosen_plan
        # The one set of offerings the plan may use, for choosing, version checks
        # and rebuilding targets alike.
        usable = plan_offerings(chosen_plan, offerings) if chosen_plan else []
        for grade in GRADES:
            row = rows.get(grade)
            choice = planned.get(grade)
            if row is not None and (row.selection or {}).get("mode") != "auto":
                # Pinned (a missing selection is pinned too): only "Use automatic"
                # returns it to the planner.
                continue
            current_identity = _single_identity(_targets(row.config)) if row is not None else None
            policy = (row.selection or {}).get("version_policy", "latest") if row else "latest"
            if (
                plan_id is None
                and row is not None
                and choice is not None
                and current_identity is not None
                and current_identity.family_key == choice.identity.family_key
            ):
                # Same family. First the targets that survive (their provider still
                # offers the current version within the plan), then the version: a
                # newer one only when every survivor has it. Deciding the version on
                # the stored targets would let a departed provider hold the grade
                # back for one pass and move it on the next.
                offered = {(item.provider_id, item.identity) for item in usable}
                survivors = [
                    provider
                    for provider, _ in _targets(row.config)
                    if (provider, current_identity) in offered
                ]
                newer = newest_on_all(current_identity, survivors, usable)
                target_identity = newer if (newer and policy == "latest") else current_identity
                choice = choice_for(target_identity, usable) or choice
            if choice is None:
                if row is not None:
                    await self._drop_grade(session, row, report)
                continue
            selection = {
                "kind": "grade",
                "grade": grade,
                "mode": "auto",
                "plan": chosen_plan,
                "identity": choice.identity.family_key,
                "version": choice.identity.version_label,
                "version_policy": policy,
            }
            config = _route_config(grade, choice).model_dump(mode="json")
            if row is None:
                session.add(
                    InferenceRoute(
                        route_id=f"iroute_{uuid.uuid4().hex}",
                        owner_email=owner,
                        name=grade,
                        revision=1,
                        config=config,
                        selection=selection,
                    )
                )
                report.changes.append(
                    Change(
                        "grade_set",
                        f"cognis/{grade}",
                        None,
                        choice.identity.key,
                        owner,
                        plan=chosen_plan,
                        first_setup=not rows,
                    )
                )
                continue
            if row.config != config or row.selection != selection:
                before = current_identity.key if current_identity else None
                if not await self._write_route(
                    session, row, {"config": config, "selection": selection}
                ):
                    # A person changed the grade meanwhile: their edit stands.
                    continue
                if before != choice.identity.key:
                    report.changes.append(
                        Change(
                            "grade_switched", f"cognis/{grade}", before, choice.identity.key, owner
                        )
                    )
        await session.flush()

    @staticmethod
    async def _write_route(
        session: AsyncSession, row: InferenceRoute, values: dict[str, Any]
    ) -> bool:
        """Write ``row`` through the one route compare-and-swap (``write_route``).

        ``False`` when someone else changed the row since it was read; the planner
        then leaves that change alone and reports nothing for this row.
        """
        written = await write_route(
            session,
            route_id=row.route_id,
            owner=row.owner_email,
            revision=row.revision,
            values=values,
        )
        if written:
            await session.refresh(row)
        else:
            session.expunge(row)
        return written

    async def _drop_grade(
        self, session: AsyncSession, row: InferenceRoute, report: ReconcileReport
    ) -> None:
        """No provider offers the grade's model any more."""
        reference = f"cognis/{row.name}"
        cleared: list[Change] = []
        # The roles are cleared only together with the grade they point to.
        savepoint = await session.begin_nested()
        if row.owner_email == SYSTEM_USER_EMAIL:
            auto_rows = await session.scalars(
                select(ModelRouting).where(
                    ModelRouting.owner_email == SYSTEM_USER_EMAIL,
                    ModelRouting.model == reference,
                )
            )
            for role in auto_rows:
                if role.selection and role.selection.get("mode") == "auto":
                    await session.delete(role)
                    cleared.append(Change("role_cleared", role.task_type, reference, None))
            await session.flush()
        try:
            await InferenceRouteStore.assert_unreferenced(session, row)
        except ValueError:
            # Still referenced by something a person chose; the provider removal that
            # led here is refused by its own dependency check.
            await savepoint.rollback()
            return
        if not await delete_route(
            session, route_id=row.route_id, owner=row.owner_email, revision=row.revision
        ):
            # A person changed the grade meanwhile: their edit stands.
            await savepoint.rollback()
            session.expunge(row)
            return
        await savepoint.commit()
        session.expunge(row)
        report.changes.extend(cleared)
        report.changes.append(Change("grade_set", reference, None, None, row.owner_email))

    async def grade_views(
        self, session: AsyncSession, owner: str = SYSTEM_USER_EMAIL
    ) -> list[GradeView]:
        """The grades ``owner`` resolves: their own first, then the instance's."""
        by_name = await self._grade_rows(session)
        if owner != SYSTEM_USER_EMAIL:
            by_name |= await self._grade_rows(session, owner)
        views = []
        for grade in GRADES:
            row = by_name.get(grade)
            if row is None:
                views.append(GradeView(grade, None, None, None, None, None, []))
                continue
            selection = row.selection or {}
            targets = _targets(row.config)
            identity = _single_identity(targets)
            views.append(
                GradeView(
                    grade=grade,
                    route_id=row.route_id,
                    mode=selection.get("mode", "pinned"),
                    identity=identity.key if identity else None,
                    version_policy=selection.get("version_policy"),
                    plan=selection.get("plan"),
                    targets=[{"provider_id": p, "model": m} for p, m in targets],
                    owner_scope="global" if row.owner_email == SYSTEM_USER_EMAIL else "user",
                )
            )
        return views

    # Roles ------------------------------------------------------------------

    async def companions_required(self, session: AsyncSession) -> bool:
        """Whether any active agent needs the companion roles.

        System agents do not decide this: a delegated specialist runs with its parent's
        capabilities, and their stored rows only hold references.
        """
        return companions_required(
            await session.scalars(
                select(Agent.capabilities).where(
                    Agent.status == "active", Agent.is_system.is_(False)
                )
            ),
            mnemory_installed=self.mnemory_installed,
        )

    async def _roles(
        self, session: AsyncSession, offerings: list[Offering], report: ReconcileReport
    ) -> None:
        grades = await self._grade_rows(session)
        required = await self.companions_required(session)
        report.companions_required = required
        rows = {
            row.task_type: row
            for row in await session.scalars(
                select(ModelRouting).where(ModelRouting.owner_email == SYSTEM_USER_EMAIL)
            )
        }
        changed = False
        for role in AUTO_ROLES:
            desired = self._desired_role(role, grades, offerings, required)
            report.capabilities[role] = desired is not None or (
                role in rows and (rows[role].selection or {}).get("mode") != "auto"
            )
            row = rows.get(role)
            if row is not None and (row.selection or {}).get("mode") != "auto":
                continue
            if desired is None:
                if row is not None:
                    await session.delete(row)
                    report.changes.append(Change("role_cleared", role, row.model, None))
                    changed = True
                continue
            provider_id, model, config = desired
            if row is None:
                session.add(
                    ModelRouting(
                        route_id=f"route_{uuid.uuid4().hex[:12]}",
                        task_type=role,
                        owner_email=SYSTEM_USER_EMAIL,
                        provider_id=provider_id,
                        model=model,
                        config=config,
                        selection={"mode": "auto"},
                    )
                )
                report.changes.append(
                    Change(
                        "capability_added" if role in CAPABILITY_ROLES else "role_set",
                        role,
                        None,
                        _reference(provider_id, model),
                    )
                )
                changed = True
            elif (row.provider_id, row.model, row.config) != (provider_id, model, config):
                before = _reference(row.provider_id, row.model)
                row.provider_id, row.model, row.config = provider_id, model, config
                report.changes.append(
                    Change("role_set", role, before, _reference(provider_id, model))
                )
                changed = True
        if changed:
            await bump_routing_revision(session, None)
        await session.flush()

    @staticmethod
    def _desired_role(
        role: str,
        grades: Mapping[str, InferenceRoute],
        offerings: list[Offering],
        companions: bool,
    ) -> tuple[str | None, str, dict[str, Any] | None] | None:
        if role in GRADE_ROLES or role in COMPANION_GRADE_ROLES:
            if role in COMPANION_GRADE_ROLES and not companions:
                return None
            grade, effort = GRADE_ROLES.get(role) or (COMPANION_GRADE_ROLES[role], None)
            if grade not in grades:
                return None
            return None, f"cognis/{grade}", {"reasoning_effort": effort} if effort else None
        if role == "attachment_analysis":
            standard = grades.get("standard")
            by_target = {(item.provider_id, item.model_id): item for item in offerings}
            if standard is not None and all(
                (target := by_target.get(pair)) is not None and eligible(role, target)
                for pair in _targets(standard.config)
            ):
                return None, "cognis/standard", None
            candidates = [item for item in offerings if eligible(role, item)]
        elif role == "companion_embedding":
            if not companions:
                return None
            candidates = [item for item in offerings if eligible(role, item)]
            role = "embedding"
        else:
            candidates = [item for item in offerings if eligible(role, item)]
        choice = preferred(role, candidates)
        return (choice.provider_id, choice.model_id, None) if choice else None

    # Retirement and offers --------------------------------------------------

    async def _retire_pinned(
        self,
        session: AsyncSession,
        offerings: list[Offering],
        retired: set[tuple[str, str]],
        report: ReconcileReport,
    ) -> None:
        """Move pinned routes and roles off retired models as a whole, or ask.

        A subject moves only when every retired identity in it has one successor
        version that all of that identity's providers offer, and the whole
        replacement validates. Otherwise it stays as it is and an unresolved offer
        (``model_retired_unresolved``) asks for a choice. A notice is staged only
        with the write it announces.
        """

        def is_gone(provider_id: str | None, model: str) -> bool:
            return (str(provider_id), model) in retired or is_retired_in_catalog(identify(model))

        def replacement_for(targets: list[tuple[str, str]]) -> list[tuple[str, str]] | None:
            gone = {
                identify(model) for provider_id, model in targets if is_gone(provider_id, model)
            }
            successors: dict[ModelIdentity, ModelIdentity] = {}
            for identity in gone:
                providers = [p for p, m in targets if identify(m) == identity]
                successor = retirement_successor_on_all(identity, providers, offerings)
                if successor is None:
                    return None
                successors[identity] = successor
            result = []
            for provider_id, model in targets:
                successor = successors.get(identify(model))
                if successor is None:
                    result.append((provider_id, model))
                    continue
                result.append(
                    (
                        provider_id,
                        next(
                            item.model_id
                            for item in offerings
                            if item.provider_id == provider_id and item.identity == successor
                        ),
                    )
                )
            return result if len(set(result)) == len(result) else None

        for row in await session.scalars(select(InferenceRoute)):
            if (row.selection or {}).get("mode") == "auto":
                continue
            targets = _targets(row.config)
            if not any(is_gone(provider_id, model) for provider_id, model in targets):
                continue
            new_targets = replacement_for(targets)
            config = None
            if new_targets is not None:
                candidate = dict(row.config)
                candidate["targets"] = [
                    {**target, "model": new_targets[index][1]}
                    for index, target in enumerate(row.config["targets"])
                ]
                try:
                    config = NamedRouteConfig.model_validate(candidate).model_dump(mode="json")
                except ValueError:
                    config = None
            after = _single_identity(new_targets) if config is not None and new_targets else None

            async def move_route(row: InferenceRoute = row, config: Any = config) -> bool:
                return await self._write_route(session, row, {"config": config})

            await self._record_retirement(
                session,
                row.owner_email,
                "named_route",
                row.route_id,
                f"cognis/{row.name}",
                " + ".join(_reference(p, m) for p, m in targets),
                (after.key if after else "+".join(m for _, m in new_targets or []))
                if config is not None
                else None,
                report,
                move=move_route if config is not None else None,
            )
        roles_changed = False
        for role_row in await session.scalars(select(ModelRouting)):
            if (
                (role_row.selection or {}).get("mode") == "auto"
                or role_row.model.startswith("cognis/")
                or not role_row.provider_id
                or not is_gone(role_row.provider_id, role_row.model)
            ):
                continue
            replaced = replacement_for([(role_row.provider_id, role_row.model)])

            async def move_role(
                role_row: ModelRouting = role_row, model: str = replaced[0][1] if replaced else ""
            ) -> bool:
                nonlocal roles_changed
                role_row.model = model
                roles_changed = True
                return True

            await self._record_retirement(
                session,
                role_row.owner_email,
                "role",
                role_row.route_id,
                role_row.task_type,
                _reference(role_row.provider_id, role_row.model),
                identify(replaced[0][1]).key if replaced else None,
                report,
                move=move_role if replaced else None,
            )
        await session.flush()
        if roles_changed:
            # A bulk statement expires loaded rows, so it runs after the loop.
            await bump_routing_revision(session, None)

    async def _record_retirement(
        self,
        session: AsyncSession,
        owner: str,
        subject_type: str,
        subject_ref: str,
        label: str,
        before: str,
        after: str | None,
        report: ReconcileReport,
        *,
        move: Callable[[], Awaitable[bool]] | None,
    ) -> None:
        """Record a retirement outcome once, together with the move it announces.

        ``move`` stages the move to ``after``; when it loses to someone else's
        change, nothing is recorded and the next pass decides again.
        """
        key = _dedupe("retired", owner, subject_type, subject_ref, before, after or "")
        if await session.scalar(select(ModelOffer.offer_id).where(ModelOffer.dedupe_key == key)):
            return
        if move is not None and not await move():
            return
        now = _now()
        if after:
            # The question asked earlier for this subject is answered by the move.
            for open_question in await session.scalars(
                select(ModelOffer).where(
                    ModelOffer.owner_email == owner,
                    ModelOffer.subject_type == subject_type,
                    ModelOffer.subject_ref == subject_ref,
                    ModelOffer.kind == "retired",
                    ModelOffer.status == "unresolved",
                )
            ):
                open_question.status = "superseded"
                open_question.resolved_at = now
        session.add(
            ModelOffer(
                offer_id=f"moffer_{uuid.uuid4().hex}",
                owner_email=owner,
                kind="retired",
                subject_type=subject_type,
                subject_ref=subject_ref,
                subject_label=label[:200],
                from_model=before[:512],
                to_model=after,
                status="applied_auto" if after else "unresolved",
                dedupe_key=key,
                created_at=now,
                resolved_at=now if after else None,
            )
        )
        report.changes.append(Change("retired_migrated", label, before, after, owner))

    async def _offers(
        self, session: AsyncSession, offerings: list[Offering], report: ReconcileReport
    ) -> None:
        """Offer newer versions for everything pinned, and close offers that lapsed.

        An open offer stays open only while its subject still has the offered
        version on every one of its providers (``offerings`` excludes retired
        models); it is then bound to the subject's current revision. A closed
        offer whose update applies again reopens, unless the person accepted or
        dismissed it.
        """
        now = _now()
        applicable: dict[str, PinnedSubject] = {}
        for subject in await pinned_subjects(session):
            identity = _single_identity(subject.targets)
            if identity is None or not identity.version:
                continue
            providers = [provider for provider, _ in subject.targets]
            newer = newest_on_all(identity, providers, subject.usable(offerings))
            if newer is None:
                continue
            key = _dedupe(
                "update", subject.owner, subject.type, subject.ref, identity.key, newer.key
            )
            applicable[key] = subject
            before = " + ".join(_reference(p, m) for p, m in subject.targets)
            existing = await session.scalar(select(ModelOffer).where(ModelOffer.dedupe_key == key))
            if existing is not None:
                if existing.status in {"open", "superseded"}:
                    existing.status = "open"
                    existing.resolved_at = None
                    existing.from_model = before[:512]
                    existing.subject_revision = subject.revision
                continue
            session.add(
                ModelOffer(
                    offer_id=f"moffer_{uuid.uuid4().hex}",
                    owner_email=subject.owner,
                    kind="update",
                    subject_type=subject.type,
                    subject_ref=subject.ref,
                    subject_label=subject.label[:200],
                    from_model=before[:512],
                    to_model=newer.key,
                    status="open",
                    dedupe_key=key,
                    created_at=now,
                    subject_revision=subject.revision,
                )
            )
            report.changes.append(
                Change("offer", subject.label, identity.key, newer.key, subject.owner)
            )
        await session.flush()
        # A newer offer replaces the open one for the same subject, and an offer
        # whose subject or version is gone lapses.
        for lapsed in await session.scalars(
            select(ModelOffer).where(
                ModelOffer.kind == "update",
                ModelOffer.status == "open",
                ModelOffer.dedupe_key.not_in(list(applicable)),
            )
        ):
            lapsed.status = "superseded"
            lapsed.resolved_at = now
        await session.flush()

    # Notices ----------------------------------------------------------------

    async def _change_notices(
        self, session: AsyncSession, report: ReconcileReport, staged: StagedNotices
    ) -> None:
        """Tell each subject's owner what this pass changed (global: administrators)."""
        if not report.changes:
            return
        admins = await admin_recipients(session)
        for subject_owner in dict.fromkeys(change.owner for change in report.changes):
            system = subject_owner == SYSTEM_USER_EMAIL
            changes = [change for change in report.changes if change.owner == subject_owner]
            for kind, title, body in _change_reports(changes):
                for recipient in admins if system else [subject_owner]:
                    row = await stage_system_notice(
                        session,
                        SystemNotice(
                            user_email=recipient,
                            kind=kind,
                            severity="info",
                            # Each report is its own event, never a refresh of an older one.
                            dedupe_key=f"model-change:{uuid.uuid4().hex}",
                            title=title,
                            body=body,
                            href=_ROUTING_HREF,
                            audience="admins" if system else None,
                        ),
                    )
                    if row is not None:
                        staged.opened.append(row)

    async def _problem_notices(
        self, session: AsyncSession, report: ReconcileReport, staged: StagedNotices
    ) -> None:
        """Keep one open notice per open problem, and resolve the ones that are gone.

        Problems are open and unresolved offers (to the subject's owner; global
        subjects to every administrator) and companion roles that active agents need
        and no provider serves (administrators). Repeating an open one changes
        nothing visible; a notice whose problem is gone is resolved, so Fix it ends.
        """
        admins = await admin_recipients(session)
        wanted: set[tuple[str, str]] = set()

        async def stage(notice: SystemNotice) -> None:
            wanted.add((notice.user_email, notice.dedupe_key))
            row = await stage_system_notice(session, notice)
            if row is not None:
                staged.opened.append(row)

        offers = await session.scalars(
            select(ModelOffer)
            .where(ModelOffer.status.in_(("open", "unresolved")))
            .order_by(ModelOffer.created_at, ModelOffer.offer_id)
        )
        for offer in offers.all():
            if offer.owner_email == SYSTEM_USER_EMAIL:
                for admin in admins:
                    await stage(offer_notice(admin, offer, audience="admins"))
            else:
                await stage(offer_notice(offer.owner_email, offer, audience=None))
        missing = [
            role
            for role in COMPANION_ROLES
            if report.companions_required and not report.capabilities.get(role)
        ]
        for admin in admins if missing else []:
            await stage(
                SystemNotice(
                    user_email=admin,
                    kind="capability.missing",
                    severity="warning",
                    dedupe_key=_COMPANIONS_NOTICE,
                    title="Memory and guardrails have no model",
                    body=(
                        "Agents use Mnemory or Intaris evaluation, but no provider serves "
                        f"{', '.join(missing)}."
                    ),
                    href=_ROUTING_HREF,
                    subject=NoticeSubject(capability=missing[0]),
                    audience="admins",
                )
            )
        still_open = await session.execute(
            select(InboxNotificationRow.user_email, InboxNotificationRow.dedupe_key).where(
                InboxNotificationRow.kind.in_(_PROBLEM_KINDS),
                InboxNotificationRow.resolved_at.is_(None),
            )
        )
        for recipient, key in still_open.all():
            if key is None or (recipient, key) in wanted:
                continue
            if not key.startswith((_OFFER_NOTICE, _COMPANIONS_NOTICE)):
                continue  # Another owner's notice of the same kind.
            if await resolve_system_notice(session, user_email=recipient, dedupe_key=key):
                staged.resolved_for.add(recipient)


ReportKind = Literal["model.updated_automatically", "model.retired_migrated", "capability.added"]


def _subject_words(subject: str) -> str:
    """``cognis/smart`` and ``companion_lite`` as people read them."""
    return subject.removeprefix("cognis/").replace("_", " ").capitalize()


def _model_words(value: str | None) -> str:
    """A grade, an identity or a provider's model as a name, never a route."""
    if not value:
        return "not configured"
    if value.startswith("cognis/"):
        return f"the {value.removeprefix('cognis/')} model"
    family, _, version = value.partition("@")
    name = family.split("/", 1)[-1]
    if not version:
        identity = identify(name)
        name, version = identity.family, identity.version_label
    words = " ".join(
        word.upper() if len(word) <= 3 and word.isalpha() else word[:1].upper() + word[1:]
        for word in name.split("/")[-1].replace("_", "-").split("-")
        if word
    )
    return f"{words} {version}" if version else words


def _change_reports(changes: Sequence[Change]) -> list[tuple[ReportKind, str, str]]:
    """Group one owner's changes into report notices: kind, title and body."""
    groups: dict[tuple[ReportKind, str], list[str]] = {}
    first_setup = any(change.first_setup and change.after for change in changes)
    if first_setup:
        # The grades in words; the roles follow them and need no line of their own.
        grades = [c for c in changes if c.kind == "grade_set" and c.after]
        plan = next((c.plan for c in grades if c.plan), None)
        words = ", ".join(
            f"{c.subject.removeprefix('cognis/')} {_model_words(c.after)}" for c in grades
        )
        # A plan retired since has no label.
        name = catalog()["plans"].get(plan, {}).get("label") if plan else None
        label = f"{name} · " if name else ""
        groups[("model.updated_automatically", "Models configured")] = [f"{label}{words}."]
    for change in changes:
        if change.kind in {"grade_set", "role_set", "role_cleared"}:
            if not first_setup:
                groups.setdefault(("model.updated_automatically", "Models updated"), []).append(
                    f"{_subject_words(change.subject)}: {_model_words(change.after)}"
                )
        elif change.kind == "grade_switched":
            groups.setdefault(("model.updated_automatically", "Models updated"), []).append(
                f"{_subject_words(change.subject)}: "
                f"{_model_words(change.before)} → {_model_words(change.after)}"
            )
        elif change.kind == "retired_migrated" and change.after:
            groups.setdefault(("model.retired_migrated", "Retired model replaced"), []).append(
                f"{change.subject}: {change.before} → {change.after}"
            )
        elif change.kind == "capability_added":
            groups.setdefault(("capability.added", "New capability available"), []).append(
                f"{change.subject}: {change.after}"
            )
    reports: list[tuple[ReportKind, str, str]] = []
    for (kind, title), lines in groups.items():
        body = "\n".join(lines[:20])
        if first_setup and title == "Models configured":
            body += "\nSystem agents now use these grades unless you set their model."
        reports.append((kind, title, body[:2000]))
    return reports


async def clear_role_selection(session: AsyncSession, role: str) -> bool:
    """Return a role to automatic choice by removing its row."""
    result = await session.execute(
        delete(ModelRouting).where(
            ModelRouting.owner_email == SYSTEM_USER_EMAIL, ModelRouting.task_type == role
        )
    )
    return bool(getattr(result, "rowcount", 0))
