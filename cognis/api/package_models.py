"""Request and response models of the packages API (docs/specs/packages.md, API).

Mirrored in ``ui/src/lib/types/api.ts``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cognis.core.packages.manifest import StoreCategoryId

PackagePlanAction = Literal["configure", "adopt", "remove"]
PackageOperationAction = Literal["create", "update", "delete", "adopt", "kept", "noop", "trash"]
PackagePlanStatus = Literal[
    "pending", "applying", "applied", "failed", "stale", "interrupted", "discarded", "expired"
]
PackageConfigurationStatus = Literal["active", "needs_attention", "removed"]
PackageHealthStatus = Literal["ok", "warning", "error"]
PackageHealthSeverity = Literal["warning", "error"]
PackageHealthCode = Literal[
    "needs_owner_approval",
    "apply_failed",
    "resource_missing",
    "schedule_disabled",
    "task_failed",
    "task_waiting",
    "data_stale",
    "profile_missing",
    "hook_off",
    "grade_unavailable",
    # Integration system checks (``package_checks``).
    "integration_check_failed",
    "integration_needs_authorization",
    "integration_unchecked",
    # An app's ``requires``: the chosen integration is gone, or it does not work.
    "requirement_missing",
    "requirement_unhealthy",
]


class PackageAppInfo(BaseModel):
    """How a package's configurations appear as apps."""

    icon: dict[str, str | None]
    accent: str
    category: str
    entry: str


class PackageSummary(BaseModel):
    """One installed package in the catalog."""

    id: str
    name: str
    summary: str
    version: str
    # What the package is: an integration (a connection), an app, else skills only.
    kind: Literal["integration", "app", "skill"]
    app: PackageAppInfo | None = None
    skills: list[str] = Field(default_factory=list)
    configuration_count: int = 0
    # An agent template: its setup makes one agent, offered where a person makes agents.
    template: bool = False


class PackageAdoptInput(BaseModel):
    """A live object the person names to adopt an existing deployment (as in the manifest)."""

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    title: str
    widget: str = Field(alias="x-cognis")
    filter: dict[str, Any] | None = Field(default=None, alias="x-cognis-filter")


class PackageResourceOverview(BaseModel):
    """One resource the package manages."""

    key: str
    kind: str
    title: str
    repeated: bool = False
    conditional: bool = False


class PackageEntryRef(BaseModel):
    """The document an app tile opens."""

    kind: Literal["deliverable"] = "deliverable"
    id: str
    title: str | None = None


class PackageHealthIssue(BaseModel):
    """One thing wrong with a configuration, computed when it is read."""

    severity: PackageHealthSeverity
    code: PackageHealthCode
    # The live name of the resource (as in ``resources``), or the configuration's title.
    title: str
    # Fixed text; never an upstream error message.
    message: str
    resource_key: str | None = None
    schedule_id: str | None = None
    task_id: str | None = None


class PackageHealth(BaseModel):
    """Whether a configuration works: ``status`` is its worst issue's severity, else ok."""

    status: PackageHealthStatus
    issues: list[PackageHealthIssue]


PackageStatusTone = Literal["neutral", "attention"]


class PackageStatusLine(BaseModel):
    """The one short line an app shows on the dashboard; never shown once it is stale."""

    text: str
    tone: PackageStatusTone = "neutral"
    updated_at: datetime


class PackageConfigurationSummary(BaseModel):
    """One of the caller's configurations."""

    id: str
    package_id: str
    package_name: str
    package_version: str
    title: str
    status: PackageConfigurationStatus
    status_detail: str | None = None
    app: PackageAppInfo | None = None
    # The store icon of the pinned release; null when it has none.
    icon_url: str | None = None
    entry: PackageEntryRef | None = None
    badge: int | None = None
    # The app's own status line; null when it has none or it is older than 18 hours.
    status_line: PackageStatusLine | None = None
    updated_at: datetime
    health_status: PackageHealthStatus
    health_issue_count: int
    needs_owner_approval: bool
    # The project the app belongs to; its members (viewer and above) can read it.
    project_id: str | None = None
    owner_email: str
    # The owner's name as people know them; null for an account without one.
    owner_name: str | None = None
    # Only the owner can plan, apply, discard and remove.
    can_manage: bool


