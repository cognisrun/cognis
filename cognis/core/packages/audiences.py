"""Install, update, accept and remove instance packages for their audiences (B5).

Every operation takes the package fence first. A ``user`` audience is a person's
got record; project and instance audiences make a package available. Package
skill shares are projections of the active audiences, written only here.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from cognis.core.packages.files import MAX_ENTRY_BYTES
from cognis.core.packages.planner import PackageError
from cognis.core.packages.releases import (
    RELEASE_SOURCES,
    load_release,
    release_visible_to,
    version_key,
)
from cognis.core.project_access import resolve_project_role_by_id, role_satisfies
from cognis.core.workflow_step_scope import GRANTING_ORIGINS
from cognis.store.models import (
    PackageAudienceRow,
    PackageConfigurationRow,
    PackagePlanRow,
    PackageReleaseSkillRow,
    PackageVersionRow,
    SkillRow,
    SkillShareRow,
    User,
)
from cognis.store.package_fences import lock_package

logger = logging.getLogger(__name__)

AUDIENCE_TYPES = ("user", "project", "instance")


def _now() -> datetime:
    return datetime.now(UTC)


def package_skill_id(package_id: str, local_id: str) -> str:
    """The runtime skill ID of a package's local skill, bound to the package forever."""
    return f"pkg.{package_id}.{local_id}"


def require_consent(agent_id: str | None, creation_origin: str | None) -> None:
    """Get and accept run another person's code for the caller: the owner decides.

    A person (REST) decides for themselves; an agent only in a turn whose
    provenance grants owner consent, as ``manage_schedules`` decides it.
    """
    from cognis.core.packages.service import caller_origin

    if caller_origin(agent_id, creation_origin) not in GRANTING_ORIGINS:
        raise PackageError(
            403,
            "consent_required",
            "Only you can get this app for yourself. Open the store to get it.",
        )


@dataclass(frozen=True)
class CapabilityGrowth:
    """What a release declares beyond another's capabilities, by the rule that decides consent (B0).

    ``new_codes`` are capabilities the older release did not have at all. ``added`` maps
    a capability both have to its plain-language items that are new; the list is empty
    when only a technical detail changed that the plain words do not tell apart.
    """

    new_codes: tuple[str, ...]
    added: dict[str, list[str]]
    becomes_executable: bool

    @property
    def grew(self) -> bool:
        """Whether the person must OK the update again."""
        return bool(self.new_codes or self.added or self.becomes_executable)


def capability_growth(old: PackageVersionRow, new: PackageVersionRow) -> CapabilityGrowth:
    """Compare two releases: a new capability code, program tool name, tool area, host or
    credential, or becoming executable. Tools count by their plain-language area, not by
    tool ID: another tool in an area already granted is no new capability.
    """

    def items(row: PackageVersionRow) -> set[tuple[str, str]]:
        found: set[tuple[str, str]] = set()
        for capability in row.capabilities or []:
            code = str(capability.get("code"))
            found.add((code, ""))
            listed = capability.get("detail" if code == "uses_tools" else "technical")
            found.update((code, str(item)) for item in listed or [])
        return found

    def words(row: PackageVersionRow, code: str) -> set[str]:
        """The plain-language items a release shows for a capability: what people read, not tool or program IDs."""
        return {
            str(item)
            for capability in row.capabilities or []
            if str(capability.get("code")) == code
            for item in capability.get("detail") or []
        }

    added = items(new) - items(old)
    new_codes = tuple(sorted(code for code, item in added if item == ""))
    more: dict[str, list[str]] = {}
    for code, item in sorted(added):
        if item == "" or code in new_codes:
            continue
        # What is new in words is what the new release lists and the old one did not. A program or tool ID
        # cannot be paired with its label by position: the labels and the IDs are each deduplicated and sorted.
        more[code] = sorted(words(new, code) - words(old, code))
    return CapabilityGrowth(new_codes, more, bool(new.executable and not old.executable))


def capabilities_grew(old: PackageVersionRow, new: PackageVersionRow) -> bool:
    """Whether ``new`` needs consent again (B0)."""
    return capability_growth(old, new).grew


@dataclass(frozen=True)
class ExpectedAudience:
    """An audience whose waiting update the person reviewed: its current version is what they compared with."""

    audience_type: str
    audience_ref: str | None
    from_version: str


