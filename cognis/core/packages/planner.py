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
    schedule_digest,
    schedule_view,
)
from cognis.core.packages.locales import (
    LANGUAGE_FIELD,
    Catalogs,
    document_catalogs,
    localize,
    package_catalogs,
)
from cognis.core.packages.manifest import (
    ArtifactGrantSpec,
    DuckDBArtifactSpec,
    DuckDBRowsSpec,
    LoadedPackage,
    PackageImageSpec,
    RichDocumentSpec,
    ScheduleSpec,
    WorkflowSpec,
    image_resource_key,
    read_package_image,
)
from cognis.core.packages.naming import document_title, grant_title, schedule_title
from cognis.core.packages.references import (
    document_paths,
    foreign_paths,
    foreign_purposes,
    unchecked_link_paths,
    written_fields,
    written_schedule,
)
from cognis.models.schedule import describe_cron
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
)
_DELETE_ORDER = {"schedule": 0, "workflow": 1, "artifact_grant": 2}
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
        if block.get("type") in {"accordion", "gallery", "modal", "tabs"} and isinstance(
            block.get("items"), list
        ):
            pending.extend(block["items"])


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


def image_revisions(detail: dict[str, Any] | None) -> list[str]:
    """Every file revision a setup saved for one package image (its ledger detail)."""
    revisions = (detail or {}).get("revisions")
    return [str(item) for item in revisions] if isinstance(revisions, list) else []


def normalized_workflow(definition: dict[str, Any], masked: list[str]) -> dict[str, Any]:
    """The comparable part of a workflow definition, with ``masked`` pointers removed."""
    normalized = validate_workflow_definition(copy.deepcopy(definition))
    result = {name: normalized.get(name) for name in _WORKFLOW_FIELDS}
    for pointer in masked:
        delete_pointer(result, pointer)
    return result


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
    ) -> None:
        self.package = package
        self.manifest = package.manifest
        self.context = context
        self.owner = context.owner_email
        self.reader = LiveReader(session_factory, artifact_store, context.owner_email)
        self.catalogs = package_catalogs(package.manifest, package.files)
        # The language the plan renders in: the default until ``plan`` has the config.
        self.language = self.catalogs.default if self.catalogs else None
        self.evaluator = Evaluator(package.read_asset, self._localize)
        self.ops: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.sentinels: dict[str, str] = {}
        self.res: dict[str, Any] = {}
        self.matched: dict[str, Any] = {}
        self.inputs: dict[str, str] = {}
        # Lineages of this setup's own DuckDB documents, as planned.
        self.documents: set[str] = set()
        # Stand-in IDs of the DuckDB documents this plan creates.
        self.new_documents: set[str] = set()
        # Lineages (or stand-ins) of the setup's own Rich documents, as planned.
        self.rich_documents: set[str] = set()
        self.agent_names: dict[str, str] = {}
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
            "configuration_id": self._configuration_identity(),
            "res": self.res,
            "matched": self.matched,
            "input": self.inputs,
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

    def _configuration_identity(self) -> str:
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
        context = self.base_context(config)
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
            set(owned) - desired,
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
        return self._finish()

    def _check_final_workflows(self) -> None:
        """Refuse a plan whose actions or schedules run a workflow this plan removes.

        While planning, a reference may name a workflow of the setup's ledger; the ones
        the release no longer has are removed after all desired resources are planned,
        so the references are checked again against the workflows the plan keeps. Only
        documents the plan writes count here: one it leaves as it is keeps the workflows
        its live actions run (``_retained_runs``).
        """
        named = dict(self.named_workflows)
        for op in self.ops:
            if op["kind"] == "rich_document" and op["action"] in {"create", "update"}:
                named[op["resource_key"]] = _action_workflows(op["payload"]["document"])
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
        by the delete rules."""
        owned = self.context.ledger
        for key in sorted(
            owned,
            key=lambda name: (_DELETE_ORDER.get(owned[name].kind, 3), name),
        ):
            self._append(await self._removal(key, owned))
        return self._finish()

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
        if self.context.published and self.context.action != "remove":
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
            | self.picked
            | {
                row.resource_id
                for row in self.context.ledger.values()
                if row.kind in {"duckdb_artifact", "rich_document"}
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
        try:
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
            assert isinstance(spec, DuckDBRowsSpec)
            return await self._plan_rows(spec, key, context)
        except LiveReadError as exc:
            raise read_failure(exc, f"{self.manifest.name}: ", adopting=False) from exc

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
            lineage, spec.alias, spec.meta.table, spec.meta.key_column, spec.meta.value_column
        )
        if read.values.get(spec.version.key) != spec.version.value:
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
        stale = [step for step in maintain if values.get(step["digest_row"]) != step["digest"]]
        action = "update" if stale else ("noop" if ledger is not None else "adopt")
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
            },
            "diff": [
                {
                    "path": f"/maintain/{step['name']}",
                    "from": values.get(step["digest_row"]),
                    "to": step["digest"],
                }
                for step in stale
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

    # -- workflow ---------------------------------------------------------------------

    async def _plan_workflow(
        self, spec: WorkflowSpec, key: str, context: dict[str, Any]
    ) -> dict[str, Any]:
        workflow_id = self.evaluate(spec.workflow_id, context, f"{key}.workflow_id")
        if self.context.release_executable is not None:
            # Instance setups never share a workflow: each gets its own ID.
            workflow_id = (
                f"pkg-{sha256_12(self.manifest.id + self._configuration_identity())}-{key}"
            )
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
        desired_cmp = normalized_workflow(_without_tag(definition, spec.digest_tag), masked)
        live_cmp = normalized_workflow(_without_tag(live_definition or {}, spec.digest_tag), masked)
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
        workflow_expect = await self._workflow_expectation(desired["workflow_id"])
        agent_id = desired["agent_id"]
        agent_name = self.agent_names.get(agent_id)
        title = schedule_title(desired["name"], agent_id, agent_name)
        timing = describe_cron(desired["cron_expr"])
        if timing == desired["cron_expr"]:
            timing = "At the times set in the schedule"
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

    def render_document(
        self, spec: RichDocumentSpec, context: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        """The filled document, the source whose digest decides updates, and its language.

        The template, the catalogs and the bindings decide whether a later plan
        updates the document, and so does a change of its language (``_plan_document``);
        patches apply when it is written.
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
        self._require_flagged(bool(document.get("actions")), key)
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
        """A live document of the setup as the app wrote it."""
        from cognis.store.deliverable_storage import hydrate_deliverable_payload

        await hydrate_deliverable_payload(head, self.reader.store)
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
        ledger = owned[key]
        common = {
            "resource_key": key,
            "kind": ledger.kind,
            "resource_id": ledger.resource_id,
        }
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
        return {
            **common,
            "action": "kept",
            "title": {
                "duckdb_artifact": f"{self.manifest.name} data",
                "duckdb_rows": f"{self.manifest.name} settings",
                "rich_document": f"{self.manifest.name} document",
                "package_image": f"{self.manifest.name} image",
            }.get(ledger.kind, "App item"),
            "summary": "Keep this in place without managing it through the app.",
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
        }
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


def _without_tag(definition: dict[str, Any], prefix: str | None) -> dict[str, Any]:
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