class ProjectApp(BaseModel):
    """An app of a project, as the project detail lists it."""

    configuration_id: str
    package_id: str
    title: str
    health_status: PackageHealthStatus
    icon_url: str | None = None
    entry: PackageEntryRef | None = None


class AppLinkTarget(BaseModel):
    """The app a link names, as a chat reference shows it: name, icon and what it opens."""

    configuration_id: str
    package_id: str
    title: str
    app: PackageAppInfo | None = None
    icon_url: str | None = None
    entry: PackageEntryRef | None = None


class PackageLedgerResource(BaseModel):
    """A live resource a configuration owns."""

    key: str
    kind: str
    resource_id: str
    # The live name where the resource has one, the agent of a grant, else the
    # package's title for the resource, else its key.
    title: str


class PackageCheckOutcome(BaseModel):
    """The result of one system check of an integration setup, just run."""

    key: str
    # None: the checked account runs on another controller, which judges it.
    status: Literal["ok", "failed", "needs_authorization"] | None
    # A fixed code, never an upstream error message.
    error_code: str | None = None
    duration_ms: int = 0


class PackageConfigurationDetail(PackageConfigurationSummary):
    """A configuration with its config values and resources."""

    config: dict[str, Any]
    resources: list[PackageLedgerResource]
    created_at: datetime
    health: PackageHealth


class PackageIntegrationChoice(BaseModel):
    """One of the person's integration setups an app can use."""

    configuration_id: str
    title: str


class PackageSignIn(BaseModel):
    """The OAuth client to create for an integration, as this instance needs it."""

    mode: Literal["controller_public", "loopback_manual"]
    client_type: Literal["web", "desktop"]
    # What to enter as the client's redirect URI (web clients only need it).
    redirect_uri: str


class PackageDetail(PackageSummary):
    """A package with what a configure form and review need."""

    description: str = ""
    config_schema: dict[str, Any]
    agent_brief: str | None = None
    # Adopt inputs by name; None when the package cannot adopt.
    adopt_inputs: dict[str, PackageAdoptInput] | None = None
    resources: list[PackageResourceOverview] = Field(default_factory=list)
    # Plain-language lines on what applying the package can do.
    permissions: list[str] = Field(default_factory=list)
    configurations: list[PackageConfigurationSummary] = Field(default_factory=list)
    # An integration: how the person's own OAuth client returns to this instance.
    sign_in: PackageSignIn | None = None
    # An app that requires capabilities: the person's integrations that provide each
    # one with every operation it uses (the choices of ``integrations.<capability>``).
    integration_choices: dict[str, list[PackageIntegrationChoice]] = Field(default_factory=dict)


class StoreCategory(BaseModel):
    """One category in the Store's navigation."""

    id: StoreCategoryId
    label: str


class StorePublisher(BaseModel):
    """The listing's publisher identity."""

    id: str
    name: str
    verified: bool
    avatar_url: str | None = None
    github_url: str | None = None
    bio: str | None = None


class StoreRemoteSource(BaseModel):
    """Where a package of another Cognis instance comes from."""

    # The instance's host, and the publisher's handle there.
    instance: str
    publisher_handle: str
    # Whether the instance offers the package now, as far as this one knows.
    offered: bool


class StoreInstance(BaseModel):
    """An instance whose offer the Store shows (trusted ones only).

    ``unreachable``: it did not answer when it was asked last, and its listings are what it
    offered before. ``loading``: it is asked for the first time.
    """

    instance: str
    status: Literal["ok", "unreachable", "loading"]
    # It is being asked at this moment, so the catalog may change soon.
    asking: bool


# ``instance_unreachable`` and ``not_usable`` are for packages of other instances: it does
# not answer, or its release breaks a rule of this Cognis.
StoreInstallBlocked = Literal["requires_cognis", "instance_unreachable", "not_usable"]


