"""Package manifests (``cognis-package.json``): model, validation and bundled discovery.

A bundled package is a directory with ``cognis-package.json`` at its root under
``cognis/system_skills``; an instance release is a published archive. Every path
in the manifest is relative to the package root, read through ``PackageFiles``.
"""

from __future__ import annotations

import hashlib
import json
import re
import zlib
from dataclasses import dataclass
from datetime import date
from functools import cache
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

from markdown_it import MarkdownIt
from packaging.version import Version
from PIL import Image, ImageSequence
from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    ValidationError,
    model_validator,
)

from cognis.core.deliverable_media import RICH_MEDIA_MAX_DIMENSION, RICH_MEDIA_MAX_PIXELS
from cognis.core.packages.capabilities import CAPABILITIES, core_capability, is_custom
from cognis.core.packages.config_schema import check_schema
from cognis.core.packages.files import DirectoryPackageFiles, PackageFileLimitError, PackageFiles
from cognis.core.svg_sanitizer import sanitize_svg
from cognis.models.hooks import HookDefinition

MANIFEST_FILENAME = "cognis-package.json"
BUNDLED_ROOT = Path(__file__).resolve().parents[2] / "system_skills"
_KEY = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"
StoreCategoryId = Literal[
    "productivity", "home", "family", "money", "health", "work", "developer", "fun"
]
# Where a package came from: with Cognis, published here, or fetched from Cognis Store or
# from another Cognis instance.
PackageSource = Literal["bundled", "instance", "store", "federated"]
_IMAGE_FORMATS = {".png": "PNG", ".webp": "WEBP", ".jpg": "JPEG", ".jpeg": "JPEG"}
_SEMVER = r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"


class ManifestError(ValueError):
    """A package manifest is invalid."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class IconSpec(_Model):
    """An icon from the icon set (``name``) or a package asset.

    ``image`` names one of the package's ``images``: the header icon of the app's entry
    document when its template sets none (``metadata.viewer_identity.icon``).
    """

    name: str | None = None
    asset: str | None = None
    image: str | None = None


class AppSpec(_Model):
    """How a configuration appears as an app."""

    icon: IconSpec
    accent: str
    category: str
    # Resource key of the document the tile opens.
    entry: str
    personal_only: bool = False


PACKAGE_IMAGE_NAME = r"^[a-z][a-z0-9_]{0,47}$"
# Raster images up to a Store screenshot's size; an SVG only as the sanitized app icon.
PACKAGE_IMAGE_LIMIT = 1536 * 1024
PACKAGE_ICON_SVG_LIMIT = 64 * 1024


class PackageImageSpec(_Model):
    """A static image the package ships in ``images/`` for its documents.

    Setup saves it as a file of the owner; a template names it as ``pkg:<name>`` in a media
    reference (``planner.resolve_package_images``).
    """

    name: Annotated[str, Field(pattern=PACKAGE_IMAGE_NAME)]
    path: str
    alt: str = Field(default="", max_length=200)


class PackageHookSpec(_Model):
    """A hook the app brings, as ``app:<package id>:<name>``.

    It exists for the person who set the app up (``core.hooks.installed_app_hooks``)
    and runs only on agents they enable it for. It is a prompt: it runs with the
    agent's own tools and authorization, never code of the package.
    """

    name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")]
    definition: HookDefinition

    @model_validator(mode="after")
    def _prompt_only(self) -> PackageHookSpec:
        if self.definition.action != "prompt":
            raise ValueError(f"hook {self.name!r}: an app hook must be a prompt")
        # Imported here: hook management builds on the store, the manifest must not.
        from cognis.core.hooks import HookError, validate_hook

        try:
            validate_hook(self.definition)
        except HookError as exc:
            raise ValueError(f"hook {self.name!r}: {exc}") from exc
        return self


class StoreScreenshotSpec(_Model):
    """A package screenshot and its short caption."""

    src: str
    caption: str = Field(max_length=80)


# The first Cognis that reads ``store.source``; older ones reject a manifest that has it.
SOURCE_REQUIRES_COGNIS = "0.28.0"


class StoreSpec(_Model):
    """Metadata and media for a package's Store listing."""

    tagline: str = Field(max_length=80)
    category: StoreCategoryId
    keywords: list[str] = Field(default_factory=list, max_length=8)
    icon: str
    banner: str | None = None
    screenshots: list[StoreScreenshotSpec] = Field(default_factory=list, max_length=8)
    homepage: str | None = None
    support: str | None = None
    # Where the package's source can be read and improved. Cognis before 0.28.0 rejects a
    # manifest with this field, so a version that sets it must require at least
    # SOURCE_REQUIRES_COGNIS (checked in ``PackageManifest``).
    source: str | None = Field(default=None, max_length=2000, pattern=r"^https://\S+$")

    def media_kind(self, path: str) -> Literal["icon", "banner", "screenshot"] | None:
        """Return the role of an exactly declared media path."""
        if path == self.icon:
            return "icon"
        if path == self.banner:
            return "banner"
        if any(image.src == path for image in self.screenshots):
            return "screenshot"
        return None

    def media_kinds(self, path: str) -> tuple[Literal["icon", "banner", "screenshot"], ...]:
        """Return every role of an exactly declared media path; one file may have several."""
        kinds: list[Literal["icon", "banner", "screenshot"]] = []
        if path == self.icon:
            kinds.append("icon")
        if path == self.banner:
            kinds.append("banner")
        if any(image.src == path for image in self.screenshots):
            kinds.append("screenshot")
        return tuple(kinds)


class AdoptInputSpec(_Model):
    """A live object the person names to adopt an existing deployment."""

    title: str
    widget: Literal["artifact"] = Field(alias="x-cognis")
    filter: dict[str, Any] | None = Field(default=None, alias="x-cognis-filter")