# -- coverage -----------------------------------------------------------------------------


async def _member(db: Any, project_id: str, email: str) -> bool:
    _, resolution = await resolve_project_role_by_id(db, project_id, email)
    return role_satisfies(resolution.role, "use")


async def covering_audiences(
    db: Any,
    package_id: str,
    owner: str,
    project_id: str | None,
    *,
    executable: bool,
    exclude_audience_id: str | None = None,
) -> list[PackageAudienceRow]:
    """The live audiences that cover ``owner`` for a configuration (the B0 coverage rule).

    An executable configuration needs the owner's own got record; availability
    audiences never substitute. A non-executable one needs any audience covering
    the owner in the configuration's project.
    """
    rows = list(
        await db.scalars(
            sa.select(PackageAudienceRow).where(
                PackageAudienceRow.package_id == package_id,
                PackageAudienceRow.removed_at.is_(None),
            )
        )
    )
    covering: list[PackageAudienceRow] = []
    for row in rows:
        if row.audience_id == exclude_audience_id:
            continue
        if row.audience_type == "user" and row.audience_ref == owner:
            covering.append(row)
        elif executable:
            continue
        elif row.audience_type == "instance" or (
            row.audience_type == "project"
            and project_id is not None
            and row.audience_ref == project_id
            and await _member(db, project_id, owner)
        ):
            covering.append(row)
    return covering


async def plan_audience(
    db: Any, package_id: str, owner: str, project_id: str | None
) -> tuple[PackageAudienceRow, PackageVersionRow]:
    """The owner's covering audience a new or upgraded configuration is planned from.

    The owner's got record when its release is executable; otherwise the covering
    audience with the highest release. The plan targets that audience's release.
    """
    got = next(
        iter(await covering_audiences(db, package_id, owner, project_id, executable=True)), None
    )
    if got is not None:
        release = await db.get(PackageVersionRow, (package_id, got.version))
        if release is not None and release.executable:
            return got, release
    best: tuple[PackageAudienceRow, PackageVersionRow] | None = None
    for audience in await covering_audiences(db, package_id, owner, project_id, executable=False):
        release = await db.get(PackageVersionRow, (package_id, audience.version))
        if release is None or release.executable:
            continue
        if best is None or version_key(release.version) > version_key(best[1].version):
            best = (audience, release)
    if best is None:
        raise PackageError(403, "package_not_installed", "Get this app first, then set it up.")
    return best


# -- skills -------------------------------------------------------------------------------


async def _created_local_ids(db: Any, package_id: str, version: str) -> set[str]:
    return set(
        await db.scalars(
            sa.select(PackageReleaseSkillRow.local_id).where(
                PackageReleaseSkillRow.package_id == package_id,
                PackageReleaseSkillRow.version == version,
            )
        )
    )


async def prepare_release_skills(
    session_factory: Any, artifact_store: Any, package_id: str, version: str
) -> dict[str, dict[str, Any]]:
    """Parse, in memory, the skills a release does not have yet (no database writes).

    Keyed in skill ID order (same package prefix): concurrent creators of two
    releases that list the same skills in different orders take their locks in
    one order.
    """
    from cognis.tools.skill_service import parse_cognis_package

    package, _row = await load_release(session_factory, artifact_store, package_id, version)
    local_ids = sorted(
        package.manifest.skills, key=lambda local: package_skill_id(package_id, local)
    )
    async with session_factory() as db:
        done = await _created_local_ids(db, package_id, version)
    missing = [local_id for local_id in local_ids if local_id not in done]

    def parse() -> dict[str, dict[str, Any]]:
        return {
            local_id: parse_cognis_package(
                package.files.read_bytes(f"skills/{local_id}.cognispkg", MAX_ENTRY_BYTES)
            )[0]
            for local_id in missing
        }

    return await asyncio.to_thread(parse)


async def create_release_skills(
    db: Any,
    artifact_store: Any,
    package_id: str,
    version: str,
    parsed: dict[str, dict[str, Any]],
    created: list[Any],
) -> None:
    """Create the prepared skills as immutable package-owned skill versions.

    Owner NULL, ``source="package"``, never auto-loaded; recorded in
    ``package_release_skills``. The skill row's head follows the newest release.
    Runs in the caller's transaction: the caller commits, and on rollback removes
    the assets of ``created`` with :func:`discard_release_skill_assets`.
    """
    from cognis.tools.skill_service import create_skill_version_with_assets

    done = await _created_local_ids(db, package_id, version)
    for local_id, data in parsed.items():
        if local_id in done:
            continue
        await _create_release_skill(
            db,
            artifact_store,
            package_id,
            version,
            local_id,
            data,
            created,
            create_skill_version_with_assets,
        )


