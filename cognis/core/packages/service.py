"""Packages: catalog, configurations, plans and their apply lifecycle.

Transport-neutral: the REST routes and the agent tools adapt this service.
Everything is scoped to one owner; there is no admin bypass. Only
:meth:`PackageService.apply_plan` mutates resources. It acts for the owner
like other management: as the person (REST) or as an agent with its turn's
provenance (``package_apply``), which decides the provenance of the schedules
and workflow edits it makes, as ``manage_schedules`` does.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from cognis.api.package_models import (
    AppLinkTarget,
    PackageAdoptInput,
    PackageAppInfo,
    PackageConfigurationDetail,
    PackageConfigurationSummary,
    PackageDetail,
    PackageEntryRef,
    PackageIntegrationChoice,
    PackageLedgerResource,
    PackageOperationResult,
    PackagePlan,
    PackagePlanRequest,
    PackagePlanResult,
    PackageResourceOverview,
    PackageSignIn,
    PackageStatusLine,
    PackageStatusTone,
    PackageSummary,
    ProjectApp,
)
from cognis.core.data_sql import authorized_source
from cognis.core.mcp_oauth import oauth_callback_setup
from cognis.core.packages import integrations, requirements
from cognis.core.packages.access import readable_configurations
from cognis.core.packages.adoption import (
    KIND_NAMES,
    REFUSALS,
    adopted_write,
    adoption_refusal,
    adopts_in_place,
    in_place,
)
from cognis.core.packages.agent_resources import plan_changes_agents
from cognis.core.packages.applier import (
    Applier,
    ApplyFenced,
    IncompleteApply,
    OutOfScope,
    failure_text,
    refuse_unknown_operations,
    unknown_operation_kinds,
)
from cognis.core.packages.audiences import covering_audiences, plan_audience
from cognis.core.packages.checks import CheckResult, resolve_check_notices
from cognis.core.packages.checks import run_checks as run_integration_checks
from cognis.core.packages.checks import stored_results as stored_check_results
from cognis.core.packages.config_schema import (
    ConfigErrors,
    WidgetValue,
    create_only_paths,
    pointer_get,
    validate_config,
    widget_values,
)
from cognis.core.packages.health import (
    REQUIREMENT_MISSING,
    REQUIREMENT_UNHEALTHY,
    DataAge,
    Finding,
    agent_has_profile,
    check_findings,
    check_health,
    data_ages,
    health_status,
    package_health,
    pending_updates,
    stale_data,
)
from cognis.core.packages.live import LiveReader, LiveReadError, owner_actor
from cognis.core.packages.locales import (
    LANGUAGE_FIELD,
    Catalogs,
    match_language,
    package_catalogs,
    person_language,
    with_language_field,
)
from cognis.core.packages.manifest import (
    DuckDBArtifactSpec,
    LoadedPackage,
    PackageManifest,
    RichDocumentSpec,
    bundled_packages,
)
from cognis.core.packages.naming import (
    agent_label,
    document_title,
    grant_title,
    hook_title,
    schedule_title,
)
from cognis.core.packages.ownership import LEDGER_KINDS
from cognis.core.packages.planner import (
    PackageError,
    PlanContext,
    Planner,
    canonical_hash,
    live_language,
    read_failure,
)
from cognis.core.packages.releases import RELEASE_SOURCES, load_release, release_visible_to
from cognis.core.packages.status_line import (
    STATUS_LINE_MAX_CHARS,
    fresh_status_line,
    stored_status_line,
)
from cognis.core.packages.store_client import OfficialStoreClient
from cognis.core.packages.store_ops import StoreOperations
from cognis.core.project_access import (
    agent_works_with_project,
    can_read_task,
    resolve_project_role_by_id,
    role_satisfies,
)
from cognis.core.workflow_step_scope import (
    AGENT_COMPOSED,
    GRANTING_ORIGINS,
    OWNER_CONFIGURED,
    OWNER_DELEGATED,
)
from cognis.models.deliverable import ArtifactRevisionError
from cognis.store.coordination import database_now_expression
from cognis.store.models import (
    Agent,
    ChannelAccountRow,
    CoordinationLeaseRow,
    DeliverableRow,
    MCPServerRow,
    PackageAudienceRow,
    PackageClaimRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    PackageVersionRow,
    Schedule,
    ScheduleFireRow,
    Task,
    User,
    WorkflowRow,
)
from cognis.store.package_fences import lock_package
from cognis.store.queries import get_artifact_lineage_head, lock_project
from cognis.store.schedule_fires import schedule_lease_key

if TYPE_CHECKING:
    from cognis.core.federation.service import FederationService

logger = logging.getLogger(__name__)

APPLY_LEASE = timedelta(minutes=10)
# Data file revisions whose health rows a controller keeps.
_DATA_HEALTH_KEPT = 64
# How long a claimed apply waits for the setup's running scheduled work to finish.
# The claim already stops new fires, so only work that started before it is waited
# for; well below APPLY_LEASE, so recovery never takes a waiting claim.
TASK_DRAIN_WAIT = timedelta(minutes=2)
TASK_DRAIN_POLL_SECONDS = 2.0
PLAN_TTL = timedelta(hours=24)
_RECOVERY_DETAIL = "Setup was interrupted. Review the changes again to finish."


def _now() -> datetime:
    return datetime.now(UTC)


def caller_origin(agent_id: str | None, creation_origin: str | None) -> str:
    """The provenance a caller acts with: the person, or an agent with its turn's own.

    As in ``manage_schedules``: an agent keeps approvals only when the agent loop
    decided its turn acts for the owner (``owner_delegated``).
    """
    if agent_id is None:
        return OWNER_CONFIGURED
    return OWNER_DELEGATED if creation_origin == OWNER_DELEGATED else AGENT_COMPOSED


async def planned_hook_changes(
    db: Any, owner: str, plan: Any
) -> tuple[list[tuple[str, str]], dict[str, tuple[str | None, str | None]]]:
    """What ``plan_changes_agents`` needs to judge the hooks of ``plan``'s package.

    The owner's hook assignments of those hooks that are turned on, as ``(agent ID,
    hook ID)``, whoever made them, and each hook's definition digest once the plan is
    applied and now. A hook that is off runs nothing; a plan that turns one on is a
    create or update operation of its own.
    Both resolve like the agents' hooks do (``hooks.installed_app_hooks``): from the
    newest release among the owner's setups of the package, with the plan's setup
    at the plan's release, or without it for a removal.
    """
    from cognis.core.hooks import APP_HOOK_PREFIX, installed_app_hooks
    from cognis.core.packages.agent_resources import hook_definition_digest
    from cognis.store.models import Agent, AgentHookAssignmentRow

    now = await installed_app_hooks(db, owner, plan.package_id)
    applied = await installed_app_hooks(
        db,
        owner,
        plan.package_id,
        planned=(
            plan.configuration_id,
            None if plan.action == "remove" else plan.package_version,
        ),
    )
    definitions = {
        hook_id: (
            hook_definition_digest(applied[hook_id][0] if hook_id in applied else None),
            hook_definition_digest(now[hook_id][0] if hook_id in now else None),
        )
        for hook_id in now.keys() | applied.keys()
    }
    prefix = f"{APP_HOOK_PREFIX}{plan.package_id}:"
    assigned = await db.execute(
        sa.select(AgentHookAssignmentRow.agent_id, AgentHookAssignmentRow.hook_id)
        .join(Agent, Agent.agent_id == AgentHookAssignmentRow.agent_id)
        .where(
            Agent.owner_email == owner,
            AgentHookAssignmentRow.enabled.is_(True),
            sa.func.substr(AgentHookAssignmentRow.hook_id, 1, len(prefix)) == prefix,
        )
    )
    return [(agent_id, hook_id) for agent_id, hook_id in assigned.all()], definitions


def _person_required(plan: PackagePlanRow) -> PackageError:
    """The refusal of a plan an agent may apply only with a person's approval."""
    return PackageError(
        403,
        "person_required",
        "These changes create or change an agent, so a person has to approve "
        "them. Ask the person to approve the request, or to apply the changes "
        "themselves in Cognis.",
        details={"review": f"/apps/review/{plan.plan_id}"},
    )


async def plan_needs_person(factory: Any, owner: str, plan_id: str, agent_id: str) -> bool:
    """Whether ``agent_id`` applying the owner's plan ``plan_id`` needs a person's
    approval (``plan_changes_agents``); the guardrails ask for it before the call
    runs, and :meth:`PackageService.apply_plan` refuses without it. A plan that is
    not the owner's is refused there as not found."""
    async with factory() as db:
        row: PackagePlanRow | None = await db.get(PackagePlanRow, plan_id)
        if row is None or row.owner_email != owner:
            return False
        assignments, definitions = await planned_hook_changes(db, owner, row)
    return plan_changes_agents(
        list(row.operations or []), agent_id, assignments=assignments, definitions=definitions
    )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def seed_bundled_packages(session: Any) -> None:
    """Install every bundled package version: insert it, or refresh its manifest."""
    from cognis.store.queries import insert_row_if_absent

    packages = await asyncio.to_thread(bundled_packages)
    table = PackageVersionRow.__table__
    for package in packages.values():
        manifest = package.manifest
        await insert_row_if_absent(
            session,
            table,  # type: ignore[arg-type]
            {
                "package_id": manifest.id,
                "version": manifest.version,
                "source": "bundled",
                "manifest": package.raw,
                "content_hash": package.content_hash,
                "created_at": _now(),
            },
            index_elements=["package_id", "version"],
        )
        await session.execute(
            sa.update(PackageVersionRow)
            .where(
                PackageVersionRow.package_id == manifest.id,
                PackageVersionRow.version == manifest.version,
                PackageVersionRow.content_hash != package.content_hash,
            )
            .values(manifest=package.raw, content_hash=package.content_hash)
        )


@dataclass
class PackageRuntime:
    """The services apply writes through."""

    session_factory: Any
    artifact_store: Any
    # The one client of Cognis Store; it owns every request to the store.
    official_store: OfficialStoreClient
    scheduler: Any = None
    notification_service: Any = None
    controller_owner_id: str | None = None
    # Trash: an uninstall that deletes the app's data moves it there.
    content_lifecycle: Any = None
    # For the apps of trusted instances, both ways. Without it there are none.
    federation: FederationService | None = None
    # The memory provider an agent the app creates or renames tells its identity to.
    memory: Any = None
    # Integrations: asks an executor to load its changed MCP servers, and the channel
    # manager that starts and stops channel accounts (built after this runtime).
    reconfigure_executor: Callable[[str], None] | None = None
    channel_manager: Callable[[], Any] | None = None
    # Publishes PACKAGE_CHECK_CHANGED when an integration check changes its result.
    event_bus: Any = None
    # Lists and calls controller-hosted MCP servers with their owner's sign-in (checks).
    mcp_oauth_service: Any = None
    # Removing a setup deletes the credentials it created (integrations.CREATED_KEY).
    credentials: Any = None
    # Delivers the system notices of failed integration checks (checks.py).
    inbox: Any = None


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