class DiscoverSpec(_Model):
    """One slot of live state discovered before an adopt plan derives config.

    ``schedule`` finds the owner's schedules whose fields equal ``where`` (paths
    such as ``vars.journal``); ``many`` keys several by one field (one slot per
    agent). ``duckdb_rows`` reads a key/value table; ``rich_document`` finds a
    document lineage and the label language its title matches.
    """

    kind: Literal["schedule", "duckdb_rows", "rich_document"]
    where: dict[str, Any] = Field(default_factory=dict)
    many: str | None = None
    known_vars: list[str] = Field(default_factory=list)
    artifact: Any = None
    alias: str = "t"
    table: str | None = None
    key_column: str | None = None
    value_column: str | None = None
    lineage: Any = None
    template: str | None = None


class AdoptSpec(_Model):
    """How an existing deployment is adopted."""

    inputs: dict[str, AdoptInputSpec]
    discover: dict[str, DiscoverSpec] = Field(default_factory=dict)
    config: dict[str, Any]


class _Resource(_Model):
    key: Annotated[str, Field(pattern=_KEY)]
    when: Any = None
    for_each: Any = None
    for_each_key: Any = None
    # Items with the same key collapse into the first instead of being an error.
    distinct: bool = False


class KeyValueTable(_Model):
    """A key/value table inside a data artifact."""

    table: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]*$")]
    key_column: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]*$")]
    value_column: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]*$")]


class VersionSpec(_Model):
    """The row of ``meta`` that names the schema version an existing artifact must have."""

    key: str
    value: str
    message: str
    # Older versions an update may move to ``value``: the planner then reruns every
    # maintain step, and one of them must set ``key`` to ``value`` in the same commit,
    # so a failed migration leaves the old version and can be planned again. With
    # upgrades, versions are integers and only move up.
    upgrade_from: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _distinct_upgrades(self) -> VersionSpec:
        if len(set(self.upgrade_from)) != len(self.upgrade_from):
            raise ValueError("version.upgrade_from lists distinct versions")
        if self.upgrade_from and not all(v.isdigit() for v in [self.value, *self.upgrade_from]):
            raise ValueError("version.upgrade_from needs integer versions")
        if any(int(v) >= int(self.value) for v in self.upgrade_from):
            raise ValueError("version.upgrade_from lists only versions lower than value")
        return self


class MaintainSpec(_Model):
    """Idempotent SQL run when its digest differs from the one stored in ``digest_row``,
    or when an earlier step of the resource runs (its views may read what that step defines)."""

    name: str
    sql: Any
    digest_row: str


class RehearseSpec(_Model):
    """Work the app runs on its data (a merge, say) that a plan tries on a throwaway copy
    of the existing data after its maintain steps, so an update that would break it
    shows as a plan warning before apply. Its statements run in order with ``params``,
    as the agent ``agent`` names (the one that does this work), else as the owner."""

    name: str
    title: str
    sql: Any
    params: dict[str, Any] = Field(default_factory=dict)
    agent: Any = None


class DataHealthSpec(_Model):
    """What an app's health reads in its data: one row per thing the app should keep
    reading (a source), as ``label``, ``since`` (when it was last read, as text) and
    ``stale_at`` (a timestamp from which that is too long ago, or NULL).

    The answer is kept for the data file's revision, so the query must not depend on the
    current time or on who asks.
    """

    sql: str


class DuckDBArtifactSpec(_Resource):
    """A DuckDB data artifact the owner publishes; never deleted by the package."""

    kind: Literal["duckdb_artifact"]
    use_package_label: bool = False
    alias: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    title: str
    adopt_input: str | None = None
    create_sql: list[Any]
    create_params: dict[str, Any] = Field(default_factory=dict)
    meta: KeyValueTable
    version: VersionSpec
    maintain: list[MaintainSpec] = Field(default_factory=list)
    rehearse: list[RehearseSpec] = Field(default_factory=list)
    health: DataHealthSpec | None = None


class DuckDBRowsSpec(_Resource):
    """Managed key/value rows; ``null`` means no value (absent or empty)."""

    kind: Literal["duckdb_rows"]
    artifact: Any
    alias: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    table: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]*$")]
    key_column: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]*$")]
    value_column: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]*$")]
    rows: dict[str, Any]
    # Appended in the same commit when rows change, in order.
    event_sql: str | list[str] | None = None


class ArtifactGrantSpec(_Resource):
    """An agent's access to an artifact."""

    kind: Literal["artifact_grant"]
    artifact: Any
    agent_id: Any
    permission: Literal["read", "write"]


class AgentProfileSpec(_Model):
    """A runtime profile of a package's agent: a model grade, never a provider or model."""

    grade: Literal["fast", "standard", "smart", "frontier"]
    # A reasoning level (``NORMALIZED_REASONING_LEVELS``); checked with the profile.
    effort: str | None = None
    description: str = ""
    agent_switchable: bool = True
    # The profile's own instructions (``system_prompt_extra``); a value or an asset.
    instructions: Any = None


class AgentSkillSpec(_Model):
    """A skill the package's agent has; ``auto_load`` puts its instructions in every turn."""

    skill_id: str
    auto_load: bool = False


class AgentSpec(_Resource):
    """An agent the package creates and keeps as declared, group by group.

    Its ID is chosen at the first plan from the rendered name. A group the person
    changed is never written over (``agent_resources``). Removing the setup keeps the
    agent, detached from the package.
    """

    kind: Literal["agent"]
    name: Any
    description: Any = None
    instructions: Any = None
    personality: Any = None
    executor: Any = None
    capabilities: Any = None
    profiles: dict[str, AgentProfileSpec] = Field(default_factory=dict)
    default_profile: str | None = None
    skills: list[AgentSkillSpec] = Field(default_factory=list)
    # No field turns on the management tools: an app never lets its agent manage
    # Cognis; only the person does, in the agent's own settings.
    directed_by: Any = None
    # Creating the agent makes it the person's main assistant unless they chose one
    # (``core/setup``); a chosen main assistant is never replaced.
    main_assistant: bool = False

    @model_validator(mode="after")
    def _known_default(self) -> AgentSpec:
        if self.default_profile is not None and self.default_profile not in self.profiles:
            raise ValueError(f"{self.key}: default_profile must name one of its profiles")
        if self.for_each is not None:
            raise ValueError(f"{self.key}: an agent takes no for_each")
        return self