async def discard_release_skill_assets(artifact_store: Any, created: list[Any]) -> None:
    """Remove the assets uploaded for skill versions whose transaction rolled back."""
    from cognis.tools.skill_service import cleanup_unpublished_skill_assets

    for version_row in created:
        await cleanup_unpublished_skill_assets(artifact_store, version_row)


async def ensure_release_skills(
    session_factory: Any, artifact_store: Any, package_id: str, version: str
) -> None:
    """Create a release's skills once, outside the package fence (install's path)."""
    parsed = await prepare_release_skills(session_factory, artifact_store, package_id, version)
    if not parsed:
        return
    # Not under the package fence: asset uploads run inside this transaction. Two
    # concurrent creators collide on the skill, version-number or release-skill keys;
    # the loser rolls back and finds the winner's rows on its next attempt.
    for attempt in range(2):
        created: list[Any] = []
        async with session_factory() as db:
            try:
                await create_release_skills(
                    db, artifact_store, package_id, version, parsed, created
                )
                await db.commit()
                return
            except BaseException as exc:
                await db.rollback()
                await discard_release_skill_assets(artifact_store, created)
                if not isinstance(exc, IntegrityError) or attempt:
                    raise


async def _create_release_skill(
    db: Any,
    artifact_store: Any,
    package_id: str,
    version: str,
    local_id: str,
    data: dict[str, Any],
    created: list[Any],
    create_version: Any,
) -> None:
    from cognis.store.queries import create_skill, get_next_version_number, set_current_version
    from cognis.tools.skill_service import validate_authored_skill_tools

    skill_id = package_skill_id(package_id, local_id)
    tools = validate_authored_skill_tools(data.get("tools"))
    instructions = str(data.get("instructions") or "")
    description = data.get("description") if isinstance(data.get("description"), str) else None
    tags = [item for item in data.get("tags") or [] if isinstance(item, str)]
    row = await db.get(SkillRow, skill_id)
    if row is None:
        row = await create_skill(
            db,
            skill_id=skill_id,
            name=str(data.get("name") or local_id),
            description=description,
            instructions=instructions,
            tools=tools,
            linked_tool_ids=data.get("linked_tool_ids") or [],
            prompt_templates=data.get("prompt_templates"),
            tags=tags,
            auto_load=False,
            is_system=False,
            source="package",
            owner_email=None,
            package_id=package_id,
        )
    elif row.package_id != package_id:
        raise PackageError(409, "skill_id_taken", "Another app owns a skill with this ID.")
    version_row = await create_version(
        db,
        artifact_store,
        skill_id=skill_id,
        version_number=await get_next_version_number(db, skill_id),
        owner_email=None,
        instructions=instructions,
        tools=tools,
        linked_tool_ids=data.get("linked_tool_ids") or [],
        prompt_templates=data.get("prompt_templates"),
        secret_placeholders=data.get("secret_placeholders"),
        steps=data.get("steps"),
        assets=data.get("assets"),
        allow_binary_assets=True,
    )
    created.append(version_row)
    db.add(
        PackageReleaseSkillRow(
            package_id=package_id,
            version=version,
            local_id=local_id,
            skill_id=skill_id,
            skill_version_id=version_row.version_id,
        )
    )
    head_release = (
        await db.scalar(
            sa.select(PackageReleaseSkillRow.version).where(
                PackageReleaseSkillRow.skill_version_id == row.current_version_id
            )
        )
        if row.current_version_id
        else None
    )
    if head_release is None or version_key(version) > version_key(head_release):
        await set_current_version(db, skill_id, version_row.version_id)


# -- share projection ---------------------------------------------------------------------


