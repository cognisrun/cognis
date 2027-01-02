"""The package reconciler: desired resources against live state, as a typed plan.

Planning reads live state and the configuration's ledger and writes nothing.
Each operation carries its full desired payload and ``expect``, the live state it
was computed from, which apply checks before the first mutation and again at
its own mutation.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import uuid
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa

from cognis.core.management import validate_workflow_definition
from cognis.core.packages.adoption import (
    IN_PLACE,
    NotAdoptable,
    adoptable,
    adopted_title,
    adopted_write,
    in_place,
)
from cognis.core.packages.agent_resources import (
    BASELINE_GROUPS,
    after_writes,
    assignment_digest,
    assignment_value,
    blank_agent,
    created_agent,
    desired_groups,
    group_digest,
    group_label,
    hook_definition_digest,
    live_digests,
    platform_context,
    removable,
    template_capability_issue,
    template_skill_issue,
    written_digest,
)
from cognis.core.packages.config_schema import pointer_get, widget_values
from cognis.core.packages.expressions import (
    COMPUTED_AT_APPLY,
    Evaluator,
    ExpressionError,
    digest12,
    display_text,
    has_placeholders,
    holds_placeholder,
    sentinel,
    sha256_12,
    to_placeholders,
)
from cognis.core.packages.live import (
    GRANTING_ORIGINS,
    Access,
    LiveReader,
    LiveReadError,
    maintain_batch,
    schedule_digest,
    schedule_view,
)
from cognis.core.packages.locales import (
    LANGUAGE_FIELD,
    Catalogs,
    document_catalogs,
    localize,
    package_catalogs,
    preferred_language,
)
from cognis.core.packages.manifest import (
    AdoptedSpec,
    AgentSpec,
    ArtifactGrantSpec,
    ChannelAccountSpec,
    DuckDBArtifactSpec,
    DuckDBRowsSpec,
    HookAssignmentSpec,
    LoadedPackage,
    McpServerSpec,
    PackageImageSpec,
    RichDocumentSpec,
    ScheduleSpec,
    WorkflowSpec,
    image_resource_key,
    read_package_image,
)
from cognis.core.packages.naming import document_title, grant_title, hook_title, schedule_title
from cognis.core.packages.ownership import CONTENT_KINDS, LEDGER_KINDS, AppRelease
from cognis.core.packages.references import (
    document_paths,
    foreign_paths,
    foreign_purposes,
    purpose_namespace,
    unchecked_link_paths,
    written_fields,
    written_schedule,
)
from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.models.rich_items import ITEM_SLOTS
from cognis.models.schedule import describe_cron
from cognis.store.hook_opt_outs import hook_opt_outs
from cognis.store.models import (
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    Schedule,
)

logger = logging.getLogger(__name__)

_PERMISSION_RANK = {None: 0, "read": 1, "write": 2, "owner": 3}
_ACCESS_LABEL = {"read": "view", "write": "view and edit", "owner": "own"}
_PLACEHOLDER = re.compile(r"\$\{(?:([tq]):)?([a-z_]+)\}")
# A package image reference: the whole value ``pkg:<image name>``.
_PACKAGE_IMAGE_REF = re.compile(r"pkg:([a-z][a-z0-9_]{0,47})")
# Workflow fields a plan compares; runtime and ownership fields are the store's.
_WORKFLOW_FIELDS = (
    "name",
    "description",
    "criteria",
    "tags",
    "interaction",
    "defaults",
    "steps",
    "presentation",
    "work",
)
# Channel accounts and MCP servers first: the agents that use them stop using them.
_DELETE_ORDER = {
    "channel_account": -2,
    "mcp_server": -1,
    "schedule": 0,
    "workflow": 1,
    "hook_assignment": 2,
    "artifact_grant": 2,
}
# What an uninstall that deletes the app's data moves to Trash: its documents, data
# files and pictures, after everything else, so the schedules and workflows it deletes
# no longer use them.
TRASH_KINDS = CONTENT_KINDS
_DIFF_LIMIT = 60
# An adopt operation changes nothing in the object; the setup only starts to manage it.
_ADOPTED = "Already as the app needs it. The app starts managing it."


class PackageError(Exception):
    """A request the package service refuses, with its HTTP status and code."""

    def __init__(
        self, status: int, code: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def read_failure(exc: LiveReadError, prefix: str, *, adopting: bool) -> PackageError:
    """The refusal for a live read that failed, in the package's own words.

    Data without what the package reads is invalid input (422); any other read
    failure may pass, so the plan is not computed now (409).
    """
    if exc.code == "data_invalid":
        if adopting:
            return PackageError(
                422,
                "adopt_invalid",
                f"{prefix}This file does not contain the data the app needs. "
                "Choose a file from an existing setup or start a new one.",
            )
        return PackageError(422, "resource_invalid", f"{prefix}{exc.message}")
    return PackageError(409, "resource_unavailable", f"{prefix}{exc.message}")


def deliverable_identity(plan_id: str, index: int) -> str:
    """The deliverable ID apply passes to the Rich writer for one operation."""
    return "dlv_" + uuid.uuid5(uuid.NAMESPACE_URL, f"cognis:package:{plan_id}:{index}").hex


def image_identity(plan_id: str, index: int) -> str:
    """The artifact ID apply saves one package image under."""
    return "art_" + uuid.uuid5(uuid.NAMESPACE_URL, f"cognis:package:{plan_id}:{index}").hex


def schedule_identity(plan_id: str, index: int) -> str:
    """The schedule ID apply creates for one operation."""
    return "sched_" + uuid.uuid5(uuid.NAMESPACE_URL, f"cognis:package:{plan_id}:{index}").hex


async def created_schedule_ids(db: Any, configuration_id: str) -> set[str]:
    """The schedule IDs a configuration's plans create.

    Only package apply names a schedule (``schedule_identity`` of its plan and
    operation); people and agents never choose schedule IDs. A schedule with one of
    these IDs is therefore one this setup made, while a ledger entry alone is not: a
    Cognis 0.24 setup could record a schedule it took over by matching it.
    """
    rows = await db.execute(
        sa.select(PackagePlanRow.plan_id, PackagePlanRow.operations).where(
            PackagePlanRow.configuration_id == configuration_id
        )
    )
    return {
        schedule_identity(plan_id, op["index"])
        for plan_id, operations in rows
        for op in operations or []
        if op.get("kind") == "schedule" and op.get("action") == "create"
    }


def _action_workflows(document: dict[str, Any]) -> set[str]:
    """The stored workflows a Rich document's actions run (by ID)."""
    actions = document.get("actions")
    return {
        action["workflow"]
        for action in (actions.values() if isinstance(actions, dict) else ())
        if isinstance(action, dict) and isinstance(action.get("workflow"), str)
    }


def canonical_hash(value: Any) -> str:
    """SHA-256 of canonical JSON."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def set_pointer(document: Any, pointer: str, value: Any, *, skip_unknown: bool = False) -> None:
    """Set a JSON pointer; static projections may skip parents represented by None."""
    parts = [part for part in pointer.split("/") if part]
    target = document
    for part in parts[:-1]:
        if skip_unknown and target is None:
            return
        target = target[int(part)] if isinstance(target, list) else target[part]
    if skip_unknown and target is None:
        return
    if isinstance(target, list):
        target[int(parts[-1])] = value
    else:
        target[parts[-1]] = value


def delete_pointer(document: Any, pointer: str) -> None:
    """Remove a JSON pointer from ``document`` when it exists."""
    parts = [part for part in pointer.split("/") if part]
    target = document
    for part in parts[:-1]:
        if isinstance(target, list):
            if not part.isdigit() or int(part) >= len(target):
                return
            target = target[int(part)]
        elif isinstance(target, dict) and part in target:
            target = target[part]
        else:
            return
    if isinstance(target, dict):
        target.pop(parts[-1], None)


def json_diff(before: Any, after: Any, path: str = "") -> list[dict[str, Any]]:
    """Leaf-level differences as ``{path, from, to}``; lists of other length differ whole."""
    if isinstance(before, dict) and isinstance(after, dict):
        diffs: list[dict[str, Any]] = []
        for key in sorted(set(before) | set(after)):
            diffs += json_diff(before.get(key), after.get(key), f"{path}/{key}")
        return diffs
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return [
            entry
            for index, (old, new) in enumerate(zip(before, after, strict=True))
            for entry in json_diff(old, new, f"{path}/{index}")
        ]
    return [] if before == after else [{"path": path or "/", "from": before, "to": after}]


def fill_template(
    text: str,
    labels: dict[str, str],
    bindings: dict[str, Any],
    images: Mapping[str, str] | None = None,
    header_only: str | None = None,
) -> Any:
    """Fill ``${t:key}`` labels, ``${q:key}`` SQL-quoted labels and ``${name}`` bindings,
    after resolving the template's ``pkg:<name>`` image references
    (``resolve_package_images``)."""

    def one(match: re.Match[str]) -> str:
        kind, name = match[1], match[2]
        if kind is None:
            return str(bindings[name])
        value = labels[name]
        return value.replace("'", "''") if kind == "q" else value

    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, str):
            return _PLACEHOLDER.sub(one, value)
        return value

    # Images resolve in the template as written, before labels and bindings: a value a
    # person typed into the setup is never read as an image reference.
    return walk(resolve_package_images(json.loads(text), images or {}, header_only))


# Blocks whose ``media.ref`` may name a package image (cards include card_grid items).
_PACKAGE_MEDIA_BLOCKS = frozenset({"figure", "hero", "card", "custom"})


def resolve_package_images(
    document: Any, images: Mapping[str, str], header_only: str | None = None
) -> Any:
    """Replace each ``pkg:<name>`` media reference with the file ID of the package's image.

    A reference is a whole string value in one of the media positions: ``media.ref`` of a
    figure, hero, card or custom block, a value of a custom block's ``assets``, a query
    gallery's ``fallback_image.ref`` and ``metadata.viewer_identity.icon.ref``. The SVG
    app icon (``header_only``) may only be the header icon. Raises ``ValueError`` for a
    name the package does not declare and for ``pkg:`` anywhere else.
    """
    if not isinstance(document, dict):
        return document

    def resolve(holder: Any, key: str, *, header: bool = False) -> None:
        if not isinstance(holder, dict):
            return
        match = _PACKAGE_IMAGE_REF.fullmatch(str(holder.get(key)))
        if match is None:
            return
        name = match[1]
        if name not in images:
            raise ValueError(f"the template uses an image the app does not have: {name!r}")
        if name == header_only and not header:
            raise ValueError(
                f"the SVG app icon {name!r} is only the header icon; "
                "ship a PNG, JPEG or WebP image to show it in the document"
            )
        holder[key] = images[name]

    for block in _template_blocks(document):
        if block.get("type") in _PACKAGE_MEDIA_BLOCKS:
            resolve(block.get("media"), "ref")
        if block.get("type") == "custom" and isinstance(block.get("assets"), dict):
            for name in list(block["assets"]):
                resolve(block["assets"], name)
        if block.get("type") == "gallery" and isinstance(block.get("items"), dict):
            resolve(block.get("fallback_image"), "ref")
    identity = document.get("metadata", {})
    identity = identity.get("viewer_identity") if isinstance(identity, dict) else None
    resolve(identity.get("icon") if isinstance(identity, dict) else None, "ref", header=True)
    refuse_package_image_refs(document, "$")
    return document


def _custom_sources(document: dict[str, Any]) -> list[str]:
    return [
        block["source"]
        for block in _template_blocks(document)
        if str(block.get("type")).strip() == "custom" and "source" in block
    ]


def _template_blocks(document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Every block of a template as written, through the block containers only.

    Patches have not run yet, so nothing else is read or checked here: a page or a field
    a patch fills later may be missing or null (Rich validation runs after the patches).
    """
    pages = document.get("pages")
    roots = (
        [page.get("blocks") for page in pages if isinstance(page, dict)]
        if isinstance(pages, list)
        else [document.get("blocks")]
    )
    pending = [block for root in roots if isinstance(root, list) for block in root]
    while pending:
        block = pending.pop()
        if not isinstance(block, dict):
            continue
        yield block
        for key in ("blocks", "children"):
            if isinstance(block.get(key), list):
                pending.extend(block[key])
        kind = str(block.get("type")).strip()
        items = block.get("items")
        if kind in {"accordion", "gallery", "modal", "tabs"} and isinstance(items, list):
            pending.extend(items)