class StoreComesWith(BaseModel):
    """A newer version of a bundled package that comes with a later Cognis.

    ``requires_cognis`` is that Cognis version, or null when the store does not say.
    """

    version: str
    requires_cognis: str | None


class StoreListing(BaseModel):
    """One package listed in the Store, with the caller's setup status."""

    package_id: str
    name: str
    tagline: str
    category: StoreCategoryId
    keywords: list[str]
    kind: Literal["integration", "app", "skill"]
    publisher: StorePublisher
    icon_url: str
    banner_url: str | None
    # The app's accent name from its manifest (``blue``, ``green`` …); null for a skill
    # and for a Cognis Store listing, whose index does not carry it.
    accent: str | None = None
    source: Literal["bundled", "instance", "store", "federated"]
    latest_version: str
    installed_version: str | None
    update_available: bool
    configuration_count: int
    health_status: PackageHealthStatus | None
    # The projects the caller can see that the package was made available to (instance packages).
    available_for: list[str] = Field(default_factory=list)
    # Cognis Store (C4): why the shown version cannot be installed here, and for a
    # package that ships with Cognis, the newer version a later Cognis brings.
    install_blocked: StoreInstallBlocked | None = None
    # The Cognis version the shown Cognis Store version needs, so a card can name it.
    requires_cognis: str | None = None
    comes_with: StoreComesWith | None = None
    # Set for a package from another Cognis instance.
    remote: StoreRemoteSource | None = None


class StoreCatalog(BaseModel):
    """The Store categories and listings."""

    categories: list[StoreCategory]
    featured: StoreListing | None
    listings: list[StoreListing]
    # Whether Cognis Store listings could be read; bundled and instance listings are
    # there either way.
    store_status: Literal["ok", "disabled", "unreachable"] = "ok"
    # Package IDs of the *New on Cognis Store* row: the 8 newest by release date.
    new_on_store: list[str] = Field(default_factory=list)
    # Package IDs of the rotating *New on Cognis Store* hero, in the store's order: only
    # listings the caller has, never one that comes with Cognis.
    heroes: list[str] = Field(default_factory=list)
    # The other Cognis instances whose offers are shown; empty while this one does not
    # federate or trusts none.
    instances: list[StoreInstance] = Field(default_factory=list)


class StoreScreenshot(BaseModel):
    """An image and its caption on the product page."""

    url: str
    caption: str


StoreCapabilityCode = Literal[
    "creates_schedules",
    "runs_agents",
    "writes_data",
    "creates_documents",
    "grants_access",
    "runs_program_tools",
    "uses_tools",
    "network",
    "credentials",
    "creates_agents",
]


class StoreCapability(BaseModel):
    """A capability established from the package's static declarations."""

    code: StoreCapabilityCode
    label: str
    # Plain-language items for people; raw identifiers stay in ``technical``.
    detail: list[str]
    technical: list[str]


StoreAudienceType = Literal["user", "project", "instance"]
StoreVisibility = Literal["private", "projects", "people", "everyone"]


class StoreAudienceRef(BaseModel):
    """Who a package is installed for: oneself, a project or everyone in this Cognis.

    ``id`` is the project ID for ``project`` and null for ``user`` and ``instance``.
    """

    type: StoreAudienceType
    id: str | None = None


class StoreGrowthItem(BaseModel):
    """One capability an update adds: a whole new one, or new items of one the audience already has."""

    code: StoreCapabilityCode
    new_capability: bool
    # Plain-language items that are new; empty when only a technical detail changed.
    items: list[str]


class StoreUpdatePreview(BaseModel):
    """What moving an audience to ``to_version`` adds, by the same rule that decides consent.

    ``items`` is empty when the release the audience has now is not one the caller can
    see: whether the update needs an OK is still told, what changed is not.
    """

    to_version: str
    needs_ok: bool
    becomes_executable: bool
    items: list[StoreGrowthItem]