async def project_shares(db: Any, package_id: str) -> None:
    """Make the package skills' shares match its active audiences (inside the fence).

    A non-executable release projects for every audience, an executable one only
    for got (``user``) records. Each audience shares the skills of its accepted
    release. A deleted project's audience is removed instead of projected.
    """
    audiences = list(
        await db.scalars(
            sa.select(PackageAudienceRow)
            .where(
                PackageAudienceRow.package_id == package_id,
                PackageAudienceRow.removed_at.is_(None),
            )
            .order_by(PackageAudienceRow.granted_at, PackageAudienceRow.audience_id)
        )
    )
    desired: dict[tuple[str, str, str | None], str] = {}
    for audience in audiences:
        if audience.audience_type == "project":
            from cognis.store.queries import lock_project

            project = await lock_project(db, audience.audience_ref)
            if project is None or project.status == "deleted":
                audience.removed_at = _now()
                continue
        release = await db.get(PackageVersionRow, (package_id, audience.version))
        if release is None or (release.executable and audience.audience_type != "user"):
            continue
        skills = await db.scalars(
            sa.select(PackageReleaseSkillRow.skill_id).where(
                PackageReleaseSkillRow.package_id == package_id,
                PackageReleaseSkillRow.version == audience.version,
            )
        )
        target = None if audience.audience_type == "instance" else audience.audience_ref
        for skill_id in skills:
            desired.setdefault((skill_id, audience.audience_type, target), audience.granted_by)
    active = list(
        await db.scalars(
            sa.select(SkillShareRow)
            .join(SkillRow, SkillRow.skill_id == SkillShareRow.skill_id)
            .where(SkillRow.package_id == package_id, SkillShareRow.revoked_at.is_(None))
        )
    )
    now = _now()
    for share in active:
        key = (share.skill_id, share.audience_type, share.audience_id)
        if key in desired:
            desired.pop(key)
        else:
            share.revoked_at = now
    await db.flush()
    for (skill_id, audience_type, audience_id), granted_by in desired.items():
        db.add(
            SkillShareRow(
                share_id=f"skshr_{uuid.uuid4().hex}",
                skill_id=skill_id,
                audience_type=audience_type,
                audience_id=audience_id,
                granted_by=granted_by,
                granted_at=now,
            )
        )
    await db.flush()


# -- lifecycle ----------------------------------------------------------------------------


@dataclass(frozen=True)
class AudienceChange:
    """What an update did to one audience: ``updated``, ``pending`` or ``unchanged``."""

    audience_id: str
    audience_type: str
    audience_ref: str
    version: str
    pending_version: str | None
    outcome: str


async def manages_audience(db: Any, actor: str, audience_type: str, audience_ref: str) -> bool:
    """Whether ``actor`` may install for, update and remove this audience."""
    if audience_type == "user":
        return audience_ref == actor
    if audience_type == "project":
        _, resolution = await resolve_project_role_by_id(db, audience_ref, actor)
        return role_satisfies(resolution.role, "manage")
    user = await db.get(User, actor)
    return user is not None and user.is_active and user.role == "admin"


async def _deliverable_release(
    db: Any, package_id: str, version: str, audience_type: str, audience_ref: str
) -> PackageVersionRow:
    """The release, unwithdrawn and visible to the receiving audience (B4 rules)."""
    release: PackageVersionRow | None = await db.get(PackageVersionRow, (package_id, version))
    if release is None or release.source not in RELEASE_SOURCES:
        raise PackageError(404, "package_not_found", "This app is not available.")
    if release.withdrawn_at is not None or not await release_visible_to(
        db, release, audience_type, audience_ref
    ):
        raise PackageError(404, "package_not_found", "This app is not available.")
    return release


async def _reviewed_waiting(
    db: Any,
    actor: str,
    package_id: str,
    version: str,
    expected: list[ExpectedAudience] | None,
) -> list[PackageAudienceRow]:
    """The audiences the actor manages that wait for ``version``, if they are what was reviewed.

    409 ``pending_changed`` when none waits, when ``expected`` differs from them, or
    without ``expected`` (an agent) when more than one waits.
    """
    waiting = [
        row
        for row in await db.scalars(
            sa.select(PackageAudienceRow).where(
                PackageAudienceRow.package_id == package_id,
                PackageAudienceRow.pending_version == version,
                PackageAudienceRow.removed_at.is_(None),
            )
        )
        if await manages_audience(db, actor, row.audience_type, row.audience_ref)
    ]
    if not waiting:
        raise PackageError(
            409, "pending_changed", "No update to this version is waiting for your OK."
        )
    if expected is None:
        if len(waiting) != 1:
            raise PackageError(
                409,
                "pending_changed",
                "Several audiences are waiting for your OK. Name the ones you reviewed.",
            )
    else:
        reviewed = {
            (
                item.audience_type,
                audience_key(item.audience_type, item.audience_ref, actor),
                item.from_version,
            )
            for item in expected
        }
        if reviewed != {(r.audience_type, r.audience_ref, r.version) for r in waiting}:
            raise PackageError(
                409,
                "pending_changed",
                "The update waiting for your OK changed. Look again.",
            )
    return waiting