class HookAssignmentSpec(_Resource):
    """A hook the package turns on for an agent.

    ``hook`` is one of the package's own hooks (``app:<package id>:<name>``) or a
    ``system:`` hook. ``on_remove`` says what removing the setup does: ``off`` turns
    it off, ``keep`` leaves it on.
    """

    kind: Literal["hook_assignment"]
    agent_id: Any
    hook: str
    run_separately: bool = False
    parameters: dict[str, Any] = Field(default_factory=dict)
    on_remove: Literal["off", "keep"] = "off"


class DerivationSpec(_Model):
    """A named value core derives from current state at plan and at mutation time."""

    derive: Literal["check_tools"]
    artifact: Any


class WorkflowSpec(_Resource):
    """A user workflow with a fixed ID."""

    kind: Literal["workflow"]
    workflow_id: Any
    definition: Any
    overrides: dict[str, Any] = Field(default_factory=dict)
    derived: dict[str, DerivationSpec] = Field(default_factory=dict)
    shared: bool = False
    # Appends ``<prefix><digest12 of the definition>`` to its tags.
    digest_tag: str | None = None


class ScheduleSpec(_Resource):
    """A cron schedule of a workflow; ``match`` names the fields that identify it live."""

    kind: Literal["schedule"]
    name: Any
    workflow_id: Any
    agent_id: Any
    # One of the agent's profiles; empty means the agent's own setting. A package that
    # does not declare it leaves the live schedule's profile alone.
    agent_profile_id: Any = None
    cron_expr: Any
    timezone: Any
    vars: Any = Field(default_factory=dict)
    # Further vars kept as found; ``vars`` wins on a shared name.
    extra_vars: Any = None
    task_title: Any
    task_description: Any
    trigger_lineages: Any = Field(default_factory=list)
    precheck: Any = False
    allow_silent_completion: Any = False
    enabled: Any = True
    # Fields that identify the live schedule: workflow_id, agent_id or vars.<name>.
    match: list[Annotated[str, Field(pattern=r"^(workflow_id|agent_id|vars\.[a-z_]+)$")]] = Field(
        default_factory=lambda: ["workflow_id", "agent_id"]
    )
    adopt_slot: str | None = None


class OptionalSource(_Model):
    """A provider's named data resource and explicitly exported actions."""

    package: str
    resource: str
    enabled_by: str
    blocks: str
    before_index: int | None = Field(default=None, ge=0)
    actions_by: str | None = None
    actions: list[str] = Field(default_factory=list)


class RichDocumentSpec(_Resource):
    """A Rich document created from a template once and kept unless changed locally."""

    kind: Literal["rich_document"]
    template: str
    optional_sources: dict[str, OptionalSource] = Field(default_factory=dict)
    # Releases made for Cognis 0.24: a per-document labels file and its literal language
    # (``locales.document_catalogs``). Packages now use ``locales/``.
    labels: str | None = None
    language: Any = None
    bindings: dict[str, Any] = Field(default_factory=dict)
    patches: list[dict[str, Any]] = Field(default_factory=list)
    execution_agent: Any
    adopt_slot: str | None = None

    @model_validator(mode="after")
    def _labels_with_language(self) -> RichDocumentSpec:
        if (self.labels is None) != (self.language is None):
            raise ValueError(f"{self.key}: labels and language go together")
        return self


# The kinds of existing objects a personal package may adopt, with the shape of their IDs.
ADOPTABLE_IDS = {
    "rich_document": r"dlv_[0-9a-f]{32}",
    "data_artifact": r"art_[0-9a-f]{32}",
    "workflow": r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}",
    "schedule": r"sched_[0-9a-f]{32}",
}


class AdoptedSpec(_Resource):
    """An existing object of the setup's owner that a personal package adopts in place.

    The package never creates, changes or deletes it: applying records it in the setup's
    ledger (so the app groups and opens it) and removing the setup lets it go. Only an
    owner-only personal release adopts, and only the owner's own objects
    (``cognis.core.packages.adoption``). ``data_artifact`` exists only adopted: a file
    of any type (JSON in practice) the app's documents read. ``adopt`` is the lineage
    ID of a document or file, or the ID of a workflow or schedule.

    An adopted ``rich_document`` may name a ``template``: a file of the app holding the
    document's payload as the app wants it (``documents/<slug>.rich.json``). It is the
    one exception to "never changes": a release whose template differs from the
    document updates it in place, as the next revision of the same lineage, through the
    plan the owner reviews (``Planner._plan_adopted_document``).
    """

    kind: Literal["rich_document", "data_artifact", "workflow", "schedule"]
    adopt: str
    title: str | None = Field(default=None, max_length=200)
    template: str | None = None

    @model_validator(mode="after")
    def _one_object(self) -> AdoptedSpec:
        if (
            self.when is not None
            or self.for_each is not None
            or self.for_each_key is not None
            or self.distinct
        ):
            raise ValueError(f"{self.key}: an adopted object takes no when or for_each")
        if not re.fullmatch(ADOPTABLE_IDS[self.kind], self.adopt):
            raise ValueError(f"{self.key}: adopt must be the ID of a {self.kind}")
        if self.template is not None and self.kind != "rich_document":
            raise ValueError(f"{self.key}: only an adopted rich_document takes a template")
        return self


