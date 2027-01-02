"""Store projections of bundled, instance and fetched packages and the caller's configurations.

Fetched ones come from Cognis Store or from another Cognis instance.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from typing import Any, Literal, NamedTuple, get_args

import sqlalchemy as sa

from cognis.api.package_models import (
    PackageConfigurationSummary,
    PackageHealthStatus,
    StoreAudience,
    StoreAudienceRef,
    StoreCapability,
    StoreCapabilityCode,
    StoreCatalog,
    StoreCategory,
    StoreComesWith,
    StoreGot,
    StoreGrowthItem,
    StoreInformation,
    StoreInstallBlocked,
    StoreInstance,
    StoreListing,
    StoreProduct,
    StorePublisher,
    StorePublisherVisibility,
    StoreRemoteSource,
    StoreResource,
    StoreScreenshot,
    StoreUpdatePreview,
    StoreVersion,
)
from cognis.core.federation.identity import origin_authority
from cognis.core.packages.audiences import (
    capabilities_grew,
    capability_growth,
    manages_audience,
)
from cognis.core.packages.expressions import Evaluator
from cognis.core.packages.federated_release import RemoteSource, is_federated
from cognis.core.packages.instance_catalogs import (
    InspectedRelease,
    InstanceCatalogs,
    RemotePackage,
)
from cognis.core.packages.locales import (
    ListingText,
    listing_text,
    package_catalogs,
    person_language,
)
from cognis.core.packages.manifest import (
    AgentSpec,
    LoadedPackage,
    ManifestError,
    PackageManifest,
    PackageSource,
    StoreCategoryId,
    StoreSpec,
    WorkflowSpec,
    changelog_sections,
    check_publisher_avatar,
    check_store_media,
    media_url,
    read_store_media,
    store_media_url,
    store_publisher_media_url,
)
from cognis.core.packages.planner import PackageError, set_pointer
from cognis.core.packages.releases import load_release, release_visible_to, version_key
from cognis.core.packages.service import PackageService
from cognis.core.packages.store_client import (
    IndexI18n,
    IndexPackage,
    IndexVersion,
    MediaKind,
    StoreIndex,
    check_media_name,
    check_package_id,
    check_publisher_id,
    check_version,
)
from cognis.core.project_access import resolve_project_role, role_satisfies
from cognis.core.system_skill_assets import load_system_skill_assets
from cognis.models.skill import SkillToolSpec
from cognis.models.workflow import normalize_program_tool_id
from cognis.store.models import PackageAudienceRow, PackageVersionRow, ProjectRow, User
from cognis.store.queries import list_projects_for_user
from cognis.store.usernames import usernames_by_email
from cognis.tools.skill_tool_file import derive_program_tool_specs

_CAPABILITY_LABELS: dict[StoreCapabilityCode, str] = {
    "creates_schedules": "Runs on a schedule",
    "runs_agents": "Lets your agents work on it",
    "writes_data": "Keeps its own data in your Cognis",
    "creates_documents": "Adds documents to your Library",
    "grants_access": "Gives the agents you choose access to its data",
    "runs_program_tools": "Runs its own small programs",
    "uses_tools": "Can change things in your Cognis",
    "network": "Connects to the internet",
    "credentials": "Uses credentials you save in Cognis",
    "creates_agents": "Adds an agent to your Cognis",
}
_GENERATED_SERVER_ID = re.compile(r"mcp_[0-9a-f]+")
logger = logging.getLogger(__name__)
# The areas of Cognis that built-in tools touch, as people name them.
_TOOL_AREAS: dict[str, str] = {
    "data_sql": "Its data tables",
    "artifact_write": "Documents and files",
    "artifact_publish": "Documents and files",
    "artifact_copy": "Documents and files",
    "artifact_get_content": "Documents and files",
    "artifact_share": "Who can open its documents",
    "manage_schedules": "Schedules",
    "create_workflow": "Workflows",
    "get_workflow": "Workflows",
    "update_workflow": "Workflows",
    "manage_agents": "Agents",
}
_HEALTH_ORDER: tuple[PackageHealthStatus, ...] = ("error", "warning", "ok")


def _health(configs: list[PackageConfigurationSummary]) -> PackageHealthStatus | None:
    statuses = {config.health_status for config in configs}
    return next((status for status in _HEALTH_ORDER if status in statuses), None)


def _listing(
    manifest: PackageManifest,
    store: StoreSpec,
    configs: list[PackageConfigurationSummary],
    *,
    publisher: StorePublisher,
    source: PackageSource,
    installed_version: str | None,
    update_available: bool,
    available_for: list[str] | None = None,
    remote: StoreRemoteSource | None = None,
) -> StoreListing:
    return StoreListing(
        package_id=manifest.id,
        name=manifest.name,
        tagline=store.tagline,
        category=store.category,
        keywords=store.keywords,
        kind=manifest.kind,
        publisher=publisher,
        icon_url=media_url(manifest, source, store.icon),
        banner_url=media_url(manifest, source, store.banner) if store.banner is not None else None,
        accent=manifest.app.accent if manifest.app is not None else None,
        source=source,
        latest_version=manifest.version,
        installed_version=installed_version,
        update_available=update_available,
        configuration_count=len(configs),
        health_status=_health(configs),
        available_for=available_for or [],
        remote=remote,
    )


def _index_publisher(index: StoreIndex, entry: IndexPackage) -> StorePublisher:
    publisher = index.publishers.get(entry.publisher)
    if publisher is None:
        return StorePublisher(id=entry.publisher, name=entry.publisher, verified=False)
    return StorePublisher(
        id=entry.publisher,
        name=publisher.name,
        verified=publisher.verified,
        avatar_url=(
            store_publisher_media_url(entry.publisher) if publisher.avatar is not None else None
        ),
        github_url=publisher.github.url if publisher.github is not None else None,
        bio=publisher.bio,
    )


def _remote_publisher(name: str, handle: str) -> StorePublisher:
    """A person on another instance. Nobody here can say more about them."""
    return StorePublisher(id=handle, name=name, verified=False)


def _store_listing(
    index: StoreIndex,
    entry: IndexPackage,
    configs: list[PackageConfigurationSummary],
    got: PackageAudienceRow | None,
    available_for: list[str],
    wanted: str | None = None,
) -> StoreListing:
    """A listing from the verified index."""
    return _offered_listing(
        entry, _index_publisher(index, entry), "store", configs, got, available_for, wanted
    )


def _remote_listing(
    package: RemotePackage,
    configs: list[PackageConfigurationSummary],
    got: PackageAudienceRow | None,
    available_for: list[str],
    wanted: str | None = None,
) -> StoreListing:
    """A listing of another instance. There is no update while it does not answer."""
    listing = _offered_listing(
        package.entry,
        _remote_publisher(package.publisher_name, package.publisher_handle),
        "federated",
        configs,
        got,
        available_for,
        wanted,
    )
    listing.remote = StoreRemoteSource(
        instance=package.instance, publisher_handle=package.publisher_handle, offered=True
    )
    if not package.answering:
        listing.update_available = False
        listing.install_blocked = "instance_unreachable"
    return listing


def _offered_listing(
    entry: IndexPackage,
    publisher: StorePublisher,
    source: Literal["store", "federated"],
    configs: list[PackageConfigurationSummary],
    got: PackageAudienceRow | None,
    available_for: list[str],
    wanted: str | None,
) -> StoreListing:
    """The newest installable version, else the newest, in the viewer's language
    (``wanted``) when the version has it."""
    shown = entry.shown
    installable = shown if shown.install_blocked is None else None
    listing = StoreListing(
        package_id=entry.id,
        name=shown.name,
        tagline=shown.store.tagline,
        category=shown.store.category,
        keywords=shown.store.keywords,
        kind=entry.kind,
        publisher=publisher,
        icon_url=store_media_url(entry.id, shown.version, shown.store.icon),
        banner_url=store_media_url(entry.id, shown.version, shown.store.banner)
        if shown.store.banner is not None
        else None,
        source=source,
        latest_version=shown.version,
        installed_version=got.version if got is not None else None,
        # Only a version still in the offer can be updated to or accepted.
        update_available=got is not None
        and (
            (
                got.pending_version is not None
                and (pending := entry.version(got.pending_version)) is not None
                and pending.install_blocked is None
            )
            or (
                installable is not None
                and version_key(installable.version) > version_key(got.version)
            )
        ),
        configuration_count=len(configs),
        health_status=_health(configs),
        available_for=available_for,
        install_blocked=shown.install_blocked,
        requires_cognis=shown.requires_cognis,
    )
    return _localized(listing, shown.listing_in(wanted))


def _offer_row(entry: IndexPackage, version: IndexVersion) -> PackageVersionRow:
    """An unsaved release row with what the index says of an offered version.

    The growth rule and visibility read only these fields; it is never added to a
    session, and the fetched row has the same capabilities (``import_store_release``
    refuses an archive that differs).
    """
    return PackageVersionRow(
        package_id=entry.id,
        version=version.version,
        source="store",
        manifest={},
        content_hash=version.archive.sha256 if version.archive is not None else "",
        release_digest=version.archive.sha256 if version.archive is not None else None,
        published_by=None,
        visibility="everyone",
        visibility_targets=[],
        withdrawn_at=None,
        capabilities=[item.model_dump(mode="json") for item in version.capabilities],
        executable=version.executable,
    )


def _unread_row(package: RemotePackage, version: IndexVersion) -> PackageVersionRow:
    """An unsaved release row of another instance. Nobody read what it can do."""
    return PackageVersionRow(
        package_id=package.entry.id,
        version=version.version,
        source="federated",
        manifest={},
        content_hash="",
        published_by=None,
        visibility="everyone",
        visibility_targets=[],
        withdrawn_at=None,
        capabilities=[],
        executable=False,
        released_at=datetime.combine(version.released_at, time(), UTC)
        if version.released_at is not None
        else None,
    )


def _inspected_row(
    package: RemotePackage, version: IndexVersion, inspected: InspectedRelease
) -> PackageVersionRow:
    """The row that installing the release would write, as far as the page needs it."""
    row = _unread_row(package, version)
    row.release_digest = inspected.release_digest
    row.capabilities = inspected.capabilities
    row.executable = inspected.executable
    return row


def _offered_product(
    listing: StoreListing,
    entry: IndexPackage,
    text: IndexI18n | None,
    *,
    source_label: str,
    versions: list[StoreVersion],
    capabilities: list[StoreCapability],
    executable: bool,
    configurations: list[PackageConfigurationSummary],
    got: PackageAudienceRow | None,
    audiences: list[StoreAudience],
    can_install: list[StoreAudienceRef],
) -> StoreProduct:
    """The product page of a package from its index entry, in the language of ``text``."""
    shown = entry.shown
    return StoreProduct(
        **listing.model_dump(),
        description_md=text.description_md
        if text is not None and text.description_md is not None
        else shown.description_md,
        screenshots=_captions(
            [
                StoreScreenshot(
                    url=store_media_url(entry.id, shown.version, image.src),
                    caption=image.caption,
                )
                for image in shown.store.screenshots
            ],
            text,
        ),
        versions=versions,
        capabilities=capabilities,
        information=StoreInformation(
            size_bytes=shown.archive.size if shown.archive is not None else None,
            license=shown.license,
            requires_cognis=listing.requires_cognis,
            homepage=shown.store.homepage,
            support=shown.store.support,
            source_code=shown.store.source,
            publisher_name=listing.publisher.name,
            source_label=source_label,
            languages=list(shown.i18n),
        ),
        resources=[],
        configurations=configurations,
        executable=executable,
        got=StoreGot(version=got.version, pending_version=got.pending_version)
        if got is not None
        else None,
        audiences=audiences,
        can_install=can_install,
        publisher_can_manage=False,
        publisher_visibility=None,
    )


def _comes_with(listing: StoreListing, index: StoreIndex | None) -> StoreComesWith | None:
    """The newer version a later Cognis brings of a bundled package, if the index lists one."""
    entry = index.package(listing.package_id) if index is not None else None
    if entry is None or not entry.bundled:
        return None
    newest = entry.versions[0]
    if version_key(newest.version) <= version_key(listing.latest_version):
        return None
    return StoreComesWith(version=newest.version, requires_cognis=newest.requires_cognis)


def _heroes(index: StoreIndex | None, listings: list[StoreListing]) -> list[str]:
    """The index's hero package IDs that the caller has a listing of, in order.

    Only Cognis Store listings: packages that come with Cognis are not got from the store, and
    an instance package listed under the same ID is not the store's.
    """
    if index is None or index.featured is None:
        return []
    shown = {listing.package_id for listing in listings if listing.source == "store"}
    return list(dict.fromkeys(item for item in index.featured.hero_ids if item in shown))


def _localized(listing: StoreListing, text: ListingText | IndexI18n | None) -> StoreListing:
    """``listing`` with the name and tagline of ``text``, where it has them."""
    if text is None:
        return listing
    update = {"name": text.name, "tagline": text.tagline}
    return listing.model_copy(update={key: value for key, value in update.items() if value})


def _captions(
    screenshots: list[StoreScreenshot], text: ListingText | IndexI18n | None
) -> list[StoreScreenshot]:
    captions = text.captions if text is not None else []
    return [
        image.model_copy(update={"caption": caption})
        if position < len(captions) and (caption := captions[position])
        else image
        for position, image in enumerate(screenshots)
    ]


def _bundled_listing(
    package: LoadedPackage,
    store: StoreSpec,
    configs: list[PackageConfigurationSummary],
    index: StoreIndex | None,
    text: ListingText | None = None,
) -> StoreListing:
    listing = _listing(
        package.manifest,
        store,
        configs,
        publisher=StorePublisher(id="cognis", name="Cognis", verified=True),
        source="bundled",
        installed_version=package.manifest.version,
        update_available=False,
    )
    listing.comes_with = _comes_with(listing, index)
    return _localized(listing, text)


def _humanize(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").strip().capitalize()


def _tool_area(tool_id: str) -> str:
    if ":" not in tool_id:
        # A plain tool name from a tool_call step.
        return _TOOL_AREAS.get(tool_id) or _humanize(tool_id)
    namespace, _, name = tool_id.partition(":")
    if namespace == "builtin" and name in _TOOL_AREAS:
        return _TOOL_AREAS[name]
    if namespace == "mcp":
        server, _, tool = name.partition(":")
        # A server written as its generated ID has no name to show; the tool's own name does.
        if not _GENERATED_SERVER_ID.fullmatch(server):
            return _humanize(server)
        return _humanize(tool)
    # Skill tool IDs read `skill:<skill id>:<tool>`: the skill ID is no name for people.
    return _humanize(name.rpartition(":")[2])


def _static_tool_ids(tools: list[object]) -> set[str]:
    ids: set[str] = set()
    for tool in tools:
        if isinstance(tool, str):
            # Unqualified names and selectors need a runtime inventory to resolve.
            with suppress(ValueError):
                ids.add(normalize_program_tool_id(tool))
    return ids


def _literal_tool_id(tool: str) -> str | None:
    """A ``tool_call`` step's tool as written: canonical, or a plain name resolved at run time."""
    tool = tool.strip()
    if ":" in tool:
        with suppress(ValueError):
            return normalize_program_tool_id(tool)
        return None
    return tool if re.fullmatch(r"[A-Za-z0-9_.-]+", tool) else None