def audience_key(audience_type: str, audience_ref: str | None, actor: str) -> str:
    """The stored ``audience_ref`` of an audience the actor names (422/403 when invalid)."""
    if audience_type not in AUDIENCE_TYPES:
        raise PackageError(422, "invalid_audience", "Choose who gets the app.")
    if audience_type == "instance":
        return ""
    if audience_type == "user":
        if audience_ref not in (None, actor):
            raise PackageError(403, "forbidden", "People get apps for themselves.")
        return actor
    if not audience_ref:
        raise PackageError(422, "invalid_audience", "Choose a project.")
    return audience_ref


class PackageLifecycle:
    """Transport-neutral install, update, accept and remove of instance packages."""

    def __init__(self, session_factory: Any, artifact_store: Any) -> None:
        self.factory = session_factory
        self.artifact_store = artifact_store

    async def install(
        self,
        actor: str,
        package_id: str,
        version: str,
        audience_type: str,
        audience_ref: str | None = None,
        *,
        release_digest: str | None = None,
        agent_id: str | None = None,
        creation_origin: str | None = None,
    ) -> PackageAudienceRow:
        """Get a release for oneself, or make it available to a project or everyone.

        ``user`` is Get (owner consent); a project manager installs for the
        project, an admin for the instance. ``release_digest``, when given, is the
        release the person was shown; another one is 409 ``pending_changed``.
        """
        ref = audience_key(audience_type, audience_ref, actor)
        if audience_type == "user":
            require_consent(agent_id, creation_origin)
        async with self.factory() as db:
            await self._check_install(
                db, actor, package_id, version, audience_type, ref, release_digest
            )
        await ensure_release_skills(self.factory, self.artifact_store, package_id, version)
        async with self.factory() as db:
            await lock_package(db, package_id)
            await self._check_install(
                db, actor, package_id, version, audience_type, ref, release_digest
            )
            if audience_type == "project":
                from cognis.store.queries import lock_project

                project = await lock_project(db, ref)
                if project is None or project.status == "deleted":
                    raise PackageError(404, "project_not_found", "This project could not be found.")
            await self.refuse_installed(db, package_id, audience_type, ref)
            row = PackageAudienceRow(
                audience_id="paud_" + uuid.uuid4().hex,
                package_id=package_id,
                audience_type=audience_type,
                audience_ref=ref,
                version=version,
                pending_version=None,
                granted_by=actor,
                granted_at=_now(),
            )
            db.add(row)
            await db.flush()
            await project_shares(db, package_id)
            await db.commit()
            await db.refresh(row)
            return row

    async def _check_install(
        self,
        db: Any,
        actor: str,
        package_id: str,
        version: str,
        audience_type: str,
        ref: str,
        release_digest: str | None,
    ) -> None:
        if not await manages_audience(db, actor, audience_type, ref):
            raise PackageError(403, "forbidden", "You can't install apps for this audience.")
        release = await _deliverable_release(db, package_id, version, "user", actor)
        await _deliverable_release(db, package_id, version, audience_type, ref)
        if release_digest is not None and release.release_digest != release_digest:
            raise PackageError(
                409, "pending_changed", "This app changed since you looked at it. Look again."
            )

    async def refuse_installed(
        self, db: Any, package_id: str, audience_type: str, ref: str
    ) -> None:
        """409 ``already_installed`` when the audience has the package."""
        if await self._active(db, package_id, audience_type, ref) is not None:
            raise PackageError(409, "already_installed", "This app is already installed here.")

    @staticmethod
    async def _active(
        db: Any, package_id: str, audience_type: str, ref: str
    ) -> PackageAudienceRow | None:
        row: PackageAudienceRow | None = await db.scalar(
            sa.select(PackageAudienceRow).where(
                PackageAudienceRow.package_id == package_id,
                PackageAudienceRow.audience_type == audience_type,
                PackageAudienceRow.audience_ref == ref,
                PackageAudienceRow.removed_at.is_(None),
            )
        )
        return row

    async def update(self, actor: str, package_id: str, version: str) -> list[AudienceChange]:
        """Move the audiences the actor manages to ``version``.

        Immediately when capabilities did not grow, otherwise into
        ``pending_version`` until the audience's manager accepts.
        """
        # The release must be unwithdrawn and visible to the actor. The first look
        # spares parsing an unavailable release; the authoritative one runs under the
        # fence, before anything is written, and the skills are created in the same
        # transaction as the audiences and shares.
        async with self.factory() as db:
            await _deliverable_release(db, package_id, version, "user", actor)
        parsed = await prepare_release_skills(
            self.factory, self.artifact_store, package_id, version
        )
        try:
            return await self._update_once(actor, package_id, version, parsed)
        except IntegrityError:
            # An install creating this release's skills outside the fence won the race.
            # Start over: fence, access check and skill lookup all run again.
            return await self._update_once(actor, package_id, version, parsed)

    async def _update_once(
        self, actor: str, package_id: str, version: str, parsed: dict[str, dict[str, Any]]
    ) -> list[AudienceChange]:
        changes: list[AudienceChange] = []
        created: list[Any] = []
        async with self.factory() as db:
            try:
                await lock_package(db, package_id)
                target = await _deliverable_release(db, package_id, version, "user", actor)
                await create_release_skills(
                    db, self.artifact_store, package_id, version, parsed, created
                )
                audiences = list(
                    await db.scalars(
                        sa.select(PackageAudienceRow).where(
                            PackageAudienceRow.package_id == package_id,
                            PackageAudienceRow.removed_at.is_(None),
                        )
                    )
                )
                for audience in audiences:
                    if not await manages_audience(
                        db, actor, audience.audience_type, audience.audience_ref
                    ):
                        continue
                    outcome = "unchanged"
                    if version_key(version) > version_key(audience.version) and (
                        await release_visible_to(
                            db, target, audience.audience_type, audience.audience_ref
                        )
                    ):
                        current = await db.get(PackageVersionRow, (package_id, audience.version))
                        if current is not None and not capabilities_grew(current, target):
                            audience.version = version
                            audience.pending_version = None
                            outcome = "updated"
                        else:
                            audience.pending_version = version
                            outcome = "pending"
                    changes.append(
                        AudienceChange(
                            audience.audience_id,
                            audience.audience_type,
                            audience.audience_ref,
                            audience.version,
                            audience.pending_version,
                            outcome,
                        )
                    )
                await project_shares(db, package_id)
                await db.commit()
            except BaseException:
                await db.rollback()
                await discard_release_skill_assets(self.artifact_store, created)
                raise
        return changes

    async def check_pending(
        self,
        actor: str,
        package_id: str,
        version: str,
        *,
        expected: list[ExpectedAudience] | None = None,
    ) -> None:
        """Refuse an accept that :meth:`accept_pending` would refuse for its waiting audiences.

        Reads the database only and writes nothing, so a caller can refuse before any
        outbound request; :meth:`accept_pending` checks again under the fence.
        """
        async with self.factory() as db:
            await _reviewed_waiting(db, actor, package_id, version, expected)

    async def accept_pending(
        self,
        actor: str,
        package_id: str,
        version: str,
        *,
        expected: list[ExpectedAudience] | None = None,
        agent_id: str | None = None,
        creation_origin: str | None = None,
    ) -> list[AudienceChange]:
        """Accept ``version`` for the audiences the actor reviewed, if they are exactly the waiting ones.

        All or nothing, in one fence and one transaction: a waiting audience whose
        release is no longer deliverable to it fails the whole accept. ``expected`` names
        the audiences, with the version each started from, that the person was shown; any
        difference from what waits now is 409 ``pending_changed`` and nothing is written.
        Without it (an agent) exactly one audience must be waiting.
        """
        require_consent(agent_id, creation_origin)
        async with self.factory() as db:
            await lock_package(db, package_id)
            waiting = await _reviewed_waiting(db, actor, package_id, version, expected)
            for row in waiting:
                await _deliverable_release(
                    db, package_id, version, row.audience_type, row.audience_ref
                )
            accepted: list[AudienceChange] = []
            for row in waiting:
                row.version = version
                row.pending_version = None
                accepted.append(
                    AudienceChange(
                        row.audience_id,
                        row.audience_type,
                        row.audience_ref,
                        version,
                        None,
                        "accepted",
                    )
                )
            await project_shares(db, package_id)
            await db.commit()
            return accepted

    async def accept(
        self,
        actor: str,
        package_id: str,
        version: str,
        audience_type: str = "user",
        audience_ref: str | None = None,
        *,
        agent_id: str | None = None,
        creation_origin: str | None = None,
    ) -> PackageAudienceRow:
        """Accept the exact pending release shown; the same consent rule as Get."""
        require_consent(agent_id, creation_origin)
        ref = audience_key(audience_type, audience_ref, actor)
        async with self.factory() as db:
            await lock_package(db, package_id)
            audience = await self._active(db, package_id, audience_type, ref)
            if audience is None or not await manages_audience(db, actor, audience_type, ref):
                raise PackageError(404, "audience_not_found", "This app is not installed here.")
            if audience.pending_version != version:
                raise PackageError(
                    409, "pending_changed", "The update waiting for your OK changed. Look again."
                )
            await _deliverable_release(db, package_id, version, audience_type, ref)
            audience.version = version
            audience.pending_version = None
            await project_shares(db, package_id)
            await db.commit()
            await db.refresh(audience)
            return audience

    async def remove(
        self, actor: str, package_id: str, audience_type: str, audience_ref: str | None = None
    ) -> None:
        """Remove an audience the actor manages and revoke its projected shares.

        Refused (409 ``in_use``) while a live configuration would lose its only
        covering audience, or a plan bound to this audience is applying.
        """
        ref = audience_key(audience_type, audience_ref, actor)
        async with self.factory() as db:
            await lock_package(db, package_id)
            audience = await self._active(db, package_id, audience_type, ref)
            if audience is None or not await manages_audience(db, actor, audience_type, ref):
                raise PackageError(404, "audience_not_found", "This app is not installed here.")
            await end_audiences(db, [audience])
            await db.commit()