class McpServerSpec(_Resource):
    """An MCP server of the owner, made and kept by an integration's setup.

    Values are expressions. A secret is never a value: ``env``, ``headers`` and
    ``auth`` hold ``$credential:<id>.<field>`` references to credentials the person
    picked in the form (``x-cognis: credential``). A local (``stdio``) server runs on
    the owner's executor that ``executor`` names. The controller lists and calls a
    remote server for its owner (``host: controller``), so it needs no executor and
    reaches the owner's turns on every executor.
    """

    kind: Literal["mcp_server"]
    name: Any
    description: Any = None
    transport: Literal["stdio", "streamable_http", "sse"]
    command: Any = None
    args: Any = Field(default_factory=list)
    env: Any = Field(default_factory=dict)
    url: Any = None
    headers: Any = Field(default_factory=dict)
    auth: Any = None
    timeout_seconds: int = Field(default=30, ge=1, le=600)
    executor: Any = None

    @model_validator(mode="after")
    def _transport_fields(self) -> McpServerSpec:
        if self.transport == "stdio" and self.executor is None:
            raise ValueError(f"{self.key}: a local MCP server needs an executor")
        if self.transport != "stdio" and self.executor is not None:
            raise ValueError(f"{self.key}: a remote MCP server runs on the controller")
        if self.transport == "stdio" and self.command is None:
            raise ValueError(f"{self.key}: a stdio server needs a command")
        if self.transport != "stdio" and (self.url is None or self.command is not None):
            raise ValueError(f"{self.key}: a remote server needs a url and no command")
        return self


class ChannelAccountSpec(_Resource):
    """A chat channel account (Telegram, WhatsApp...) an integration's setup makes and keeps.

    ``credentials`` maps the channel's credential fields to ``$credential:`` references;
    ``settings`` are the channel's other fields.
    """

    kind: Literal["channel_account"]
    channel_type: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    display_name: Any
    agent_id: Any
    credentials: Any = Field(default_factory=dict)
    settings: Any = Field(default_factory=dict)
    dm_policy: Any = "pairing"
    allowed_senders: Any = Field(default_factory=list)
    enabled: Any = True


class ProvidedCapabilitySpec(_Model):
    """How an integration serves one capability: the resource that serves it and, for an
    MCP server, the tool each operation it provides calls (``operation: tool name``).

    A publisher's own capability (``<publisher>.<name>``) lists which of its operations
    only read in ``read_only``; a core capability's operations are defined by Cognis.
    """

    resource: str
    operations: dict[str, str] = Field(default_factory=dict)
    read_only: list[str] = Field(default_factory=list)


class IntegrationCheckSpec(_Model):
    """A check that proves the integration works, run as a system check (no agent).

    ``tools_present``: the server lists every tool the integration's operations name. For
    an OAuth server the check first refreshes the token at the issuer (which proves the
    sign-in) and lists with it. A check never calls a service tool.
    ``channel_status``: the channel account connects.
    """

    key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    kind: Literal["tools_present", "channel_status"]
    resource: str


class IntegrationSpec(_Model):
    """What makes a package an integration: the capabilities it provides and its checks."""

    provides: dict[str, ProvidedCapabilitySpec] = Field(min_length=1)
    checks: list[IntegrationCheckSpec] = Field(default_factory=list, max_length=8)


class RequirementSpec(_Model):
    """A capability an app needs from one of the person's integrations.

    ``enabled_by`` names a boolean config path (``sources.calendar``); without it the app
    always needs the capability.
    """

    operations: list[str] = Field(min_length=1)
    enabled_by: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*$")
    title: str | None = Field(default=None, max_length=80)


def _check_capability(name: str, where: str) -> None:
    if core_capability(name) is None and not is_custom(name):
        raise ValueError(
            f"{where}: unknown capability {name!r}; use one of {sorted(CAPABILITIES)} "
            "or a capability of your own as <publisher>.<name>"
        )


def _resource_tag(value: Any) -> str | None:
    """A resource's model: an adopted object (``adopt``, or the adopt-only
    ``data_artifact``), else the one its ``kind`` names."""
    if isinstance(value, dict):
        kind = value.get("kind")
        return "adopted" if "adopt" in value or kind == "data_artifact" else kind
    return "adopted" if isinstance(value, AdoptedSpec) else getattr(value, "kind", None)


ResourceSpec = Annotated[
    Annotated[DuckDBArtifactSpec, Tag("duckdb_artifact")]
    | Annotated[DuckDBRowsSpec, Tag("duckdb_rows")]
    | Annotated[ArtifactGrantSpec, Tag("artifact_grant")]
    | Annotated[AgentSpec, Tag("agent")]
    | Annotated[HookAssignmentSpec, Tag("hook_assignment")]
    | Annotated[WorkflowSpec, Tag("workflow")]
    | Annotated[ScheduleSpec, Tag("schedule")]
    | Annotated[RichDocumentSpec, Tag("rich_document")]
    | Annotated[McpServerSpec, Tag("mcp_server")]
    | Annotated[ChannelAccountSpec, Tag("channel_account")]
    | Annotated[AdoptedSpec, Tag("adopted")],
    Discriminator(_resource_tag),
]