class StoreAudience(BaseModel):
    """An active audience of a package that the caller can see.

    ``update`` is set for an audience the caller manages that has a release to move to
    (the waiting one, else the newest) which the caller can see.
    """

    audience: StoreAudienceRef
    label: str
    version: str
    pending_version: str | None
    can_manage: bool
    update: StoreUpdatePreview | None = None


class StoreGot(BaseModel):
    """The caller's own record of getting a package (B3)."""

    version: str
    pending_version: str | None


class StorePublisherVisibility(BaseModel):
    """Who sees a package's releases; shown to its publisher only."""

    visibility: StoreVisibility
    targets: list[str]
    # For ``people``: each target's username, by email.
    target_usernames: dict[str, str] = Field(default_factory=dict)


class StoreVersion(BaseModel):
    """Release notes and capabilities of one version.

    ``capabilities_grew`` is true when this version declares a capability the next
    lower listed version does not (B0): people who got that one must OK the update.
    ``executable`` is true when this release runs its own programs; becoming executable
    is itself growth, even when no capability row changes.
    """

    version: str
    released_at: date | None
    notes_md: str
    capabilities: list[StoreCapability]
    capabilities_grew: bool
    withdrawn: bool
    executable: bool
    # The archive digest that Get sends back to bind what was shown (null for bundled).
    release_digest: str | None = None
    install_blocked: Literal["requires_cognis"] | None = None
    requires_cognis: str | None = None


class StoreInformation(BaseModel):
    """Package information for the product page."""

    size_bytes: int | None
    license: str
    requires_cognis: str | None
    homepage: str | None
    support: str | None
    # The manifest's ``store.source``: where the package's source code can be read.
    source_code: str | None
    publisher_name: str
    source_label: str
    # The languages the package comes in (language tags, default first when known);
    # empty when it has none or does not say.
    languages: list[str] = Field(default_factory=list)


class StoreResource(BaseModel):
    """One resource declared by the package."""

    key: str
    kind: str
    title: str


class StoreProduct(StoreListing):
    """The product page and configurations the caller can read."""

    description_md: str
    screenshots: list[StoreScreenshot]
    versions: list[StoreVersion]
    capabilities: list[StoreCapability]
    information: StoreInformation
    resources: list[StoreResource]
    configurations: list[PackageConfigurationSummary]
    # Instance packages (B7). Bundled packages: not executable, no got record, no
    # audiences and nothing to install: they are set up directly.
    executable: bool
    got: StoreGot | None
    audiences: list[StoreAudience]
    can_install: list[StoreAudienceRef]
    publisher_can_manage: bool
    publisher_visibility: StorePublisherVisibility | None
    # For the publisher: whether the package is offered to trusted instances. Null when it
    # is not theirs, or while this Cognis does not federate.
    offered_to_instances: bool | None = None


class ValidationIssue(BaseModel):
    """A validation message and the package file it refers to."""

    path: str
    message: str


class ValidationReport(BaseModel):
    """The result and static capability summary for exact release bytes."""

    ok: bool = False
    errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)
    package_id: str | None = None
    version: str | None = None
    release_digest: str
    executable: bool = False
    capabilities: list[StoreCapability] = Field(default_factory=list)

    def _error(self, path: str, message: str) -> None:
        self.errors.append(ValidationIssue(path=path, message=message))


class StoreOfferRequest(BaseModel):
    """Offer the package to trusted instances, or end the offer."""

    offered: bool


class StorePublishRequest(BaseModel):
    """Publish an archive the caller can read; ``validate_only`` publishes nothing."""

    archive_artifact_id: str
    visibility: StoreVisibility
    targets: list[str] = Field(default_factory=list)
    validate_only: bool = False


class StorePublishResult(BaseModel):
    """The validator's report and, once published, the caller's listing."""

    report: ValidationReport
    listing: StoreListing | None


class StoreVisibilityRequest(BaseModel):
    """Change who sees a package. Without ``version`` every unwithdrawn release changes."""

    visibility: StoreVisibility
    targets: list[str] = Field(default_factory=list)
    version: str | None = None