async def end_audiences(
    db: Any, audiences: list[PackageAudienceRow], *, leaving_owner: str | None = None
) -> None:
    """End live audiences and revoke their projected shares: the one removal path.

    Takes the package fences (sorted) unless the caller holds them, so it must run
    before the caller locks a project row. Refused (409 ``in_use``) while a plan
    bound to an audience is applying, or a live configuration would lose its only
    covering audience. ``leaving_owner``'s own configurations do not count: they
    are deleted with that person.
    """
    packages = sorted({audience.package_id for audience in audiences})
    for package_id in packages:
        await lock_package(db, package_id)
    blocked = 0
    for audience in audiences:
        blocked += await _uncovered_by_removal(db, audience, leaving_owner)
    if blocked:
        raise PackageError(
            409,
            "in_use",
            f"{blocked} setup(s) still use this app. Remove them first.",
            details={"configurations": blocked},
        )
    now = _now()
    for audience in audiences:
        audience.removed_at = now
    await db.flush()
    for package_id in packages:
        await project_shares(db, package_id)


async def _uncovered_by_removal(
    db: Any, audience: PackageAudienceRow, leaving_owner: str | None
) -> int:
    applying = await db.scalar(
        sa.select(sa.func.count()).where(
            PackagePlanRow.audience_id == audience.audience_id,
            PackagePlanRow.status == "applying",
        )
    )
    blocked = int(applying or 0)
    configurations = list(
        await db.scalars(
            sa.select(PackageConfigurationRow).where(
                PackageConfigurationRow.package_id == audience.package_id,
                PackageConfigurationRow.status != "removed",
            )
        )
    )
    for configuration in configurations:
        if configuration.owner_email == leaving_owner:
            continue
        release = await db.get(
            PackageVersionRow, (configuration.package_id, configuration.package_version)
        )
        executable = bool(release is not None and release.executable)
        before = await covering_audiences(
            db,
            audience.package_id,
            configuration.owner_email,
            configuration.project_id,
            executable=executable,
        )
        if audience.audience_id not in {row.audience_id for row in before}:
            continue
        if len(before) == 1:
            blocked += 1
    return blocked