class PackageManifest(_Model):
    """A validated ``cognis-package.json``."""

    schema_version: Literal[1]
    id: Annotated[str, Field(pattern=r"^(?:local\.)?[a-z0-9-]+\.[a-z0-9-]+$")]
    name: str
    version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    publisher: Annotated[str, Field(pattern=r"^(?:local\.)?[a-z0-9-]+$")]
    license: str
    summary: str
    description_asset: str | None = None
    changelog_asset: str | None = None
    # The lowest Cognis version the package works with; the store and the instance compare it.
    requires_cognis: Annotated[str, Field(pattern=_SEMVER)] | None = None
    skills: list[str] = Field(default_factory=list)
    app: AppSpec | None = None
    # Makes the package an integration (``kind``): what it provides and how it is checked.
    integration: IntegrationSpec | None = None
    # Capabilities the package needs from the person's integrations, by capability.
    requires: dict[str, RequirementSpec] = Field(default_factory=dict)
    action_exports: dict[str, str] = Field(default_factory=dict)
    store: StoreSpec | None = None
    config_schema: dict[str, Any]
    # The ``locales/`` catalog that has every key; required when the package has catalogs.
    default_language: str | None = None
    agent_brief_asset: str | None = None
    # An agent template: a package whose setup is one agent (``kind: agent``), offered
    # where a person makes a new agent.
    template: bool = False
    adopt: AdoptSpec | None = None
    resources: list[ResourceSpec]
    badge: dict[str, Any] | None = None
    images: list[PackageImageSpec] = Field(default_factory=list, max_length=32)
    hooks: list[PackageHookSpec] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def _consistent(self) -> PackageManifest:
        if not self.id.startswith(f"{self.publisher}.") or "." in self.id.removeprefix(
            f"{self.publisher}."
        ):
            raise ValueError("id must be the publisher followed by one package name")
        keys = [resource.key for resource in self.resources]
        if len(keys) != len(set(keys)):
            raise ValueError("resource keys must be unique")
        if self.app is not None and not any(
            resource.key == self.app.entry and resource.kind == "rich_document"
            for resource in self.resources
        ):
            raise ValueError("app.entry must name a rich_document resource")
        adopted = [(spec.kind, spec.adopt) for spec in self.adopted]
        if len(adopted) != len(set(adopted)):
            raise ValueError("each adopted object must be named once")
        names = [image.name for image in self.images]
        if len(names) != len(set(names)):
            raise ValueError("image names must be unique")
        hook_names = [hook.name for hook in self.hooks]
        if len(hook_names) != len(set(hook_names)):
            raise ValueError("hook names must be unique")
        from cognis.core.hooks import BUNDLED_HOOKS, app_hook_id

        own_hooks = {app_hook_id(self.id, name) for name in hook_names}
        agents = [resource for resource in self.resources if isinstance(resource, AgentSpec)]
        for index, resource in enumerate(self.resources):
            if not isinstance(resource, HookAssignmentSpec):
                continue
            if resource.hook not in own_hooks | set(BUNDLED_HOOKS):
                raise ValueError(
                    f"{resource.key}: hook must be one of the package's own hooks or a system hook"
                )
            if any(isinstance(later, AgentSpec) for later in self.resources[index:]):
                # The planner learns an agent's ID from its resource, so it comes first.
                raise ValueError(f"{resource.key}: agents must come before hook assignments")
        if self.template and len(agents) != 1:
            raise ValueError("a template sets up exactly one agent")
        if any(key == "image" or key.startswith("image.") for key in keys):
            raise ValueError("resource keys starting with image are reserved for images")
        if self.app is not None and self.app.icon.image not in {None, *names}:
            raise ValueError("app.icon.image must name one of the package's images")
        if self.icon_image is not None and not 0 < len(self.icon_alt) <= 64:
            # The header icon's accessible name (viewer_identity.icon.alt) is 1..64.
            raise ValueError(
                "the app icon image's alt (or the app name) must be 1 to 64 characters"
            )
        inputs = set(self.adopt.inputs) if self.adopt else set()
        slots = set(self.adopt.discover) if self.adopt else set()
        for resource in self.resources:
            if isinstance(resource, DuckDBArtifactSpec) and resource.adopt_input not in (
                inputs | {None}
            ):
                raise ValueError(f"{resource.key}: unknown adopt_input")
            if isinstance(
                resource, ScheduleSpec | RichDocumentSpec
            ) and resource.adopt_slot not in (slots | {None}):
                raise ValueError(f"{resource.key}: unknown adopt_slot")
        if (
            self.store is not None
            # Older Cognis rejects the key itself, also with a null value.
            and "source" in self.store.model_fields_set
            and (
                self.requires_cognis is None
                or Version(self.requires_cognis) < Version(SOURCE_REQUIRES_COGNIS)
            )
        ):
            raise ValueError(
                f"store.source needs requires_cognis {SOURCE_REQUIRES_COGNIS} or later"
            )
        check_schema(self.config_schema)
        self._check_integration()
        return self

    def _check_integration(self) -> None:
        """Capabilities, operations, the resources that serve them and checks must agree."""
        servers = {
            resource.key: resource
            for resource in self.resources
            if isinstance(resource, McpServerSpec | ChannelAccountSpec)
        }
        if servers and self.integration is None:
            raise ValueError("only an integration package makes MCP servers or channel accounts")
        if self.integration is not None and self.app is not None:
            raise ValueError("a package is an integration or an app, not both")
        if "integrations" in self.config_schema.get("properties", {}):
            raise ValueError("config_schema: integrations is the field Cognis adds for requires")
        for name, requirement in self.requires.items():
            _check_capability(name, f"requires.{name}")
            capability = core_capability(name)
            if capability is not None:
                unknown = [op for op in requirement.operations if op not in capability.operations]
                if unknown:
                    raise ValueError(f"requires.{name}: unknown operation {unknown[0]!r}")
        if self.integration is None:
            return
        for name, provided in self.integration.provides.items():
            where = f"integration.provides.{name}"
            _check_capability(name, where)
            resource = servers.get(provided.resource)
            if resource is None:
                raise ValueError(f"{where}: resource must name an mcp_server or channel_account")
            if isinstance(resource, ChannelAccountSpec) and provided.operations:
                raise ValueError(f"{where}: a channel account serves no tool operations")
            capability = core_capability(name)
            if capability is not None:
                if provided.read_only:
                    raise ValueError(f"{where}: Cognis defines which core operations only read")
                unknown = [op for op in provided.operations if op not in capability.operations]
                if unknown:
                    raise ValueError(f"{where}: unknown operation {unknown[0]!r}")
            elif not set(provided.read_only) <= set(provided.operations):
                raise ValueError(f"{where}: read_only must list operations it provides")
        keys = [check.key for check in self.integration.checks]
        if len(keys) != len(set(keys)):
            raise ValueError("integration check keys must be unique")
        for check in self.integration.checks:
            where = f"integration.checks.{check.key}"
            resource = servers.get(check.resource)
            expected = ChannelAccountSpec if check.kind == "channel_status" else McpServerSpec
            if not isinstance(resource, expected):
                needed = "channel_account" if expected is ChannelAccountSpec else "mcp_server"
                raise ValueError(f"{where}: a {check.kind} check needs a {needed} resource")

    @property
    def kind(self) -> Literal["integration", "app", "skill"]:
        """What the package is, by precedence: an integration, an app, else skills only."""
        if self.integration is not None:
            return "integration"
        return "app" if self.app is not None else "skill"

    def resource(self, key: str) -> Any:
        """The resource spec with this key."""
        return next(resource for resource in self.resources if resource.key == key)

    @property
    def adopted(self) -> list[AdoptedSpec]:
        """The existing objects this package adopts in place."""
        return [resource for resource in self.resources if isinstance(resource, AdoptedSpec)]

    @property
    def managed(self) -> list[Any]:
        """The resources this package creates and keeps as it declares them."""
        return [resource for resource in self.resources if not isinstance(resource, AdoptedSpec)]

    def image(self, name: str) -> PackageImageSpec:
        """The declared image with this name."""
        return next(image for image in self.images if image.name == name)

    @property
    def icon_image(self) -> str | None:
        """The image the app's entry document shows as its header icon, if any."""
        return self.app.icon.image if self.app is not None else None

    @property
    def icon_alt(self) -> str:
        """The accessible name of the header icon image: its alt, else the app name."""
        icon = self.icon_image
        alt = (self.image(icon).alt or "").strip() if icon is not None else ""
        return alt or self.name.strip()