def static_workflow_definition(resource: WorkflowSpec, read_asset: Callable[[str], str]) -> Any:
    """Resolve the static part of a workflow and its manifest overrides."""
    evaluator = Evaluator(read_asset)
    definition = evaluator.evaluate(resource.definition, {}, static_only=True)
    if not isinstance(definition, dict):
        return definition
    for pointer, value in resource.overrides.items():
        set_pointer(
            definition,
            pointer,
            evaluator.evaluate(value, {}, static_only=True),
            skip_unknown=True,
        )
    for pointer in resource.derived:
        set_pointer(definition, pointer, None, skip_unknown=True)
    return definition


def derive_capabilities(
    manifest: PackageManifest,
    program_tools: Mapping[str, Sequence[SkillToolSpec]],
    workflow_definitions: Iterable[dict[str, Any]],
) -> list[StoreCapability]:
    """Describe the capabilities declared by a package's static inputs.

    Objects a personal package adopts are not counted: it creates, changes and runs
    nothing of them; they keep working as they did.
    """
    kinds = {resource.kind for resource in manifest.managed}
    details: dict[StoreCapabilityCode, set[str]] = {}
    technical: dict[StoreCapabilityCode, set[str]] = {}
    if "schedule" in kinds:
        details["creates_schedules"] = set()
        details["runs_agents"] = set()
    if kinds & {"duckdb_artifact", "duckdb_rows"}:
        details["writes_data"] = set()
    if "rich_document" in kinds:
        details["creates_documents"] = set()
    if "artifact_grant" in kinds:
        details["grants_access"] = set()
    agents = [resource for resource in manifest.managed if isinstance(resource, AgentSpec)]
    if agents:
        details["creates_agents"] = set()

    tools: set[str] = set()
    for definition in workflow_definitions:
        if not isinstance(steps := definition.get("steps"), list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            if step.get("type") == "run":
                details["runs_agents"] = set()
            if (
                step.get("type") == "program"
                and isinstance(program := step.get("program"), dict)
                and isinstance(declared := program.get("tools"), list)
            ):
                tools.update(_static_tool_ids(declared))
            # A tool_call step makes the release executable like a program does; its
            # literally written tool counts toward the areas consent covers (B0).
            if (
                step.get("type") == "tool_call"
                and isinstance(call := step.get("tool_call"), dict)
                and isinstance(tool := call.get("tool"), str)
                and (tool_id := _literal_tool_id(tool)) is not None
            ):
                tools.add(tool_id)

    program_names: dict[str, str] = {}
    hosts: set[str] = set()
    credentials: set[str] = set()
    for skill_id, specs in program_tools.items():
        for tool in specs:
            assert tool.recipe is not None and tool.recipe.program is not None
            program = tool.recipe.program
            program_names[tool.name] = skill_id
            if program.side_effects:
                tools.update(_static_tool_ids(list(program.tools)))
            hosts.update(program.network)
            credentials.update(credential.id for credential in program.credentials)

    def program_tool_title(name: str, skill_id: str) -> str:
        # The prefix that repeats the package or the declaring skill adds nothing: "journal_add_check" reads "Add check".
        prefix, separator, rest = name.partition("_")
        own = prefix.lower() in {manifest.name.lower(), skill_id}
        return _humanize(rest if separator and own else name)

    if program_names:
        details["runs_program_tools"] = {
            program_tool_title(name, skill_id) for name, skill_id in program_names.items()
        }
        technical["runs_program_tools"] = set(program_names)
    if tools:
        details["uses_tools"] = {_tool_area(tool) for tool in tools}
        technical["uses_tools"] = tools
    if hosts:
        details["network"] = hosts
        technical["network"] = hosts
    if credentials:
        details["credentials"] = {_humanize(name) for name in credentials}
        technical["credentials"] = credentials
    return [
        StoreCapability(
            code=code,
            label=label,
            detail=sorted(details[code]),
            technical=sorted(technical.get(code, ())),
        )
        for code, label in _CAPABILITY_LABELS.items()
        if code in details
    ]


def _capabilities(package: LoadedPackage) -> list[StoreCapability]:
    manifest = package.manifest
    definitions = [
        definition
        for resource in manifest.resources
        if isinstance(resource, WorkflowSpec)
        and isinstance(definition := static_workflow_definition(resource, package.read_asset), dict)
    ]
    tools = {
        skill_id: derive_program_tool_specs(
            {
                metadata["filename"]: content
                for metadata, content in load_system_skill_assets(skill_id)
            }
        )
        for skill_id in manifest.skills
    }
    return derive_capabilities(manifest, tools, definitions)


def _screenshots(
    manifest: PackageManifest,
    store: StoreSpec,
    source: PackageSource = "bundled",
) -> list[StoreScreenshot]:
    return [
        StoreScreenshot(url=media_url(manifest, source, image.src), caption=image.caption)
        for image in store.screenshots
    ]


def _description(package: LoadedPackage, text: ListingText | None) -> str:
    if text is not None and text.description_md is not None:
        return text.description_md
    asset = package.manifest.description_asset
    return package.read_asset(asset) if asset else ""


def _languages(package: LoadedPackage) -> list[str]:
    catalogs = package_catalogs(package.manifest, package.files)
    return catalogs.tags if catalogs is not None else []


def _resources(manifest: PackageManifest) -> list[StoreResource]:
    return [
        StoreResource(
            key=resource.key,
            kind=resource.kind,
            title=getattr(resource, "title", None) or resource.key,
        )
        for resource in manifest.resources
    ]


def _product(
    package: LoadedPackage,
    store: StoreSpec,
    configs: list[PackageConfigurationSummary],
    index: StoreIndex | None,
    wanted: str | None,
) -> StoreProduct:
    manifest = package.manifest
    text = listing_text(manifest, package.files, wanted)
    listing = _bundled_listing(package, store, configs, index, text)
    sections = (
        changelog_sections(package.read_asset(manifest.changelog_asset))
        if manifest.changelog_asset is not None
        else [(manifest.version, None, "")]
    )
    capabilities = _capabilities(package)
    return StoreProduct(
        **listing.model_dump(),
        description_md=_description(package, text),
        screenshots=_captions(_screenshots(manifest, store), text),
        versions=[
            StoreVersion(
                version=version,
                released_at=released_at,
                notes_md=notes,
                capabilities=capabilities,
                capabilities_grew=False,
                withdrawn=False,
                executable=False,
            )
            for version, released_at, notes in sorted(
                sections, key=lambda section: tuple(map(int, section[0].split("."))), reverse=True
            )
        ],
        capabilities=capabilities,
        information=StoreInformation(
            size_bytes=None,
            license=manifest.license,
            requires_cognis=manifest.requires_cognis,
            homepage=store.homepage,
            support=store.support,
            source_code=store.source,
            publisher_name=listing.publisher.name,
            source_label="Included with Cognis",
            languages=_languages(package),
        ),
        resources=_resources(manifest),
        configurations=configs,
        executable=False,
        got=None,
        audiences=[],
        can_install=[],
        publisher_can_manage=False,
        publisher_visibility=None,
    )


class StoreMedia(NamedTuple):
    """One Store image; ``immutable`` allows the browser to keep it for good."""

    content: bytes
    content_type: str
    immutable: bool


async def _checked_media(name: str, kinds: tuple[MediaKind, ...], raw: bytes) -> StoreMedia:
    """A fetched picture. One that is listed in several roles must pass the checks of each."""
    checked = await asyncio.to_thread(
        lambda: [check_store_media(name, kind, raw) for kind in kinds]
    )
    content, content_type = checked[0]
    return StoreMedia(content, content_type, immutable=False)


@dataclass
class _InstancePackage:
    """What the caller sees of one instance package."""

    releases: list[PackageVersionRow]  # visible to the caller, newest first
    shown: PackageVersionRow
    got: PackageAudienceRow | None
    publisher: StorePublisher
    # Names of the projects the caller can view that the package was made available to.
    available_for: list[str] = field(default_factory=list)
    source: PackageSource = "instance"
    # False for a fetched package outside the current offer: no Get and no Update.
    offered: bool = True
    remote: StoreRemoteSource | None = None


def _source_label(found: _InstancePackage) -> str:
    if found.remote is not None:
        return found.remote.instance
    return "Cognis Store" if found.source == "store" else "Shared in this Cognis"


class ConfigurationUpdate(NamedTuple):
    """A newer release for one setup: ``version`` is the one on offer, ``waiting_for_ok``
    says it needs the person's OK before it can be used."""

    available: bool
    version: str | None
    waiting_for_ok: bool


def _audience_ref(row: PackageAudienceRow) -> StoreAudienceRef:
    return StoreAudienceRef(
        type=row.audience_type,
        id=row.audience_ref if row.audience_type == "project" else None,
    )


class StoreCatalogService:
    """Read the Store: bundled packages, the instance packages the caller can see, the
    current offer of Cognis Store, and what trusted instances offer."""

    def __init__(self, packages: PackageService) -> None:
        self.packages = packages
        self.official_store = packages.store.official_store
        self.instances: InstanceCatalogs = packages.store.instances

    async def _configs(self, owner: str) -> defaultdict[str, list[PackageConfigurationSummary]]:
        configs: defaultdict[str, list[PackageConfigurationSummary]] = defaultdict(list)
        for config in await self.packages.read_configurations(owner):
            configs[config.package_id].append(config)
        return configs

    @staticmethod
    async def _got_rows(
        db: Any, owner: str, package_ids: list[str] | None
    ) -> dict[str, PackageAudienceRow]:
        statement = sa.select(PackageAudienceRow).where(
            PackageAudienceRow.audience_type == "user",
            PackageAudienceRow.audience_ref == owner,
            PackageAudienceRow.removed_at.is_(None),
        )
        if package_ids is not None:
            statement = statement.where(PackageAudienceRow.package_id.in_(package_ids))
        return {row.package_id: row for row in await db.scalars(statement)}

    @staticmethod
    async def _available_for(db: Any, owner: str, package_ids: list[str]) -> dict[str, list[str]]:
        """Per package, the projects it was made available to that the caller can view."""
        found: dict[str, list[str]] = {package_id: [] for package_id in package_ids}
        if not package_ids:
            return found
        # The audiences a caller reads: the same projects `_audiences` shows them.
        projects = await db.scalars(
            sa.select(PackageAudienceRow)
            .where(
                PackageAudienceRow.package_id.in_(package_ids),
                PackageAudienceRow.audience_type == "project",
                PackageAudienceRow.removed_at.is_(None),
            )
            .order_by(PackageAudienceRow.granted_at, PackageAudienceRow.audience_id)
        )
        for row in projects:
            project = await db.get(ProjectRow, row.audience_ref)
            if project is not None and role_satisfies(
                (await resolve_project_role(db, project, owner)).role, "view"
            ):
                found[row.package_id].append(str(project.name))
        return found

    async def _instance_packages(
        self,
        db: Any,
        owner: str,
        package_id: str | None = None,
        source: PackageSource = "instance",
    ) -> dict[str, _InstancePackage]:
        """The instance packages the caller can see, or has got, by package ID (B4 visibility).

        With another ``source``: the releases this instance fetched from there, outside the
        current offer (no Get, no Update).
        """
        statement = sa.select(PackageVersionRow).where(PackageVersionRow.source == source)
        if package_id is not None:
            statement = statement.where(PackageVersionRow.package_id == package_id)
        by_package: defaultdict[str, list[PackageVersionRow]] = defaultdict(list)
        for row in await db.scalars(statement):
            by_package[row.package_id].append(row)
        got_rows = await self._got_rows(db, owner, [package_id] if package_id else None)
        found: dict[str, _InstancePackage] = {}
        for pid, rows in by_package.items():
            visible = [row for row in rows if await release_visible_to(db, row, "user", owner)]
            visible.sort(key=lambda row: version_key(row.version), reverse=True)
            got = got_rows.get(pid)
            # Visibility (B4) decides who sees the listing: a person who got a release that
            # became private keeps it, but the Store no longer shows it to them. A package
            # without an unwithdrawn visible release has no live listing.
            shown = next((row for row in visible if row.withdrawn_at is None), None)
            if shown is None:
                continue
            if source == "federated":
                origin = RemoteSource.model_validate(shown.remote_source)
                found[pid] = _InstancePackage(
                    visible,
                    shown,
                    got,
                    _remote_publisher(origin.publisher_name, origin.publisher_handle),
                    source=source,
                    offered=False,
                    remote=StoreRemoteSource(
                        instance=origin_authority(origin.origin),
                        publisher_handle=origin.publisher_handle,
                        offered=False,
                    ),
                )
                continue
            publisher = await db.get(User, shown.published_by) if shown.published_by else None
            manifest = PackageManifest.model_validate(shown.manifest)
            found[pid] = _InstancePackage(
                visible,
                shown,
                got,
                StorePublisher(
                    id=manifest.publisher,
                    name=(publisher.name if publisher is not None else None) or manifest.publisher,
                    verified=False,
                ),
                source=source,
                offered=source == "instance",
            )
        for pid, names in (await self._available_for(db, owner, list(found))).items():
            found[pid].available_for = names
        return found

    @staticmethod
    def _instance_listing(
        found: _InstancePackage, configs: list[PackageConfigurationSummary]
    ) -> StoreListing | None:
        manifest = PackageManifest.model_validate(found.shown.manifest)
        if manifest.store is None:
            return None
        got = found.got
        return _listing(
            manifest,
            manifest.store,
            configs,
            publisher=found.publisher,
            source=found.source,
            installed_version=got.version if got is not None else None,
            update_available=found.offered
            and got is not None
            and (
                got.pending_version is not None
                or version_key(found.shown.version) > version_key(got.version)
            ),
            available_for=found.available_for,
            remote=found.remote,
        )

    async def _release_text(
        self, found: _InstancePackage, wanted: str | None
    ) -> ListingText | None:
        """The listing texts of the shown release in ``wanted``, read from its files.

        A release without ``locales/`` has none, so its files are not read for a card.
        A release whose archive cannot be read (missing or failing verification) keeps
        the manifest's texts on its card, so one release never hides the others; its
        product page still refuses to open.
        """
        if PackageManifest.model_validate(found.shown.manifest).default_language is None:
            return None
        try:
            package, _ = await load_release(
                self.packages.factory,
                self.packages.runtime.artifact_store,
                found.shown.package_id,
                found.shown.version,
            )
        except (PackageError, OSError) as exc:
            logger.warning(
                "package listing not localized",
                extra={
                    "extra_data": {
                        "package_id": found.shown.package_id,
                        "version": found.shown.version,
                        "error_class": type(exc).__name__,
                        "error_code": getattr(exc, "code", None),
                    }
                },
            )
            return None
        return await asyncio.to_thread(listing_text, package.manifest, package.files, wanted)

    async def catalog(self, owner: str) -> StoreCatalog:
        """List the bundled packages, the instance packages the caller can see, the current
        offer of Cognis Store (merged by package ID in that order) and the packages of
        trusted instances, whose IDs nobody else has."""
        installed = await self.packages.installed_bundled_packages()
        configs = await self._configs(owner)
        status, index = await self.official_store.status()
        wanted = await person_language(self.packages.factory, owner)
        listings = [
            _bundled_listing(
                package,
                store,
                configs[package_id],
                index,
                await asyncio.to_thread(listing_text, package.manifest, package.files, wanted),
            )
            for package_id, (package, _) in sorted(installed.items())
            if (store := package.manifest.store) is not None
        ]
        async with self.packages.factory() as db:
            instance = await self._instance_packages(db, owner)
        for package_id, found in sorted(instance.items()):
            if (listing := self._instance_listing(found, configs[package_id])) is not None:
                listings.append(_localized(listing, await self._release_text(found, wanted)))
        offered: list[IndexPackage] = []
        if index is not None:
            local = await self.packages.store.local_package_ids()
            offered = [
                entry for entry in index.packages if entry.store_package and entry.id not in local
            ]
            async with self.packages.factory() as db:
                ids = [entry.id for entry in offered]
                got = await self._got_rows(db, owner, ids)
                available_for = await self._available_for(db, owner, ids)
            listings.extend(
                _store_listing(
                    index,
                    entry,
                    configs[entry.id],
                    got.get(entry.id),
                    available_for[entry.id],
                    wanted,
                )
                for entry in offered
            )
        instances, remote = await self._remote_listings(owner, configs, wanted)
        hero = index.featured.hero if index is not None and index.featured else None
        featured = next((listing for listing in listings if listing.package_id == hero), None)
        if featured is None:
            # No hero this instance lists: the first bundled app (C4).
            featured = next(
                (item for item in listings if item.source == "bundled" and item.kind == "app"),
                None,
            )
        if featured is None:
            featured = next(
                (listing for listing in listings if listing.banner_url is not None), None
            )
        # Added last: Cognis never features a package of another instance.
        listings.extend(remote)
        newest = sorted(
            (entry for entry in offered if entry.versions[0].released_at is not None),
            key=lambda entry: (entry.versions[0].released_at, entry.id),
            reverse=True,
        )
        return StoreCatalog(
            categories=[
                StoreCategory(id=category, label=category.capitalize())
                for category in get_args(StoreCategoryId)
            ],
            featured=featured,
            listings=listings,
            store_status=status,
            new_on_store=[entry.id for entry in newest[:8]],
            heroes=_heroes(index, listings),
            instances=instances,
        )

    async def _remote_listings(
        self,
        owner: str,
        configs: Mapping[str, list[PackageConfigurationSummary]],
        wanted: str | None,
    ) -> tuple[list[StoreInstance], list[StoreListing]]:
        """What trusted instances offer, and what the caller has from one that does not any more.

        Reads copies only, so no other instance delays the Store.
        """
        catalogs = await self.instances.catalogs()
        offered = {item.entry.id: item for catalog in catalogs for item in catalog.packages}
        async with self.packages.factory() as db:
            fetched = await self._instance_packages(db, owner, source="federated")
            got = await self._got_rows(db, owner, list(offered))
            available_for = await self._available_for(db, owner, list(offered))
        listings = [
            _remote_listing(
                package,
                configs.get(package_id, []),
                got.get(package_id),
                available_for[package_id],
                wanted,
            )
            for package_id, package in offered.items()
        ]
        for package_id, found in sorted(fetched.items()):
            if package_id in offered or (
                found.got is None and not found.available_for and not configs.get(package_id)
            ):
                continue
            listing = self._instance_listing(found, configs.get(package_id, []))
            if listing is not None:
                listings.append(_localized(listing, await self._release_text(found, wanted)))
        return [
            StoreInstance(
                instance=origin_authority(item.origin), status=item.status, asking=item.asking
            )
            for item in catalogs
        ], listings

    async def listing(self, owner: str, package_id: str) -> StoreListing | None:
        """The caller's listing of one instance package, if they can see it."""
        async with self.packages.factory() as db:
            found = (await self._instance_packages(db, owner, package_id)).get(package_id)
        if found is None:
            return None
        configs = [
            item
            for item in await self.packages.read_configurations(owner)
            if item.package_id == package_id
        ]
        listing = self._instance_listing(found, configs)
        if listing is None:
            return None
        wanted = await person_language(self.packages.factory, owner)
        return _localized(listing, await self._release_text(found, wanted))

    async def configuration_update(
        self, owner: str, package_id: str, pinned_version: str
    ) -> ConfigurationUpdate:
        """Whether a setup pinned to ``pinned_version`` has a newer release on offer.

        Uses the catalog's own ``update_available`` (an audience with a newer release or one
        waiting for its OK); a package whose current release is newer than the pin (a bundled
        package a later Cognis ships, or an update already accepted) also counts.
        """
        listing = next(
            (
                item
                for item in (await self.catalog(owner)).listings
                if item.package_id == package_id
            ),
            None,
        )
        if listing is None:
            return ConfigurationUpdate(False, None, False)
        async with self.packages.factory() as db:
            got = (await self._got_rows(db, owner, [package_id])).get(package_id)
        pending = got.pending_version if got is not None else None
        waiting = listing.update_available and pending is not None
        newer_than_pin = listing.installed_version is not None and version_key(
            listing.installed_version
        ) > version_key(pinned_version)
        if not (listing.update_available or newer_than_pin):
            return ConfigurationUpdate(False, None, False)
        version = pending if waiting else listing.latest_version
        return ConfigurationUpdate(
            True, version if listing.update_available else listing.installed_version, waiting
        )

    async def product(self, owner: str, package_id: str) -> StoreProduct | None:
        """Return the product page of one listed package, if the caller can see it."""
        installed = await self.packages.installed_bundled_packages()
        configs = [
            item
            for item in await self.packages.read_configurations(owner)
            if item.package_id == package_id
        ]
        if package_id in installed:
            package, _ = installed[package_id]
            if (store := package.manifest.store) is None:
                return None
            _status, index = await self.official_store.status()
            wanted = await person_language(self.packages.factory, owner)
            return await asyncio.to_thread(_product, package, store, configs, index, wanted)
        if is_federated(package_id):
            offered = await self.instances.package(package_id)
            if offered is not None:
                return await self._remote_product(owner, offered, configs)
            return await self._instance_product(owner, package_id, configs, source="federated")
        if not await self.packages.store.from_store(package_id):
            return await self._instance_product(owner, package_id, configs)
        _status, index = await self.official_store.status()
        entry = index.package(package_id) if index is not None else None
        if index is not None and entry is not None and entry.store_package:
            return await self._store_product(owner, index, entry, configs)
        return await self._instance_product(owner, package_id, configs, source="store")

    async def _store_product(
        self,
        owner: str,
        index: StoreIndex,
        entry: IndexPackage,
        configs: list[PackageConfigurationSummary],
    ) -> StoreProduct:
        """The product page of an offered store package, from the verified index only.

        Browsing never downloads an archive: what the release sets up and its config
        schema are read once it is fetched (``package_get``).
        """
        shown = entry.shown
        offered_rows = [
            _offer_row(entry, item) for item in entry.versions if item.install_blocked is None
        ]
        shown_row = _offer_row(entry, shown)
        async with self.packages.factory() as db:
            got = (await self._got_rows(db, owner, [entry.id])).get(entry.id)
            available_for = (await self._available_for(db, owner, [entry.id]))[entry.id]
            found = _InstancePackage(
                offered_rows, shown_row, got, _index_publisher(index, entry), available_for
            )
            user = await db.get(User, owner)
            read_only = user is None or not user.is_active or user.role == "viewer"
            audiences, installed = await self._audiences(
                db, owner, entry.id, found, read_only=read_only
            )
            can_install = (
                await self._can_install(db, owner, found, installed)
                if shown.install_blocked is None
                else []
            )
        wanted = await person_language(self.packages.factory, owner)
        listing = _store_listing(index, entry, configs, got, available_for, wanted)
        text = shown.listing_in(wanted)
        ascending = list(reversed(entry.versions))
        versions = [
            StoreVersion(
                version=item.version,
                released_at=item.released_at,
                notes_md=item.notes_md,
                capabilities=list(item.capabilities),
                capabilities_grew=position > 0
                and capabilities_grew(
                    _offer_row(entry, ascending[position - 1]), _offer_row(entry, item)
                ),
                withdrawn=False,
                executable=item.executable,
                release_digest=item.archive.sha256 if item.archive is not None else None,
                install_blocked=item.install_blocked,
                requires_cognis=item.requires_cognis,
            )
            for position, item in enumerate(ascending)
        ]
        return _offered_product(
            listing,
            entry,
            text,
            source_label="Cognis Store",
            versions=list(reversed(versions)),
            capabilities=list(shown.capabilities),
            executable=shown.executable,
            configurations=configs,
            got=got,
            audiences=audiences,
            can_install=can_install,
        )

    async def _remote_product(
        self,
        owner: str,
        package: RemotePackage,
        configs: list[PackageConfigurationSummary],
        *,
        ask_again: bool = True,
    ) -> StoreProduct | None:
        """The product page of a package that a trusted instance offers.

        What it can do is read from its archive, which is downloaded for this page unless
        this instance fetched or read it before. Without that nobody can get it. Whoever
        has the app already then sees the release that they have.
        """
        entry, shown = package.entry, package.entry.shown
        assert shown.archive is not None
        listed = {item.version: item for item in entry.versions}
        async with self.packages.factory() as db:
            fetched = {
                row.version: row
                for row in await db.scalars(
                    sa.select(PackageVersionRow).where(PackageVersionRow.package_id == entry.id)
                )
            }
        known = fetched.get(shown.version)
        blocked: StoreInstallBlocked | None = shown.install_blocked
        requires_cognis = shown.requires_cognis
        if not package.answering:
            blocked = "instance_unreachable"
        elif known is not None:
            source = RemoteSource.model_validate(known.remote_source)
            if source.release_digest != shown.archive.sha256:
                blocked = "not_usable"
            elif known.withdrawn_at is not None:
                # Nobody used it for a while. Getting it reads the archive again, so does this.
                known = None
        if known is None and blocked is None:
            try:
                inspected = await self.instances.inspect(package, shown)
            except PackageError as exc:
                if exc.code == "not_offered" and ask_again:
                    await asyncio.shield(self.instances.ask(package.origin))
                    fresh = await self.instances.package(entry.id)
                    if fresh is not None:
                        return await self._remote_product(owner, fresh, configs, ask_again=False)
                    return await self._instance_product(
                        owner, entry.id, configs, source="federated"
                    )
                blocked = (
                    "instance_unreachable" if exc.code == "instance_unavailable" else "not_usable"
                )
            else:
                blocked, requires_cognis = inspected.install_blocked, inspected.requires_cognis
                known = _inspected_row(package, shown, inspected)
        if blocked in {"instance_unreachable", "not_usable"}:
            mine = await self._instance_product(owner, entry.id, configs, source="federated")
            if mine is not None:
                return mine.model_copy(update={"install_blocked": blocked})
        async with self.packages.factory() as db:
            got = (await self._got_rows(db, owner, [entry.id])).get(entry.id)
            available_for = (await self._available_for(db, owner, [entry.id]))[entry.id]
            held = set(
                await db.scalars(
                    sa.select(PackageAudienceRow.version).where(
                        PackageAudienceRow.package_id == entry.id,
                        PackageAudienceRow.removed_at.is_(None),
                    )
                )
            )
            # What this instance knows from archives: the offered releases that it read, and
            # those that people here have.
            releases = {
                version: row
                for version, row in fetched.items()
                if version in listed or version in held
            }
            if known is not None:
                releases[shown.version] = known
            newest_first = sorted(
                releases.values(), key=lambda row: version_key(row.version), reverse=True
            )
            found = _InstancePackage(
                newest_first,
                known or _unread_row(package, shown),
                got,
                _remote_publisher(package.publisher_name, package.publisher_handle),
                available_for,
                source="federated",
                offered=blocked is None,
            )
            user = await db.get(User, owner)
            read_only = user is None or not user.is_active or user.role == "viewer"
            audiences, installed = await self._audiences(
                db, owner, entry.id, found, read_only=read_only
            )
            can_install = (
                await self._can_install(db, owner, found, installed) if blocked is None else []
            )
        wanted = await person_language(self.packages.factory, owner)
        listing = _remote_listing(package, configs, got, available_for, wanted)
        listing.install_blocked, listing.requires_cognis = blocked, requires_cognis
        if blocked is not None:
            listing.update_available = False
        ascending = list(reversed(newest_first))
        versions = [
            StoreVersion(
                version=row.version,
                released_at=row.released_at.date() if row.released_at else None,
                notes_md=listed[row.version].notes_md if row.version in listed else "",
                capabilities=[
                    StoreCapability.model_validate(item) for item in row.capabilities or []
                ],
                capabilities_grew=index > 0 and capabilities_grew(ascending[index - 1], row),
                withdrawn=False,
                executable=row.executable,
                release_digest=row.release_digest,
            )
            for index, row in enumerate(ascending)
        ]
        return _offered_product(
            listing,
            entry,
            shown.listing_in(wanted),
            source_label=package.instance,
            versions=list(reversed(versions)),
            capabilities=[
                StoreCapability.model_validate(item) for item in found.shown.capabilities or []
            ],
            executable=bool(found.shown.executable),
            configurations=configs,
            got=got,
            audiences=audiences,
            can_install=can_install,
        )

    @staticmethod
    async def _update_preview(
        db: Any, found: _InstancePackage, row: PackageAudienceRow
    ) -> StoreUpdatePreview | None:
        """What the audience's next release adds, by the rule that decides consent.

        The next release is the one waiting for the OK while the caller can still see it,
        else the newest the caller sees when it is newer than the audience's. What changed
        is told only when the release the audience has is one the caller can see; whether
        an OK is needed always is.
        """
        shown = found.shown.version
        listed = {release.version: release for release in found.releases}
        target_version = (
            row.pending_version
            if row.pending_version in listed
            else shown
            if version_key(shown) > version_key(row.version)
            else None
        )
        target = listed.get(target_version) if target_version else None
        current = await db.get(PackageVersionRow, (row.package_id, row.version))
        if target is None or current is None:
            return None
        growth = capability_growth(current, target)
        items: list[StoreGrowthItem] = []
        if row.version in listed:
            items = [
                StoreGrowthItem(
                    code=code,
                    new_capability=code in growth.new_codes,
                    items=growth.added.get(code, []),
                )
                for code in sorted({*growth.new_codes, *growth.added})
            ]
        return StoreUpdatePreview(
            to_version=target.version,
            needs_ok=growth.grew,
            becomes_executable=growth.becomes_executable,
            items=items,
        )

    async def _audiences(
        self, db: Any, owner: str, package_id: str, found: _InstancePackage, *, read_only: bool
    ) -> tuple[list[StoreAudience], set[tuple[str, str | None]]]:
        """The audiences the caller can see, and the (type, id) pairs already installed."""
        rows = list(
            await db.scalars(
                sa.select(PackageAudienceRow)
                .where(
                    PackageAudienceRow.package_id == package_id,
                    PackageAudienceRow.removed_at.is_(None),
                )
                .order_by(PackageAudienceRow.granted_at, PackageAudienceRow.audience_id)
            )
        )
        shown: list[StoreAudience] = []
        for row in rows:
            if row.audience_type == "user":
                if row.audience_ref != owner:
                    continue
                label = "You"
            elif row.audience_type == "instance":
                label = "Everyone in this Cognis"
            else:
                project = await db.get(ProjectRow, row.audience_ref)
                if project is None or not role_satisfies(
                    (await resolve_project_role(db, project, owner)).role, "view"
                ):
                    continue
                label = str(project.name)
            can_manage = not read_only and await manages_audience(
                db, owner, row.audience_type, row.audience_ref
            )
            shown.append(
                StoreAudience(
                    audience=_audience_ref(row),
                    label=label,
                    version=row.version,
                    pending_version=row.pending_version,
                    can_manage=can_manage,
                    update=await self._update_preview(db, found, row)
                    if can_manage and found.offered
                    else None,
                )
            )
        installed = {(row.audience_type, row.audience_ref) for row in rows}
        return shown, installed

    async def _can_install(
        self,
        db: Any,
        owner: str,
        found: _InstancePackage,
        installed: set[tuple[str, str | None]],
    ) -> list[StoreAudienceRef]:
        """The audiences the caller may install the shown release for (none for viewers)."""
        user = await db.get(User, owner)
        shown = found.shown
        if user is None or not user.is_active or user.role == "viewer" or shown.withdrawn_at:
            return []
        options: list[StoreAudienceRef] = []
        if ("user", owner) not in installed:
            options.append(StoreAudienceRef(type="user"))
        for project in await list_projects_for_user(db, owner):
            if (
                ("project", project.project_id) not in installed
                and role_satisfies((await resolve_project_role(db, project, owner)).role, "manage")
                and await release_visible_to(db, shown, "project", project.project_id)
            ):
                options.append(StoreAudienceRef(type="project", id=project.project_id))
        if (
            user.role == "admin"
            and ("instance", "") not in installed
            and await release_visible_to(db, shown, "instance", "")
        ):
            options.append(StoreAudienceRef(type="instance"))
        return options

    async def _instance_product(
        self,
        owner: str,
        package_id: str,
        configs: list[PackageConfigurationSummary],
        source: PackageSource = "instance",
    ) -> StoreProduct | None:
        """The product page of an instance package, or of a fetched package outside the
        current offer, built from its releases in package storage.

        A fetched package outside the offer (delisted, its source off or unreachable) has a
        page only for callers with an audience or setup of it, without Get or Update.
        """
        async with self.packages.factory() as db:
            found = (await self._instance_packages(db, owner, package_id, source)).get(package_id)
            if found is None:
                return None
            user = await db.get(User, owner)
            read_only = user is None or not user.is_active or user.role == "viewer"
            audiences, installed = await self._audiences(
                db, owner, package_id, found, read_only=read_only
            )
            if not found.offered and not audiences and not configs:
                return None
            can_install = (
                await self._can_install(db, owner, found, installed) if found.offered else []
            )
            published_by_owner = not read_only and bool(
                await db.scalar(
                    sa.select(sa.func.count()).where(
                        PackageVersionRow.package_id == package_id,
                        PackageVersionRow.published_by == owner,
                    )
                )
            )
            target_usernames = (
                await usernames_by_email(db, found.shown.visibility_targets or [])
                if published_by_owner and found.shown.visibility == "people"
                else {}
            )
        listing = self._instance_listing(found, configs)
        if listing is None:
            return None
        shown = found.shown
        package, _ = await load_release(
            self.packages.factory, self.packages.runtime.artifact_store, package_id, shown.version
        )
        manifest, store = package.manifest, package.manifest.store
        assert store is not None
        wanted = await person_language(self.packages.factory, owner)
        text = await asyncio.to_thread(listing_text, manifest, package.files, wanted)
        listing = _localized(listing, text)
        notes = {
            version: text
            for version, _date, text in (
                changelog_sections(package.read_asset(manifest.changelog_asset))
                if manifest.changelog_asset is not None
                else []
            )
        }
        ascending = list(reversed(found.releases))
        versions = [
            StoreVersion(
                version=row.version,
                released_at=row.released_at.date() if row.released_at else None,
                notes_md=notes.get(row.version, ""),
                capabilities=[
                    StoreCapability.model_validate(item) for item in row.capabilities or []
                ],
                capabilities_grew=index > 0 and capabilities_grew(ascending[index - 1], row),
                withdrawn=row.withdrawn_at is not None,
                executable=row.executable,
                release_digest=row.release_digest,
            )
            for index, row in enumerate(ascending)
        ]
        got = found.got
        return StoreProduct(
            **listing.model_dump(),
            description_md=_description(package, text),
            screenshots=_captions(_screenshots(manifest, store, found.source), text),
            versions=list(reversed(versions)),
            capabilities=[
                StoreCapability.model_validate(item) for item in shown.capabilities or []
            ],
            information=StoreInformation(
                size_bytes=shown.size_bytes,
                license=manifest.license,
                requires_cognis=manifest.requires_cognis,
                homepage=store.homepage,
                support=store.support,
                source_code=store.source,
                publisher_name=listing.publisher.name,
                source_label=_source_label(found),
                languages=await asyncio.to_thread(_languages, package),
            ),
            resources=_resources(manifest),
            configurations=configs,
            executable=shown.executable,
            got=StoreGot(version=got.version, pending_version=got.pending_version)
            if got is not None
            else None,
            audiences=audiences,
            can_install=can_install,
            publisher_can_manage=published_by_owner,
            publisher_visibility=StorePublisherVisibility(
                visibility=shown.visibility,
                targets=list(shown.visibility_targets or []),
                target_usernames=target_usernames,
            )
            if published_by_owner
            else None,
            offered_to_instances=await self.packages.store.offers.is_offered(package_id)
            if published_by_owner and await self.packages.store.offers.available()
            else None,
        )

    async def media(
        self, owner: str, package_id: str, version: str, path: str
    ) -> StoreMedia | None:
        """Read only the requested version's exact declared media path.

        Bundled media is immutable for every reader; an instance release's media is
        only as long-lived as the caller's right to see it, and a withdrawn release
        has none, for its publisher too.
        """
        installed = await self.packages.installed_bundled_packages()
        if package_id in installed:
            package, _ = installed[package_id]
        else:
            async with self.packages.factory() as db:
                found = (await self._instance_packages(db, owner, package_id)).get(package_id)
                allowed = found is not None and any(
                    row.version == version and row.withdrawn_at is None for row in found.releases
                )
            if not allowed:
                return None
            try:
                package, _ = await load_release(
                    self.packages.factory,
                    self.packages.runtime.artifact_store,
                    package_id,
                    version,
                )
            except PackageError:
                return None
        store = package.manifest.store
        if (
            package.manifest.version != version
            or store is None
            or (kind := store.media_kind(path)) is None
        ):
            return None
        try:
            content, content_type = await asyncio.to_thread(
                lambda: read_store_media(package.files, path, kind)
            )
        except ManifestError:
            return None
        return StoreMedia(content, content_type, immutable=package_id in installed)

    async def store_media(
        self, owner: str, package_id: str, version: str, name: str
    ) -> StoreMedia | None:
        """One media file of a package version from Cognis Store (C3) or another instance.

        Offered versions: only names the verified index lists for that version, fetched
        within the kind's limit and checked against the index digest before decoding,
        then the package media checks. A fetched release outside the current offer is
        served from package storage to callers with an audience or setup of it. Never
        stored on the server.
        """
        try:
            check_package_id(package_id)
            check_version(version)
            if is_federated(package_id):
                return await self._remote_media(owner, package_id, version, name)
            check_media_name(name)
        except PackageError:
            return None
        if not await self.packages.store.from_store(package_id):
            return None
        _status, index = await self.official_store.status()
        entry = index.package(package_id) if index is not None else None
        offered = entry.version(version) if entry is not None and entry.store_package else None
        if entry is not None and offered is not None:
            kinds = offered.store.media_kinds(name)
            if not kinds:
                return None
            try:
                raw = await self.official_store.media(entry, offered, name, kinds)
                return await _checked_media(name, kinds, raw)
            except (PackageError, ManifestError):
                return None
        return await self._fetched_store_media(owner, package_id, version, name, "store")

    async def _remote_media(
        self, owner: str, package_id: str, version: str, name: str
    ) -> StoreMedia | None:
        """A picture that another instance lists, or one of the release that people here have.

        The listing names pictures by their digest and an archive by its own file names, so
        a name cannot mean both.
        """
        package = await self.instances.package(package_id)
        offered = package.entry.version(version) if package is not None else None
        if package is not None and offered is not None:
            kinds = offered.store.media_kinds(name)
            if kinds:
                try:
                    raw = await self.instances.media(package, offered, name, kinds)
                    return await _checked_media(name, kinds, raw)
                except (PackageError, ManifestError):
                    return None
        return await self._fetched_store_media(owner, package_id, version, name, "federated")

    async def publisher_avatar(self, publisher_id: str) -> StoreMedia | None:
        """The GitHub avatar of a publisher in the verified Cognis Store index (C3).

        Fetched through the store transport within the avatar limit, checked against
        the index digest before decoding, then the image checks. Never cached on the
        server.
        """
        try:
            check_publisher_id(publisher_id)
        except PackageError:
            return None
        _status, index = await self.official_store.status()
        publisher = index.publishers.get(publisher_id) if index is not None else None
        if publisher is None or publisher.avatar is None:
            return None
        try:
            raw = await self.official_store.publisher_avatar(publisher_id, publisher.avatar)
            content, content_type = await asyncio.to_thread(check_publisher_avatar, raw)
        except (PackageError, ManifestError):
            return None
        return StoreMedia(content, content_type, immutable=False)

    async def _fetched_store_media(
        self,
        owner: str,
        package_id: str,
        version: str,
        name: str,
        source: Literal["store", "federated"],
    ) -> StoreMedia | None:
        configs = [
            item
            for item in await self.packages.read_configurations(owner)
            if item.package_id == package_id
        ]
        async with self.packages.factory() as db:
            found = (await self._instance_packages(db, owner, package_id, source)).get(package_id)
            if found is None or not any(row.version == version for row in found.releases):
                return None
            if not configs:
                audiences, _installed = await self._audiences(
                    db, owner, package_id, found, read_only=True
                )
                if not audiences:
                    return None
        try:
            package, _row = await load_release(
                self.packages.factory, self.packages.runtime.artifact_store, package_id, version
            )
        except PackageError:
            return None
        store = package.manifest.store
        path = f"media/{name}"
        kinds = store.media_kinds(path) if store is not None else ()
        if not kinds:
            return None
        try:
            checked = await asyncio.to_thread(
                lambda: [read_store_media(package.files, path, kind) for kind in kinds]
            )
        except ManifestError:
            return None
        content, content_type = checked[0]
        return StoreMedia(content, content_type, immutable=False)