def refuse_package_image_refs(value: Any, path: str) -> None:
    """Raise ``ValueError`` for a ``pkg:<name>`` value the package wrote outside a media
    reference: left in the template after ``resolve_package_images``, or in a Rich patch
    value as written (patches never resolve images; what a person entered is not checked).
    """
    if isinstance(value, dict):
        for key, item in value.items():
            refuse_package_image_refs(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            refuse_package_image_refs(item, f"{path}[{index}]")
    elif isinstance(value, str) and _PACKAGE_IMAGE_REF.fullmatch(value):
        raise ValueError(
            f"{path}: pkg: image references go only in media references "
            "(media.ref, custom assets, gallery fallback_image.ref, the header icon)"
        )


def adopted_document(
    text: str, images: Mapping[str, str], header_only: str | None = None
) -> dict[str, Any]:
    """An adopted document's template as the app writes it: the payload as written, with
    only its ``pkg:<name>`` image references resolved, normalized as publishing does.

    It has no labels or bindings, so ``${...}`` text (a custom view's script, SQL) stays
    as written. Raises ``ValueError`` for a template that is not a Rich payload.
    """
    document = resolve_package_images(json.loads(text), images, header_only)
    if not isinstance(document, dict):
        raise ValueError("the template must be a Rich document object")
    normalized, _ = normalize_required_rich_payload(document)
    return normalized


async def live_document(head: Any, store: Any) -> dict[str, Any]:
    """A revision's payload as its author wrote it, normalized as publishing does: without
    the media manifest Cognis keeps beside it, so its media stay named by their keys."""
    from cognis.store.deliverable_storage import hydrate_deliverable_payload

    await hydrate_deliverable_payload(head, store)
    payload = {
        name: copy.deepcopy(value)
        for name, value in (head.rich_payload or {}).items()
        if name != "media_manifest"
    }
    normalized, _ = normalize_required_rich_payload(payload)
    return normalized


def image_revisions(detail: dict[str, Any] | None) -> list[str]:
    """Every file revision a setup saved for one package image (its ledger detail)."""
    revisions = (detail or {}).get("revisions")
    return [str(item) for item in revisions] if isinstance(revisions, list) else []


def shown_files(payload: dict[str, Any]) -> frozenset[str]:
    """The files a stored revision shows: its media manifest and its custom blocks' assets.

    An adopted document written from the app's template may go on showing them, and no
    other file of the owner's but the app's own pictures (``Applier._document``).
    """
    from cognis.core.rich_custom import custom_blocks

    manifest = payload.get("media_manifest")
    media = {
        entry["artifact_ref"]
        for entry in (manifest.values() if isinstance(manifest, dict) else ())
        if isinstance(entry, dict) and isinstance(entry.get("artifact_ref"), str)
    }
    assets = {
        ref
        for block, _ in custom_blocks(payload)
        for ref in (block.get("assets") or {}).values()
        if isinstance(ref, str)
    }
    return frozenset(media | assets)


def unvouched_file(document: dict[str, Any], allowed: Collection[str]) -> str | None:
    """The path of the first file a normalized document names that is not ``allowed``.

    The files apply lets a person's own publication show (``publish_human_rich_document``
    ``own_files``): its media references and its custom blocks' assets.
    """
    from cognis.core.deliverable_media import media_refs
    from cognis.core.rich_custom import custom_blocks

    for ref, path in media_refs(document):
        if ref not in allowed:
            return path
    for block, path in custom_blocks(document):
        for name, ref in (block.get("assets") or {}).items():
            if ref not in allowed:
                return f"{path}.assets.{name}"
    return None


def normalized_workflow(definition: dict[str, Any], masked: list[str]) -> dict[str, Any]:
    """The comparable part of a workflow definition, with ``masked`` pointers removed."""
    normalized = validate_workflow_definition(copy.deepcopy(definition))
    result = {name: normalized.get(name) for name in _WORKFLOW_FIELDS}
    for pointer in masked:
        delete_pointer(result, pointer)
    return result


@dataclass
class _Rehearsal:
    """An app's own work to try on a copy of its data once the whole plan is known."""

    title: str
    alias: str
    lineage: str
    maintain: list[str]
    work: list[str]
    params: dict[str, Any]
    agent_id: str | None


@dataclass
class PlanContext:
    """What a plan is computed for."""

    owner_email: str
    plan_id: str
    action: str
    configuration: PackageConfigurationRow | None
    ledger: dict[str, PackageLedgerRow]
    adopt_inputs: dict[str, str] = field(default_factory=dict)
    select: dict[str, str] = field(default_factory=dict)
    # The caller's provenance; only a granting one may restore schedule approvals.
    creation_origin: str = "owner_configured"
    # The project a new setup is created in; an adopted document must be in it or in none.
    project_id: str | None = None
    # An instance release's ``executable`` flag; None for a bundled package.
    release_executable: bool | None = None
    # The language an existing setup's documents are in where its ledger does not
    # record it (setups made before Cognis recorded it); see PackageService.
    setup_language: str | None = None
    # The release may adopt the owner's existing objects in place: an owner-only
    # personal release, checked by the service (``adoption.adoption_refusal``).
    adopt_in_place: bool = False
    # A remove plan that also moves the app's documents, data and pictures to Trash.
    trash_data: bool = False
    # Resource keys of document updates an earlier apply left pending (``health.
    # pending_updates``): their binding check warns but does not block the plan, so
    # the rest of the setup stays changeable while the document waits for a fix.
    pending_resources: frozenset[str] = frozenset()
    # How an OAuth client returns to this instance (``mcp_oauth.oauth_callback_setup``):
    # ``sign_in`` in the resources' context, so an integration sets its callback mode.
    sign_in: dict[str, str] = field(default_factory=dict)
    # The owner's integration setups an app's ``requires`` can bind to
    # (``requirements.offers``); empty for a project's setup, which binds none yet.
    integration_offers: tuple[Any, ...] = ()

    @property
    def grants(self) -> bool:
        """Whether the caller may give schedules the owner's approval."""
        return self.creation_origin in GRANTING_ORIGINS

    @property
    def published(self) -> bool:
        """Whether the package is a published (instance or store) release, not bundled.

        A published package acts only on what its setup made and its ledger records,
        and on the documents the person picked (docs/specs/apps-store.md, E1).
        """
        return self.release_executable is not None


class Planner:
    """Compute one plan's operations."""

    def __init__(
        self,
        *,
        session_factory: Any,
        artifact_store: Any,
        package: LoadedPackage,
        context: PlanContext,
        lifecycle: Any = None,
        memory: Any = None,
    ) -> None:
        self.package = package
        # The controller's memory backends, which decide what a new agent is made with.
        self.memory = memory
        self.manifest = package.manifest
        self.context = context
        # Trash, which previews what an uninstall with the app's data may move there.
        self.lifecycle = lifecycle
        # Removal operations of the documents, data and pictures such an uninstall
        # moves to Trash or keeps, by resource key (``_trash_removals``), and the deleted
        # workflows whose documents go first (by workflow ID, those documents' keys).
        self.trashing: dict[str, dict[str, Any]] = {}
        self.held_workflows: dict[str, set[str]] = {}
        self.owner = context.owner_email
        self.reader = LiveReader(session_factory, artifact_store, context.owner_email)
        self.catalogs = package_catalogs(package.manifest, package.files)
        # The language the plan renders in: the default until ``plan`` has the config.
        self.language = self.catalogs.default if self.catalogs else None
        self.evaluator = Evaluator(package.read_asset, self._localize)
        self.ops: list[dict[str, Any]] = []
        # Who runs each workflow on a schedule of this plan, and when: shown on the
        # workflow, so a review sees the agent its new scheduled work runs as.
        self.scheduled_runs: dict[str, list[str]] = {}
        self.warnings: list[str] = []
        # The apps' own work to try on copies of their data once every resource is planned.
        self.rehearsals: list[_Rehearsal] = []
        # The data each existing data file holds once this plan's maintain steps ran, by
        # lineage: its alias and those steps (``_check_bindings`` runs them on a copy).
        self.data_copies: dict[str, tuple[str, list[str], dict[str, Any]]] = {}
        # Data files whose maintain steps the data's own checks refuse (already a warning).
        self.refused_data: set[str] = set()
        self.sentinels: dict[str, str] = {}
        self.res: dict[str, Any] = {}
        self.connections: dict[str, dict[str, str]] = {}
        self.matched: dict[str, Any] = {}
        self.inputs: dict[str, str] = {}
        # Lineages of this setup's own DuckDB documents, as planned.
        self.documents: set[str] = set()
        # Stand-in IDs of the DuckDB documents this plan creates.
        self.new_documents: set[str] = set()
        # Lineages (or stand-ins) of the setup's own Rich documents, as planned.
        self.rich_documents: set[str] = set()
        # Objects the plan adopts in place: the app's own to name, never to write.
        self.adopted: set[str] = set()
        self.agent_names: dict[str, str] = {}
        # Agents this plan's agent resources make or keep: ID to resource key.
        self.planned_agents: dict[str, str] = {}
        self.adopt_slots: dict[str, Schedule] = {}
        self.kept_schedules: list[tuple[str, Schedule]] = []
        # Schedules a published package's ledger names but the setup did not make.
        self.released_schedules: list[tuple[str, Schedule]] = []
        # Documents the person picked in the form's document fields (``plan``).
        self.picked: set[str] = set()
        # IDs of the workflows planned so far, and the workflow each planned schedule
        # runs (published packages; ``_check_final_workflows``).
        self.workflow_ids: set[str] = set()
        self.named_workflows: dict[str, set[str]] = {}
        # Rich documents of the setup the plan leaves as they are, by resource key: their
        # reviewed head and the workflows their live actions run (``_retained_runs``).
        self.retained: dict[str, tuple[str, str | None, set[str]]] = {}
        # The file ID each package image has in this plan (an existing revision or a
        # stand-in), and the digest of its bytes; documents render with these.
        self.images: dict[str, str] = {}
        self.image_digests: dict[str, str] = {}
        # The app icon when it is an SVG: only the header may show it.
        self.svg_icon: str | None = None
        self.ledger_version = context.configuration.ledger_version if context.configuration else 0
        self._claimed: set[str] | None = None
        self._made: set[str] | None = None

    # -- evaluation -------------------------------------------------------------------

    def _localize(self, text: str) -> str:
        if self.catalogs is None or self.language is None:
            return text
        try:
            return localize(text, self.catalogs.text(self.language))
        except KeyError as exc:
            raise PackageError(
                422, "invalid_manifest_value", "The app uses a text its languages do not have."
            ) from exc

    def base_context(self, config: dict[str, Any]) -> dict[str, Any]:
        """The evaluation context of the resources; a chosen language applies to it."""
        if self.catalogs is not None and self.catalogs.offered and LANGUAGE_FIELD in config:
            self.language = config[LANGUAGE_FIELD]
        return {
            "config": config,
            "owner_email": self.owner,
            "configuration_id": self.configuration_identity(),
            "res": self.res,
            "connections": self.connections,
            "matched": self.matched,
            "input": self.inputs,
            "platform": platform_context(self.memory),
            "sign_in": self.context.sign_in,
        }

    def evaluate(self, value: Any, context: dict[str, Any], path: str) -> Any:
        try:
            result = self.evaluator.evaluate(value, context, path)
        except ExpressionError as exc:
            # The sandbox's text can quote the live values it evaluated.
            logger.warning(
                "package value not computed",
                extra={
                    "extra_data": {"path": path, "error_type": type(exc.__cause__ or exc).__name__}
                },
            )
            raise PackageError(
                422, "invalid_manifest_value", "The app could not prepare these changes."
            ) from exc
        if holds_placeholder(result):
            # Only this planner refers to what a plan creates; a value shaped like its
            # reference would make apply resolve it to a resource nobody reviewed.
            logger.warning(
                "package value shaped like a plan reference",
                extra={"extra_data": {"package_id": self.manifest.id, "path": path}},
            )
            raise PackageError(
                422, "invalid_manifest_value", "The app could not prepare these changes."
            )
        return result

    def configuration_identity(self) -> str:
        configuration = self.context.configuration
        if configuration is not None:
            return configuration.configuration_id
        return "pcfg_" + self.context.plan_id.removeprefix("pplan_")

    def _require_flagged(self, executable: bool, key: str) -> None:
        """Fail closed on rendered executable content the release is not flagged for (B0)."""
        if executable and self.context.release_executable is False:
            logger.warning(
                "package release mismatch",
                extra={"extra_data": {"package_id": self.manifest.id, "resource_key": key}},
            )
            raise PackageError(
                422, "release_mismatch", "This app contains programs it did not declare."
            )

    def _refuse_chat_revisions(self, document: dict[str, Any]) -> None:
        """Refuse at review what ``publish_human_rich_document`` would refuse at apply."""
        from cognis.core.deliverable_writes import chat_revises

        if chat_revises(document):
            raise PackageError(
                422,
                "invalid_manifest_value",
                f"{self.manifest.name}: only the app changes its document, not the document's "
                "chat. Leave allow_revisions out.",
            )

    def _set_res(self, key: str, ident: str) -> None:
        parts = key.split(".")
        target = self.res
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = {"id": ident}

    def _new(self, key: str, prefix: str) -> str:
        stand_in = sentinel(prefix, self.context.plan_id, key)
        self.sentinels[key] = stand_in
        return stand_in

    def _is_new(self, value: Any) -> bool:
        """Whether a value is built from an ID this plan creates (such as a workflow ID):
        whether the plan stores it as a placeholder apply fills in (``_finish``)."""
        return bool(to_placeholders(value, self.sentinels) != value)

    async def _made_schedules(self) -> set[str]:
        """The schedules this setup's plans created (see :func:`created_schedule_ids`)."""
        if self._made is None:
            self._made = set()
            if self.context.configuration is not None:
                async with self.reader.factory() as db:
                    self._made = await created_schedule_ids(
                        db, self.context.configuration.configuration_id
                    )
        return self._made

    def _document_in_scope(self, artifact: Any) -> bool:
        """Whether a published package may act on this document: one this plan creates
        (its exact stand-in), one of the setup's own, or one the person picked.

        Bundled packages are not limited.
        """
        if not self.context.published:
            return True
        return isinstance(artifact, str) and (
            artifact in self.new_documents or artifact in self.documents
        )

    @staticmethod
    def _out_of_scope() -> PackageError:
        return PackageError(
            422,
            "resource_invalid",
            "The app can only change its own data and the documents you pick.",
        )

    async def _claimed_ids(self) -> set[str]:
        """Resource IDs another configuration's ledger holds."""
        if self._claimed is None:
            own = (
                self.context.configuration.configuration_id
                if self.context.configuration is not None
                else ""
            )
            async with self.reader.factory() as db:
                self._claimed = set(
                    await db.scalars(
                        sa.select(PackageLedgerRow.resource_id).where(
                            PackageLedgerRow.configuration_id != own
                        )
                    )
                )
        return self._claimed

    # -- adoption ---------------------------------------------------------------------

    async def discover(self) -> dict[str, Any]:
        """Validate adopt inputs, find the live deployment and derive its config."""
        adopt = self.manifest.adopt
        if adopt is None or self.context.published:
            # Only bundled packages take over an existing setup (docs/specs/apps-store.md,
            # E1); a published release with an adopt section is refused before this.
            raise PackageError(422, "adopt_unsupported", "This app cannot use an existing setup.")
        for name, input_spec in adopt.inputs.items():
            ref = self.context.adopt_inputs.get(name)
            if not ref:
                raise PackageError(422, "adopt_invalid", f"Choose the {input_spec.title.lower()}.")
            artifact = await self.reader.artifact(ref)
            if artifact is not None and self.context.project_id:
                from cognis.core.packages.privacy import personal_setup

                async with self.reader.factory() as db:
                    if await personal_setup(db, artifact):
                        raise PackageError(422, "adopt_invalid", "Choose a shareable document.")
            if artifact is None or any(
                getattr(artifact, key, None) != value
                for key, value in (input_spec.filter or {}).items()
            ):
                raise PackageError(
                    422,
                    "adopt_invalid",
                    f"Choose one of your own documents for {input_spec.title.lower()}.",
                )
            if self.context.project_id and artifact.project_id not in (
                None,
                self.context.project_id,
            ):
                raise PackageError(
                    422,
                    "adopt_invalid",
                    f"{input_spec.title} belongs to another project.",
                )
            self.inputs[name] = artifact.lineage_id or artifact.artifact_id
        unknown = sorted(set(self.context.adopt_inputs) - set(adopt.inputs))
        if unknown:
            raise PackageError(
                422, "adopt_invalid", "The app does not recognize one of your choices."
            )
        for resource in self.manifest.resources:
            if isinstance(resource, DuckDBArtifactSpec) and resource.adopt_input:
                title = adopt.inputs[resource.adopt_input].title
                try:
                    await self._check_version(
                        resource, self.inputs[resource.adopt_input], adopting=True
                    )
                except LiveReadError as exc:
                    raise read_failure(exc, f"{title}: ", adopting=True) from exc
        claimed = await self._claimed_ids()
        context = self.base_context({})
        ambiguous: dict[str, list[dict[str, Any]]] = {}
        used_select: set[str] = set()
        for slot, spec in adopt.discover.items():
            if spec.kind == "duckdb_rows":
                source = self.evaluate(spec.artifact, context, f"adopt.discover.{slot}")
                assert spec.table and spec.key_column and spec.value_column
                read = await self.reader.table(
                    source, spec.alias, spec.table, spec.key_column, spec.value_column
                )
                self.matched[slot] = read.values
            elif spec.kind == "rich_document":
                lineage = self.evaluate(spec.lineage, context, f"adopt.discover.{slot}")
                head = await self.reader.deliverable_head(lineage) if lineage else None
                self.matched[slot] = None if head is None else await self._document_view(head, spec)
            else:
                where = self.evaluate(spec.where, context, f"adopt.discover.{slot}")
                rows = [
                    row
                    for row in await self.reader.schedules()
                    if row.schedule_id not in claimed
                    and all(_schedule_field(row, path) == value for path, value in where.items())
                ]
                rows.sort(key=lambda row: (row.created_at, row.schedule_id))
                groups: dict[str, list[Schedule]] = {}
                for row in rows:
                    name = f"{slot}[{_schedule_field(row, spec.many)}]" if spec.many else slot
                    groups.setdefault(name, []).append(row)
                chosen: list[Schedule] = []
                for name, candidates in groups.items():
                    pick = candidates[0] if len(candidates) == 1 else None
                    if pick is None:
                        selected = self.context.select.get(name)
                        pick = next(
                            (row for row in candidates if row.schedule_id == selected), None
                        )
                        if pick is None:
                            ambiguous[name] = [schedule_view(row) for row in candidates]
                            continue
                        used_select.add(name)
                    chosen.append(pick)
                    self.adopt_slots[name] = pick
                    self.kept_schedules += [
                        (name, row) for row in candidates if row.schedule_id != pick.schedule_id
                    ]
                views = [self._slot_view(row, spec.known_vars) for row in chosen]
                self.matched[slot] = views if spec.many else (views[0] if views else None)
            context = self.base_context({})
        if ambiguous:
            raise PackageError(
                422,
                "adopt_ambiguous",
                "Several schedules do the same job. Choose one for each job.",
                details={"candidates": ambiguous},
            )
        stray = sorted(set(self.context.select) - used_select)
        if stray:
            raise PackageError(
                422, "adopt_invalid", "One of the selected schedules was not offered as a choice."
            )
        return {
            name: self.evaluate(value, context, f"adopt.config.{name}")
            for name, value in adopt.config.items()
        }

    @staticmethod
    def _slot_view(row: Schedule, known_vars: list[str]) -> dict[str, Any]:
        view = schedule_view(row)
        view["extra_vars"] = {
            key: value for key, value in view["vars"].items() if key not in known_vars
        }
        return view

    async def _document_view(self, head: Any, spec: Any) -> dict[str, Any]:
        # Only packages with locales/ adopt documents: 0.24 labels releases could not.
        language = None
        if spec.template and self.catalogs is not None:
            language = await self._live_language(head, self.catalogs)
        return {
            "lineage_id": head.lineage_id or head.deliverable_id,
            "head": head.deliverable_id,
            "execution_agent": head.owner_agent_id,
            "language": language,
        }

    # -- desired state ----------------------------------------------------------------

    async def plan(
        self, config: dict[str, Any], picked: Collection[str] = ()
    ) -> list[dict[str, Any]]:
        """Operations that bring the live state to ``config``; ``picked`` are the
        documents the person picked (``PackageService._picks``), counted only in the
        document fields of ``config``."""
        if (
            self.manifest.app
            and self.manifest.app.personal_only
            and self.context.project_id is not None
        ):
            raise PackageError(422, "invalid_config", "Set up this app for yourself only.")
        context = self.base_context(config)
        # Binds before any resource reads it; fills the one fitting choice into config.
        # (``requirements`` raises this module's PackageError, so it is imported here.)
        from cognis.core.packages import requirements

        context["integrations"], unbound = requirements.bind(
            self.manifest, config, self.context.integration_offers
        )
        self.warnings += unbound
        self.picked = set(picked) & set(
            widget_values(self.manifest.config_schema, config, "artifact")
        )
        desired: set[str] = set()
        for image in self.manifest.images:
            op = await self._plan_image(image)
            desired.add(op["resource_key"])
            self._append(op)
        for spec in self.manifest.resources:
            if spec.when is not None and not self.evaluate(spec.when, context, f"{spec.key}.when"):
                continue
            for key, item in self._instances(spec, context):
                local = {**context, "item": item} if item is not None else context
                op = await self._plan_resource(spec, key, local)
                desired.add(key)
                self._append(op)
        if self.context.published:
            self._check_final_workflows()
        owned = self.context.ledger
        for key in sorted(
            {key for key, row in owned.items() if row.kind in LEDGER_KINDS} - desired,
            key=lambda name: (_DELETE_ORDER.get(owned[name].kind, 3), name),
        ):
            self._append(await self._removal(key, owned))
        for slot, row in self.kept_schedules:
            self._append(
                {
                    "resource_key": f"kept.{slot}.{row.schedule_id}",
                    "kind": "schedule",
                    "action": "kept",
                    "resource_id": row.schedule_id,
                    "title": schedule_title(row.name, row.agent_id, None),
                    "summary": "Leave this schedule alone. You chose another one for this job.",
                    "payload": schedule_view(row),
                    "detail": "unselected",
                    "expect": {},
                }
            )
        for key, row in self.released_schedules:
            self._append(self._released_schedule(f"released.{key}.{row.schedule_id}", row))
        for rehearsal in self.rehearsals:
            await self._rehearse(rehearsal)
        await self._check_bindings()
        return self._finish()

    def _settings_writes(self, lineage: str, alias: str, params: dict[str, Any]) -> list[str]:
        """The statements of this plan's settings rows written to one data file, as
        apply orders them after its maintain steps; their values go into ``params``."""
        statements = []
        for op in self.ops:
            payload = op.get("payload") or {}
            if (
                op["kind"] != "duckdb_rows"
                or op["action"] not in {"create", "update"}
                or payload.get("artifact_id") != lineage
            ):
                continue
            table = f"{alias}.{payload['table']}"
            key_column, value_column = payload["key_column"], payload["value_column"]
            for name, want in sorted(payload["rows"].items()):
                number = len(params)
                params[f"rehearse_k{number}"] = name
                statements.append(f"DELETE FROM {table} WHERE {key_column} = $rehearse_k{number}")
                if want is not None:
                    params[f"rehearse_v{number}"] = want
                    statements.append(
                        f"INSERT INTO {table} ({key_column}, {value_column}) "
                        f"VALUES ($rehearse_k{number}, $rehearse_v{number})"
                    )
            event_sql = payload.get("event_sql") or []
            statements += [event_sql] if isinstance(event_sql, str) else event_sql
        return statements

    async def _check_bindings(self) -> None:
        """Evaluate every data binding of each document this plan writes, as the write
        evaluates it, against copies of its data as the plan leaves them.

        A binding that fails blocks the plan (``blocked`` on the operation, refused by
        apply) and is named in a warning; one an earlier apply left pending stays
        pending without running, so the rest of the setup can still change. A check
        that could not run warns.
        """
        for op in self.ops:
            payload = op.get("payload") or {}
            document = payload.get("document")
            if (
                op["kind"] != "rich_document"
                or op["action"] not in {"create", "update"}
                or not isinstance(document, dict)
                or not document.get("data_sources")
                # A file this plan creates holds only what its creation writes.
                or self._is_new(document["data_sources"])
                # Its data cannot reach the new version; that warning names the cause.
                or any(
                    isinstance(source, dict) and source.get("artifact") in self.refused_data
                    for source in document["data_sources"].values()
                )
            ):
                continue
            copies = {}
            for lineage, (alias, maintain, params) in self.data_copies.items():
                params = dict(params)
                statements = [*maintain, *self._settings_writes(lineage, alias, params)]
                if statements:
                    copies[lineage] = (alias, statements, params)
            outcome = await self.reader.check_bindings(
                document,
                payload.get("execution_agent"),
                copies,
                self.context.configuration.configuration_id if self.context.configuration else None,
            )
            if outcome is None:
                continue
            failed, path, code = outcome
            title = op["title"]
            if not failed:
                self.warnings.append(
                    f"{title}: its data could not be tried on a copy ({code}), so this "
                    "update is not verified. Review it again to retry."
                )
            elif op["resource_key"] in self.context.pending_resources:
                # Apply leaves it waiting without running it (``Applier.run``).
                op["blocked"] = {"path": path, "error_code": code, "pending": True}
                self.warnings.append(
                    f"{title}: a part of it ({path}) still fails on your data ({code}). "
                    "The rest applies; the document stays as it is until a fixed version."
                )
            else:
                op["blocked"] = {"path": path, "error_code": code}
                self.warnings.append(
                    f"{title}: a part of it ({path}) fails on a copy of your data ({code}). "
                    "This update cannot be applied until the app fixes it."
                )

    async def _rehearse(self, rehearsal: _Rehearsal) -> None:
        """Try the app's own work (a merge, say) on a throwaway copy of the person's data
        as this plan leaves it: its maintain steps, then the settings it writes to that
        data, as apply orders them. A failure is a warning before apply."""
        params = dict(rehearsal.params)
        statements = [
            *rehearsal.maintain,
            *self._settings_writes(rehearsal.lineage, rehearsal.alias, params),
        ]
        outcome = await self.reader.rehearse_work(
            {rehearsal.alias: rehearsal.lineage},
            [*statements, *rehearsal.work],
            params,
            rehearsal.agent_id,
        )
        if outcome is None:
            return
        failed, reason = outcome
        if failed:
            self.warnings.append(
                f"{rehearsal.title} on a copy of your data failed: {reason} "
                "Applying this update would stop it."
            )
            return
        # Not running to its end (a busy host's time limit) says nothing about the
        # update, so it is a note on the data's operation, never a warning.
        for op in self.ops:
            if op["kind"] == "duckdb_artifact" and op["resource_id"] == rehearsal.lineage:
                op["summary"] += (
                    f" {rehearsal.title} could not be tried on a copy of your data ({reason})."
                )

    def _check_final_workflows(self) -> None:
        """Refuse a plan whose actions or schedules run a workflow this plan removes.

        While planning, a reference may name a workflow of the setup's ledger; the ones
        the release no longer has are removed after all desired resources are planned,
        so the references are checked again against the workflows the plan keeps. Only
        documents the plan writes count here: one it leaves as it is keeps the workflows
        its live actions run (``_retained_runs``).
        """
        named = dict(self.named_workflows)
        # The app's own workflows a removal could delete; adopted ones are only let go.
        managed = {
            row.resource_id
            for row in self.context.ledger.values()
            if row.kind == "workflow" and not in_place(row.detail)
        }
        for op in self.ops:
            if op["kind"] == "rich_document" and op["action"] in {"create", "update"}:
                runs = _action_workflows(op["payload"]["document"])
                # An adopted document may run any of its owner's workflows (``adopted_write``).
                named[op["resource_key"]] = runs & managed if adopted_write(op) else runs
        for key, workflows in named.items():
            if not workflows <= self.workflow_ids:
                logger.warning(
                    "package resource runs a workflow the plan removes",
                    extra={"extra_data": {"package_id": self.manifest.id, "resource_key": key}},
                )
                raise self._out_of_scope()

    @staticmethod
    def _released_schedule(resource_key: str, row: Schedule) -> dict[str, Any]:
        """A schedule the setup's ledger names but the app did not make: left alone."""
        return {
            "resource_key": resource_key,
            "kind": "schedule",
            "action": "kept",
            "resource_id": row.schedule_id,
            "title": schedule_title(row.name, row.agent_id, None),
            "summary": "Leave this schedule alone. The app did not make it, so it stops "
            "managing it.",
            "payload": schedule_view(row),
            "detail": "unselected",
            "expect": {},
        }

    async def remove(self) -> list[dict[str, Any]]:
        """Operations of a remove plan: everything the configuration's ledger records,
        by the delete rules; with ``trash_data`` its documents, data and pictures go to
        Trash unless something outside the app uses them or others share them."""
        owned = self.context.ledger
        if self.context.trash_data:
            self.trashing = await self._trash_removals(owned)
        held = {
            key: set(documents)
            for key, row in owned.items()
            if (documents := self.held_workflows.get(row.resource_id)) and row.kind == "workflow"
        }
        for key in sorted(
            (
                name
                for name, row in owned.items()
                if row.kind in LEDGER_KINDS and name not in self.trashing and name not in held
            ),
            key=lambda name: (_DELETE_ORDER.get(owned[name].kind, 3), name),
        ):
            self._append(await self._removal(key, owned))
        # In the order they can go: each only once nothing left behind uses it. The
        # workflows a document's actions run go right after it, so a document a failed
        # step leaves behind keeps them.
        for key, removal in self.trashing.items():
            self._append(removal)
            for workflow, documents in held.items():
                documents.discard(key)
                if not documents:
                    self._append(await self._removal(workflow, owned))
            held = {workflow: documents for workflow, documents in held.items() if documents}
        return self._finish()

    async def _trash_removals(self, owned: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """What an uninstall with the app's data does with each document, data file and
        picture of the setup: move it to Trash, or keep it, saying why; those it moves
        first, in the order they can go.

        Kept is anything used from outside the app (Trash's in-use check, plain links
        included, as for anything automatic) or shared with other people. Uses by the
        schedules and workflows the same plan deletes first do not count. An object goes
        only after everything of the app that uses it went (apply moves them one by
        one, and nothing may leave a broken use behind if a later step fails). A
        document that goes no longer keeps the workflows its actions run, so this is
        decided again until nothing more stays.
        """
        if self.lifecycle is None:
            raise PackageError(
                503, "trash_unavailable", "Moving the app's data to Trash is not available."
            )
        entries = {key: row for key, row in owned.items() if row.kind in TRASH_KINDS}
        heads: dict[str, Any] = {}
        gone: dict[str, dict[str, Any]] = {}
        for key, row in entries.items():
            head = await (
                self.reader.deliverable_head(row.resource_id)
                if row.kind == "rich_document"
                else self.reader.artifact(row.resource_id)
            )
            if head is None:
                gone[key] = {
                    "resource_key": key,
                    "kind": row.kind,
                    "resource_id": row.resource_id,
                    "action": "kept",
                    "title": KIND_TITLES.get(row.kind, "App item"),
                    "summary": "Already in Trash or deleted.",
                    "payload": {},
                    "detail": "detached",
                }
            else:
                heads[key] = head
        runs = {
            key: _action_workflows(await self._live_payload(head))
            for key, head in heads.items()
            if entries[key].kind == "rich_document"
        }
        schedules = {
            str(op["resource_id"])
            for key, row in owned.items()
            if row.kind == "schedule"
            and (op := await self._removal(key, owned))["action"] == "delete"
        }
        going = set(heads)
        reasons: dict[str, str] = {}
        while True:
            workflows = await self._deleted_workflows(owned, schedules, runs, going)
            # A deleted workflow a document that goes runs is deleted only after it.
            self.held_workflows = {
                workflow: {key for key in going if workflow in runs.get(key, set())}
                for workflow in workflows
            }
            self.held_workflows = {
                workflow: documents
                for workflow, documents in self.held_workflows.items()
                if documents
            }
            deleted = {("schedule", ref) for ref in schedules} | {
                ("workflow", ref) for ref in workflows
            }
            order, stays = await self._trash_order(
                entries, heads, going, deleted, self.held_workflows
            )
            reasons.update(stays)
            if not stays:
                break
            going -= set(stays)
        removals: dict[str, dict[str, Any]] = {}
        for key in [*order, *sorted(set(heads) - set(order))]:
            row, head = entries[key], heads[key]
            title = head.title if row.kind == "rich_document" else head.filename
            common = {
                "resource_key": key,
                "kind": row.kind,
                "resource_id": row.resource_id,
                "title": title or KIND_TITLES.get(row.kind, "App item"),
                "payload": {},
            }
            if key in reasons:
                removals[key] = {
                    **common,
                    "action": "kept",
                    "summary": reasons[key],
                    "detail": "detached",
                }
                continue
            summary = "Moves to Trash. You can restore it from Trash for a while."
            if runs.get(key, set()) & workflows:
                summary = (
                    "Moves to Trash. You can restore it from Trash for a while, but its "
                    "actions will not run again: their workflows are deleted."
                )
            removals[key] = {**common, "action": "trash", "summary": summary, "risk": "deletes"}
        return {**removals, **gone}

    async def _deleted_workflows(
        self,
        owned: dict[str, Any],
        schedules: set[str],
        runs: dict[str, set[str]],
        going: set[str],
    ) -> set[str]:
        """The app's workflows a removal deletes when ``going`` documents go to Trash: the
        same rule as ``_workflow_removal``, with only the documents left behind running
        their actions' workflows."""
        kept_runs: set[str] = set()
        if self.context.published:
            for key, row in owned.items():
                if row.kind == "rich_document" and key not in going:
                    kept_runs |= runs.get(key, set())
        deleted = set()
        for row in owned.values():
            if row.kind != "workflow" or in_place(row.detail):
                continue
            if row.resource_id in kept_runs or await self.reader.workflow(row.resource_id) is None:
                continue
            if not await self.reader.workflow_in_use(
                row.resource_id, self._configuration_id(), frozenset(schedules)
            ):
                deleted.add(row.resource_id)
        return deleted

    async def _trash_order(
        self,
        entries: dict[str, Any],
        heads: dict[str, Any],
        going: set[str],
        deleted: set[tuple[str, str]],
        held: dict[str, set[str]],
    ) -> tuple[list[str], dict[str, str]]:
        """An order in which ``going`` can move to Trash one by one, documents first, and
        why the rest cannot: used outside the app, by what stays, or shared. ``deleted``
        users are gone by then, except a ``held`` workflow, gone only once every
        document that runs it went."""
        from cognis.core.content_lifecycle import ContentLifecycleError, LifecycleActor

        objects = frozenset(entries[key].resource_id for key in going)
        pending = sorted(going, key=lambda key: (entries[key].kind != "rich_document", key))
        order: list[str] = []
        reasons: dict[str, str] = {}
        progress = True
        while pending and progress:
            progress = False
            for key in list(pending):
                row, head = entries[key], heads[key]
                document = row.kind == "rich_document"
                release = AppRelease(
                    self._configuration_id(),
                    objects,
                    before=frozenset(entries[done].resource_id for done in order),
                )
                try:
                    impact = await self.lifecycle.deletion_impact(
                        LifecycleActor(kind="person", email=self.owner),
                        "deliverable" if document else "artifact",
                        head.deliverable_id if document else head.artifact_id,
                        release=release,
                    )
                except ContentLifecycleError as exc:
                    if exc.status == 503:
                        raise PackageError(503, exc.code, exc.message) from exc
                    reasons[key] = "Stays: Cognis keeps it."
                    continue
                gone = deleted - {
                    ("workflow", workflow)
                    for workflow, documents in held.items()
                    if not documents <= set(order)
                }
                uses = [
                    use
                    for use in [*impact.in_use, *impact.links]
                    if (use.user_kind, use.user_id) not in gone
                ]
                shared = await self.reader.people_shared_with(
                    "deliverable" if document else "artifact", row.resource_id
                )
                reason = _kept_reason(uses, shared)
                if reason is None:
                    order.append(key)
                    pending.remove(key)
                    reasons.pop(key, None)
                    progress = True
                else:
                    reasons[key] = reason
        return order, {key: reasons[key] for key in pending}

    def _instances(
        self, spec: Any, context: dict[str, Any]
    ) -> list[tuple[str, dict[str, Any] | None]]:
        if spec.for_each is None:
            return [(spec.key, None)]
        items = self.evaluate(spec.for_each, context, f"{spec.key}.for_each") or []
        found: dict[str, Any] = {}
        for item in items:
            key = self.evaluate(spec.for_each_key, {**context, "item": item}, spec.key)
            instance = f"{spec.key}[{key}]"
            if instance in found:
                if spec.distinct:
                    continue
                raise PackageError(
                    422,
                    "invalid_config",
                    "The same choice appears twice. Remove one of them.",
                    details={"key": key},
                )
            found[instance] = item
        return list(found.items())

    def _append(self, op: dict[str, Any]) -> None:
        if self.context.published and self.context.action != "remove" and not adopted_write(op):
            self._check_references(op)
        op = {
            "index": len(self.ops),
            "resource_key": op["resource_key"],
            "kind": op["kind"],
            "action": op["action"],
            "resource_id": op.get("resource_id"),
            "title": op["title"],
            "summary": op.get("summary", ""),
            "payload": op.get("payload", {}),
            "diff": op.get("diff") if op["action"] == "update" else None,
            "risk": op.get("risk"),
            "detail": op.get("detail"),
            "expect": {**op.get("expect", {}), "ledger_version": self.ledger_version},
        }
        self.ops.append(op)

    def _in_scope(self) -> set[str]:
        """The documents a published package's resources may name, and stand-ins of what
        this plan creates (a resource names those as the planner's references)."""
        return (
            set(self.sentinels.values())
            | self.documents
            | self.rich_documents
            | self.adopted
            | self.picked
            | {
                row.resource_id
                for row in self.context.ledger.values()
                if row.kind in {"duckdb_artifact", "rich_document", "data_artifact"}
            }
            | {
                revision
                for row in self.context.ledger.values()
                if row.kind == "package_image"
                for revision in image_revisions(row.detail)
            }
        )

    def _own_workflow(self, workflow_id: str) -> bool:
        """Whether ``workflow_id`` is one of this setup's workflows: planned so far in this
        plan or recorded in its ledger."""
        return workflow_id in self.workflow_ids or any(
            row.kind == "workflow" and row.resource_id == workflow_id
            for row in self.context.ledger.values()
        )

    def _check_references(self, op: dict[str, Any]) -> None:
        """Refuse an operation of a published package that names anything outside its scope.

        Checks what the operation writes, as rendered, so a template, a computed value
        or a free-text setting cannot name another document (``references``). The
        applier checks the same with the IDs it substituted.
        """
        payload, allowed = op.get("payload") or {}, self._in_scope()
        kind = op["kind"]
        if kind == "rich_document" and "document" in payload:
            written = payload["document"]
            paths = document_paths(written, allowed, self._own_workflow)
        elif kind == "schedule" and op["action"] in {"create", "update"}:
            written = written_schedule(payload)
            paths = foreign_paths(written, allowed)
            if not self._own_workflow(str(payload.get("workflow_id"))):
                paths.append("/workflow_id")
        else:
            written = written_fields(kind, payload)
            paths = foreign_paths(written, allowed)
        self._check_purposes(written, op["resource_key"])
        if paths:
            logger.warning(
                "package resource names something outside its setup",
                extra={
                    "extra_data": {
                        "package_id": self.manifest.id,
                        "resource_key": op["resource_key"],
                        "paths": paths[:5],
                    }
                },
            )
            if unchecked_link_paths(written):
                raise PackageError(
                    422,
                    "resource_invalid",
                    "Links in apps from a project or Cognis Store must point to a document "
                    "by its ID. Check the links in your settings, or ask the app's publisher "
                    "for a newer version.",
                )
            raise self._out_of_scope()

    def _check_purposes(self, written: Any, resource_key: str) -> None:
        """Refuse file labels a published package may not use: anything but its own,
        including a file it writes without a label (``references.foreign_purposes``)."""
        foreign = foreign_purposes(written, self.manifest.id)
        if not foreign:
            return
        logger.warning(
            "package resource uses file labels outside its setup",
            extra={
                "extra_data": {
                    "package_id": self.manifest.id,
                    "resource_key": resource_key,
                    "paths": list(foreign)[:5],
                }
            },
        )
        labels = sorted({label for label in foreign.values() if label is not None})
        raise PackageError(
            422,
            "resource_invalid",
            (
                f"This version of the app wants to use your files labelled “{labels[0]}”. "
                "An app may only use its own labels."
                if labels
                else "This version of the app saves files without a label of its own."
            )
            + " Ask its publisher for a newer version.",
            details={"labels": labels},
        )

    def _finish(self) -> list[dict[str, Any]]:
        for op in self.ops:
            if op["kind"] == "workflow" and op["action"] in {"create", "update"}:
                runs = self.scheduled_runs.get(op["payload"]["workflow_id"])
                op["summary"] += (
                    f" Runs {'; '.join(runs)}."
                    if runs
                    else " No schedule of the app runs it; it runs when something starts it."
                )
        try:
            ops = to_placeholders(self.ops, self.sentinels)
        except ExpressionError as exc:
            raise PackageError(
                422, "invalid_manifest_value", "The app could not prepare these changes."
            ) from exc
        for op in ops:
            if isinstance(op["resource_id"], dict):
                op["resource_id"] = None
            op["title"] = display_text(op["title"])
            op["summary"] = display_text(op["summary"])
        return list(ops)

    async def _plan_resource(self, spec: Any, key: str, context: dict[str, Any]) -> dict[str, Any]:
        held = self.context.ledger.get(key)
        if held is not None and in_place(held.detail) != isinstance(spec, AdoptedSpec):
            # An object adopted as it is never becomes one the app manages (it would be
            # rendered over, deleted or hidden), nor the other way round.
            raise PackageError(
                422,
                "adopt_invalid",
                f"{self.manifest.name}: {key} was adopted as it is, or made by the app; "
                "it can't change between the two. Give the new resource a new key.",
            )
        try:
            if isinstance(spec, AdoptedSpec):
                return await self._plan_in_place(spec, key)
            if isinstance(spec, DuckDBArtifactSpec):
                return await self._plan_artifact(spec, key, context)
            if isinstance(spec, ArtifactGrantSpec):
                return await self._plan_grant(spec, key, context)
            if isinstance(spec, WorkflowSpec):
                return await self._plan_workflow(spec, key, context)
            if isinstance(spec, ScheduleSpec):
                return await self._plan_schedule(spec, key, context)
            if isinstance(spec, RichDocumentSpec):
                return await self._plan_document(spec, key, context)
            if isinstance(spec, AgentSpec):
                return await self._plan_agent(spec, key, context)
            if isinstance(spec, HookAssignmentSpec):
                return await self._plan_hook(spec, key, context)
            if isinstance(spec, McpServerSpec | ChannelAccountSpec):
                from cognis.core.packages import integrations

                return await integrations.plan_resource(self, spec, key, context)
            assert isinstance(spec, DuckDBRowsSpec)
            return await self._plan_rows(spec, key, context)
        except LiveReadError as exc:
            raise read_failure(exc, f"{self.manifest.name}: ", adopting=False) from exc

    # -- adopted in place -------------------------------------------------------------

    async def _plan_in_place(self, spec: AdoptedSpec, key: str) -> dict[str, Any]:
        """Adopt one of the owner's existing objects as it is (``adoption``).

        The operation changes nothing in the object: applying only records it in the
        setup's ledger, after checking it again under its lock.
        """
        if not self.context.adopt_in_place:
            raise PackageError(
                422,
                "adopt_unsupported",
                "Only your own personal apps can adopt documents, data, workflows and "
                "schedules you already have.",
            )
        async with self.reader.factory() as db:
            try:
                found = await adoptable(
                    db,
                    self.owner,
                    spec.kind,
                    spec.adopt,
                    project_id=self.context.project_id,
                    configuration_id=self.configuration_identity(),
                )
            except NotAdoptable as exc:
                raise PackageError(422, "adopt_invalid", exc.message) from exc
        if spec.kind == "workflow":
            self.workflow_ids.add(found.id)
        elif spec.kind == "rich_document":
            self.rich_documents.add(found.id)
        self.adopted.add(found.id)
        self._set_res(key, found.id)
        ledger = self.context.ledger.get(key)
        if ledger is not None and (ledger.kind, ledger.resource_id) != (spec.kind, found.id):
            # Another object under the key would let the adopted one go unlisted.
            raise PackageError(
                422,
                "adopt_invalid",
                f"{self.manifest.name}: {key} adopted another item. Give the new one a new key.",
            )
        if spec.template is not None:
            return await self._plan_adopted_document(spec, key, found, ledger)
        kept = ledger is not None
        return {
            "resource_key": key,
            "kind": spec.kind,
            "action": "noop" if kept else "adopt",
            "resource_id": found.id,
            "title": found.title,
            "summary": (
                "Part of the app, as it is."
                if kept
                else "Becomes part of the app as it is. Nothing in it changes."
            ),
            "payload": {"adopt": found.id},
            "detail": IN_PLACE,
            # Apply checks again that the owner may still adopt it.
            "expect": {"adoptable": True},
        }

    async def _plan_adopted_document(
        self, spec: AdoptedSpec, key: str, found: Any, ledger: PackageLedgerRow | None
    ) -> dict[str, Any]:
        """An adopted document the app ships a template of: kept, recorded, or updated in
        place as the next revision of the same lineage.

        The template (its ``pkg:`` images resolved) and the live head are compared as
        written, both normalized as publishing normalizes them. The ledger records the
        digest of the document the app last wrote or found equal to its template, and
        that revision (``observed_revision``), as for the documents an app makes:

        - a template unchanged since then plans nothing, whatever the head is now;
        - a changed template equal to the head records it (``noop``): how an app made
          before documents had templates takes its document's payload as its own;
        - any other is an ``update`` whose diff is the change to the live head. When the
          head is no longer the revision the app recorded, the update says so
          (``changed_locally``) and the plan warns: applying replaces those changes,
          which stay in the document's history.

        A document the app adopts now must equal its template: adopting changes nothing.
        """
        assert spec.template is not None
        head = await self.reader.deliverable_head(found.id)
        if head is None:
            raise PackageError(422, "adopt_invalid", "The document is in Trash. Restore it first.")
        try:
            desired = adopted_document(
                self.package.read_asset(spec.template), self.images, self.svg_icon
            )
        except ValueError as exc:
            raise PackageError(
                422, "invalid_manifest_value", "The app could not prepare the document."
            ) from exc
        digest = canonical_hash(desired)
        common = {
            "resource_key": key,
            "kind": "rich_document",
            "resource_id": found.id,
            "title": found.title,
        }
        if ledger is not None and ledger.payload_digest == digest:
            return {
                **common,
                "action": "noop",
                "summary": "Part of the app, as it is.",
                "payload": {"adopt": found.id},
                "detail": IN_PLACE,
                "expect": {"adoptable": True},
            }
        try:
            live = await live_document(head, self.reader.store)
        except RichPayloadValidationError as exc:
            raise PackageError(
                422,
                "adopt_invalid",
                f"{self.manifest.name}: its document is no longer a Rich document. Restore "
                "its Rich revision first.",
            ) from exc
        # What apply records: the reviewed head, under the document's lock.
        recorded = {
            "adopt": found.id,
            "head": head.deliverable_id,
            "digest": digest,
        }
        if ledger is None:
            if desired != live:
                raise PackageError(
                    422,
                    "adopt_invalid",
                    f"{self.manifest.name}: an app adopts its document as it is. Make the "
                    "template the document as it is now, and change it in a later version.",
                )
            return {
                **common,
                "action": "adopt",
                "summary": "Becomes part of the app as it is. Nothing in it changes.",
                "payload": recorded,
                "detail": IN_PLACE,
                "expect": {"adoptable": True, "head": head.deliverable_id},
            }
        if desired == live:
            return {
                **common,
                "action": "noop",
                "summary": "Part of the app, as it is.",
                "payload": recorded,
                "detail": IN_PLACE,
                "expect": {"adoptable": True, "head": head.deliverable_id},
            }
        # Only an update passes the document to apply.
        self._refuse_chat_revisions(desired)
        if holds_placeholder(desired):
            # Apply fills in what the plan creates in what it writes (``substitute``).
            raise PackageError(
                422,
                "invalid_manifest_value",
                f'{self.manifest.name}: the app can\'t change a document with a "$new" key '
                "in it. Keep its template as the document is.",
            )
        # Apply may show only these files (``Applier._document``): refuse the rest now, not
        # after the owner reviewed the plan. ``live_document`` hydrated the head.
        allowed = (
            shown_files(head.rich_payload or {})
            | set(self.images.values())
            | {
                revision
                for row in self.context.ledger.values()
                if row.kind == "package_image"
                for revision in image_revisions(row.detail)
            }
        )
        if unvouched_file(desired, allowed) is not None:
            raise PackageError(
                422,
                "invalid_manifest_value",
                f"{self.manifest.name}: the document's template shows a file the document "
                "does not show now. Add the picture to the app's images/ and name it "
                "pkg:<name> in the template's media reference or custom view assets.",
            )
        changed_locally = ledger.observed_revision not in {None, head.deliverable_id}
        if changed_locally:
            self.warnings.append(
                "A document of the app was changed outside the app since the app last wrote "
                "it. Applying replaces those changes with the app's version; they stay in "
                "the document's history."
            )
        return {
            **common,
            "action": "update",
            "summary": (
                "Replace the document's changes made outside the app with the app's version."
                if changed_locally
                else "Update the document with the app's latest version."
            ),
            "payload": {
                "lineage_id": found.id,
                "head": head.deliverable_id,
                "execution_agent": head.owner_agent_id,
                "document": desired,
                "in_place": True,
            },
            "diff": json_diff(live, desired)[:_DIFF_LIMIT],
            "detail": "changed_locally" if changed_locally else None,
            "expect": {"head": head.deliverable_id},
        }

    # -- duckdb_artifact --------------------------------------------------------------

    def _maintain(self, spec: DuckDBArtifactSpec, context: dict[str, Any]) -> list[dict[str, Any]]:
        steps = []
        for item in spec.maintain:
            sql = self.evaluate(item.sql, context, f"{spec.key}.maintain.{item.name}")
            steps.append(
                {
                    "name": item.name,
                    "digest_row": item.digest_row,
                    "digest": digest12(sql),
                    "sql": sql if isinstance(sql, list) else [sql],
                }
            )
        return steps

    async def _check_version(
        self, spec: DuckDBArtifactSpec, lineage: str, *, adopting: bool
    ) -> dict[str, str]:
        read = await self.reader.table(
            lineage,
            spec.alias,
            spec.meta.table,
            spec.meta.key_column,
            spec.meta.value_column,
            keys={spec.version.key, *(item.digest_row for item in spec.maintain)},
        )
        found = read.values.get(spec.version.key)
        if found != spec.version.value and (adopting or found not in spec.version.upgrade_from):
            raise PackageError(
                422,
                "adopt_invalid" if adopting else "resource_invalid",
                spec.version.message,
                details={"found": read.values.get(spec.version.key)},
            )
        return read.values

    async def _plan_artifact(
        self, spec: DuckDBArtifactSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        maintain = self._maintain(spec, context)
        ledger = self.context.ledger.get(key)
        live = None
        if ledger is not None:
            live = await self.reader.artifact(ledger.resource_id)
            if live is None:
                raise PackageError(
                    409,
                    "resource_missing",
                    f"{spec.title} is missing. Restore it from Trash or remove this setup.",
                )
        elif spec.adopt_input and spec.adopt_input in self.inputs:
            live = await self.reader.artifact(self.inputs[spec.adopt_input])
        if live is None:
            ident = self._new(key, "art_")
            self.new_documents.add(ident)
            self._set_res(key, ident)
            label = purpose_namespace(self.manifest.id) if spec.use_package_label else None
            if spec.use_package_label and not label:
                raise PackageError(422, "resource_invalid", "This app has no file label.")
            return {
                "resource_key": key,
                "kind": "duckdb_artifact",
                "action": "create",
                "title": spec.title,
                "summary": "Create a file to keep the app’s data in your Library.",
                "payload": {
                    "alias": spec.alias,
                    "version_key": spec.version.key,
                    "filename": "dataset.duckdb",
                    **({"purpose": label} if label else {}),
                    "create_sql": self.evaluate(spec.create_sql, context, f"{key}.create_sql"),
                    "create_params": self.evaluate(
                        spec.create_params, context, f"{key}.create_params"
                    ),
                    "meta": spec.meta.model_dump(),
                    "maintain": maintain,
                },
                "expect": {"absent": True},
            }
        lineage = live.lineage_id or live.artifact_id
        self._set_res(key, lineage)
        self.documents.add(lineage)
        values = await self._check_version(spec, lineage, adopting=False)
        upgrading = values.get(spec.version.key) != spec.version.value
        # An upgrade reruns every step in order: the migration changes tables the
        # other steps' views read. Otherwise every step from the first changed one
        # reruns: a later step's views read what the earlier steps define, and a view
        # left bound to an object an earlier step replaced fails when it is read.
        first = next(
            (
                index
                for index, step in enumerate(maintain)
                if upgrading or values.get(step["digest_row"]) != step["digest"]
            ),
            len(maintain),
        )
        stale = maintain[first:]
        if upgrading and not stale:
            raise PackageError(
                422,
                "resource_invalid",
                spec.version.message,
                details={"found": values.get(spec.version.key)},
            )
        action = "update" if stale else ("noop" if ledger is not None else "adopt")
        statements, params = maintain_batch(
            spec.alias,
            spec.meta.model_dump(),
            stale,
            (spec.version.key, spec.version.value) if upgrading else None,
        )
        refused = None
        if stale:
            # Apply runs these steps under the data's own checks; try them now on a
            # throwaway copy so the review shows which rows would stop the update.
            refused = await self.reader.rehearse({spec.alias: lineage}, statements, params)
            if refused is not None:
                self.refused_data.add(lineage)
                self.warnings.append(
                    f"{spec.title}: {refused} Applying will fail until it is fixed."
                )
        if refused is None:
            self.data_copies[lineage] = (spec.alias, statements if stale else [], params)
            for work in spec.rehearse:
                sql = self.evaluate(work.sql, context, f"{key}.rehearse.{work.name}")
                self.rehearsals.append(
                    _Rehearsal(
                        title=f"{spec.title}: {work.title}",
                        alias=spec.alias,
                        lineage=lineage,
                        maintain=statements,
                        # Statements, or lists of them (one per asset), in order.
                        work=[
                            statement
                            for part in (sql if isinstance(sql, list) else [sql])
                            for statement in (part if isinstance(part, list) else [part])
                        ],
                        params={
                            **params,
                            **self.evaluate(work.params, context, f"{key}.rehearse.{work.name}"),
                        },
                        agent_id=self.evaluate(
                            work.agent, context, f"{key}.rehearse.{work.name}.agent"
                        ),
                    )
                )
        return {
            "resource_key": key,
            "kind": "duckdb_artifact",
            "action": action,
            "resource_id": lineage,
            "title": spec.title,
            "summary": (
                "Update how the app checks and displays its data."
                if stale
                else (_ADOPTED if action == "adopt" else "Up to date.")
            ),
            "payload": {
                "artifact_id": lineage,
                "alias": spec.alias,
                "version_key": spec.version.key,
                "meta": spec.meta.model_dump(),
                "maintain": stale,
                **({"upgrade_to": spec.version.value} if upgrading else {}),
            },
            "diff": [
                *(
                    [
                        {
                            "path": "/version",
                            "from": values.get(spec.version.key),
                            "to": spec.version.value,
                        }
                    ]
                    if upgrading
                    else []
                ),
                *(
                    {
                        "path": f"/maintain/{step['name']}",
                        "from": values.get(step["digest_row"]),
                        "to": step["digest"],
                    }
                    for step in stale
                    if upgrading or values.get(step["digest_row"]) != step["digest"]
                ),
            ],
            "expect": {
                "version": values.get(spec.version.key),
                "digests": {
                    step["digest_row"]: values.get(step["digest_row"]) for step in maintain
                },
                # A journal that moves to another project after review must not be claimed.
                **({"project_id": live.project_id} if self.context.project_id else {}),
            },
        }

    # -- artifact_grant ---------------------------------------------------------------

    async def _plan_grant(
        self, spec: ArtifactGrantSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        artifact = self.evaluate(spec.artifact, context, f"{key}.artifact")
        agent = self.evaluate(spec.agent_id, context, f"{key}.agent_id")
        if not self._document_in_scope(artifact):
            # A published package gives agents access only to its own data and the
            # documents the person picked.
            raise self._out_of_scope()
        new = artifact in self.new_documents
        access = Access(None, None) if new else await self.reader.access(artifact, agent)
        current = access.effective
        ledger = self.context.ledger.get(key)
        payload: dict[str, Any] = {
            "artifact_id": artifact,
            "agent_id": agent,
            "permission": spec.permission,
        }
        agent_name = self.agent_names.get(agent)
        title = grant_title(agent_name)
        expect = {"permission": current, "explicit": access.explicit}
        if new and self.context.project_id:
            # A new document in the project is writable by the project's agents from the
            # start; the explicit share is still written, so it outlasts their assignment.
            expect["permission"] = await self.reader.project_agent_access(
                self.context.project_id, agent
            )
        if current is not None and _PERMISSION_RANK[current] >= _PERMISSION_RANK[spec.permission]:
            detail = (ledger.detail or {}).get("grant") if ledger is not None else "observed"
            return {
                "resource_key": key,
                "kind": "artifact_grant",
                "action": "noop" if ledger is not None else "adopt",
                "resource_id": f"{artifact}:{agent}",
                "title": title,
                "summary": (
                    f"{agent_name or 'The selected agent'} already owns this data."
                    if current == "owner"
                    else f"{agent_name or 'The selected agent'} can already "
                    f"{_ACCESS_LABEL[current]} this data."
                ),
                "payload": payload,
                "detail": detail,
                "expect": expect,
            }
        return {
            "resource_key": key,
            "kind": "artifact_grant",
            # Both write the explicit share; undoing restores the explicit share as it was.
            "action": "create" if current is None else "update",
            "resource_id": None if new else f"{artifact}:{agent}",
            "title": title,
            "summary": f"Let the selected agent {_ACCESS_LABEL[spec.permission]} this data.",
            "payload": payload,
            "diff": [{"path": "/permission", "from": current, "to": spec.permission}],
            "risk": "grants_access",
            "detail": "created" if current is None else "upgraded",
            "expect": expect,
        }

    # -- agent ------------------------------------------------------------------------

    def _render_agent(self, spec: AgentSpec, key: str, context: dict[str, Any]) -> dict[str, Any]:
        rendered: dict[str, Any] = {
            name: self.evaluate(getattr(spec, name), context, f"{key}.{name}")
            for name in (
                "name",
                "description",
                "instructions",
                "personality",
                "executor",
                "capabilities",
                "directed_by",
            )
        }
        if not isinstance(rendered["name"], str) or not rendered["name"].strip():
            raise PackageError(422, "invalid_manifest_value", f"{key}: the agent needs a name.")
        rendered["profiles"] = {
            profile_id: {
                **profile.model_dump(exclude={"instructions"}),
                "instructions": self.evaluate(
                    profile.instructions, context, f"{key}.profiles.{profile_id}.instructions"
                ),
            }
            for profile_id, profile in spec.profiles.items()
        }
        rendered["default_profile"] = spec.default_profile
        rendered["skills"] = [skill.model_dump() for skill in spec.skills]
        self._check_template(rendered, key)
        return rendered

    def _check_template(self, rendered: dict[str, Any], key: str) -> None:
        """An app's agent gets only the settings and skills the allowlist names
        (``agent_resources``), whichever source the app comes from."""
        from cognis.core.packages.audiences import package_skill_id

        bundled = self.package.source == "bundled"
        capabilities = rendered["capabilities"]
        issues = (
            ["must list its capabilities one by one"]
            if capabilities is not None and not isinstance(capabilities, dict)
            else [
                issue
                for name, value in sorted((capabilities or {}).items())
                if value is not None and (issue := template_capability_issue(name, value))
            ]
        )
        release_skills = (
            set(self.manifest.skills)
            if bundled
            else {package_skill_id(self.manifest.id, local) for local in self.manifest.skills}
        )
        issues += [
            issue
            for skill in rendered["skills"]
            if (issue := template_skill_issue(skill["skill_id"], release_skills=release_skills))
        ]
        if issues:
            raise PackageError(
                422, "template_not_allowed", f"{self.manifest.name} ({key}): {issues[0]}."
            )

    async def _new_agent_id(self, name: str, key: str) -> str:
        """An ID for the agent this setup makes: its name, unless another agent has it."""
        from cognis.api.common import slugify

        base = slugify(name) or "agent"
        if await self.reader.agent(base) is None and base not in self.planned_agents:
            return base
        return f"{base}-{sha256_12(self.configuration_identity() + key)[:6]}"

    async def _plan_agent(
        self, spec: AgentSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        """Bring the agent's groups to the manifest, leaving every group the person
        changed (``agent_resources``)."""
        rendered = self._render_agent(spec, key, context)
        desired = desired_groups(rendered)
        ledger = self.context.ledger.get(key)
        recorded: dict[str, str] = dict((ledger.detail or {}).get("groups") or {}) if ledger else {}
        # Groups the person changed at some point: theirs for good, whatever a later
        # release asks for (``kept_groups`` on the ledger row).
        theirs = set((ledger.detail or {}).get("kept_groups") or []) if ledger else set()
        row = await self.reader.agent(ledger.resource_id) if ledger is not None else None
        if row is not None and (
            row.owner_email != self.owner
            or row.agent_id.startswith("system:")
            or row.agent_type != "primary"
        ):
            raise PackageError(
                422, "resource_invalid", f"{self.manifest.name}: the agent is no longer yours."
            )
        agent_id = row.agent_id if row is not None else None
        if agent_id is None:
            agent_id = await self._new_agent_id(rendered["name"], key)
        self.planned_agents[agent_id] = key
        self.agent_names[agent_id] = rendered["name"]
        self._set_res(key, agent_id)
        title = rendered["name"]
        if row is None:
            if not desired.get("executor"):
                raise PackageError(
                    422, "invalid_config", f"{title}: choose the computer this agent works on."
                )
            blank = blank_agent()
            groups = {
                group: digest
                for group, value in desired.items()
                if (digest := written_digest(blank, group, value)) is not None
            }
            # The settings the agent is made with, declared or not (``BASELINE_GROUPS``).
            created = live_digests(created_agent(desired, self.memory), list(BASELINE_GROUPS))
            groups.update(
                {
                    group: digest
                    for group, digest in created.items()
                    if group not in groups and digest is not None
                }
            )
            return {
                "resource_key": key,
                "kind": "agent",
                "action": "create",
                "resource_id": agent_id,
                "title": title,
                "summary": "Create this agent. It becomes your main assistant unless you chose one."
                if spec.main_assistant
                else "Create this agent.",
                "payload": {
                    "agent_id": agent_id,
                    "writes": desired,
                    "groups": groups,
                    "kept": [],
                    "main_assistant": spec.main_assistant,
                },
                "risk": None,
                "detail": None,
                "expect": {"absent": True},
            }
        examined = sorted(set(desired) | set(recorded) | set(BASELINE_GROUPS))
        live = live_digests(row, examined)
        stored_theirs = set(theirs)
        # Drift first, for every group the app wrote or recorded a baseline of, whether
        # this release declares it or not: a group the person changed since is theirs
        # for good, also when this release leaves it out and a later one asks for it.
        theirs |= {group for group in recorded if live[group] != recorded[group]}
        writes: dict[str, Any] = {}
        kept: list[str] = []
        final: dict[str, str] = {}
        for group, value in desired.items():
            want = written_digest(row, group, value)
            have = live[group]
            if group in theirs:
                # Even when the app now asks for the person's value.
                kept.append(group)
                continue
            unchanged = recorded[group] == have if group in recorded else have is None
            if have == want:
                if want is not None:
                    final[group] = want
            elif unchanged:
                writes[group] = value
                if want is not None:
                    final[group] = want
            else:
                # The person set it before the app did: theirs.
                kept.append(group)
        for group in sorted(set(recorded) - set(desired)):
            if group in theirs or not removable(group):
                continue
            if group.startswith("profile:") and (
                row.default_agent_profile_id == group.removeprefix("profile:")
                and "default_profile" not in writes
            ):
                continue
            writes[group] = None
        # Baselines of the settings this release leaves alone, as they are once the
        # writes are written, so a later release that sets one sees whether the person
        # changed it. Nothing is written for them.
        after = live_digests(after_writes(row, writes), list(BASELINE_GROUPS))
        final.update(
            {
                group: digest
                for group, digest in after.items()
                if group not in desired and group not in theirs and digest is not None
            }
        )
        changed = [group_label(group) for group in writes]
        summary = f"Update {', '.join(changed)}." if changed else "Already as the app sets it up."
        if kept:
            summary += (
                f" You changed {', '.join(group_label(group) for group in kept)}; "
                "that stays as you set it."
            )
        op: dict[str, Any] = {
            "resource_key": key,
            "kind": "agent",
            "action": "update" if writes else "noop",
            "resource_id": agent_id,
            "title": title,
            "summary": summary,
            "payload": {
                "agent_id": agent_id,
                "writes": writes,
                "groups": final,
                "kept": kept,
                # Persisted as the ledger's ``kept_groups``; a group once kept stays kept
                # even while the manifest no longer declares it.
                "kept_groups": sorted(theirs | set(kept)),
                # Whether the ledger row changes: a write bumps the setup's ledger
                # version and so every other plan reviewed meanwhile.
                "record": ledger is None
                or recorded != final
                or stored_theirs != theirs | set(kept),
            },
            "risk": None,
            # A group the person changed stays theirs.
            "detail": "changed_locally" if kept else None,
            "expect": {"groups": live},
        }
        if writes:
            op["diff"] = [
                {"path": f"/{group}", "from": "set", "to": "removed" if value is None else "set"}
                for group, value in writes.items()
            ]
        return op

    # -- hook assignment --------------------------------------------------------------

    async def _plan_hook(
        self, spec: HookAssignmentSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        """Turn one hook on for an agent; a person who turned it off keeps it off."""
        agent_id = self.evaluate(spec.agent_id, context, f"{key}.agent_id")
        if not isinstance(agent_id, str) or not agent_id:
            raise PackageError(422, "invalid_config", f"{key}: choose an agent for this hook.")
        if agent_id not in self.planned_agents:
            if self.context.published:
                # A published package turns hooks on only for the agents it made.
                raise self._out_of_scope()
            row = await self.reader.agent(agent_id)
            if row is None or row.owner_email != self.owner or agent_id.startswith("system:"):
                raise PackageError(422, "invalid_config", f"{key}: the agent is not yours.")
            self.agent_names.setdefault(agent_id, row.name)
        hook_id = spec.hook
        agent = await self.reader.agent(agent_id)
        opted = hook_opt_outs(agent.tools if agent is not None else None)
        want = assignment_value(True, spec.parameters, spec.run_separately)
        want_digest = group_digest(want)
        live = await self.reader.hook_assignment(agent_id, hook_id)
        have = assignment_digest(live)
        ledger = self.context.ledger.get(key)
        resource_id = f"{hook_id}@{agent_id}"
        agent_name = self.agent_names.get(agent_id) or agent_id
        # What the hook does now and once this release is applied: an upgrade can
        # change it for the agent while its assignment stays (``plan_changes_agents``).
        from cognis.core.hooks import app_hook_id

        running = await self.reader.running_hook_digest(hook_id)
        released = next(
            (
                hook_definition_digest(own.definition)
                for own in self.manifest.hooks
                if app_hook_id(self.manifest.id, own.name) == hook_id
            ),
            running,
        )
        common: dict[str, Any] = {
            "resource_key": key,
            "kind": "hook_assignment",
            "resource_id": resource_id,
            "title": hook_title(self.manifest, hook_id, agent_name),
            "payload": {
                "agent_id": agent_id,
                "hook_id": hook_id,
                "assignment": want,
                "on_remove": spec.on_remove,
                "definition_digest": released,
                "running_definition_digest": running,
            },
            "expect": {"assignment": have},
        }
        if ledger is not None and ledger.resource_id != resource_id:
            ledger = None
        recorded = (ledger.detail or {}) if ledger is not None else {}
        if hook_id in opted or (ledger is not None and live is None):
            # The person turned it off or removed it after an app set it: it stays so,
            # also when the agent left the setup and came back (the agent's opt-outs,
            # ``hooks.HOOK_OPT_OUTS``).
            common["payload"]["record"] = False
            return {
                **common,
                "action": "noop",
                "summary": f"You turned this hook off for {agent_name}; it stays off.",
                "detail": "opted_out",
            }
        if have == want_digest:
            # A ledger write bumps the setup's ledger version and so every other plan
            # reviewed meanwhile: write only what changes.
            common["payload"]["record"] = (
                ledger is None
                or ledger.payload_digest != want_digest
                or recorded.get("on_remove", "off") != spec.on_remove
            )
            return {
                **common,
                "action": "noop" if ledger is not None else "adopt",
                "summary": f"Already on for {agent_name}.",
                "detail": recorded.get("hook") if ledger else "observed",
            }
        if live is not None and (ledger is None or have != ledger.payload_digest):
            # The person set this hook for the agent themselves (before the app did, or
            # since then): it stays as they set it.
            return {
                **common,
                "action": "noop",
                "summary": f"You changed this hook for {agent_name}; it stays as you set it.",
                "detail": "changed_locally",
            }
        # What to restore on removal: the assignment before the app first changed it.
        prior = (
            recorded["prior"]
            if "prior" in recorded
            else (
                None
                if live is None
                else assignment_value(live.enabled, live.parameters, live.run_separately)
            )
        )
        common["payload"]["prior"] = prior
        return {
            **common,
            "action": "create" if live is None else "update",
            "summary": f"Turn this hook on for {agent_name}.",
            # Where it came from stays: a hook that was on before the app is never
            # turned off by it.
            "detail": recorded.get("hook") or ("created" if live is None else "enabled"),
        }

    async def _hook_removal(self, ledger: Any, common: dict[str, Any]) -> dict[str, Any]:
        hook_id, _, agent_id = ledger.resource_id.rpartition("@")
        live = await self.reader.hook_assignment(agent_id, hook_id)
        have = assignment_digest(live)
        title = hook_title(self.manifest, hook_id, self.agent_names.get(agent_id) or agent_id)
        recorded = ledger.detail or {}
        agent = await self.reader.agent(agent_id)
        # Only an assignment the app changed itself (``prior``: what was there before)
        # and nobody changed since is restored; anything else stays as it is.
        if (
            recorded.get("on_remove", "off") == "keep"
            or hook_id in hook_opt_outs(agent.tools if agent is not None else None)
            or "prior" not in recorded
            or live is None
            or have != ledger.payload_digest
        ):
            return {
                **common,
                "action": "kept",
                "title": title,
                "summary": "Stays as it is. The app lets it go.",
                "payload": {},
                "detail": "detached",
            }
        prior = recorded["prior"]
        return {
            **common,
            "action": "delete",
            "title": title,
            "summary": "Turn this hook off."
            if prior is None or not prior["enabled"]
            else "Set this hook back to how it was before the app.",
            "payload": {"agent_id": agent_id, "hook_id": hook_id, "assignment": prior},
            "detail": None,
            "expect": {"assignment": have},
        }

    # -- workflow ---------------------------------------------------------------------

    async def _plan_workflow(
        self, spec: WorkflowSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        workflow_id = self.evaluate(spec.workflow_id, context, f"{key}.workflow_id")
        if self.context.release_executable is not None:
            # Instance setups never share a workflow: each gets its own ID.
            workflow_id = f"pkg-{sha256_12(self.manifest.id + self.configuration_identity())}-{key}"
        elif spec.shared and self.context.project_id:
            # A workflow the owner's setups share is bound to one project, so each project
            # (and the owner's personal setups) gets its own; the personal ID is unchanged.
            workflow_id = f"{workflow_id}-{sha256_12(self.context.project_id)}"
        definition = copy.deepcopy(self.evaluate(spec.definition, context, f"{key}.definition"))
        for pointer, value in spec.overrides.items():
            set_pointer(definition, pointer, self.evaluate(value, context, f"{key}{pointer}"))
        definition["workflow_id"] = workflow_id
        row = None if self._is_new(workflow_id) else await self.reader.workflow(workflow_id)
        if row is not None and (row.is_system or row.owner_email != self.owner):
            raise PackageError(
                409, "resource_conflict", "This app needs a workflow that you do not own."
            )
        ledger = self.context.ledger.get(key)
        if (
            row is not None
            and self.context.published
            and (ledger is None or ledger.resource_id != workflow_id)
        ):
            # Its ID does not prove the app made it (a workflow could have had it before
            # the ID was reserved for apps); only its ledger does.
            raise PackageError(
                409,
                "resource_conflict",
                "A workflow with the name this app needs already exists. Rename or delete it.",
            )
        self.workflow_ids.add(workflow_id)
        live_definition = dict(row.definition or {}) if row is not None else None
        derived: dict[str, dict[str, Any]] = {}
        for pointer, derivation in spec.derived.items():
            artifact = self.evaluate(derivation.artifact, context, f"{key}{pointer}")
            if not self._document_in_scope(artifact):
                # Deriving reads the document; a published package reads only its own
                # data and the documents the person picked.
                raise self._out_of_scope()
            derived[pointer] = {"derive": derivation.derive, "artifact": artifact}
            current = pointer_get(live_definition, pointer) if live_definition else None
            found = await self.reader.derive(
                {"derive": derivation.derive, "artifact": None}
                if artifact in self.new_documents
                else derived[pointer],
                current,
            )
            self.warnings += found.warnings
            set_pointer(definition, pointer, found.value)
        self._require_flagged(
            any(
                isinstance(step, dict) and step.get("type") in {"program", "tool_call"}
                for step in definition.get("steps") or []
            ),
            key,
        )
        if spec.digest_tag:
            base_tags = list(definition.get("tags") or [])
            definition["tags"] = [
                *base_tags,
                COMPUTED_AT_APPLY
                if has_placeholders(to_placeholders(definition, self.sentinels))
                else spec.digest_tag + digest12(definition),
            ]
        self._set_res(key, workflow_id)
        payload = {
            "workflow_id": workflow_id,
            "definition": definition,
            "derived": derived,
            "digest_tag": spec.digest_tag,
        }
        title = definition.get("name") or "App workflow"
        if row is None:
            return {
                "resource_key": key,
                "kind": "workflow",
                "action": "create",
                "title": title,
                "summary": "Add the steps the app will follow.",
                "payload": payload,
                "risk": "runs_code",
                "expect": {"absent": True},
            }
        from cognis.core.workflow_management import workflow_definition_digest

        masked = list(spec.derived)
        desired_cmp = normalized_workflow(without_digest_tag(definition, spec.digest_tag), masked)
        live_cmp = normalized_workflow(
            without_digest_tag(live_definition or {}, spec.digest_tag), masked
        )
        diff = json_diff(live_cmp, desired_cmp)
        for pointer in masked:
            before = pointer_get(live_definition, pointer)
            after = pointer_get(definition, pointer)
            if before != after:
                diff.append({"path": pointer, "from": before, "to": after})
        action = "update" if diff else ("noop" if key in self.context.ledger else "adopt")
        if diff and not self.context.grants:
            # update_user_workflow demotes the schedules that use an edited workflow.
            self.warnings.append(
                "This change removes approval from schedules that use the workflow. "
                "The owner can approve them again from the app or their own chat."
            )
        return {
            "resource_key": key,
            "kind": "workflow",
            "action": action,
            "resource_id": workflow_id,
            "title": title,
            "summary": (
                "Update the steps or settings this app uses."
                if diff
                else (_ADOPTED if action == "adopt" else "Up to date.")
            ),
            "payload": payload,
            "diff": diff[:_DIFF_LIMIT],
            "risk": "runs_code" if diff else None,
            "expect": {"digest": workflow_definition_digest(live_definition or {})},
        }

    # -- schedule ---------------------------------------------------------------------

    async def _plan_schedule(
        self, spec: ScheduleSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        def value(name: str) -> Any:
            return self.evaluate(getattr(spec, name), context, f"{key}.{name}")

        vars_ = dict(value("vars") or {})
        extra = value("extra_vars") if spec.extra_vars is not None else None
        desired = {
            "name": value("name"),
            "workflow_id": value("workflow_id"),
            "agent_id": value("agent_id"),
            "schedule_type": "cron",
            "cron_expr": value("cron_expr"),
            "timezone": value("timezone"),
            "vars": {**(extra or {}), **vars_},
            "task_title": value("task_title"),
            "task_description": value("task_description"),
            "trigger_lineages": list(value("trigger_lineages") or []),
            "precheck": bool(value("precheck")),
            "allow_silent_completion": bool(value("allow_silent_completion")),
            "enabled": bool(value("enabled")),
            # Where the schedule runs is reviewed like the rest: a move shows in the diff.
            "project_id": self.context.project_id,
        }
        if self.context.published and not (
            all(
                self._document_in_scope(lineage) or lineage in self.rich_documents
                for lineage in desired["trigger_lineages"]
            )
            and self._own_workflow(str(desired["workflow_id"]))
        ):
            # A published package's schedule runs only its own workflows and watches only
            # its own documents and the ones the person picked; checked before reading
            # the workflow it names.
            raise self._out_of_scope()
        if self.context.published:
            self.named_workflows[key] = {str(desired["workflow_id"])}
        row = await self._live_schedule(spec, key, desired)
        if spec.agent_profile_id is not None:
            desired["agent_profile_id"] = value("agent_profile_id") or None
        else:
            # The package has no opinion: a profile set on the live schedule stays while
            # its agent does.
            desired["agent_profile_id"] = (
                row.agent_profile_id
                if row is not None and row.agent_id == desired["agent_id"]
                else None
            )
        recorded = self.context.ledger.get(key)
        if (
            row is not None
            and recorded is not None
            and recorded.resource_id == row.schedule_id
            and bool(row.enabled) != desired["enabled"]
            # Resumed, or paused by a person or agent: not stopped by the scheduler
            # after failures or by revoked access, which the app's plan turns back on.
            and (row.enabled or row.disabled_reason == "disabled_by_user")
            and self._wants_as_before(spec, key, context, desired["enabled"])
        ):
            # Paused or resumed outside the app (only that is allowed there): whether it
            # runs stays as it is until the app's own setting for it changes.
            desired["enabled"] = bool(row.enabled)
        workflow_expect = await self._workflow_expectation(desired["workflow_id"])
        agent_id = desired["agent_id"]
        agent_name = self.agent_names.get(agent_id)
        title = schedule_title(desired["name"], agent_id, agent_name)
        timing = describe_cron(desired["cron_expr"])
        if timing == desired["cron_expr"]:
            timing = "At the times set in the schedule"
        if desired["enabled"]:
            self.scheduled_runs.setdefault(str(desired["workflow_id"]), []).append(
                f"{timing[:1].lower()}{timing[1:]} ({desired['timezone']}) as {agent_name or agent_id}"
            )
        summary = (
            f"{timing} ({desired['timezone']}), "
            f"as {agent_name or agent_id}."
            + (" Runs a quick check first (approved by you)." if desired["precheck"] else "")
            + (" Also runs when its data changes." if desired["trigger_lineages"] else "")
            + ("" if desired["enabled"] else " Turned off.")
        )
        if row is None:
            self._set_res(key, self._new(key, "sched_"))
            return {
                "resource_key": key,
                "kind": "schedule",
                "action": "create",
                "title": title,
                "summary": summary,
                # match: the fields that make another schedule this one (apply checks).
                # A published package never takes another schedule, so nothing matches.
                "payload": {**desired, "match": [] if self.context.published else list(spec.match)},
                "risk": "runs_code",
                "expect": {"absent": True, **workflow_expect},
            }
        recorded = self.context.ledger.get(key)
        tracked = recorded is not None and recorded.resource_id == row.schedule_id
        if not tracked and row.project_id not in (None, desired["project_id"]):
            raise PackageError(
                422,
                "adopt_invalid",
                "This schedule already belongs to another project. "
                "Choose one that is in this project or in none.",
            )
        self._set_res(key, row.schedule_id)
        live = schedule_view(row)
        diff = [
            {"path": f"/{name}", "from": live[name], "to": desired[name]}
            for name in desired
            if live[name] != desired[name]
        ]
        if row.project_id is None and desired["project_id"] is not None:
            summary += f" Moves into {await self.reader.project_name(desired['project_id'])}."
        detail = None
        if not diff and self.context.grants and row.creation_origin not in GRANTING_ORIGINS:
            # Only a caller that may grant approvals restores them.
            detail = "repair_provenance"
            diff = [
                {
                    "path": "/creation_origin",
                    "from": row.creation_origin,
                    "to": self.context.creation_origin,
                }
            ]
        elif diff and not self.context.grants and row.creation_origin in GRANTING_ORIGINS:
            # A change by a caller that may not grant approvals removes this one's,
            # as manage_schedules does.
            diff.append(
                {
                    "path": "/creation_origin",
                    "from": row.creation_origin,
                    "to": self.context.creation_origin,
                }
            )
        action = "update" if diff else ("noop" if tracked else "adopt")
        expect: dict[str, Any] = {"digest": schedule_digest(row), **workflow_expect}
        if action == "update":
            # The update stamps the caller's provenance, so it may only replace the
            # approval the review saw (the digest leaves provenance out).
            expect["grants"] = row.creation_origin in GRANTING_ORIGINS
        return {
            "resource_key": key,
            "kind": "schedule",
            "action": action,
            "resource_id": row.schedule_id,
            "title": title,
            "summary": (
                "Restore your approval to check for work before running." if detail else summary
            ),
            "payload": desired,
            "diff": diff,
            "risk": ("grants_access" if detail else "runs_code") if diff else None,
            "detail": detail,
            "expect": expect,
        }

    def _wants_as_before(
        self, spec: ScheduleSpec, key: str, context: dict[str, Any], wanted: bool
    ) -> bool:
        """Whether the app wanted the schedule on (or off) under the setup's applied config
        just as it does now: then a different live state is the owner's pause or resume."""
        configuration = self.context.configuration
        if configuration is None:
            return False
        try:
            before = self.evaluate(
                spec.enabled, {**context, "config": configuration.config}, f"{key}.enabled"
            )
        except PackageError:
            # The applied config no longer evaluates: the app's setting decides.
            return False
        return bool(before) == wanted

    async def _live_schedule(
        self, spec: ScheduleSpec, key: str, desired: dict[str, Any]
    ) -> Schedule | None:
        ledger = self.context.ledger.get(key)
        if ledger is not None:
            recorded = await self.reader.schedule(ledger.resource_id)
            if recorded is not None:
                if not self.context.published or recorded.schedule_id in (
                    await self._made_schedules()
                ):
                    return recorded
                # Taken over by matching it (Cognis 0.24): the app did not make it, so
                # it leaves it alone and makes its own.
                self.released_schedules.append((key, recorded))
                return None
            # Deleted outside the package: a schedule that fills its place (one the
            # owner made instead) is taken over below rather than duplicated.
        if self.context.published:
            # A published package reuses only the schedule its setup's ledger records;
            # it never takes over one of the person's by matching it.
            return None
        if spec.adopt_slot and self.context.action == "adopt":
            slot = (
                f"{spec.adopt_slot}[{key[key.index('[') + 1 : -1]}]"
                if spec.for_each is not None
                else spec.adopt_slot
            )
            return self.adopt_slots.get(slot)
        if self._is_new(desired["workflow_id"]) or self._is_new(desired["vars"]):
            return None
        claimed = await self._claimed_ids()
        candidates = [
            row
            for row in await self.reader.schedules()
            if row.schedule_id not in claimed
            and all(
                _schedule_field(row, path) == _desired_field(desired, path) for path in spec.match
            )
        ]
        if len(candidates) > 1:
            selected = self.context.select.get(key)
            pick = next((row for row in candidates if row.schedule_id == selected), None)
            if pick is None:
                raise PackageError(
                    422,
                    "adopt_ambiguous",
                    "Several schedules do the same job. Choose the one this app should use.",
                    details={"candidates": {key: [schedule_view(row) for row in candidates]}},
                )
            return pick
        return candidates[0] if candidates else None

    async def _workflow_expectation(self, workflow_id: Any) -> dict[str, Any]:
        """What a schedule's workflow must be when the schedule is written with owner approval."""
        for op in self.ops:
            if op["kind"] == "workflow" and op["payload"]["workflow_id"] == workflow_id:
                if op["action"] in {"create", "update"}:
                    return {"workflow_op": op["index"]}
                return {"workflow_digest": op["expect"]["digest"]}
        if self._is_new(workflow_id):
            raise PackageError(
                422, "invalid_manifest_value", "The app could not prepare a workflow it needs."
            )
        return {"workflow_digest": await self.reader.workflow_digest(workflow_id)}

    # -- rich_document ----------------------------------------------------------------

    async def _connect_sources(
        self,
        spec: RichDocumentSpec,
        context: dict[str, Any],
        document: dict[str, Any],
        source: dict[str, Any],
        language: str,
    ) -> None:
        """Resolve optional personal integrations without granting document access."""
        import sqlalchemy as sa

        from cognis.core.packages.manifest import bundled_packages

        if self.context.published or not self.manifest.app or not self.manifest.app.personal_only:
            raise PackageError(
                422, "resource_invalid", "Connections require a personal bundled app."
            )
        config = context["config"]
        labels = self._document_catalogs(spec).texts[language]
        for alias, link in spec.optional_sources.items():
            resolved = self.connections.setdefault(spec.key, {})
            resolved[alias] = ""
            if config.get(link.enabled_by) is not True:
                continue
            provider = bundled_packages().get(link.package)
            if not provider:
                continue
            setup = PackageConfigurationRow
            ledger = PackageLedgerRow
            async with self.reader.factory() as db:
                matches = (
                    await db.scalars(
                        sa.select(ledger.resource_id)
                        .join(setup, setup.configuration_id == ledger.configuration_id)
                        .where(
                            setup.owner_email == self.reader.owner,
                            setup.project_id.is_(None),
                            # A setup whose last update failed still owns its live data.
                            setup.status.in_(("active", "needs_attention")),
                            setup.package_id == link.package,
                            ledger.kind == "duckdb_artifact",
                            ledger.resource_key == link.resource,
                        )
                        .limit(2)
                    )
                ).all()
            if not matches:
                continue
            if len(matches) != 1:
                raise PackageError(422, "invalid_config", "More than one personal source matches.")
            lineage = matches[0]
            resolved[alias] = lineage
            document.setdefault("data_sources", {})[alias] = {"artifact": lineage}
            params = {**source["bindings"], "source": lineage}
            blocks = fill_template(self.package.read_asset(link.blocks), labels, params)
            actions = {}
            if link.actions_by and config.get(link.actions_by) is True:
                path = provider.manifest.action_exports.get(link.resource)
                if not path:
                    raise PackageError(422, "resource_invalid", "This source has no actions.")
                # The provider's labels, in the document's language when it has that catalog.
                provided = package_catalogs(provider.manifest, provider.files)
                offered = fill_template(
                    provider.read_asset(path),
                    provided.text(preferred_language(provided, language)) if provided else {},
                    {"source": lineage},
                )
                for name in link.actions:
                    if name not in offered or name in document.get("actions", {}):
                        raise PackageError(422, "resource_invalid", "An action is unavailable.")
                    actions[name] = offered[name]
                for action in actions.values():
                    # An inverse the document does not import cannot run: no undo then.
                    undo = action.get("undo")
                    if isinstance(undo, dict) and undo.get("run") not in actions:
                        action.pop("undo")
                document.setdefault("actions", {}).update(actions)
            groups = blocks if isinstance(blocks, dict) else {None: blocks}
            targets = {page["id"]: page for page in document.get("pages", [])}
            for page_id, additions in groups.items():
                target = document if page_id is None else targets.get(page_id)
                if not target or "blocks" not in target or not isinstance(additions, list):
                    raise PackageError(422, "resource_invalid", "Invalid source placement.")
                position = link.before_index
                # `$at` names a block of the template as written: the source block and the
                # ones after it go before that block, wherever earlier insertions moved it.
                written = list(target["blocks"])
                for block in additions:
                    at = block.pop("$at", None)
                    # `$acts`: the block exists only to act (an action history, say).
                    acts_only = block.pop("$acts", False)
                    if not actions and (
                        acts_only or block.get("run") or block.get("type") == "actions"
                    ):
                        continue
                    if not actions:
                        block.pop("row_actions", None)
                        # Without the actions an item list reads, nothing in it runs.
                        if isinstance(block.get("item"), dict):
                            for gesture in (*ITEM_SLOTS, "order", "bulk", "capture"):
                                block["item"].pop(gesture, None)
                    if at is not None:
                        if type(at) is not int or not 0 <= at < len(written):
                            raise PackageError(422, "resource_invalid", "Invalid source placement.")
                        position = next(
                            i for i, item in enumerate(target["blocks"]) if item is written[at]
                        )
                    if position is None:
                        target["blocks"].append(block)
                    else:
                        target["blocks"].insert(position, block)
                        position += 1
            source.setdefault("connections", {})[alias] = canonical_hash([lineage, blocks, actions])

    async def _require_readable_sources(self, spec: RichDocumentSpec, agent: str | None) -> None:
        """Refuse a document whose agent cannot read an app it connects to.

        Connecting grants nothing, so writing the document would fail after the rest
        of the setup was made. That holds for a document an earlier apply left pending
        too: its retry would fail the same way.
        """
        from cognis.core.packages.manifest import bundled_packages

        errors = []
        for alias, lineage in self.connections.get(spec.key, {}).items():
            if not lineage or await self.reader.agent_reads(lineage, agent):
                continue
            link = spec.optional_sources[alias]
            app = bundled_packages()[link.package].manifest.name
            choose = (
                f"choose an agent that {app} already uses, "
                if self.context.configuration is None
                else ""
            )
            errors.append(
                {
                    "path": f"/{link.enabled_by}",
                    "message": (
                        f"{self.agent_names.get(agent or '') or 'The chosen agent'} cannot read your "
                        f"{app} data. Add this agent in the {app} setup, {choose}"
                        "or turn this option off."
                    ),
                }
            )
        if errors:
            raise PackageError(
                422,
                "invalid_config",
                " ".join(error["message"] for error in errors),
                details={"errors": errors},
            )

    def render_document(
        self, spec: RichDocumentSpec, context: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        """The filled document, the source whose digest decides updates, and its language.

        The template, the catalogs and the bindings decide whether a later plan
        updates the document, and so does a change of its language (``_plan_document``);
        custom views also depend on source files supplied by patches.
        """
        catalogs = self._document_catalogs(spec)
        if spec.labels is None:
            language = self.language or catalogs.default
            texts = catalogs.text(language)
        else:
            # A 0.24 labels document renders exactly as there: in its evaluated language,
            # with no fallback.
            language = self.evaluate(spec.language, context, f"{spec.key}.language")
            if not isinstance(language, str) or language not in catalogs.texts:
                raise PackageError(
                    422, "invalid_config", "Choose a language this document supports."
                )
            texts = catalogs.texts[language]
        template_text = self.package.read_asset(spec.template)
        bindings = self.evaluate(spec.bindings, context, f"{spec.key}.bindings")
        try:
            document = fill_template(
                template_text, texts, bindings, self.images, header_only=self.svg_icon
            )
        except ValueError as exc:
            raise PackageError(
                422, "invalid_manifest_value", "The app could not prepare the document."
            ) from exc
        icon = self.manifest.icon_image
        header_icon: dict[str, str] | None = None
        if (
            icon is not None
            and self.manifest.app is not None
            and spec.key == self.manifest.app.entry
            and isinstance(document, dict)
        ):
            metadata = document.setdefault("metadata", {})
            if isinstance(metadata, dict):
                identity = metadata.get("viewer_identity") or {}
                if isinstance(identity, dict) and "icon" not in identity:
                    header_icon = {"image": icon, "alt": self.manifest.icon_alt}
                    metadata["viewer_identity"] = {
                        **identity,
                        "icon": {"ref": self.images[icon], "alt": self.manifest.icon_alt},
                    }
        for patch in spec.patches:
            try:
                refuse_package_image_refs(patch.get("value"), f"{spec.key}.patches")
            except ValueError as exc:
                raise PackageError(
                    422, "invalid_manifest_value", "The app could not prepare the document."
                ) from exc
            patch_value = self.evaluate(patch.get("value"), context, f"{spec.key}.patches")
            if patch.get("distinct") and isinstance(patch_value, list):
                patch_value = sorted(dict.fromkeys(patch_value))
            if patch.get("op") not in {"replace", "add"}:
                raise PackageError(
                    422, "invalid_manifest_value", "The app could not prepare the document."
                )
            set_pointer(document, patch["path"], patch_value)
        if holds_placeholder(document):
            # The template is package data too (see ``evaluate``).
            raise PackageError(
                422, "invalid_manifest_value", "The app could not prepare the document."
            )
        source = {
            "template": hashlib.sha256(template_text.encode()).hexdigest(),
            # Named for the 0.24 labels file, so setups made then keep their digest.
            "labels": catalogs.digest,
            "bindings": bindings,
            # Only packages with images have the key, so other setups keep their digest.
            **({"images": dict(self.image_digests)} if self.image_digests else {}),
            # Which image the header shows (its bytes are in ``images``).
            **({"header_icon": header_icon} if header_icon else {}),
        }
        return document, source, language

    async def _plan_image(self, image: PackageImageSpec) -> dict[str, Any]:
        """Save one package image as a file of the owner, or keep the one saved before.

        A changed image becomes the next revision of the saved file (a new file when its
        format changed); earlier revisions stay, so documents that show them keep them.

        Retention: the app never deletes its images. Remove and uninstall plans keep them
        (``kept``) like the app's documents, so they stay in the person's Library and every
        document revision keeps the exact image revision it names.
        """
        key = image_resource_key(image.name)
        content, mime_type = await asyncio.to_thread(
            read_package_image,
            self.package.files,
            image,
            icon=image.name == self.manifest.icon_image,
        )
        digest = hashlib.sha256(content).hexdigest()
        self.image_digests[image.name] = digest
        if mime_type == "image/svg+xml":
            self.svg_icon = image.name
        ledger = self.context.ledger.get(key)
        live = await self.reader.artifact(ledger.resource_id) if ledger is not None else None
        title = image.alt or image.path.removeprefix("images/")
        common: dict[str, Any] = {"resource_key": key, "kind": "package_image", "title": title}
        if (
            ledger is not None
            and live is not None
            and ledger.payload_digest == digest
            # Documents show the exact revision, so a live newer head is not enough.
            and await self.reader.artifact_revision_live(str(ledger.observed_revision))
        ):
            self.images[image.name] = str(ledger.observed_revision)
            return {
                **common,
                "action": "noop",
                "resource_id": ledger.resource_id,
                "summary": "Up to date.",
                "payload": {"lineage_id": ledger.resource_id},
            }
        self.images[image.name] = self._new(key, "art_")
        payload = {
            "name": image.name,
            "path": image.path,
            "icon": image.name == self.manifest.icon_image,
            "mime_type": mime_type,
            "sha256": digest,
            "revisions": image_revisions(ledger.detail) if ledger is not None else [],
        }
        if live is None:
            return {
                **common,
                "action": "create",
                "summary": "Save a picture the app shows in your Library.",
                "payload": payload,
                "expect": {"absent": True},
            }
        lineage = live.lineage_id or live.artifact_id
        return {
            **common,
            "action": "update",
            "resource_id": lineage,
            "summary": "Update a picture the app shows.",
            "payload": {
                **payload,
                "lineage_id": lineage,
                # A revision keeps the format; another format starts a new file.
                "supersedes": live.artifact_id if live.mime_type == mime_type else None,
            },
            "diff": [{"path": "/image", "from": ledger.payload_digest, "to": digest}]
            if ledger is not None
            else [],
            "expect": {"head": live.artifact_id},
        }

    def legacy_language(self, config: dict[str, Any]) -> str | None:
        """The language a setup's document of a Cognis 0.24 release (a ``labels`` file)
        rendered in: its ``language`` evaluated against ``config`` as that release did.

        Only documents the setup's ledger records count; one repeated per item is skipped.
        """
        context = self.base_context(config)
        for spec in self.manifest.resources:
            if (
                isinstance(spec, RichDocumentSpec)
                and spec.labels is not None
                and spec.for_each is None
                and spec.key in self.context.ledger
            ):
                language = self.evaluate(spec.language, context, f"{spec.key}.language")
                if isinstance(language, str):
                    return language
        return None

    def _document_catalogs(self, spec: RichDocumentSpec) -> Catalogs:
        if spec.labels is None and self.catalogs is not None:
            return self.catalogs
        return document_catalogs(spec, self.manifest, self.package.files)

    async def _live_language(self, head: Any, catalogs: Catalogs) -> str | None:
        return await live_language(head, catalogs, self.reader.store)

    async def _plan_document(
        self, spec: RichDocumentSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        document, source, language = self.render_document(spec, context)
        if spec.optional_sources:
            await self._connect_sources(spec, context, document, source, language)
        self._require_flagged(bool(document.get("actions")), key)
        self._refuse_chat_revisions(document)
        content_digest = canonical_hash(source)
        agent = self.evaluate(spec.execution_agent, context, f"{key}.execution_agent")
        ledger = self.context.ledger.get(key)
        head = None
        adopted = False
        if ledger is not None:
            head = await self.reader.deliverable_head(ledger.resource_id)
            adopted = bool((ledger.detail or {}).get("adopted"))
        elif (
            spec.adopt_slot
            and not self.context.published
            and isinstance(self.matched.get(spec.adopt_slot), dict)
        ):
            head = await self.reader.deliverable_head(self.matched[spec.adopt_slot]["lineage_id"])
            adopted = True
        # Apply records the digest of the source with created IDs substituted.
        digests = {"digest_source": source}
        title = document.get("title") or "App document"
        if head is None:
            stand_in = self._new(key, "dlv_")
            self.rich_documents.add(stand_in)
            self._set_res(key, stand_in)
            await self._require_readable_sources(spec, agent)
            return {
                "resource_key": key,
                "kind": "rich_document",
                "action": "create",
                "title": title,
                "summary": "Add a document to your Library.",
                "payload": {
                    "document": document,
                    "execution_agent": agent,
                    "language": language,
                    **digests,
                },
                "expect": {"absent": True},
            }
        lineage = head.lineage_id or head.deliverable_id
        self._set_res(key, lineage)
        if ledger is not None:
            self.rich_documents.add(lineage)
        # A document the plan leaves alone is named as it is live, as its setup names it.
        live_title = await document_title(head, self.reader.store) or title
        base = {
            "lineage_id": lineage,
            "head": head.deliverable_id,
            "execution_agent": head.owner_agent_id,
            "adopted": adopted,
            "language": language,
            **digests,
        }
        common = {
            "resource_key": key,
            "kind": "rich_document",
            "resource_id": lineage,
            "title": live_title,
            "expect": {"head": head.deliverable_id},
        }
        catalogs = self._document_catalogs(spec)
        if ledger is None:
            # Adopting changes nothing, so the ledger records the language it is in.
            live_language = (
                await self._live_language(head, catalogs) if catalogs.offered else language
            )
            return {
                **common,
                "action": "adopt",
                "summary": "Keep using the existing document without changing it.",
                "payload": {**base, "language": live_language},
            }
        rendered = None
        if catalogs.offered:
            # Written before the ledger recorded it (Cognis 0.24): the language the
            # setup rendered in, as the service recovered it.
            rendered = (
                (ledger.detail or {}).get("language")
                or self.context.setup_language
                or catalogs.default
            )
        # A labels document (0.24) takes its language only when written, as it did there.
        switched = rendered is not None and rendered != language
        changed_locally = head.deliverable_id != ledger.observed_revision
        # Patches are not part of the digest, so a pick used only in a patch can change
        # while a published app's document still names the earlier one.
        live = await self._live_payload(head) if self.context.published else None
        outdated = live is not None and self._names_outside(live)
        if outdated and changed_locally:
            self.warnings.append(
                "The app’s document was edited outside the app and still uses a document "
                "you no longer chose. The app leaves it as it is."
            )
        unchanged = content_digest == ledger.payload_digest and not switched and not outdated
        # Compare resolved sources against the actual revision, not the package
        # version: an earlier update may have advanced it without writing the view.
        if unchanged and spec.patches and not adopted:
            views = _custom_sources(document)
            if views or live is not None:
                current = live if live is not None else await self._live_payload(head)
                unchanged = views == _custom_sources(current)
        if live is not None and (unchanged or changed_locally):
            # Left as it is (``noop`` or ``kept``): the workflows its live actions run
            # stay (``_workflow_removal``).
            self.retained[key] = (lineage, head.deliverable_id, _action_workflows(live))
        if unchanged:
            return {**common, "action": "noop", "summary": "Up to date.", "payload": base}
        if changed_locally:
            return {
                **common,
                "action": "kept",
                "detail": "changed_locally",
                "summary": "Keep this document because it was edited outside the app.",
                "payload": base,
            }
        await self._require_readable_sources(spec, head.owner_agent_id)
        return {
            **common,
            "title": title,
            "action": "update",
            "summary": "Update the document with the app’s latest version.",
            "payload": {**base, "document": document},
            "diff": [
                *(
                    [{"path": "/document", "from": ledger.payload_digest, "to": content_digest}]
                    if content_digest != ledger.payload_digest
                    else []
                ),
                *([{"path": "/language", "from": rendered, "to": language}] if switched else []),
                *(
                    [{"path": "/documents", "from": "your earlier choice", "to": "your choice"}]
                    if outdated
                    else []
                ),
            ],
        }

    async def _live_payload(self, head: Any) -> dict[str, Any]:
        """A live document of the setup as the app wrote it.

        Empty when the head's stored file is gone or does not match its record: a lost
        document shows, names and runs nothing, and its setup must stay plannable to
        repair it (as ``document_title`` names it).
        """
        from cognis.store.deliverable_storage import (
            DeliverablePayloadIntegrityError,
            hydrate_deliverable_payload,
        )

        try:
            await hydrate_deliverable_payload(head, self.reader.store)
        except (FileNotFoundError, DeliverablePayloadIntegrityError):
            return {}
        payload = head.rich_payload or {}
        # Cognis writes the media manifest and names media by its key there; the app
        # named the file itself (its own pictures), so compare that.
        manifest = payload.get("media_manifest")
        refs = {
            key: entry["artifact_ref"]
            for key, entry in (manifest.items() if isinstance(manifest, dict) else ())
            if isinstance(entry, dict) and isinstance(entry.get("artifact_ref"), str)
        }

        def named(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: named(item) for key, item in value.items()}
            if isinstance(value, list):
                return [named(item) for item in value]
            return refs.get(value, value) if isinstance(value, str) else value

        return {name: named(value) for name, value in payload.items() if name != "media_manifest"}

    def _names_outside(self, live: dict[str, Any]) -> bool:
        """Whether a live document of the setup names anything outside its scope now."""
        return bool(
            document_paths(live, self._in_scope(), self._own_workflow)
            or foreign_purposes(live, self.manifest.id)
        )

    # -- duckdb_rows ------------------------------------------------------------------

    async def _plan_rows(
        self, spec: DuckDBRowsSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        artifact = self.evaluate(spec.artifact, context, f"{key}.artifact")
        if not self._document_in_scope(artifact):
            # A release writes only to its own documents and the ones the person picked.
            raise self._out_of_scope()
        new = artifact in self.new_documents
        rows = {
            name: (None if item is None else str(item))
            for name, item in self.evaluate(spec.rows, context, f"{key}.rows").items()
        }
        if new:
            current: dict[str, str | None] = dict.fromkeys(rows)
        else:
            read = await self.reader.table(
                artifact, spec.alias, spec.table, spec.key_column, spec.value_column
            )
            current = {name: read.values.get(name) for name in rows}
        changes = {
            name: want
            for name, want in rows.items()
            if (want is None and current[name] not in (None, ""))
            or (want is not None and current[name] != want)
        }
        payload = {
            "artifact_id": artifact,
            "alias": spec.alias,
            "table": spec.table,
            "key_column": spec.key_column,
            "value_column": spec.value_column,
            "rows": rows,
            "event_sql": spec.event_sql,
        }
        ledger = self.context.ledger.get(key)
        action = (
            ("create" if new else "update")
            if changes
            else ("noop" if ledger is not None else "adopt")
        )
        return {
            "resource_key": key,
            "kind": "duckdb_rows",
            "action": action,
            "resource_id": None if new else artifact,
            "title": f"{self.manifest.name} settings",
            "summary": (
                "Save the app’s settings."
                if changes
                else (_ADOPTED if action == "adopt" else "Up to date.")
            ),
            "payload": payload,
            "diff": [
                {"path": f"/rows/{name}", "from": current[name], "to": rows[name]}
                for name in sorted(changes)
            ],
            "expect": {"rows": current},
        }

    # -- removal ----------------------------------------------------------------------

    async def _removal(self, key: str, owned: dict[str, Any]) -> dict[str, Any]:
        if key in self.trashing:
            return self.trashing[key]
        ledger = owned[key]
        common = {
            "resource_key": key,
            "kind": ledger.kind,
            "resource_id": ledger.resource_id,
        }
        if in_place(ledger.detail):
            # Adopted in place: never deleted, only let go, exactly as it is.
            async with self.reader.factory() as db:
                title = await adopted_title(db, self.owner, ledger.kind, ledger.resource_id)
            return {
                **common,
                "action": "kept",
                "title": title,
                "summary": (
                    "Stays exactly as it is: workflows and schedules don't go to Trash."
                    if self.context.trash_data
                    else "Stays exactly as it is. The app lets it go."
                ),
                "payload": {},
                "detail": "detached",
            }
        if ledger.kind in {"mcp_server", "channel_account"}:
            from cognis.core.packages import integrations

            return await integrations.removal(self, key, ledger)
        if ledger.kind == "schedule":
            row = await self.reader.schedule(ledger.resource_id)
            if self.context.published and ledger.resource_id not in await self._made_schedules():
                # Taken over by matching it (Cognis 0.24): never deleted, only let go.
                if row is not None:
                    return {**self._released_schedule(key, row), "detail": "detached"}
                return {
                    **common,
                    "action": "kept",
                    "title": "Missing schedule",
                    "summary": "The schedule is already gone. Stop tracking it.",
                    "payload": {},
                    "detail": "detached",
                }
            return {
                **common,
                "action": "delete",
                "title": schedule_title(row.name, row.agent_id, None)
                if row
                else "Missing schedule",
                "summary": (
                    "Stop future runs and delete this schedule. Any current run can finish."
                    if row is not None
                    else "The schedule is already gone. Stop tracking it."
                ),
                "payload": {"schedule_id": ledger.resource_id},
                "risk": "deletes" if row is not None else None,
                "detail": None if row is not None else "gone",
                "expect": (
                    {"digest": schedule_digest(row)} if row is not None else {"absent": True}
                ),
            }
        if ledger.kind == "workflow":
            return await self._workflow_removal(ledger, common)
        if ledger.kind == "artifact_grant":
            return await self._grant_removal(ledger, common, owned)
        if ledger.kind == "hook_assignment":
            return await self._hook_removal(ledger, common)
        if ledger.kind == "agent":
            row = await self.reader.agent(ledger.resource_id)
            if row is not None:
                self.agent_names.setdefault(row.agent_id, row.name)
            return {
                **common,
                "action": "kept",
                "title": row.name if row is not None else "Missing agent",
                "summary": "The agent stays, with everything it has. The app lets it go.",
                "payload": {},
                "detail": "detached",
            }
        return {
            **common,
            "action": "kept",
            "title": {
                "duckdb_artifact": f"{self.manifest.name} data",
                "data_artifact": f"{self.manifest.name} data",
                "duckdb_rows": f"{self.manifest.name} settings",
                "rich_document": f"{self.manifest.name} document",
                "package_image": f"{self.manifest.name} image",
            }.get(ledger.kind, "App item"),
            "summary": (
                "Settings inside the app's data: they stay or go with it."
                if self.context.trash_data and ledger.kind == "duckdb_rows"
                else "Keep this in place without managing it through the app."
            ),
            "payload": {},
            "detail": "detached",
        }

    def _deleted_schedules(self) -> set[str]:
        return {
            op["resource_id"]
            for op in self.ops
            if op["kind"] == "schedule" and op["action"] == "delete"
        }

    def _configuration_id(self) -> str:
        assert self.context.configuration is not None
        return self.context.configuration.configuration_id

    async def _workflow_removal(self, ledger: Any, common: dict[str, Any]) -> dict[str, Any]:
        row = await self.reader.workflow(ledger.resource_id)
        title = row.name if row else "Missing workflow"
        if row is None:
            return {
                **common,
                "action": "delete",
                "title": title,
                "summary": "The workflow is already gone. Stop tracking it.",
                "payload": {"workflow_id": ledger.resource_id},
                "detail": "gone",
                "expect": {"absent": True},
            }
        deleted = frozenset(self._deleted_schedules())
        reason = await self.reader.workflow_in_use(
            ledger.resource_id, self._configuration_id(), deleted
        )
        retained = await self._retained_runs() if self.context.published else {}
        if not reason and any(ledger.resource_id in runs for _, _, runs in retained.values()):
            reason = "a document of this app still runs it"
        if reason:
            return {
                **common,
                "action": "kept",
                "title": title,
                "summary": f"Keep this workflow: {reason}.",
                "payload": {"workflow_id": ledger.resource_id},
                "detail": "in_use",
            }
        from cognis.core.workflow_management import workflow_definition_digest

        return {
            **common,
            "action": "delete",
            "title": title,
            "summary": "Delete the workflow.",
            # Schedules this plan deletes first; apply rechecks every other user.
            "payload": {"workflow_id": ledger.resource_id, "after_schedules": sorted(deleted)},
            "risk": "deletes",
            "expect": {
                "digest": workflow_definition_digest(dict(row.definition or {})),
                # The documents left as they are, as reviewed: one edited since could
                # run the workflow (published packages).
                **(
                    {"documents": {lineage: head for lineage, head, _ in retained.values()}}
                    if self.context.published
                    else {}
                ),
            },
        }

    async def _retained_runs(self) -> dict[str, tuple[str, str | None, set[str]]]:
        """The setup's Rich documents this plan leaves as they are, with their reviewed
        head and the workflows their live actions run: those the plan keeps unchanged
        (``noop``, ``kept``) and those it stops managing, which stay in the Library. One
        that is gone (in Trash) runs nothing now and is recorded without a head, so a
        restore before apply makes the plan stale."""
        written = {
            op["resource_key"]
            for op in self.ops
            if op["kind"] == "rich_document" and op["action"] in {"create", "update"}
        } | {key for key, op in self.trashing.items() if op["action"] == "trash"}
        for key, entry in self.context.ledger.items():
            if entry.kind != "rich_document" or key in written or key in self.retained:
                continue
            head = await self.reader.deliverable_head(entry.resource_id)
            if head is None:
                self.retained[key] = (entry.resource_id, None, set())
                continue
            live = await self._live_payload(head)
            self.retained[key] = (
                head.lineage_id or head.deliverable_id,
                head.deliverable_id,
                _action_workflows(live),
            )
        return self.retained

    async def _grant_removal(
        self, ledger: Any, common: dict[str, Any], owned: dict[str, Any]
    ) -> dict[str, Any]:
        detail = ledger.detail or {}
        artifact, agent = ledger.resource_id.rsplit(":", 1)
        granted = detail.get("permission", "write")
        title = "Agent access"
        kept = {
            **common,
            "action": "kept",
            "title": title,
            "payload": {"artifact_id": artifact, "agent_id": agent},
            "detail": "in_use",
        }
        if detail.get("grant") not in {"created", "upgraded"}:
            return {**kept, "summary": "Leave access as it was before setup."}
        try:
            access = await self.reader.access(artifact, agent)
        except LiveReadError:
            return {**kept, "summary": "Leave access alone because the file is missing."}
        # Only the explicit share the package wrote is taken back.
        if access.explicit != granted:
            return {
                **kept,
                "summary": "Leave access alone because it was changed outside the app.",
            }
        workflows = sorted(
            entry.resource_id for entry in owned.values() if entry.kind == "workflow"
        )
        documents = sorted(
            entry.resource_id for entry in owned.values() if entry.kind == "rich_document"
        )
        deleted = sorted(self._deleted_schedules())
        reason = await self.reader.grant_in_use(
            artifact,
            agent,
            self._configuration_id(),
            ignore_schedules=frozenset(deleted),
            workflow_ids=workflows,
            documents=documents,
        )
        if reason:
            return {**kept, "summary": f"Keep this access: {reason}."}
        prior = detail.get("prior_explicit")
        return {
            **common,
            "action": "delete",
            "title": title,
            "summary": (
                "Restore the agent’s previous access."
                if prior
                else "Remove the access added by the app."
            ),
            # Apply rechecks the same uses, ignoring the schedules this plan deletes first.
            "payload": {
                "artifact_id": artifact,
                "agent_id": agent,
                "restore": prior,
                "after_schedules": deleted,
                "workflow_ids": workflows,
                "documents": documents,
            },
            "risk": "deletes",
            "expect": {"permission": access.effective, "explicit": access.explicit},
        }


KIND_TITLES = {
    "rich_document": "Document",
    "duckdb_artifact": "Data file",
    "data_artifact": "Data file",
    "package_image": "Picture",
}
_USER_NOUNS = {
    "document": ("document", "documents"),
    "knowledgebase": ("knowledge base", "knowledge bases"),
    "task": ("task", "tasks"),
    "schedule": ("schedule", "schedules"),
    "audio_job": ("audio job", "audio jobs"),
    "video_job": ("video job", "video jobs"),
    "chat": ("chat", "chats"),
    "feedback": ("comment thread", "comment threads"),
    "workflow": ("workflow", "workflows"),
    "app": ("other app", "other apps"),
}


def _kept_reason(uses: list[Any], shared: int) -> str | None:
    """Why an uninstall keeps an object, by kind and count only: a plan may be read by an
    agent that may not open what uses it."""
    counts: dict[str, set[Any]] = {}
    for index, use in enumerate(uses):
        # A user the viewer may not name is listed once already (``_use_views``).
        counts.setdefault(use.user_kind, set()).add(use.user_id or ("unnamed", index))
    parts = [
        f"{len(found)} {_USER_NOUNS.get(kind, (kind, kind + 's'))[len(found) != 1]}"
        for kind, found in sorted(counts.items())
    ]
    reasons = []
    if parts:
        users = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
        reasons.append(f"still used by {users}")
    if shared:
        reasons.append(f"shared with {shared} {'person' if shared == 1 else 'people'}")
    if not reasons:
        return None
    return f"Stays: {'; '.join(reasons)}."


async def live_language(head: Any, catalogs: Catalogs, store: Any) -> str | None:
    """The language a live document is in: the catalog with the most of its own texts
    in it, or None when no single catalog has the most.

    Only texts that differ from every other catalog's text for that key count, so a
    title that reads the same in two languages decides nothing.
    """
    from cognis.store.deliverable_storage import hydrate_deliverable_payload

    await hydrate_deliverable_payload(head, store)
    live = json.dumps(head.rich_payload or {}, ensure_ascii=False)
    texts = {tag: catalogs.text(tag) for tag in catalogs.tags}
    scores = {
        tag: sum(
            1
            for key, text in own.items()
            if text
            and all(texts[other].get(key) != text for other in texts if other != tag)
            and json.dumps(text, ensure_ascii=False)[1:-1] in live
        )
        for tag, own in texts.items()
    }
    best = max(scores.values(), default=0)
    winners = [tag for tag, score in scores.items() if score == best]
    return winners[0] if best and len(winners) == 1 else None


def without_digest_tag(definition: dict[str, Any], prefix: str | None) -> dict[str, Any]:
    """A workflow definition without the tags apply computes (``digest_tag``)."""
    result = dict(definition)
    if prefix:
        result["tags"] = [
            tag
            for tag in definition.get("tags") or []
            if not str(tag).startswith(prefix) and tag != COMPUTED_AT_APPLY
        ]
    return result


def _schedule_field(row: Schedule, path: str | None) -> Any:
    if path is None:
        return None
    if path.startswith("vars."):
        return ((row.task_template or {}).get("vars") or {}).get(path[5:])
    return getattr(row, path)


def _desired_field(desired: dict[str, Any], path: str) -> Any:
    if path.startswith("vars."):
        return desired["vars"].get(path[5:])
    return desired[path]