@dataclass(frozen=True)
class LoadedPackage:
    """One package version with its files: a bundled directory or an instance release.

    ``content_hash`` is the bundled directory hash, or the release digest.
    """

    manifest: PackageManifest
    raw: dict[str, Any]
    files: PackageFiles
    content_hash: str
    source: PackageSource

    def read_asset(self, relative: str) -> str:
        """Return one asset of the package as text."""
        return self.files.read_text(relative)

    def media_url(self, path: str) -> str:
        """The version-pinned media route of one declared media path of this release."""
        return media_url(self.manifest, self.source, path)


def store_media_url(package_id: str, version: str, name: str) -> str:
    """The media route of a Cognis Store package version; ``name`` is its index media name."""
    return f"/api/v1/store/media/store/{package_id}/{version}/{quote(name)}"


def store_publisher_media_url(publisher_id: str) -> str:
    """The media route of a Cognis Store publisher's avatar."""
    return f"/api/v1/store/media/publisher/{publisher_id}"


def media_url(manifest: PackageManifest, source: PackageSource, path: str) -> str:
    """The version-pinned media route of one declared media path of a release.

    A release from Cognis Store or another instance is served by the store media route,
    whose names are the files in ``media/``; bundled and instance releases by the package
    route.
    """
    if source in {"store", "federated"}:
        return store_media_url(manifest.id, manifest.version, path.removeprefix("media/"))
    return f"/api/v1/store/packages/{manifest.id}/versions/{manifest.version}/media/{quote(path)}"


def read_package_asset(root: Path, relative: str) -> str:
    """Read an asset; paths stay inside the package directory."""
    return _asset_path(root, relative).read_text(encoding="utf-8")


def _asset_path(root: Path, relative: str) -> Path:
    if relative.startswith("/") or ".." in Path(relative).parts:
        raise ManifestError(f"asset path {relative!r} leaves the package")
    path = (root / relative).resolve()
    if root.resolve() not in path.parents:
        raise ManifestError(f"asset path {relative!r} leaves the package")
    return path


class _EndOfDataTracker(BytesIO):
    """Record that a decoder asked for bytes past the end of the data.

    A complete image never makes Pillow's decoders read beyond its end. WeasyPrint sets
    the process-global ``ImageFile.LOAD_TRUNCATED_IMAGES``, which turns that read into
    silent grey filler instead of an error. Detecting the read here keeps the check
    independent of the flag, which other threads and code rely on.
    """

    read_past_end = False

    def read(self, size: int | None = -1, /) -> bytes:
        data = super().read(size)
        if not data and size is not None and size > 0:
            self.read_past_end = True
        return data


def _check_png_data(content: bytes) -> None:
    """Raise ``OSError`` unless every PNG chunk is intact and every frame inflates fully.

    With ``ImageFile.LOAD_TRUNCATED_IMAGES`` set (see ``_EndOfDataTracker``) Pillow skips
    the checksums of ancillary chunks such as APNG frame data (``fdAT``) and ignores
    decoder errors, so a corrupted frame would load as filler.
    """
    frames: list[bytearray] = []
    previous = b""
    position = 8  # the signature; Pillow already identified the file as a PNG
    while position < len(content):
        if position + 12 > len(content):
            raise OSError("PNG chunk is truncated")
        length = int.from_bytes(content[position : position + 4], "big")
        kind = content[position + 4 : position + 8]
        end = position + 12 + length
        if end > len(content):
            raise OSError("PNG chunk is truncated")
        data = content[position + 8 : end - 4]
        if zlib.crc32(kind + data) != int.from_bytes(content[end - 4 : end], "big"):
            raise OSError("PNG chunk checksum does not match")
        if kind in (b"IDAT", b"fdAT"):
            if kind != previous:
                frames.append(bytearray())
            # A frame data chunk starts with its sequence number.
            frames[-1] += data[4:] if kind == b"fdAT" else data
        previous = kind
        position = end
    for frame in frames:
        inflater = zlib.decompressobj()
        pending = bytes(frame)
        while not inflater.eof:
            # Bounded output: only the stream's integrity matters here.
            output = inflater.decompress(pending, 1 << 20)
            pending = inflater.unconsumed_tail
            if not output and not pending:
                raise OSError("PNG frame data is incomplete")


def store_media_limit(name: str, kind: Literal["icon", "banner", "screenshot"]) -> int:
    """The byte limit of one Store media file: by kind, and for icons by format."""
    svg = kind == "icon" and Path(name).suffix.lower() == ".svg"
    return (64 if svg else 512 if kind == "icon" else 1536) * 1024