class StoreInstallRequest(BaseModel):
    """Install a release for an audience: ``user`` is Get; ``project`` and ``instance`` make it available."""

    version: str
    audience: StoreAudienceRef
    # The release the person was shown; a different one is 409 ``pending_changed``.
    release_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class StoreExpectedAudience(BaseModel):
    """An audience whose waiting update the person reviewed, and the version it started from."""

    audience: StoreAudienceRef
    from_version: str


class StoreUpdateRequest(BaseModel):
    """Move the audiences the caller manages to ``version``; ``accept`` OKs a pending update.

    ``expected`` is required with ``accept``: the audiences the person reviewed. The accept
    is refused (409 ``pending_changed``) unless they are exactly the audiences waiting now.
    """

    version: str
    accept: bool = False
    expected: list[StoreExpectedAudience] | None = None


class StoreRemoveRequest(BaseModel):
    """Remove an audience the caller manages."""

    audience: StoreAudienceRef


class StoreExportResult(BaseModel):
    """The artifact a release was exported to."""

    artifact_id: str


class StoreAudienceChange(BaseModel):
    """What an update did to one audience: ``updated``, ``pending``, ``accepted`` or ``unchanged``."""

    audience: StoreAudienceRef
    version: str
    pending_version: str | None
    outcome: Literal["updated", "pending", "accepted", "unchanged"]


class StoreUpdateResult(BaseModel):
    """The audiences an update touched."""

    package_id: str
    version: str
    changes: list[StoreAudienceChange]