class PackageService:
    """One owner-scoped entry point for the packages API and tools."""

    def __init__(self, runtime: PackageRuntime) -> None:
        self.runtime = runtime
        self.factory = runtime.session_factory
        self.store = StoreOperations(
            runtime.session_factory,
            runtime.artifact_store,
            runtime.official_store,
            runtime.federation,
        )
        # Rows of an app's health query by data file revision, which never changes.
        self._data_health: dict[tuple[str, str], list[DataAge]] = {}

    # -- catalog ------------------------------------------------------------------------

    async def installed_bundled_packages(
        self,
    ) -> dict[str, tuple[LoadedPackage, PackageVersionRow]]:
        """Return the installed versions available in this controller's bundle."""
        packages = await asyncio.to_thread(bundled_packages)
        async with self.factory() as db:
            rows = list(await db.scalars(sa.select(PackageVersionRow)))
        latest: dict[str, PackageVersionRow] = {}
        for row in rows:
            if row.package_id not in latest or _version_key(row.version) > _version_key(
                latest[row.package_id].version
            ):
                latest[row.package_id] = row
        return {
            package_id: (packages[package_id], row)
            for package_id, row in latest.items()
            if package_id in packages and packages[package_id].manifest.version == row.version
        }

    async def _package(self, package_id: str) -> tuple[LoadedPackage, PackageVersionRow]:
        found = (await self.installed_bundled_packages()).get(package_id)
        if found is None:
            raise PackageError(404, "package_not_found", "This app is not available.")
        return found

    async def _instance_release(
        self, package_id: str, version: str, release_digest: str | None = None
    ) -> LoadedPackage:
        """An instance release by exact version, verified (never reloaded by package ID)."""
        package, row = await load_release(
            self.factory, self.runtime.artifact_store, package_id, version
        )
        if release_digest is not None and row.release_digest != release_digest:
            raise PackageError(
                409, "plan_stale", "This app changed since your review. Review it again."
            )
        return package

    async def _pinned_packages(
        self, rows: list[PackageConfigurationRow]
    ) -> list[tuple[PackageConfigurationRow, LoadedPackage | None]]:
        """Each configuration with the package release it is pinned to."""
        installed = await self.installed_bundled_packages()
        pinned: list[tuple[PackageConfigurationRow, LoadedPackage | None]] = []
        for row in rows:
            package = installed.get(row.package_id, (None, None))[0]
            if package is None:
                try:
                    package = await self._instance_release(row.package_id, row.package_version)
                except PackageError:
                    package = None
            pinned.append((row, package))
        return pinned

    async def _plan_package(self, plan: PackagePlanRow) -> tuple[LoadedPackage, str]:
        """The package a plan applies, and the version its configuration is pinned to."""
        if plan.release_digest is None:
            package, version = await self._package(plan.package_id)
            return package, version.version
        return (
            await self._instance_release(
                plan.package_id, plan.package_version, plan.release_digest
            ),
            plan.package_version,
        )

    async def _bind_release(
        self,
        owner: str,
        package_id: str,
        action: str,
        configuration: PackageConfigurationRow | None,
        project_id: str | None,
    ) -> tuple[LoadedPackage, str, PackageVersionRow | None, PackageAudienceRow | None]:
        """The release a plan is computed for (B6), and the owner's covering audience.

        Bundled packages: the installed bundled version, no release row. Instance
        packages: a remove plan works from the configuration's pinned release; any
        other plan from the owner's covering audience (``package_not_installed``
        without one).
        """
        bundled = (await self.installed_bundled_packages()).get(package_id)
        if bundled is not None:
            return bundled[0], bundled[1].version, None, None
        if action == "remove":
            assert configuration is not None
            package, release = await load_release(
                self.factory,
                self.runtime.artifact_store,
                package_id,
                configuration.package_version,
            )
            return package, release.version, release, None
        async with self.factory() as db:
            audience, release = await plan_audience(db, package_id, owner, project_id)
        package, release = await load_release(
            self.factory, self.runtime.artifact_store, package_id, release.version
        )
        if release.withdrawn_at is not None:
            raise PackageError(404, "package_not_found", "This app is not available.")
        return package, release.version, release, audience

    @staticmethod
    def _app(package: LoadedPackage | None) -> PackageAppInfo | None:
        app = package.manifest.app if package is not None else None
        if app is None:
            return None
        return PackageAppInfo(
            icon=app.icon.model_dump(), accent=app.accent, category=app.category, entry=app.entry
        )

    def _summary(self, package: LoadedPackage, count: int) -> PackageSummary:
        manifest = package.manifest
        return PackageSummary(
            id=manifest.id,
            name=manifest.name,
            summary=manifest.summary,
            version=manifest.version,
            kind=manifest.kind,
            app=self._app(package),
            skills=list(manifest.skills),
            configuration_count=count,
            template=manifest.template,
        )

    async def _counts(self, owner: str) -> dict[str, int]:
        readable = readable_configurations(owner).order_by(None).subquery()
        async with self.factory() as db:
            rows = await db.execute(
                sa.select(readable.c.package_id, sa.func.count()).group_by(readable.c.package_id)
            )
            return {package_id: int(count) for package_id, count in rows.all()}

    async def list_packages(self, owner: str) -> list[PackageSummary]:
        """The catalog with the caller's configuration counts."""
        counts = await self._counts(owner)
        return [
            self._summary(package, counts.get(package_id, 0))
            for package_id, (package, _row) in sorted(
                (await self.installed_bundled_packages()).items()
            )
        ]

    async def _described_package(
        self, owner: str, package_id: str, project_id: str | None
    ) -> LoadedPackage:
        """The package version whose form the caller fills for ``package_id``."""
        bundled = (await self.installed_bundled_packages()).get(package_id)
        if bundled is not None:
            return bundled[0]
        async with self.factory() as db:
            _audience, release = await plan_audience(db, package_id, owner, project_id)
        package, _row = await load_release(
            self.factory, self.runtime.artifact_store, package_id, release.version
        )
        return package

    async def get_package(
        self, owner: str, package_id: str, project_id: str | None = None
    ) -> PackageDetail:
        """A package with its config schema, agent brief and the caller's configurations.

        An instance package is described by the release of the caller's covering audience
        (the one a new setup is planned from, in ``project_id`` when the setup is for a
        project); without one the caller must get it first.
        """
        package = await self._described_package(owner, package_id, project_id)
        manifest = package.manifest
        configurations = [
            item for item in await self.list_configurations(owner) if item.package_id == package_id
        ]
        return PackageDetail(
            **self._summary(package, len(configurations)).model_dump(),
            description=(
                await asyncio.to_thread(package.read_asset, manifest.description_asset)
                if manifest.description_asset
                else ""
            ),
            config_schema=await self._config_schema(package, owner),
            agent_brief=(
                await asyncio.to_thread(package.read_asset, manifest.agent_brief_asset)
                if manifest.agent_brief_asset
                else None
            ),
            adopt_inputs=(
                {
                    name: PackageAdoptInput(
                        title=spec.title, widget=spec.widget, filter=spec.filter
                    )
                    for name, spec in manifest.adopt.inputs.items()
                }
                if manifest.adopt
                else None
            ),
            resources=[
                PackageResourceOverview(
                    key=resource.key,
                    kind=resource.kind,
                    title=getattr(resource, "title", None) or resource.key,
                    repeated=resource.for_each is not None,
                    conditional=resource.when is not None,
                )
                for resource in manifest.resources
            ],
            permissions=_permissions(manifest),
            configurations=configurations,
            integration_choices=await self._integration_choices(owner, manifest),
            sign_in=(
                PackageSignIn.model_validate(self.sign_in())
                if integrations.signs_in_with_oauth(manifest)
                else None
            ),
        )

    def sign_in(self) -> dict[str, str]:
        """How an integration's OAuth client returns to this instance (``oauth_callback_setup``)."""
        service = self.runtime.mcp_oauth_service
        return service.callback_setup() if service is not None else oauth_callback_setup(None)

    # -- configurations -----------------------------------------------------------------

    async def _configuration(self, owner: str, configuration_id: str) -> PackageConfigurationRow:
        async with self.factory() as db:
            row: PackageConfigurationRow | None = await db.get(
                PackageConfigurationRow, configuration_id
            )
        if row is None or row.owner_email != owner:
            raise PackageError(404, "configuration_not_found", "This setup could not be found.")
        return row

    async def _ledger(self, configuration_id: str) -> dict[str, PackageLedgerRow]:
        async with self.factory() as db:
            rows = await db.scalars(
                sa.select(PackageLedgerRow).where(
                    PackageLedgerRow.configuration_id == configuration_id
                )
            )
            return {row.resource_key: row for row in rows}

    async def _ledgers(
        self, configuration_ids: list[str]
    ) -> dict[str, dict[str, PackageLedgerRow]]:
        """The ledgers of several configurations in one query."""
        ledgers: dict[str, dict[str, PackageLedgerRow]] = {key: {} for key in configuration_ids}
        if configuration_ids:
            async with self.factory() as db:
                for row in await db.scalars(
                    sa.select(PackageLedgerRow).where(
                        PackageLedgerRow.configuration_id.in_(configuration_ids)
                    )
                ):
                    ledgers[row.configuration_id][row.resource_key] = row
        return ledgers

    async def _health(
        self,
        rows: list[tuple[PackageConfigurationRow, LoadedPackage | None]],
        ledgers: dict[str, dict[str, PackageLedgerRow]],
    ) -> dict[str, list[Finding]]:
        """The health findings of the configurations, checked together."""
        async with self.factory() as db:
            findings = await check_health(db, rows, ledgers)
            checked = await stored_check_results(
                db, [row.configuration_id for row, package in rows if package is not None]
            )
        for row, package in rows:
            if row.status != "removed" and row.configuration_id in checked:
                findings[row.configuration_id] += check_findings(
                    package, checked[row.configuration_id]
                )
        stale = await asyncio.gather(
            *(
                self._stale_data(row, package, ledgers[row.configuration_id])
                for row, package in rows
            )
        )
        for (row, _), found in zip(rows, stale, strict=True):
            findings[row.configuration_id] += found
        for configuration_id, found in (await self._requirement_findings(rows)).items():
            findings[configuration_id] += found
        return findings

    async def _requirement_findings(
        self, rows: list[tuple[PackageConfigurationRow, LoadedPackage | None]]
    ) -> dict[str, list[Finding]]:
        """Apps whose chosen integration is gone, or whose checks fail."""
        bound = [
            (row, package, name, chosen)
            for row, package in rows
            if package is not None and row.status != "removed"
            for name, chosen in ((row.config or {}).get(requirements.FIELD) or {}).items()
            if name in package.manifest.requires
            and requirements.enabled(package.manifest.requires[name], row.config)
        ]
        if not bound:
            return {}
        offers: dict[str, dict[str, requirements.Offer]] = {}
        for owner in {row.owner_email for row, *_ in bound}:
            offers[owner] = {
                offer.configuration_id: offer for offer in await self.integration_offers(owner)
            }
        chosen_ids = sorted({chosen for *_, chosen in bound})
        async with self.factory() as db:
            integration_rows = list(
                await db.scalars(
                    sa.select(PackageConfigurationRow).where(
                        PackageConfigurationRow.configuration_id.in_(chosen_ids)
                    )
                )
            )
            checked = await stored_check_results(db, chosen_ids)
        failing = {
            row.configuration_id
            for row, package in await self._pinned_packages(integration_rows)
            if any(
                finding.severity == "error"
                for finding in check_findings(package, checked.get(row.configuration_id, []))
            )
        }
        found: dict[str, list[Finding]] = {}
        for row, package, name, chosen in bound:
            assert package is not None
            requirement = package.manifest.requires[name]
            offer = offers[row.owner_email].get(chosen)
            if offer is None or not requirements.fitting([offer], name, requirement):
                finding = Finding(
                    "warning", "requirement_missing", REQUIREMENT_MISSING.format(capability=name)
                )
            elif chosen in failing:
                finding = Finding(
                    "warning",
                    "requirement_unhealthy",
                    REQUIREMENT_UNHEALTHY.format(title=offer.title, capability=name),
                )
            else:
                continue
            found.setdefault(row.configuration_id, []).append(finding)
        return found

    async def _stale_data(
        self,
        row: PackageConfigurationRow,
        package: LoadedPackage | None,
        ledger: dict[str, PackageLedgerRow],
    ) -> list[Finding]:
        """What the app's own data says it has not read for too long (``DataHealthSpec``).

        One query per revision of the data file; a file that cannot be read now says
        nothing, since its other findings tell whether it is there.
        """
        if package is None or package.manifest.version != row.package_version:
            return []
        found: list[Finding] = []
        for spec in package.manifest.resources:
            item = ledger.get(spec.key)
            if not isinstance(spec, DuckDBArtifactSpec) or spec.health is None or item is None:
                continue
            # The owner's access can end while the rows are kept, so it is checked each time.
            async with self.factory() as db:
                head = await get_artifact_lineage_head(db, item.resource_id)
                if head is None:
                    continue
                try:
                    await authorized_source(db, owner_actor(row.owner_email), head.artifact_id)
                except ArtifactRevisionError:
                    continue
            key = (head.artifact_id, spec.health.sql)
            ages = self._data_health.get(key)
            if ages is None:
                reader = LiveReader(self.factory, self.runtime.artifact_store, row.owner_email)
                try:
                    result = await reader.sql(
                        {spec.alias: head.artifact_id}, spec.health.sql, read_only=True
                    )
                    ages = data_ages(result["rows"])
                except LiveReadError as exc:
                    if exc.code != "data_invalid":
                        continue
                    ages = []
                except ValueError:
                    logger.warning(
                        "package health query gave no usable rows",
                        extra={"extra_data": {"package_id": row.package_id, "resource": spec.key}},
                    )
                    ages = []
                self._data_health[key] = ages
                while len(self._data_health) > _DATA_HEALTH_KEPT:
                    self._data_health.pop(next(iter(self._data_health)))
            found += stale_data(spec.key, ages, _now())
        return found

    def _configuration_summary(
        self,
        viewer: str,
        row: PackageConfigurationRow,
        package: LoadedPackage | None,
        ledger: dict[str, PackageLedgerRow],
        findings: list[Finding],
        owner_name: str | None,
    ) -> PackageConfigurationSummary:
        manifest = package.manifest if package else None
        target = self._app_link_target(row, package, ledger)
        return PackageConfigurationSummary(
            project_id=row.project_id,
            owner_email=row.owner_email,
            owner_name=owner_name,
            can_manage=row.owner_email == viewer,
            id=row.configuration_id,
            package_id=row.package_id,
            package_name=manifest.name if manifest else row.package_id,
            package_version=row.package_version,
            title=row.title,
            status=row.status,
            status_detail=row.status_detail,
            app=target.app,
            icon_url=target.icon_url,
            entry=target.entry,
            badge=None,
            status_line=fresh_status_line(row.status_line),
            updated_at=row.updated_at,
            health_status=health_status(findings),
            health_issue_count=len(findings),
            needs_owner_approval=any(item.code == "needs_owner_approval" for item in findings),
        )

    async def list_configurations(
        self, user: str, project_id: str | None = None
    ) -> list[PackageConfigurationSummary]:
        """Recover the caller's abandoned applies, then list what the caller can read."""
        await self.recover(owner_email=user)
        return await self.read_configurations(user, project_id)

    async def read_configurations(
        self, user: str, project_id: str | None = None
    ) -> list[PackageConfigurationSummary]:
        """Read the caller's own and readable project configurations with their health."""
        async with self.factory() as db:
            rows = list(await db.scalars(readable_configurations(user, project_id)))
        packages = await self._pinned_packages(rows)
        ledgers = await self._ledgers([row.configuration_id for row in rows])
        findings = await self._health(packages, ledgers)
        ledgers, findings, _ = await self._as_read_by(user, rows, ledgers, findings)
        names = await self._owner_names({row.owner_email for row in rows})
        return [
            self._configuration_summary(
                user,
                row,
                package,
                ledgers[row.configuration_id],
                findings[row.configuration_id],
                names.get(row.owner_email),
            )
            for row, package in packages
        ]

    async def entry_configuration_id(self, user: str, lineage_id: str) -> str | None:
        """The readable configuration whose app entry document is the lineage, if any.

        Uses the read rule of ``readable_configurations``; a document that is only
        another resource of a package is not an entry.
        """
        holding = sa.select(PackageLedgerRow.configuration_id).where(
            PackageLedgerRow.kind == "rich_document", PackageLedgerRow.resource_id == lineage_id
        )
        async with self.factory() as db:
            rows = list(
                await db.scalars(
                    readable_configurations(user).where(
                        PackageConfigurationRow.configuration_id.in_(holding)
                    )
                )
            )
        ledgers, _, _ = await self._as_read_by(
            user, rows, await self._ledgers([row.configuration_id for row in rows])
        )
        for row, package in await self._pinned_packages(rows):
            app = package.manifest.app if package is not None else None
            entry = ledgers[row.configuration_id].get(app.entry) if app is not None else None
            if entry is not None and entry.resource_id == lineage_id:
                return row.configuration_id
        return None

    async def app_links(
        self, user: str, *, document_ids: Collection[str], configuration_ids: Collection[str]
    ) -> tuple[dict[str, AppLinkTarget], dict[str, AppLinkTarget]]:
        """The apps ``user`` can read that links name, without health checks.

        Returns the app of each document (a lineage ID of a document a readable
        configuration owns) and each readable configuration among ``configuration_ids``.
        A document owned by several readable configurations names the newest one.
        """
        holding = sa.select(PackageLedgerRow.configuration_id).where(
            PackageLedgerRow.kind == "rich_document",
            PackageLedgerRow.resource_id.in_(list(document_ids)),
        )
        async with self.factory() as db:
            rows = list(
                await db.scalars(
                    readable_configurations(user).where(
                        sa.or_(
                            PackageConfigurationRow.configuration_id.in_(holding),
                            PackageConfigurationRow.configuration_id.in_(list(configuration_ids)),
                        )
                    )
                )
            )
        ledgers, _, _ = await self._as_read_by(
            user, rows, await self._ledgers([row.configuration_id for row in rows])
        )
        by_document: dict[str, AppLinkTarget] = {}
        by_configuration: dict[str, AppLinkTarget] = {}
        for row, package in await self._pinned_packages(rows):
            ledger = ledgers[row.configuration_id]
            target = self._app_link_target(row, package, ledger)
            by_configuration[row.configuration_id] = target
            for item in ledger.values():
                if item.kind == "rich_document" and item.resource_id in document_ids:
                    by_document.setdefault(item.resource_id, target)
        return by_document, {
            key: value for key, value in by_configuration.items() if key in configuration_ids
        }

    def _app_link_target(
        self,
        row: PackageConfigurationRow,
        package: LoadedPackage | None,
        ledger: dict[str, PackageLedgerRow],
    ) -> AppLinkTarget:
        manifest = package.manifest if package else None
        entry = None
        if manifest is not None and manifest.app is not None and manifest.app.entry in ledger:
            entry = PackageEntryRef(id=ledger[manifest.app.entry].resource_id)
        return AppLinkTarget(
            configuration_id=row.configuration_id,
            package_id=row.package_id,
            title=row.title,
            app=self._app(package),
            icon_url=package.media_url(manifest.store.icon)
            if package is not None and manifest is not None and manifest.store is not None
            else None,
            entry=entry,
        )

    async def public_app_of_document(
        self, lineage_id: str
    ) -> tuple[PackageConfigurationRow, LoadedPackage] | None:
        """The live app configuration that owns a document, for an unauthenticated link preview.

        There is no reader: callers may disclose only public package facts (its
        name and store icon), never the configuration's own title or values.
        """
        holding = sa.select(PackageLedgerRow.configuration_id).where(
            PackageLedgerRow.kind == "rich_document", PackageLedgerRow.resource_id == lineage_id
        )
        async with self.factory() as db:
            row = await db.scalar(
                sa.select(PackageConfigurationRow)
                .where(
                    PackageConfigurationRow.configuration_id.in_(holding),
                    PackageConfigurationRow.status != "removed",
                )
                .order_by(PackageConfigurationRow.updated_at.desc())
                .limit(1)
            )
            release = (
                await db.get(PackageVersionRow, (row.package_id, row.package_version))
                if row is not None
                else None
            )
        if row is None:
            return None
        # An instance release only everyone may see has public facts: the name of a
        # private or shared one is its publisher's (a personal app's, its document's title).
        if (
            release is not None
            and release.source == "instance"
            and release.visibility != "everyone"
        ):
            return None
        package = (await self._pinned_packages([row]))[0][1]
        return (row, package) if package is not None and package.manifest.app else None

    async def _as_read_by(
        self,
        user: str,
        rows: list[PackageConfigurationRow],
        ledgers: dict[str, dict[str, PackageLedgerRow]],
        findings: dict[str, list[Finding]] | None = None,
    ) -> tuple[
        dict[str, dict[str, PackageLedgerRow]],
        dict[str, list[Finding]],
        dict[tuple[str, str], Any],
    ]:
        """The ledgers (and health findings) of setups as ``user`` may see them, and the
        exact revision of each adopted document or file they were found to read, by
        configuration and resource key (name it from that revision, not a newer one).

        Reading a project app does not make its owner's objects readable: another member
        sees an adopted document or data file only while they may read it themselves (the
        Library's own rule), and no adopted workflow or schedule (those stay the owner's,
        ID and name).
        """
        from cognis.store.document_people import person_may_read_document
        from cognis.store.queries import get_deliverable_lineage_head

        hidden: dict[str, set[str]] = {}
        seen: dict[tuple[str, str], Any] = {}
        adopted = [
            (row, item)
            for row in rows
            if row.owner_email != user
            for item in ledgers.get(row.configuration_id, {}).values()
            if in_place(item.detail)
        ]
        if adopted:
            async with self.factory() as db:
                for row, item in adopted:
                    head: Any = None
                    if item.kind == "rich_document":
                        head = await get_deliverable_lineage_head(db, item.resource_id)
                    elif item.kind == "data_artifact":
                        head = await get_artifact_lineage_head(db, item.resource_id)
                    if head is None or not await person_may_read_document(db, head, user):
                        hidden.setdefault(row.configuration_id, set()).add(item.resource_key)
                    else:
                        seen[(row.configuration_id, item.resource_key)] = head
        return (
            {
                key: {
                    name: item
                    for name, item in ledger.items()
                    if name not in hidden.get(key, set())
                }
                for key, ledger in ledgers.items()
            },
            {
                key: [
                    item
                    for item in items
                    if item.resource_key is None or item.resource_key not in hidden.get(key, set())
                ]
                for key, items in (findings or {}).items()
            },
            seen,
        )

    async def _owner_names(self, emails: set[str]) -> dict[str, str]:
        """The names of the accounts that own configurations; an account without one is left out."""
        async with self.factory() as db:
            found = await db.execute(
                sa.select(User.email, User.name).where(
                    User.email.in_(emails), User.name.is_not(None)
                )
            )
        return {email: name for email, name in found if name}

    async def project_apps(self, user: str, project_id: str) -> list[ProjectApp]:
        """The project's apps ``user`` can read, for the project detail."""
        return [
            ProjectApp(
                configuration_id=item.id,
                package_id=item.package_id,
                title=item.title,
                health_status=item.health_status,
                icon_url=item.icon_url,
                entry=item.entry,
            )
            for item in await self.read_configurations(user, project_id)
        ]

    async def get_configuration(
        self, user: str, configuration_id: str
    ) -> PackageConfigurationDetail:
        """One readable configuration with its config values, owned resources and health.

        A project member's view leaves out the task of an issue they cannot read.
        """
        await self.recover(owner_email=user)
        async with self.factory() as db:
            row = await db.scalar(
                readable_configurations(user, with_own_removed=True).where(
                    PackageConfigurationRow.configuration_id == configuration_id
                )
            )
        if row is None:
            raise PackageError(404, "configuration_not_found", "This setup could not be found.")
        package = (await self._pinned_packages([row]))[0][1]
        full = {configuration_id: await self._ledger(configuration_id)}
        ledgers, every, seen = await self._as_read_by(
            user, [row], full, await self._health([(row, package)], full)
        )
        ledger, findings = ledgers[configuration_id], every[configuration_id]
        if row.owner_email != user:
            findings = await self._readable_tasks_only(user, findings)
        owner_name = (await self._owner_names({row.owner_email})).get(row.owner_email)
        summary = self._configuration_summary(user, row, package, ledger, findings, owner_name)
        titles, live = await self._resource_titles(row.owner_email, package, ledger)
        for (_, key), head in seen.items():
            # Named only from the revision the reader was found to read, never the
            # owner's current one (not even when that revision's content can't be read).
            if isinstance(head, DeliverableRow):
                name = await document_title(head, self.runtime.artifact_store) or head.title
            else:
                name = head.filename
            titles[key] = name or KIND_NAMES[ledger[key].kind]
            live.add(key)
        fields = summary.model_dump()
        if summary.entry is not None and package is not None and package.manifest.app is not None:
            # A document that is gone has no title; health reports it as missing.
            entry = package.manifest.app.entry
            fields["entry"]["title"] = titles[entry] if entry in live else None
        config = row.config
        if row.owner_email == user and row.status != "removed" and LANGUAGE_FIELD not in config:
            config = await self._with_setup_language(row, ledger)
        return PackageConfigurationDetail(
            **fields,
            health=package_health(findings),
            config=config,
            created_at=row.created_at,
            resources=[
                PackageLedgerResource(
                    key=item.resource_key,
                    kind=item.kind,
                    resource_id=item.resource_id,
                    title=titles[item.resource_key],
                )
                for item in ledger.values()
                if item.kind in LEDGER_KINDS
            ],
        )

    async def _with_setup_language(
        self, row: PackageConfigurationRow, ledger: dict[str, PackageLedgerRow]
    ) -> dict[str, Any]:
        """The config of a setup made before its app had languages, with the language its
        documents are in, so its settings form does not offer the viewer's instead."""
        try:
            package = await self._described_package(row.owner_email, row.package_id, row.project_id)
        except PackageError:
            return row.config  # no version to change settings with; nothing to fill
        catalogs = await asyncio.to_thread(package_catalogs, package.manifest, package.files)
        if catalogs is None or not catalogs.offered:
            return row.config
        return {**row.config, LANGUAGE_FIELD: await self._setup_language(row, ledger, catalogs)}

    async def _setup_language(
        self,
        row: PackageConfigurationRow,
        ledger: dict[str, PackageLedgerRow],
        catalogs: Catalogs,
    ) -> str:
        """The language a setup's documents were rendered in, as one of ``catalogs``.

        In order: the language the ledger recorded for one of its documents; a saved
        language (as on Cognis 0.24, where it applied to new documents only, so only a
        change of it switches the documents); the one its live document is written in
        (a 0.24 ``labels`` language computed from other settings could change without
        a new rendering); for a setup pinned to a 0.24 release with ``labels``, that
        release's document language evaluated against the saved config; the default.
        A setup made before its app had languages at all rendered the default.
        """
        documents = [item for item in ledger.values() if item.kind == "rich_document"]
        for item in documents:
            recorded = (item.detail or {}).get("language")
            if isinstance(recorded, str) and recorded in catalogs.texts:
                return recorded
        saved = row.config.get(LANGUAGE_FIELD)
        if isinstance(saved, str) and saved in catalogs.texts:
            return saved
        reader = LiveReader(self.factory, self.runtime.artifact_store, row.owner_email)
        for item in documents:
            head = await reader.deliverable_head(item.resource_id)
            found = await live_language(head, catalogs, reader.store) if head else None
            if found is not None:
                return found
        pinned = (await self._pinned_packages([row]))[0][1]
        if pinned is not None and any(
            isinstance(resource, RichDocumentSpec) and resource.labels is not None
            for resource in pinned.manifest.resources
        ):
            planner = Planner(
                session_factory=self.factory,
                artifact_store=self.runtime.artifact_store,
                package=pinned,
                context=PlanContext(
                    owner_email=row.owner_email,
                    plan_id="",
                    action="configure",
                    configuration=row,
                    ledger=ledger,
                ),
            )
            legacy = match_language(catalogs.tags, planner.legacy_language(dict(row.config)))
            if legacy is not None:
                return legacy
        return catalogs.default

    async def _readable_tasks_only(self, user: str, findings: list[Finding]) -> list[Finding]:
        """The findings with ``task_id`` cleared where ``user`` cannot read that task."""
        ids = {item.task_id for item in findings if item.task_id}
        if not ids:
            return findings
        async with self.factory() as db:
            tasks = {
                task.task_id: task
                for task in await db.scalars(sa.select(Task).where(Task.task_id.in_(ids)))
            }
            readable = {
                task_id for task_id, task in tasks.items() if await can_read_task(db, task, user)
            }
        return [
            item
            if item.task_id is None or item.task_id in readable
            else replace(item, task_id=None)
            for item in findings
        ]

    async def _resource_titles(
        self, owner: str, package: LoadedPackage | None, ledger: dict[str, PackageLedgerRow]
    ) -> tuple[dict[str, str], set[str]]:
        """What a person calls each resource of a configuration, by key, and the keys
        whose resource is live under that name.

        The resource's own live name where it has one (workflow, schedule,
        document), else the package's title for the resource, else its key. A
        grant and a schedule are named for their agent. The wording is the
        plan's (``naming``).
        """
        ids = {
            kind: [row.resource_id for row in ledger.values() if row.kind == kind]
            for kind in ("workflow", "schedule", "rich_document", "mcp_server", "channel_account")
        }
        names: dict[tuple[str, str], str] = {}
        schedule_agents: dict[str, str | None] = {}
        async with self.factory() as db:
            if ids["workflow"]:
                for workflow_id, name in await db.execute(
                    sa.select(WorkflowRow.workflow_id, WorkflowRow.name).where(
                        WorkflowRow.workflow_id.in_(ids["workflow"]),
                        WorkflowRow.owner_email == owner,
                    )
                ):
                    names[("workflow", workflow_id)] = name
            if ids["schedule"]:
                for schedule_id, name, agent_id in await db.execute(
                    sa.select(Schedule.schedule_id, Schedule.name, Schedule.agent_id).where(
                        Schedule.schedule_id.in_(ids["schedule"]), Schedule.created_by == owner
                    )
                ):
                    names[("schedule", schedule_id)] = name
                    schedule_agents[schedule_id] = agent_id
            if ids["mcp_server"]:
                for server_id, name in await db.execute(
                    sa.select(MCPServerRow.server_id, MCPServerRow.name).where(
                        MCPServerRow.server_id.in_(ids["mcp_server"]),
                        MCPServerRow.owner_email == owner,
                    )
                ):
                    names[("mcp_server", server_id)] = f"MCP server {name}"
            if ids["channel_account"]:
                for account_id, name in await db.execute(
                    sa.select(ChannelAccountRow.account_id, ChannelAccountRow.display_name).where(
                        ChannelAccountRow.account_id.in_(ids["channel_account"]),
                        ChannelAccountRow.user_email == owner,
                    )
                ):
                    names[("channel_account", account_id)] = name
            grant_agents = {
                row.resource_id: row.resource_id.rsplit(":", 1)[-1]
                for row in ledger.values()
                if row.kind == "artifact_grant"
            }
            hook_agents = {
                row.resource_id: row.resource_id.rpartition("@")[2]
                for row in ledger.values()
                if row.kind == "hook_assignment"
            }
            own_agents = [row.resource_id for row in ledger.values() if row.kind == "agent"]
            agents = {
                agent.agent_id: agent
                for agent in await db.scalars(
                    sa.select(Agent).where(
                        Agent.owner_email == owner,
                        Agent.agent_id.in_(
                            {
                                *grant_agents.values(),
                                *hook_agents.values(),
                                *own_agents,
                                *filter(None, schedule_agents.values()),
                            }
                        ),
                    )
                )
            }

        def label(agent_id: str | None) -> str | None:
            return agent_label(agent_id, agents.get(agent_id)) if agent_id else None

        reader = LiveReader(self.factory, self.runtime.artifact_store, owner)
        for lineage in ids["rich_document"]:
            head = await reader.deliverable_head(lineage)
            if head is not None and (title := await document_title(head, reader.store)):
                names[("rich_document", lineage)] = title
        for row in ledger.values():
            if row.kind == "data_artifact" and (data := await reader.artifact(row.resource_id)):
                names[("data_artifact", row.resource_id)] = data.filename
        declared = {
            resource.key: getattr(resource, "title", None)
            for resource in (package.manifest.resources if package else [])
        }
        titles: dict[str, str] = {}
        for key, row in ledger.items():
            if row.kind == "artifact_grant":
                titles[key] = grant_title(label(grant_agents[row.resource_id]))
            elif row.kind == "hook_assignment":
                agent_id = hook_agents[row.resource_id]
                titles[key] = hook_title(
                    package.manifest if package else None,
                    row.resource_id.rpartition("@")[0],
                    label(agent_id) or agent_id,
                )
            elif row.kind == "agent" and (agent := agents.get(row.resource_id)):
                names[("agent", row.resource_id)] = agent.display_name or agent.name
                titles[key] = names[("agent", row.resource_id)]
            elif row.kind == "schedule" and (name := names.get(("schedule", row.resource_id))):
                agent_id = schedule_agents[row.resource_id]
                titles[key] = schedule_title(name, agent_id, label(agent_id))
            else:
                titles[key] = (
                    names.get((row.kind, row.resource_id))
                    or declared.get(key.split("[", 1)[0])
                    or key
                )
        return titles, {key for key, row in ledger.items() if (row.kind, row.resource_id) in names}

    # -- plans --------------------------------------------------------------------------

    async def _validated_config(
        self,
        package: LoadedPackage,
        raw: Any,
        owner: str,
        configuration: PackageConfigurationRow | None,
        agent_names: dict[str, str],
        project_id: str | None,
        setup_language: str | None = None,
    ) -> dict[str, Any]:
        schema = await self._config_schema(package, owner, configuration, setup_language)
        try:
            config, widgets = validate_config(schema, raw if raw is not None else {})
        except ConfigErrors as exc:
            raise PackageError(
                422,
                "invalid_config",
                "Check the setup choices and try again.",
                details={"errors": exc.errors},
            ) from exc
        errors: list[dict[str, str]] = []
        reader = LiveReader(self.factory, self.runtime.artifact_store, owner)
        for widget in widgets:
            problem = await self._widget_problem(widget, owner, reader, agent_names, project_id)
            if problem:
                errors.append({"path": widget.path, "message": problem})
        if configuration is not None:
            for path in create_only_paths(schema):
                if pointer_get(config, path) != pointer_get(configuration.config, path):
                    errors.append(
                        {"path": path, "message": "You can only set this during initial setup."}
                    )
        if errors:
            raise PackageError(
                422,
                "invalid_config",
                "Check the setup choices and try again.",
                details={"errors": errors},
            )
        return config

    async def _config_schema(
        self,
        package: LoadedPackage,
        owner: str,
        configuration: PackageConfigurationRow | None = None,
        setup_language: str | None = None,
    ) -> dict[str, Any]:
        """The package's form, with the language field when it has several catalogs.

        For a new setup the field defaults to the person's Cognis language when the
        package has it. An existing setup keeps its language; one that saved none keeps
        the one its documents are in (``setup_language``, see ``_setup_language``).
        """
        schema = requirements.with_field(package.manifest.config_schema, package.manifest)
        catalogs = await asyncio.to_thread(package_catalogs, package.manifest, package.files)
        if catalogs is None or not catalogs.offered:
            return schema
        if configuration is None:
            wanted = await person_language(self.factory, owner)
        else:
            stored = (configuration.config or {}).get(LANGUAGE_FIELD)
            wanted = stored if isinstance(stored, str) else setup_language
        return with_language_field(schema, catalogs, wanted)

    async def _integration_choices(
        self, owner: str, manifest: PackageManifest
    ) -> dict[str, list[PackageIntegrationChoice]]:
        """For each requirement, the owner's integrations the form can offer."""
        if not manifest.requires:
            return {}
        offers = await self.integration_offers(owner)
        return {
            name: [
                PackageIntegrationChoice(configuration_id=offer.configuration_id, title=offer.title)
                for offer in requirements.fitting(offers, name, requirement)
            ]
            for name, requirement in manifest.requires.items()
        }

    async def integration_offers(self, owner: str) -> list[requirements.Offer]:
        """The owner's integration setups that apps can use (``requirements.offers``)."""
        async with self.factory() as db:
            rows = list(
                await db.scalars(
                    sa.select(PackageConfigurationRow).where(
                        PackageConfigurationRow.owner_email == owner,
                        PackageConfigurationRow.project_id.is_(None),
                        PackageConfigurationRow.status != "removed",
                    )
                )
            )
        pinned = await self._pinned_packages(rows)
        async with self.factory() as db:
            return await requirements.offers(db, pinned)

    async def _widget_problem(
        self,
        found: WidgetValue,
        owner: str,
        reader: LiveReader,
        agent_names: dict[str, str],
        project_id: str | None,
    ) -> str | None:
        widget, value = found.widget, found.value
        if widget == "agent":
            async with self.factory() as db:
                agent = await db.get(Agent, value)
            if (
                agent is None
                or agent.owner_email != owner
                or agent.status != "active"
                or agent.agent_type != "primary"
                or agent.agent_id.startswith("system:")
            ):
                return "Choose one of your active agents."
            if project_id is not None:
                async with self.factory() as db:
                    usable = await agent_works_with_project(
                        db, agent=agent, user_email=owner, project_id=project_id
                    )
                if not usable:
                    message = "This agent is not assigned to the project."
                    raise PackageError(
                        422,
                        "agent_not_usable_in_project",
                        message,
                        details={"errors": [{"path": found.path, "message": message}]},
                    )
            # Reuse the validated agent for display copy. Planning does no extra lookup.
            if name := agent_label(value, agent):
                agent_names[value] = name
        elif widget == "agent_profile":
            if found.agent is None:
                return "Choose the agent first."
            async with self.factory() as db:
                agent = await db.get(Agent, found.agent)
            # Another person's agent is refused by its own field; say nothing about it here.
            if (
                agent is not None
                and agent.owner_email == owner
                and not agent_has_profile(agent, value)
            ):
                return (
                    f"{agent_label(found.agent, agent) or found.agent} has no usable profile "
                    f"named “{value}”. Choose another one, or leave it empty for the "
                    "agent’s own setting."
                )
        elif widget == "artifact":
            if await reader.artifact(value) is None:
                return "Choose one of your own documents."
        elif widget == requirements.WIDGET:
            # ``requirements.bind`` checks the choice against the owner's integrations.
            if project_id is not None:
                return "A project's app cannot use a personal connection yet."
        elif widget == "timezone":
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError):
                return "Choose a valid time zone."
        elif widget == "cron":
            from croniter import croniter

            if not croniter.is_valid(value):
                return "Enter a valid schedule."
        return None

    async def create_plan(
        self,
        owner: str,
        request: PackagePlanRequest,
        *,
        created_by_agent_id: str | None = None,
        creation_origin: str | None = None,
    ) -> PackagePlan:
        """Compute and persist a pending plan; changes nothing else.

        The plan is computed for its caller's provenance: only a caller that may
        grant approvals gets operations that restore them.
        """
        origin = caller_origin(created_by_agent_id, creation_origin)
        await self.recover(owner_email=owner)
        if (
            request.package_id not in await self.installed_bundled_packages()
            and request.configuration_id is None
            and not await self._instance_package_known(owner, request)
        ):
            # Indistinguishable from an unknown ID unless the caller can see the package.
            raise PackageError(404, "package_not_found", "This app is not available.")
        await self._check_project(owner, request)
        configuration = None
        ledger: dict[str, PackageLedgerRow] = {}
        if request.configuration_id:
            configuration = await self._configuration(owner, request.configuration_id)
            if configuration.package_id != request.package_id:
                raise PackageError(422, "invalid_request", "This setup belongs to a different app.")
            if configuration.status == "removed":
                raise PackageError(409, "configuration_removed", "This setup has been removed.")
            if configuration.claim_plan_id is not None:
                raise PackageError(
                    409,
                    "configuration_busy",
                    "Another change is in progress. Try again when it finishes.",
                )
            ledger = await self._ledger(configuration.configuration_id)
        if request.action == "adopt" and (configuration is not None or request.adopt is None):
            raise PackageError(
                422,
                "invalid_request",
                "To use existing data, start a new setup and choose what to keep.",
            )
        if request.action == "remove" and configuration is None:
            raise PackageError(422, "invalid_request", "Choose the setup you want to remove.")
        if request.trash_data and request.action != "remove":
            raise PackageError(
                422, "invalid_request", "Only removing an app can move its data to Trash."
            )
        if request.action != "adopt" and request.adopt is not None and request.adopt.inputs():
            raise PackageError(
                422,
                "invalid_request",
                "Only choose existing data when setting up the app to use it.",
            )
        plan_id = "pplan_" + uuid.uuid4().hex
        # A change to an existing app stays in the project it was set up in.
        project_id = configuration.project_id if configuration else request.project_id
        package, package_version, release, audience = await self._bind_release(
            owner, request.package_id, request.action, configuration, project_id
        )
        try:
            inputs = request.adopt.inputs() if request.adopt else {}
        except ValueError as exc:
            raise PackageError(
                422, "invalid_request", "Choose a single item for each requested input."
            ) from exc
        setup_language = None
        if configuration is not None and request.action != "remove":
            catalogs = await asyncio.to_thread(package_catalogs, package.manifest, package.files)
            if catalogs is not None and catalogs.offered:
                setup_language = await self._setup_language(configuration, ledger, catalogs)
        pending: list[str] = []
        if configuration is not None and configuration.status == "needs_attention":
            async with self.factory() as db:
                pending = (await pending_updates(db, owner, [configuration.configuration_id])).get(
                    configuration.configuration_id, []
                )
        adopt_in_place = False
        if package.manifest.adopted and request.action != "remove":
            async with self.factory() as db:
                refusal = (
                    await adoption_refusal(
                        db,
                        owner=owner,
                        package_id=request.package_id,
                        version=package_version,
                        audience_id=audience.audience_id if audience else None,
                        agent_id=created_by_agent_id,
                    )
                    if release is not None
                    else "not_personal"
                )
            if refusal == "agent_not_owners":
                raise PackageError(403, "forbidden", REFUSALS[refusal])
            if refusal is not None:
                raise PackageError(422, "adopt_unsupported", REFUSALS[refusal])
            adopt_in_place = True
        planner = Planner(
            session_factory=self.factory,
            artifact_store=self.runtime.artifact_store,
            package=package,
            context=PlanContext(
                owner_email=owner,
                plan_id=plan_id,
                action=request.action,
                configuration=configuration,
                ledger=ledger,
                adopt_inputs=inputs,
                select=request.adopt.select if request.adopt else {},
                creation_origin=origin,
                project_id=project_id,
                release_executable=release.executable if release is not None else None,
                setup_language=setup_language,
                adopt_in_place=adopt_in_place,
                trash_data=request.trash_data,
                pending_resources=frozenset(pending),
                sign_in=self.sign_in(),
                integration_offers=(
                    tuple(await self.integration_offers(owner))
                    if package.manifest.requires and project_id is None
                    else ()
                ),
            ),
            lifecycle=self.runtime.content_lifecycle,
            memory=self.runtime.memory,
        )
        try:
            config, operations = await self._planned(
                planner, package, request, owner, configuration
            )
        except LiveReadError as exc:
            raise read_failure(
                exc, f"{package.manifest.name}: ", adopting=request.action == "adopt"
            ) from exc
        plan_hash = canonical_hash(
            {
                "package_version": package_version,
                "config": config,
                "operations": operations,
                # Only a project plan names it, so other plans keep their hashes.
                **({"project_id": project_id} if project_id else {}),
                # Only an instance release has a digest; bundled hashes are unchanged.
                **({"release_digest": release.release_digest} if release else {}),
            }
        )
        now = _now()
        row = PackagePlanRow(
            plan_id=plan_id,
            owner_email=owner,
            package_id=package.manifest.id,
            package_version=package_version,
            configuration_id=configuration.configuration_id if configuration else None,
            project_id=project_id,
            release_digest=release.release_digest if release else None,
            audience_id=audience.audience_id if audience else None,
            audience_version=audience.version if audience else None,
            config_picks=sorted(planner.picked) if planner.context.published else None,
            action=request.action,
            config=config,
            operations=operations,
            warnings=planner.warnings,
            plan_hash=plan_hash,
            status="pending",
            operation_results=None,
            created_by_agent_id=created_by_agent_id,
            creation_origin=origin,
            created_at=now,
            expires_at=now + PLAN_TTL,
        )
        async with self.factory() as db:
            db.add(row)
            await db.commit()
        return self._plan_model(row)

    async def _planned(
        self,
        planner: Planner,
        package: LoadedPackage,
        request: PackagePlanRequest,
        owner: str,
        configuration: PackageConfigurationRow | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if request.action == "remove":
            assert configuration is not None
            return dict(configuration.config), await planner.remove()
        raw = request.config
        if request.action == "adopt":
            derived = await planner.discover()
            primary = self._primary_identity(package, planner.inputs)
            if primary and await self._claimed(owner, package.manifest.id, primary):
                raise PackageError(409, "adopt_conflict", "Another setup already manages this.")
            raw = raw if raw is not None else derived
        elif raw is None and configuration is not None:
            raw = configuration.config
        config = await self._validated_config(
            package,
            raw,
            owner,
            configuration,
            planner.agent_names,
            configuration.project_id if configuration else request.project_id,
            planner.context.setup_language,
        )
        picked = (
            await self._picks(package, request, configuration) if planner.context.published else ()
        )
        return config, await planner.plan(config, picked)

    async def _picks(
        self,
        package: LoadedPackage,
        request: PackagePlanRequest,
        configuration: PackageConfigurationRow | None,
    ) -> set[str]:
        """The documents the person picked in the form's document fields.

        A value counts when this request submits it in such a field, or when the setup
        recorded it as picked before. A field that became a document field in a later
        release is not a pick until the person submits it (literal IDs in defaults are
        refused when the release is validated).
        """
        found = set(widget_values(package.manifest.config_schema, request.config or {}, "artifact"))
        if configuration is not None:
            recorded = configuration.picks
            if recorded is None:
                # Setups made before picks were recorded (Cognis 0.24), when a published
                # app could not adopt: their document fields came from the person's
                # requests. Remove once 0.24 setups are no longer supported.
                pinned = (await self._pinned_packages([configuration]))[0][1]
                recorded = (
                    widget_values(pinned.manifest.config_schema, configuration.config, "artifact")
                    if pinned is not None
                    else []
                )
            found |= set(recorded)
        return found

    async def _instance_package_known(self, owner: str, request: PackagePlanRequest) -> bool:
        """Whether the caller can tell this instance package exists.

        A release visible to them, or an audience that covers them (a project audience
        only in the plan's project).
        """
        async with self.factory() as db:
            rows = list(
                await db.scalars(
                    sa.select(PackageVersionRow).where(
                        PackageVersionRow.package_id == request.package_id,
                        PackageVersionRow.source.in_(RELEASE_SOURCES),
                    )
                )
            )
            if not rows:
                return False
            for row in rows:
                if await release_visible_to(db, row, "user", owner):
                    return True
            return bool(
                await covering_audiences(
                    db, request.package_id, owner, request.project_id, executable=False
                )
            )

    async def _check_project(self, owner: str, request: PackagePlanRequest) -> None:
        """A plan's project is for new setups only, and the owner must be able to work in it."""
        if request.project_id is None:
            return
        if request.configuration_id or request.action == "remove":
            raise PackageError(
                422,
                "invalid_request",
                "A project can only be chosen when setting up a new app.",
            )
        await self._require_project_member(owner, request.project_id)

    async def _require_project_agents(
        self, owner: str, plan: PackagePlanRow, project_id: str
    ) -> None:
        """The agents a project plan runs must still work with the project.

        Agent assignments can change between review and apply, and an agent only a schedule
        or document names (no grant) has no other fence.
        """
        agents = {
            agent
            for op in plan.operations
            if op["action"] not in {"delete", "noop", "kept", "trash"}
            for agent in (
                op["payload"].get("agent_id"),
                op["payload"].get("execution_agent"),
            )
            if isinstance(agent, str)
        }
        async with self.factory() as db:
            for agent_id in sorted(agents):
                agent = await db.get(Agent, agent_id)
                if agent is None or not await agent_works_with_project(
                    db, agent=agent, user_email=owner, project_id=project_id
                ):
                    message = "This agent is not assigned to the project."
                    raise PackageError(
                        422,
                        "agent_not_usable_in_project",
                        message,
                        details={"errors": [{"path": f"/agents/{agent_id}", "message": message}]},
                    )

    async def _require_project_member(self, owner: str, project_id: str) -> None:
        async with self.factory() as db:
            _project, resolution = await resolve_project_role_by_id(db, project_id, owner)
        if resolution.role is None:
            raise PackageError(404, "project_not_found", "This project could not be found.")
        if not role_satisfies(resolution.role, "use"):
            raise PackageError(
                403, "project_forbidden", "You need to be a member to set up an app here."
            )

    @staticmethod
    def _primary_key(package: LoadedPackage) -> str | None:
        for resource in package.manifest.resources:
            if isinstance(resource, DuckDBArtifactSpec) and resource.adopt_input:
                return resource.key
        return None

    def _primary_identity(self, package: LoadedPackage, inputs: dict[str, str]) -> str | None:
        key = self._primary_key(package)
        if key is None:
            return None
        spec = package.manifest.resource(key)
        return inputs.get(spec.adopt_input)

    async def _claimed(self, owner: str, package_id: str, identity: str) -> bool:
        async with self.factory() as db:
            return await db.get(PackageClaimRow, (owner, package_id, identity)) is not None

    def _plan_model(self, row: PackagePlanRow) -> PackagePlan:
        status = row.status
        if status == "pending" and _aware(row.expires_at) <= _now():
            status = "expired"
        return PackagePlan(
            plan_id=row.plan_id,
            package_id=row.package_id,
            package_version=row.package_version,
            configuration_id=row.configuration_id,
            project_id=row.project_id,
            action=row.action,
            config=row.config,
            operations=row.operations,
            plan_hash=row.plan_hash,
            status=status,
            created_by_agent_id=row.created_by_agent_id,
            applied_by_agent_id=row.applied_by_agent_id,
            created_at=row.created_at,
            expires_at=row.expires_at,
            warnings=list(row.warnings or []),
            operation_results=[
                PackageOperationResult.model_validate(item)
                for item in row.operation_results or []
                if item
            ],
        )

    async def _owned_plan(self, owner: str, plan_id: str) -> PackagePlanRow:
        async with self.factory() as db:
            row: PackagePlanRow | None = await db.get(PackagePlanRow, plan_id)
        if row is None or row.owner_email != owner:
            raise PackageError(404, "plan_not_found", "These proposed changes could not be found.")
        return row

    async def get_plan(self, owner: str, plan_id: str) -> PackagePlan:
        """One of the caller's plans."""
        await self.recover(owner_email=owner)
        return self._plan_model(await self._owned_plan(owner, plan_id))

    async def discard_plan(self, owner: str, plan_id: str) -> PackagePlan:
        """Mark a pending plan discarded, or expired when it had already run out.

        An expired plan ends as ``expired``, as at apply, so the caller sees that
        the review had lapsed rather than that they cancelled it.
        """
        plan = await self._owned_plan(owner, plan_id)
        lapsed = plan.status == "pending" and _aware(plan.expires_at) <= _now()
        async with self.factory() as db:
            result = await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == plan_id, PackagePlanRow.status == "pending")
                .values(status="expired" if lapsed else "discarded")
            )
            await db.commit()
        if not result.rowcount:
            raise PackageError(409, "plan_not_pending", "These changes can no longer be discarded.")
        return self._plan_model(await self._owned_plan(owner, plan_id))

    async def set_status_line(
        self, owner: str, configuration_id: str, text: str, tone: PackageStatusTone = "neutral"
    ) -> PackageStatusLine:
        """Publish the setup's one status line for the dashboard.

        It is state like data, not a change of the app: the setup's ``updated_at`` and
        ledger stay as they are. Only the owner may set it.
        """
        line = " ".join(text.split())
        if not 1 <= len(line) <= STATUS_LINE_MAX_CHARS or "<" in line or ">" in line:
            raise PackageError(
                422,
                "invalid_status_line",
                f"A status line is plain text of 1 to {STATUS_LINE_MAX_CHARS} characters.",
            )
        row = await self._configuration(owner, configuration_id)
        if row.status == "removed":
            raise PackageError(404, "configuration_not_found", "This setup could not be found.")
        stored = stored_status_line(line, tone, _now())
        async with self.factory() as db:
            await db.execute(
                sa.update(PackageConfigurationRow)
                .where(PackageConfigurationRow.configuration_id == configuration_id)
                .values(status_line=stored)
            )
            await db.commit()
        saved = fresh_status_line(stored)
        assert saved is not None
        return saved

    async def run_checks(self, owner: str, configuration_id: str) -> list[CheckResult]:
        """Run the system checks of one of the owner's integration setups now."""
        row = await self._configuration(owner, configuration_id)
        package = (await self._pinned_packages([row]))[0][1]
        if row.status == "removed" or package is None:
            raise PackageError(404, "configuration_not_found", "This setup could not be found.")
        if package.manifest.integration is None:
            raise PackageError(
                422, "not_an_integration", "Only a connection's setup has checks to run."
            )
        return await run_integration_checks(
            self.runtime, row, package, await self._ledger(configuration_id)
        )

    # -- apply --------------------------------------------------------------------------

    async def apply_plan(
        self,
        owner: str,
        plan_id: str,
        plan_hash: str,
        *,
        agent_id: str | None = None,
        creation_origin: str | None = None,
        person_approved: bool = False,
    ) -> PackagePlanResult:
        """Apply one of the owner's pending plans, as the person or as an agent.

        ``plan_hash`` names the exact plan the caller saw. A plan computed for a
        caller of the other kind (one that may grant approvals, or one that may
        not) is stale for this caller: nothing is written. An agent applies a plan
        that creates or changes agents (``plan_changes_agents``) only with
        ``person_approved``: a person approved this very call.
        """
        origin = caller_origin(agent_id, creation_origin)
        # Refusals come before recovery, which can write (another plan's lease).
        plan = await self._owned_plan(owner, plan_id)
        # A plan a newer replica made can name kinds this one cannot apply: refused
        # before the claim, so nothing is committed.
        refuse_unknown_operations(plan.operations)
        planned = plan.creation_origin or OWNER_CONFIGURED
        if (planned in GRANTING_ORIGINS) != (origin in GRANTING_ORIGINS):
            raise PackageError(
                409,
                "plan_stale",
                "Schedule approvals work differently here. Review the changes again here before continuing.",
            )
        if plan.plan_hash != plan_hash:
            raise PackageError(
                409, "plan_stale", "These are not the changes you reviewed. Review them again."
            )
        if agent_id is not None and not person_approved:
            async with self.factory() as db:
                assignments, definitions = await planned_hook_changes(db, owner, plan)
            changes_agents = plan_changes_agents(
                plan.operations, agent_id, assignments=assignments, definitions=definitions
            )
        else:
            changes_agents = False
        if changes_agents:
            raise _person_required(plan)
        blocked = [op for op in plan.operations if op.get("blocked")]
        runnable = [
            op
            for op in plan.operations
            if op["action"] not in {"noop", "kept", "delete"} and not op.get("blocked")
        ]
        if any(not op["blocked"].get("pending") for op in blocked) or (blocked and not runnable):
            # The plan's binding check found a document that would fail on the data as
            # this plan leaves it (``Planner._check_bindings``): nothing is applied. One
            # an incomplete setup already waits for is left waiting while the rest
            # applies, unless nothing else would.
            raise PackageError(
                409,
                "plan_blocked",
                f"{blocked[0]['title']} would not work with your data after this update, "
                "so nothing was changed. Wait for a fixed version of the app.",
                details={
                    "blocked": [
                        {"resource_key": op["resource_key"], **op["blocked"]} for op in blocked
                    ]
                },
            )
        if agent_id is not None and adopts_in_place(plan.operations):
            # Only the owner, or one of the owner's own agents, adopts their objects; the
            # claim checks this again with the release rules under the package fence.
            async with self.factory() as db:
                agent = await db.get(Agent, agent_id)
            if agent is None or agent.owner_email != owner:
                raise PackageError(403, "forbidden", REFUSALS["agent_not_owners"])
        if plan.project_id is not None:
            # The owner's role can change between review and apply.
            await self._require_project_member(owner, plan.project_id)
            await self._require_project_agents(owner, plan, plan.project_id)
        await self.recover(owner_email=owner)
        plan = await self._owned_plan(owner, plan_id)
        package, package_version = await self._plan_package(plan)
        token = secrets.token_hex(32)
        configuration_id, ledger_version, running = await self._claim(
            plan,
            plan_hash,
            token,
            package,
            applied_by_agent_id=agent_id,
            judge_for=agent_id if agent_id is not None and not person_approved else None,
        )
        if running:
            try:
                running = await self._drain_tasks(plan)
            except BaseException:
                await self._release(plan, token, configuration_id, "pending")
                raise
            if running:
                # Nothing was applied: the plan stays pending for another try.
                await self._release(plan, token, configuration_id, "pending")
                raise PackageError(
                    409,
                    "tasks_running",
                    f"{running} task(s) started by this app are still running. "
                    "Try again when they finish.",
                    details={"count": running},
                )
        applier = Applier(
            runtime=self.runtime,
            plan=plan,
            configuration_id=configuration_id,
            claim_token=token,
            primary_key=self._primary_key(package),
            agent_id=agent_id,
            creation_origin=origin,
            # Picks count only in the document fields of the reviewed config. A bundled app
            # records none: every document field of its config is the person's (checked as
            # theirs when planned). A published plan without a record picked nothing.
            picked=frozenset(
                set(
                    widget_values(package.manifest.config_schema, plan.config, "artifact")
                    if package.source == "bundled"
                    else plan.config_picks or ()
                )
                & set(widget_values(package.manifest.config_schema, plan.config, "artifact"))
            ),
            package_files=package.files,
            # The claim rechecked that the release may adopt in place (``_check_adoption``).
            in_place=adopts_in_place(plan.operations),
            adopted={spec.key: (spec.kind, spec.adopt) for spec in package.manifest.adopted},
        )
        try:
            stale = await applier.stale_operations(ledger_version)
        except OutOfScope as exc:
            await self._release(plan, token, configuration_id, "failed")
            raise PackageError(422, exc.code, exc.message) from exc
        except BaseException:
            # Nothing was applied: never leave the claim to the lease.
            await self._release(plan, token, configuration_id, "failed")
            raise
        if stale:
            await self._release(plan, token, configuration_id, "stale")
            raise PackageError(
                409,
                "plan_stale",
                "Something changed since your review. Review the changes again before continuing.",
                details={"operations": stale},
            )
        try:
            await applier.run()
        except ApplyFenced:
            logger.warning("package apply fenced", extra={"extra_data": {"plan_id": plan_id}})
        except IncompleteApply as exc:
            await self._incomplete(plan, token, configuration_id, applier, exc.failed)
        except Exception as exc:
            index = next(
                (
                    position
                    for position, item in enumerate(applier.results)
                    if item.get("status") == "running"
                ),
                None,
            )
            code, message = failure_text(exc)
            logger.warning(
                "package apply failed",
                extra={
                    "extra_data": {
                        "plan_id": plan_id,
                        "operation": index,
                        "error_code": code,
                        "error_type": type(exc).__name__,
                    }
                },
            )
            await self._fail(plan, token, configuration_id, applier, index, code, message)
        else:
            await self._succeed(plan, token, configuration_id, package_version)
        return await self._result(plan_id)

    async def _claim(
        self,
        plan: PackagePlanRow,
        plan_hash: str,
        token: str,
        package: LoadedPackage,
        *,
        applied_by_agent_id: str | None,
        judge_for: str | None = None,
    ) -> tuple[str, int, int]:
        """Claim the plan and its configuration; also count the setup's running work.

        The claim fences new fires of the setup's schedules (``admit_package_fire``),
        so the count can only go down while the caller waits for it. ``judge_for`` is
        the agent applying without a person: the claim judges the plan for it again
        (``plan_changes_agents``), as the setups and hooks are now.
        """
        now = _now()
        async with self.factory() as db:
            # The fence first: it orders this claim against lifecycle changes of the
            # package and against fire admission of the configuration's schedules.
            await lock_package(db, plan.package_id)
            current = await db.get(PackagePlanRow, plan.plan_id)
            assert current is not None
            if current.status == "pending" and _aware(current.expires_at) <= now:
                current.status = "expired"
                await db.commit()
                raise PackageError(
                    409, "plan_not_pending", "This review expired. Start a new review."
                )
            if current.status != "pending":
                raise PackageError(
                    409, "plan_not_pending", "These changes are no longer waiting for approval."
                )
            if current.plan_hash != plan_hash:
                raise PackageError(
                    409, "plan_stale", "These are not the changes you reviewed. Review them again."
                )
            if current.project_id is not None:
                # Every project plan, removal included, needs the owner's membership at
                # claim. Grant changes lock the project row: fence, then project.
                await lock_project(db, current.project_id)
                _project, resolution = await resolve_project_role_by_id(
                    db, current.project_id, current.owner_email
                )
                if not role_satisfies(resolution.role, "use"):
                    raise PackageError(
                        409,
                        "plan_stale",
                        "Something changed since your review. Review the changes again before continuing.",
                    )
            await self._check_release_binding(db, current)
            await self._check_adoption(db, current, applied_by_agent_id)
            if judge_for is not None:
                # Under the fence, other setups of the package hold their releases; a
                # hook turned on since the first judgement counts too.
                assignments, definitions = await planned_hook_changes(
                    db, current.owner_email, current
                )
                if plan_changes_agents(
                    list(current.operations or []),
                    judge_for,
                    assignments=assignments,
                    definitions=definitions,
                ):
                    raise _person_required(current)
            running = await self._running_tasks(db, current)
            claimed = await db.execute(
                sa.update(PackagePlanRow)
                .where(
                    PackagePlanRow.plan_id == plan.plan_id,
                    PackagePlanRow.status == "pending",
                    PackagePlanRow.plan_hash == plan_hash,
                )
                .values(
                    status="applying",
                    claim_token=token,
                    claim_owner=self.runtime.controller_owner_id,
                    claimed_at=now,
                    operation_results=[],
                    applied_by_agent_id=applied_by_agent_id,
                )
                .execution_options(synchronize_session=False)
            )
            if claimed.rowcount != 1:
                await db.rollback()
                raise PackageError(
                    409, "plan_not_pending", "These changes are already in progress."
                )
            if plan.configuration_id:
                taken = await db.execute(
                    sa.update(PackageConfigurationRow)
                    .where(
                        PackageConfigurationRow.configuration_id == plan.configuration_id,
                        PackageConfigurationRow.claim_plan_id.is_(None),
                        PackageConfigurationRow.status != "removed",
                    )
                    .values(claim_plan_id=plan.plan_id)
                    .execution_options(synchronize_session=False)
                )
                if taken.rowcount != 1:
                    await db.rollback()
                    raise PackageError(
                        409,
                        "configuration_busy",
                        "Another change is in progress. Try again when it finishes.",
                    )
                configuration = await db.get(PackageConfigurationRow, plan.configuration_id)
                assert configuration is not None
                ledger_version = configuration.ledger_version
                configuration_id = plan.configuration_id
            else:
                configuration_id = "pcfg_" + plan.plan_id.removeprefix("pplan_")
                primary_key = self._primary_key(package)
                identity = f"new:{configuration_id}"
                if plan.action == "adopt" and primary_key is not None:
                    op = next(
                        item for item in plan.operations if item["resource_key"] == primary_key
                    )
                    identity = op["resource_id"]
                db.add(
                    PackageConfigurationRow(
                        configuration_id=configuration_id,
                        package_id=plan.package_id,
                        package_version=plan.package_version,
                        owner_email=plan.owner_email,
                        project_id=plan.project_id,
                        title=package.manifest.name,
                        config=plan.config,
                        picks=plan.config_picks,
                        status="active",
                        status_detail=None,
                        claim_plan_id=plan.plan_id,
                        ledger_version=0,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await db.flush()
                db.add(
                    PackageClaimRow(
                        owner_email=plan.owner_email,
                        package_id=plan.package_id,
                        primary_identity=identity,
                        configuration_id=configuration_id,
                        created_at=now,
                    )
                )
                await db.execute(
                    sa.update(PackagePlanRow)
                    .where(PackagePlanRow.plan_id == plan.plan_id)
                    .values(configuration_id=configuration_id)
                    .execution_options(synchronize_session=False)
                )
                ledger_version = 0
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise PackageError(
                    409, "adopt_conflict", "Another setup already manages this."
                ) from exc
        return configuration_id, ledger_version, running

    async def _drain_tasks(self, plan: PackagePlanRow) -> int:
        """Wait, bounded by ``TASK_DRAIN_WAIT``, until the setup's running work ends.

        Runs while holding the claim and outside any transaction; returns what still
        runs at the deadline (0 when the apply may go on).
        """
        deadline = _now() + TASK_DRAIN_WAIT
        while True:
            await asyncio.sleep(TASK_DRAIN_POLL_SECONDS)
            async with self.factory() as db:
                current = await db.get(PackagePlanRow, plan.plan_id)
                assert current is not None
                running = await self._running_tasks(db, current)
            if not running or _now() >= deadline:
                return running

    @staticmethod
    async def _check_release_binding(db: Any, plan: PackagePlanRow) -> None:
        """Recheck an instance plan's release and covering audience under the fence (B6).

        The release must still be the reviewed one and not withdrawn; a non-remove
        plan's audience must still exist with the reviewed version and still cover
        the owner. Otherwise the plan is stale and nothing is written.
        """
        if plan.release_digest is None:
            return
        stale = PackageError(
            409,
            "plan_stale",
            "Something changed since your review. Review the changes again before continuing.",
        )
        release = await db.get(PackageVersionRow, (plan.package_id, plan.package_version))
        if release is None or release.release_digest != plan.release_digest:
            raise stale
        if plan.action == "remove":
            return
        if release.withdrawn_at is not None:
            raise stale
        audience = await db.get(PackageAudienceRow, plan.audience_id)
        if (
            audience is None
            or audience.removed_at is not None
            or audience.version != plan.audience_version
        ):
            raise stale
        covering = await covering_audiences(
            db,
            plan.package_id,
            plan.owner_email,
            plan.project_id,
            executable=release.executable,
        )
        if audience.audience_id not in {row.audience_id for row in covering}:
            raise stale

    @staticmethod
    async def _check_adoption(db: Any, plan: PackagePlanRow, agent_id: str | None) -> None:
        """Recheck under the package fence that a plan adopting objects in place still may.

        The release must still be owner-only and the owner's own, and the caller the
        owner or the owner's own agent (``adoption.adoption_refusal``); each object is
        checked again when it is recorded. Removal never adopts and is never refused.
        """
        if plan.action == "remove" or not adopts_in_place(plan.operations):
            return
        refusal = (
            await adoption_refusal(
                db,
                owner=plan.owner_email,
                package_id=plan.package_id,
                version=plan.package_version,
                audience_id=plan.audience_id,
                agent_id=agent_id,
            )
            if plan.release_digest is not None
            else "not_personal"
        )
        if refusal == "agent_not_owners":
            raise PackageError(403, "forbidden", REFUSALS[refusal])
        if refusal is not None:
            raise PackageError(409, "plan_stale", REFUSALS[refusal])

    @staticmethod
    async def _running_tasks(db: Any, plan: PackagePlanRow) -> int:
        """Count work started from the setup's schedules that an upgrade or remove waits for.

        Counts unfinished scheduler tasks of the ledger's schedules and their claimed
        fires; fire admission reserves a fire under the same package fence. Rich action
        tasks are not counted: they use the release current when they start.
        """
        if plan.configuration_id is None:
            return 0
        configuration = await db.get(PackageConfigurationRow, plan.configuration_id)
        if configuration is None:
            return 0
        if plan.action != "remove" and plan.package_version == configuration.package_version:
            return 0
        # A schedule the setup adopted in place runs on as before: the plan never changes
        # it, so its work does not hold the plan back.
        schedule_ids = [
            resource_id
            for resource_id, detail in await db.execute(
                sa.select(PackageLedgerRow.resource_id, PackageLedgerRow.detail).where(
                    PackageLedgerRow.configuration_id == plan.configuration_id,
                    PackageLedgerRow.kind == "schedule",
                )
            )
            if not in_place(detail)
        ]
        if not schedule_ids:
            return 0
        # One statement, so one snapshot: a claimed fire that turns into its task
        # between two separate counts would otherwise be missed by both.
        tasks = (
            sa.select(sa.func.count())
            .where(
                Task.source_type == "scheduler",
                Task.source_ref.in_(schedule_ids),
                Task.status.not_in(("completed", "failed", "cancelled")),
            )
            .scalar_subquery()
        )
        # A claimed fire is work in flight only while a controller holds its schedule's
        # lease (it renews it until the fire is dispatched). A fire whose controller
        # stopped keeps the claimed row until the scheduler picks it up again; it does
        # not hold the plan back.
        fires = (
            sa.select(sa.func.count())
            .where(
                ScheduleFireRow.schedule_id.in_(schedule_ids),
                ScheduleFireRow.status == "claimed",
                sa.exists().where(
                    CoordinationLeaseRow.resource_key
                    == sa.literal(schedule_lease_key("")) + ScheduleFireRow.schedule_id,
                    CoordinationLeaseRow.lease_expires_at > database_now_expression(db),
                ),
            )
            .scalar_subquery()
        )
        return int(await db.scalar(sa.select(tasks + fires)) or 0)

    async def _release(
        self, plan: PackagePlanRow, token: str, configuration_id: str, status: str
    ) -> None:
        """Give up a claim before anything was applied: the plan ends as ``status``.

        Nobody applied it, so it records no applying agent either.
        """
        async with self.factory() as db:
            released = await db.execute(
                sa.update(PackagePlanRow)
                .where(
                    PackagePlanRow.plan_id == plan.plan_id,
                    PackagePlanRow.status == "applying",
                    PackagePlanRow.claim_token == token,
                )
                .values(status=status, claim_token=None, applied_by_agent_id=None)
                .execution_options(synchronize_session=False)
            )
            if released.rowcount != 1:
                return
            configuration = await db.get(
                PackageConfigurationRow, configuration_id, with_for_update=True
            )
            if configuration is not None:
                if plan.configuration_id is None:
                    # A new configuration that never applied anything is not kept.
                    await db.execute(
                        sa.delete(PackageClaimRow).where(
                            PackageClaimRow.configuration_id == configuration_id
                        )
                    )
                    await db.delete(configuration)
                    await db.execute(
                        sa.update(PackagePlanRow)
                        .where(PackagePlanRow.plan_id == plan.plan_id)
                        .values(configuration_id=None)
                        .execution_options(synchronize_session=False)
                    )
                elif configuration.claim_plan_id == plan.plan_id:
                    configuration.claim_plan_id = None
            await db.commit()

    async def _fail(
        self,
        plan: PackagePlanRow,
        token: str,
        configuration_id: str,
        applier: Applier,
        index: int | None,
        code: str,
        message: str,
    ) -> None:
        try:
            await applier.settle((index, code, message) if index is not None else None)
        except ApplyFenced:
            return
        async with self.factory() as db:
            if not await self._settle(db, plan.plan_id, token, status="failed"):
                return
            configuration = await db.get(
                PackageConfigurationRow, configuration_id, with_for_update=True
            )
            if configuration is not None:
                configuration.status = "needs_attention"
                configuration.status_detail = message
                configuration.claim_plan_id = None
                configuration.updated_at = _now()
            await db.commit()

    async def _incomplete(
        self,
        plan: PackagePlanRow,
        token: str,
        configuration_id: str,
        applier: Applier,
        failed: list[int],
    ) -> None:
        """End a plan that applied everything but the updates in ``failed`` (``Applier.run``).

        What applied is the setup's now: its ledger says so, and the saved settings are
        the reviewed ones the applied resources were made from. The setup stays on its
        version until a later plan applies the rest, which is all such a plan then holds.
        """
        changes = [op for op in applier.operations if op["action"] not in {"noop", "kept"}]
        applied = sum(1 for op in changes if applier.results[op["index"]].get("status") == "done")
        first = applier.operations[failed[0]]
        name = "The app's document" if adopted_write(first) else f"“{first['title']}”"
        async with self.factory() as db:
            if not await self._settle(db, plan.plan_id, token, status="failed"):
                return
            configuration = await db.get(
                PackageConfigurationRow, configuration_id, with_for_update=True
            )
            assert configuration is not None
            change = (
                f"The update to version {plan.package_version} is incomplete"
                if plan.package_version != configuration.package_version
                else "The change is incomplete"
            )
            configuration.status = "needs_attention"
            configuration.status_detail = (
                f"{change}: {applied} of {len(changes)} changes applied. {name} did not "
                f"update: {applier.results[failed[0]].get('error')} The setup stays on "
                f"version {configuration.package_version} until the rest applies."
            )[:1000]
            configuration.config = plan.config
            if plan.config_picks is not None:
                configuration.picks = plan.config_picks
            configuration.claim_plan_id = None
            configuration.updated_at = _now()
            await db.commit()

    async def _succeed(
        self, plan: PackagePlanRow, token: str, configuration_id: str, version: str
    ) -> None:
        async with self.factory() as db:
            if not await self._settle(db, plan.plan_id, token, status="applied"):
                return
            configuration = await db.get(
                PackageConfigurationRow, configuration_id, with_for_update=True
            )
            assert configuration is not None
            configuration.claim_plan_id = None
            configuration.updated_at = _now()
            configuration.status_detail = None
            resolved = False
            if plan.action == "remove":
                configuration.status = "removed"
                await db.execute(
                    sa.delete(PackageClaimRow).where(
                        PackageClaimRow.configuration_id == configuration_id
                    )
                )
                resolved = await resolve_check_notices(
                    db, configuration.owner_email, configuration_id
                )
            else:
                configuration.status = "active"
                configuration.config = plan.config
                if plan.config_picks is not None:
                    configuration.picks = plan.config_picks
                configuration.package_version = version
            owner = configuration.owner_email
            await db.commit()
        if resolved and self.runtime.inbox is not None:
            await self.runtime.inbox.notify_changed(owner)

    @staticmethod
    async def _settle(db: Any, plan_id: str, token: str, *, status: str) -> bool:
        """End a claim this worker still holds; False when recovery took it first."""
        settled = await db.execute(
            sa.update(PackagePlanRow)
            .where(
                PackagePlanRow.plan_id == plan_id,
                PackagePlanRow.status == "applying",
                PackagePlanRow.claim_token == token,
            )
            .values(status=status, claim_token=None)
            .execution_options(synchronize_session=False)
        )
        return bool(settled.rowcount == 1)

    async def _result(self, plan_id: str) -> PackagePlanResult:
        async with self.factory() as db:
            row = await db.get(PackagePlanRow, plan_id)
        assert row is not None
        return PackagePlanResult(
            plan_id=row.plan_id,
            status=row.status,
            configuration_id=row.configuration_id,
            applied_by_agent_id=row.applied_by_agent_id,
            operation_results=[
                PackageOperationResult.model_validate(item)
                for item in row.operation_results or []
                if item
            ],
        )

    # -- recovery -----------------------------------------------------------------------

    async def recover(
        self, *, owner_email: str | None = None, dead_owners: set[str] | None = None
    ) -> int:
        """Interrupt plans whose apply lease expired, or whose controller is gone.

        Recovery takes the claim over, which fences the lost worker, records what its
        unfinished operation committed (:meth:`Applier.settle`), then marks the plan
        interrupted and the configuration as needing attention. Nothing is resumed or
        replayed. A recovery that fails keeps the claim until its own lease expires.
        """
        cutoff = _now() - APPLY_LEASE
        async with self.factory() as db:
            query = sa.select(PackagePlanRow).where(PackagePlanRow.status == "applying")
            if owner_email is not None:
                query = query.where(PackagePlanRow.owner_email == owner_email)
            rows = list(await db.scalars(query))
        recovered = 0
        for row in rows:
            expired = row.claimed_at is None or _aware(row.claimed_at) < cutoff
            dead = dead_owners is not None and row.claim_owner in dead_owners
            if not (expired or dead):
                continue
            if unknown_operation_kinds(row.operations):
                # This replica could not record what those operations did: a replica
                # that knows them takes the plan over.
                logger.warning(
                    "package plan recovery left to a newer replica",
                    extra={"extra_data": {"plan_id": row.plan_id}},
                )
                continue
            token = secrets.token_hex(32)
            if not await self._take_over(row, token, None if dead else cutoff):
                continue
            try:
                recovered += await self._interrupt(row, token)
            except Exception as exc:
                # One plan's recovery must not block the owner's others; it is retried.
                logger.warning(
                    "package plan recovery failed",
                    extra={
                        "extra_data": {"plan_id": row.plan_id, "error_type": type(exc).__name__}
                    },
                )
        if recovered:
            logger.warning("package plans interrupted", extra={"extra_data": {"count": recovered}})
        return recovered

    async def _take_over(self, row: PackagePlanRow, token: str, cutoff: datetime | None) -> bool:
        """Take a lost worker's claim, conditional on the claim as observed.

        A worker whose fence wrote after that read (renewing ``claimed_at``) keeps
        its claim. The write waits for a worker transaction holding the plan row, and
        after it commits no write of the old worker can.
        """
        condition = [
            PackagePlanRow.plan_id == row.plan_id,
            PackagePlanRow.status == "applying",
            PackagePlanRow.claim_token == row.claim_token,
        ]
        if cutoff is not None:
            condition.append(
                sa.or_(PackagePlanRow.claimed_at.is_(None), PackagePlanRow.claimed_at < cutoff)
            )
        async with self.factory() as db:
            taken = await db.execute(
                sa.update(PackagePlanRow)
                .where(*condition)
                .values(
                    claim_token=token,
                    claimed_at=_now(),
                    claim_owner=self.runtime.controller_owner_id,
                )
                .execution_options(synchronize_session=False)
            )
            await db.commit()
        return bool(taken.rowcount == 1)

    async def _interrupt(self, row: PackagePlanRow, token: str) -> int:
        # A claim without a configuration never applied anything (the claim creates both).
        if row.configuration_id is not None:
            package, _version = await self._plan_package(row)
            applier = Applier(
                runtime=self.runtime,
                plan=row,
                configuration_id=row.configuration_id,
                claim_token=token,
                primary_key=self._primary_key(package),
            )
            try:
                await applier.settle(None)
            except ApplyFenced:
                return 0
            # A worker lost after its last operation of an incomplete apply was recorded:
            # end the plan as that worker would have (``_incomplete``).
            waiting = [item["index"] for item in applier.results if item.get("pending")]
            if waiting and all(
                item.get("status") == "done" or item.get("pending") for item in applier.results
            ):
                await self._incomplete(row, token, row.configuration_id, applier, waiting)
                return 1
        async with self.factory() as db:
            if not await self._settle(db, row.plan_id, token, status="interrupted"):
                return 0
            configuration = (
                await db.get(PackageConfigurationRow, row.configuration_id, with_for_update=True)
                if row.configuration_id is not None
                else None
            )
            if configuration is not None and configuration.claim_plan_id == row.plan_id:
                configuration.claim_plan_id = None
                if configuration.status != "removed":
                    configuration.status = "needs_attention"
                    configuration.status_detail = _RECOVERY_DETAIL
                configuration.updated_at = _now()
            await db.commit()
        return 1

    async def recover_dead_controllers(self, directory: Any) -> int:
        """At startup: interrupt plans claimed by controllers that are no longer running."""
        async with self.factory() as db:
            owners = set(
                await db.scalars(
                    sa.select(PackagePlanRow.claim_owner).where(
                        PackagePlanRow.status == "applying",
                        PackagePlanRow.claim_owner.is_not(None),
                    )
                )
            )
        dead = {
            owner
            for owner in owners - {self.runtime.controller_owner_id}
            if await directory.get_reachable(owner) is None
        }
        return await self.recover(dead_owners=dead) if dead else 0


_PERMISSION_LINES = {
    "duckdb_artifact": "Creates a data artifact you own. It is never deleted by the package.",
    "artifact_grant": "Gives your agents access to its data.",
    "workflow": "Adds workflows your agents run.",
    "schedule": "Runs those workflows on schedules, with your approval for their prechecks.",
    "rich_document": "Publishes a document run by one of your agents.",
    "duckdb_rows": "Stores its settings in its data.",
    "mcp_server": "Connects an MCP server your agents can use, with credentials you choose.",
    "channel_account": "Connects a messaging account your agent answers on.",
}


def _permissions(manifest: Any) -> list[str]:
    """What applying a package can do, one plain line per kind of resource it manages."""
    kinds = {resource.kind for resource in manifest.managed}
    return [line for kind, line in _PERMISSION_LINES.items() if kind in kinds] + (
        [
            "Adopts documents, data, workflows and schedules you already have. It never "
            "copies or deletes them, and changes only a document it keeps a template of, "
            "through a plan you approve."
        ]
        if manifest.adopted
        else []
    )