def read_store_media(
    files: PackageFiles, relative: str, kind: Literal["icon", "banner", "screenshot"]
) -> tuple[bytes, str]:
    """Read and validate Store media; return only sanitized bytes for SVG."""
    parts = relative.split("/")
    if len(parts) != 2 or parts[0] != "media" or parts[1] in {"", ".", ".."} or "\\" in relative:
        raise ManifestError(f"{kind}: {relative!r} must be a file directly inside media/")
    try:
        media_files = files.list("media")
    except ManifestError as exc:
        raise ManifestError(f"{kind}: {relative!r} must be a file directly inside media/") from exc
    if relative not in media_files:
        raise ManifestError(f"{kind}: {relative!r} must be a file directly inside media/")
    _check_media_format(relative, kind)
    limit = store_media_limit(relative, kind)
    try:
        content = files.read_bytes(relative, limit)
    except PackageFileLimitError as exc:
        raise ManifestError(f"{kind}: media exceeds {limit} bytes") from exc
    except OSError as exc:
        raise ManifestError(f"{kind}: cannot read media {relative!r}") from exc
    return check_store_media(relative, kind, content)


def _check_media_format(name: str, kind: Literal["icon", "banner", "screenshot"]) -> None:
    extension = Path(name).suffix.lower()
    svg = kind == "icon" and extension == ".svg"
    formats = {".png", ".webp"} if kind == "icon" else _IMAGE_FORMATS.keys()
    if not svg and extension not in formats:
        raise ManifestError(f"{kind}: unsupported media format")


def check_store_media(
    name: str, kind: Literal["icon", "banner", "screenshot"], content: bytes
) -> tuple[bytes, str]:
    """Check the content of one Store media file read within its limit.

    Returns the bytes to serve (sanitized for SVG) and their content type.
    """
    _check_media_format(name, kind)
    if len(content) > store_media_limit(name, kind):
        raise ManifestError(f"{kind}: media exceeds {store_media_limit(name, kind)} bytes")
    extension = Path(name).suffix.lower()
    if kind == "icon" and extension == ".svg":
        sanitized = sanitize_svg(content)
        if sanitized is None:
            raise ManifestError("icon: invalid SVG")
        return sanitized, "image/svg+xml"

    expected = _IMAGE_FORMATS[extension]
    try:
        with Image.open(BytesIO(content), formats=[expected]) as image:
            width, height = image.size
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ManifestError(f"{kind}: invalid {expected} image") from exc
    if kind == "icon" and (width != height or width < 512):
        raise ManifestError("icon: must be square and at least 512 px on each side")
    if kind == "banner" and (width < 1600 or abs(width * 9 - height * 16) * 100 > height * 16):
        raise ManifestError("banner: must be at least 1600 px wide and 16:9 within 1%")
    if kind == "screenshot" and min(width, height) < 600:
        raise ManifestError("screenshot: must be at least 600 px on the shorter side")
    # Pillow's verify() does not decode pixel data and requires reopening the image.
    stream = _EndOfDataTracker(content)
    try:
        with Image.open(stream, formats=[expected]) as image:
            image.load()
        if stream.read_past_end:
            raise OSError("image data is truncated")
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ManifestError(f"{kind}: invalid {expected} image") from exc
    return content, f"image/{expected.lower()}"


def image_resource_key(name: str) -> str:
    """The ledger key of a package image (resource keys never start with ``image.``
    by accident: ``image`` is reserved for them)."""
    return f"image.{name}"


class _TooLarge(Exception):
    """A package image decodes but exceeds the Rich media dimensions."""


def _fits_rich_media(width: int, height: int) -> bool:
    return (
        0 < width <= RICH_MEDIA_MAX_DIMENSION
        and 0 < height <= RICH_MEDIA_MAX_DIMENSION
        and width * height <= RICH_MEDIA_MAX_PIXELS
    )


def read_package_image(
    files: PackageFiles, image: PackageImageSpec, *, icon: bool
) -> tuple[bytes, str]:
    """Read and check one declared package image; return the bytes to save and their type.

    The format comes from the content, never the file name: PNG, JPEG or WebP decoded
    completely, or, for the app icon (``icon``) only, an SVG that passes the sanitizer,
    whose sanitized bytes are returned.
    """
    where = f"image {image.name!r}"
    parts = image.path.split("/")
    if len(parts) != 2 or parts[0] != "images" or parts[1] in {"", ".", ".."} or "\\" in image.path:
        raise ManifestError(f"{where}: {image.path!r} must be a file directly inside images/")
    try:
        listed = files.list("images")
    except ManifestError as exc:
        raise ManifestError(f"{where}: {image.path!r} is missing") from exc
    if image.path not in listed:
        raise ManifestError(f"{where}: {image.path!r} is missing")
    try:
        content = files.read_bytes(image.path, PACKAGE_IMAGE_LIMIT)
    except PackageFileLimitError as exc:
        raise ManifestError(f"{where}: the image exceeds {PACKAGE_IMAGE_LIMIT} bytes") from exc
    except OSError as exc:
        raise ManifestError(f"{where}: cannot read {image.path!r}") from exc
    stream = _EndOfDataTracker(content)
    width = height = 0
    try:
        with Image.open(stream, formats=sorted(set(_IMAGE_FORMATS.values()))) as decoded:
            image_format = decoded.format or ""
            width, height = decoded.size
            # Rich media publication refuses larger pictures; refuse them here, before
            # decoding, so a release that validates never fails while it is applied.
            if not _fits_rich_media(width, height):
                raise _TooLarge
            # Every frame of an animated image, not only the first.
            for frame in ImageSequence.Iterator(decoded):
                frame.load()
        if stream.read_past_end:
            raise OSError("image data is truncated")
        if image_format == "PNG":
            _check_png_data(content)
        return content, f"image/{image_format.lower()}"
    except _TooLarge:
        raise ManifestError(
            f"{where}: {width}x{height} px is larger than {RICH_MEDIA_MAX_DIMENSION} px a "
            f"side or {RICH_MEDIA_MAX_PIXELS} pixels"
        ) from None
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raster_error = exc
    if not icon:
        raise ManifestError(f"{where}: not a complete PNG, JPEG or WebP image") from raster_error
    if len(content) > PACKAGE_ICON_SVG_LIMIT:
        raise ManifestError(f"{where}: an SVG icon must be at most {PACKAGE_ICON_SVG_LIMIT} bytes")
    sanitized = sanitize_svg(content)
    if sanitized is None:
        raise ManifestError(f"{where}: not a PNG, JPEG, WebP or valid SVG image")
    if len(sanitized) > PACKAGE_ICON_SVG_LIMIT:
        # What is saved and shown is the sanitized file, which can be larger.
        raise ManifestError(f"{where}: an SVG icon must be at most {PACKAGE_ICON_SVG_LIMIT} bytes")
    return sanitized, "image/svg+xml"