class PackageAdoptRequest(BaseModel):
    """Adopt inputs by name (``{"journal": "art_..."}``) and the schedule to keep per slot."""

    model_config = ConfigDict(extra="allow")

    select: dict[str, str] = Field(default_factory=dict)

    @field_validator("select")
    @classmethod
    def _ids(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 50:
            raise ValueError("select names at most 50 slots")
        return value

    def inputs(self) -> dict[str, str]:
        """The named adopt inputs."""
        extra = self.model_extra or {}
        if not all(isinstance(item, str) for item in extra.values()):
            raise ValueError("adopt inputs are IDs")
        return {key: str(item) for key, item in extra.items()}


class PackagePlanRequest(BaseModel):
    """Compute a plan: configure (new or existing), adopt, or remove."""

    model_config = ConfigDict(extra="forbid")

    package_id: str = Field(min_length=3, max_length=128)
    configuration_id: str | None = None
    action: PackagePlanAction
    config: dict[str, Any] | None = None
    adopt: PackageAdoptRequest | None = None
    # A new setup (configure without configuration_id, or adopt) is created in this
    # project; the caller needs role member or above in it.
    project_id: str | None = None
    # Remove only: also move the app's documents, data and pictures, made or adopted,
    # to Trash; what something outside the app uses or others share stays.
    trash_data: bool = False


class PackageDiffEntry(BaseModel):
    """One changed field of an update."""

    model_config = ConfigDict(populate_by_name=True)

    path: str
    from_: Any = Field(default=None, alias="from")
    to: Any = None


class PackageOperation(BaseModel):
    """One typed operation of a plan."""

    index: int
    resource_key: str
    kind: str
    action: PackageOperationAction
    resource_id: str | None = None
    title: str
    summary: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    diff: list[PackageDiffEntry] | None = None
    risk: Literal["deletes", "runs_code", "grants_access"] | None = None
    detail: str | None = None
    expect: dict[str, Any] = Field(default_factory=dict)


class PackageOperationResult(BaseModel):
    """What apply did with one operation."""

    model_config = ConfigDict(extra="allow")

    index: int
    status: Literal["running", "done", "failed"]
    resource_id: str | None = None
    detail: str | None = None
    # A stable code and a message the package wrote; never upstream (SQL, library) text.
    error_code: str | None = None
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


class PackagePlan(BaseModel):
    """A persisted plan; applied unchanged or not at all."""

    plan_id: str
    package_id: str
    package_version: str
    configuration_id: str | None = None
    project_id: str | None = None
    action: PackagePlanAction
    config: dict[str, Any]
    operations: list[PackageOperation]
    plan_hash: str
    status: PackagePlanStatus
    created_by_agent_id: str | None = None
    # The agent that applied the plan; None when the person applied it.
    applied_by_agent_id: str | None = None
    created_at: datetime
    expires_at: datetime
    warnings: list[str] = Field(default_factory=list)
    # What apply did per operation (by ``index``); empty until the plan is applied.
    operation_results: list[PackageOperationResult] = Field(default_factory=list)


class PackagePlanApplyRequest(BaseModel):
    """The hash of the plan the person reviewed."""

    plan_hash: str = Field(min_length=64, max_length=64)


class PackagePlanResult(BaseModel):
    """The outcome of applying a plan."""

    plan_id: str
    status: PackagePlanStatus
    configuration_id: str | None = None
    applied_by_agent_id: str | None = None
    operation_results: list[PackageOperationResult] = Field(default_factory=list)


AdoptedKind = Literal["rich_document", "data_artifact", "workflow", "schedule"]


class PackageAppObject(BaseModel):
    """An existing object of the person that an app made from a document adopts as it is,
    may adopt, or leaves out."""

    kind: AdoptedKind
    id: str
    title: str
    # Why it belongs to the app, or why it stays out, in plain words.
    reason: str


class PackageMakeAppRequest(BaseModel):
    """Make an app from one of the person's Rich documents (any revision ID of it).

    ``include`` adds offered workflows and schedules (``optional``); ``exclude`` leaves
    out ones found to keep the data current (``adopts``). Neither names anything else.
    """

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(min_length=4, max_length=64)
    include: list[str] = Field(default_factory=list, max_length=50)
    exclude: list[str] = Field(default_factory=list, max_length=50)
    # The app's icon instead of the document's: a picture (img_/art_) or a Lucide name.
    icon: str | None = Field(default=None, min_length=1, max_length=64)


class PackageMakeAppPreview(BaseModel):
    """What making an app from a document does; nothing is written to preview it.

    ``adopts`` is what the app takes in as it is with the default choice: the document,
    the data files its live data reads and the workflows and schedules found to keep them
    current. ``optional`` are workflows and schedules that only mention that data: left
    out unless named in ``include``. ``left_out`` cannot be adopted, each with why.
    ``configuration_id`` is the app the document already is: a new version of it then.
    """

    document_id: str
    name: str
    package_id: str
    version: str
    project_id: str | None = None
    configuration_id: str | None = None
    summary: str
    adopts: list[PackageAppObject]
    optional: list[PackageAppObject] = Field(default_factory=list)
    left_out: list[PackageAppObject] = Field(default_factory=list)


class PackageMakeAppResult(PackageMakeAppPreview):
    """The made app: its source file, its release and the plan to review and apply."""

    source_artifact_id: str
    plan: PackagePlan


class PackageReleaseRequest(BaseModel):
    """Release the next version of one of the person's own apps from its source.

    The source is an archive (``source_artifact_id``, e.g. an exported and edited source
    file) or ``files``: text files by path, written over the app's current source (null
    deletes a file). ``version`` defaults to the next patch version, or to the source's
    own version when that is newer.
    """

    model_config = ConfigDict(extra="forbid")

    package_id: str = Field(min_length=3, max_length=128)
    source_artifact_id: str | None = Field(default=None, min_length=4, max_length=64)
    files: dict[str, str | None] | None = Field(default=None, max_length=200)
    version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$")


class PackageReleasePlan(BaseModel):
    """The update plan of one of the person's setups of the released app, or why none."""

    configuration_id: str
    plan: PackagePlan | None = None
    error: str | None = None
    message: str | None = None


class PackageReleaseResult(BaseModel):
    """A released version: its source revision, and a plan per setup, none applied."""

    package_id: str
    version: str
    release_digest: str
    source_artifact_id: str
    # Set when the version brings capabilities the person has not accepted: the setups
    # move to it only after they accept it (package_update with accept).
    waiting_for_ok: bool = False
    plans: list[PackageReleasePlan] = Field(default_factory=list)