def read_package_images(package: PackageManifest, files: PackageFiles) -> None:
    """Check every declared image of a package (blocking reads)."""
    for image in package.images:
        read_package_image(files, image, icon=image.name == package.icon_image)


PUBLISHER_AVATAR_LIMIT = 256 * 1024
PUBLISHER_AVATAR_MAX_SIDE = 1024


def check_publisher_avatar(content: bytes) -> tuple[bytes, str]:
    """Check a Cognis Store publisher avatar read within its limit.

    A square PNG, JPEG or WebP of at most 256 KB, decoded completely. Returns the
    bytes to serve and their content type.
    """
    if len(content) > PUBLISHER_AVATAR_LIMIT:
        raise ManifestError(f"avatar: media exceeds {PUBLISHER_AVATAR_LIMIT} bytes")
    stream = _EndOfDataTracker(content)
    try:
        with Image.open(stream, formats=sorted(set(_IMAGE_FORMATS.values()))) as image:
            image_format = image.format or ""
            width, height = image.size
            if width != height or width > PUBLISHER_AVATAR_MAX_SIDE:
                raise ManifestError(
                    f"avatar: must be square and at most {PUBLISHER_AVATAR_MAX_SIDE} px"
                )
            image.load()
        if stream.read_past_end:
            raise OSError("image data is truncated")
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ManifestError("avatar: invalid PNG, JPEG or WebP image") from exc
    return content, f"image/{image_format.lower()}"


def changelog_sections(markdown: str) -> list[tuple[str, date | None, str]]:
    """Extract Keep a Changelog version headings and their Markdown notes."""
    lines = markdown.splitlines(keepends=True)
    headings: list[tuple[int, int, str]] = []
    tokens = MarkdownIt().parse(markdown)
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and token.tag == "h2" and token.level == 0 and token.map:
            headings.append((token.map[0], token.map[1], tokens[index + 1].content))
    sections = []
    for index, (_, start, heading) in enumerate(headings):
        match = re.fullmatch(r"\[(\d+\.\d+\.\d+)\](?: - (\d{4}-\d{2}-\d{2}))?", heading)
        if match is None:
            continue
        end = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        released_at = date.fromisoformat(match[2]) if match[2] else None
        sections.append((match[1], released_at, "".join(lines[start:end]).strip()))
    return sections


def _asset_paths(value: Any) -> list[str]:
    if isinstance(value, dict):
        own = [value["$asset"]] if isinstance(value.get("$asset"), str) else []
        return own + [path for item in value.values() for path in _asset_paths(item)]
    if isinstance(value, list):
        return [path for item in value for path in _asset_paths(item)]
    return []


def load_package_dir(root: Path) -> LoadedPackage:
    """Load and validate one package directory (blocking file I/O)."""
    raw = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    try:
        manifest = PackageManifest.model_validate(raw)
    except (ValidationError, ValueError) as exc:
        raise ManifestError(f"{root.name}: {exc}") from exc
    referenced = _asset_paths(raw) + [
        path
        for path in (
            manifest.description_asset,
            manifest.agent_brief_asset,
            manifest.app.icon.asset if manifest.app else None,
            *[
                name
                for resource in manifest.resources
                if isinstance(resource, RichDocumentSpec)
                for name in (resource.template, resource.labels)
            ],
            *[
                spec.template
                for spec in (manifest.adopt.discover.values() if manifest.adopt else [])
            ],
            *[spec.template for spec in manifest.adopted],
        )
        if path
    ]
    for relative in referenced:
        read_package_asset(root, relative)
    # Imported here: the catalogs module builds on the manifest models.
    from cognis.core.packages.locales import check_catalogs

    check_catalogs(manifest, DirectoryPackageFiles(root))
    if manifest.changelog_asset is not None:
        try:
            sections = changelog_sections(read_package_asset(root, manifest.changelog_asset))
        except (OSError, ValueError) as exc:
            raise ManifestError("changelog_asset: invalid or unreadable changelog") from exc
        if not any(version == manifest.version for version, _, _ in sections):
            raise ManifestError(f"changelog_asset: missing section for {manifest.version}")
    read_package_images(manifest, DirectoryPackageFiles(root))
    if store := manifest.store:
        files = DirectoryPackageFiles(root)
        read_store_media(files, store.icon, "icon")
        if store.banner is not None:
            read_store_media(files, store.banner, "banner")
        for screenshot in store.screenshots:
            read_store_media(files, screenshot.src, "screenshot")
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(str(path.relative_to(root)).encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return LoadedPackage(manifest, raw, DirectoryPackageFiles(root), digest.hexdigest(), "bundled")


def load_release_files(
    files: PackageFiles, release_digest: str, source: PackageSource
) -> LoadedPackage:
    """A published or fetched release from its verified archive files (blocking parse)."""
    raw = json.loads(files.read_text(MANIFEST_FILENAME))
    try:
        manifest = PackageManifest.model_validate(raw)
    except (ValidationError, ValueError) as exc:
        raise ManifestError(f"{MANIFEST_FILENAME}: {exc}") from exc
    return LoadedPackage(manifest, raw, files, release_digest, source)


@cache
def bundled_packages() -> dict[str, LoadedPackage]:
    """Every bundled package by ID (loaded once per process)."""
    found: dict[str, LoadedPackage] = {}
    for path in sorted(BUNDLED_ROOT.glob(f"*/{MANIFEST_FILENAME}")):
        package = load_package_dir(path.parent)
        if package.manifest.id in found:
            raise ManifestError(f"duplicate bundled package {package.manifest.id}")
        found[package.manifest.id] = package
    return found


def resource_title(key: str) -> str:
    """A readable fallback title for a resource key."""
    return re.sub(r"[._]", " ", key).strip().capitalize()
