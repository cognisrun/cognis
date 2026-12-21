"""Make an app from a Rich document: a personal package that adopts it in place.

The document keeps its lineage ID, links and grants; so do the data files its live data
reads and the workflows and schedules that keep them current. Making the app writes the
generated package source (a ``.cognispkg`` archive, the package directory) as a file of
the owner, publishes it as an owner-only ``local.*`` release, gets it for the owner and
plans the setup. Applying the plan only records the adopted objects in the setup's
ledger (``adoption``); nothing is created in them, copied or deleted. A document that is
already such an app gets a new version and an update plan.

Writers are found from definitions only: a workflow the document's actions run or that
names the data in a fixed step (``tool_call``, ``program``), and a schedule that runs
one, are adopted. One that only mentions the data in its instructions, task or triggers
is offered (``optional``) and adopted only when the caller names it.
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html import escape
from io import BytesIO
from typing import Any

import sqlalchemy as sa
from PIL import Image

from cognis.api.package_models import (
    PackageAppObject,
    PackageMakeAppPreview,
    PackageMakeAppRequest,
    PackageMakeAppResult,
    PackagePlanRequest,
)
from cognis.core.packages.adoption import (
    KIND_NAMES,
    REFUSALS,
    STEP_DRAFT_OPEN,
    AdoptedObject,
    NotAdoptable,
    adoptable,
    owned_object,
    step_draft_open,
)
from cognis.core.packages.audiences import require_consent
from cognis.core.packages.expressions import sha256_12
from cognis.core.packages.files import pack_archive
from cognis.core.packages.manifest import (
    MANIFEST_FILENAME,
    bundled_packages,
    store_media_limit,
)
from cognis.core.packages.planner import PackageError
from cognis.core.packages.releases import publisher_id_of, version_key
from cognis.rendering.chart_colors import STATIC_HUE_COLORS, is_color_pin
from cognis.rendering.rich_visuals import RICH_ICON_SYMBOLS
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    DeliverableRow,
    PackageAudienceRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackageVersionRow,
    Schedule,
    WorkflowRow,
)

_REF = re.compile(r"(?:art|dlv)_[0-9a-f]{32}")
_FIXED_STEPS = frozenset({"tool_call", "program"})
_ICON_COLOR = "#4f46e5"
# The Store's smallest raster app icon (``manifest.check_store_media``).
_ICON_SIZE = 512
_ICON_DECODERS = ("PNG", "JPEG", "WEBP")
# Bounds decode memory (RGBA): 4096 x 4096 is 64 MiB.
_ICON_MAX_PIXELS = 4096 * 4096
ENTRY_KEY = "document"
ICON_IMAGE = "icon"


@dataclass(frozen=True)
class _IconImage:
    """The document's own icon picture, as the app ships it (``images/`` and the Store icon)."""

    content: bytes
    extension: str
    alt: str


@dataclass
class _Found:
    """One object the app adopts or may adopt, and why."""

    item: AdoptedObject
    reason: str

    def view(self) -> PackageAppObject:
        return PackageAppObject(
            kind=self.item.kind,
            id=self.item.id,
            title=self.item.title,
            reason=self.reason,
        )


@dataclass
class _Inspection:
    """Everything making the app needs, read as the owner; nothing written."""

    document: AdoptedObject
    name: str
    icon: str | None
    accent: str
    project_id: str | None
    icon_image: _IconImage | None
    configuration: PackageConfigurationRow | None
    package_id: str
    version: str
    previous_source: str | None
    # The document's payload as its head has it: the app's template of it.
    template: dict[str, Any] = field(default_factory=dict)
    data: list[_Found] = field(default_factory=list)
    writers: list[_Found] = field(default_factory=list)
    optional: list[_Found] = field(default_factory=list)
    left_out: list[PackageAppObject] = field(default_factory=list)

    def preview(self, adopts: list[_Found]) -> dict[str, Any]:
        objects = [found.view() for found in adopts]
        return {
            "document_id": self.document.id,
            "name": self.name,
            "package_id": self.package_id,
            "version": self.version,
            "project_id": self.project_id,
            "configuration_id": (
                self.configuration.configuration_id if self.configuration is not None else None
            ),
            "summary": adoption_summary(
                self.name, objects, existing=self.configuration is not None
            ),
            "adopts": objects,
            "optional": [found.view() for found in self.optional],
            "left_out": self.left_out,
        }


def adoption_summary(name: str, objects: list[PackageAppObject], *, existing: bool) -> str:
    """The short sentence people read: what becomes the app, and that nothing moves."""
    data = [item.title for item in objects if item.kind == "data_artifact"]
    parts = ["your document"]
    if data:
        parts.append(f"its data ({', '.join(data)})")
    for kind, one, many in (
        ("workflow", "workflow", "workflows"),
        ("schedule", "schedule", "schedules"),
    ):
        count = sum(1 for item in objects if item.kind == kind)
        if count:
            parts.append(f"{count} {one if count == 1 else many}")
    kept = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
    start = f"{name} gets a new version." if existing else f"{name} becomes an app."
    return f"{start} It keeps {kept}. Nothing is copied or deleted."


def _dict(value: Any) -> dict[str, Any]:
    """A JSON object of a stored payload, or an empty one for anything else."""
    return value if isinstance(value, dict) else {}


def _slug(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", folded).strip("-")[:40].strip("-") or "app"


def _icon_svg(symbol: str, color: str) -> bytes:
    """A square app icon: the document's symbol (or the app's initial) on its accent."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">'
        f'<rect width="512" height="512" rx="112" fill="{color}"/>'
        '<text x="256" y="264" text-anchor="middle" dominant-baseline="middle" '
        'font-family="system-ui, sans-serif" font-size="240" font-weight="600" '
        f'fill="#ffffff">{escape(symbol)}</text></svg>'
    ).encode()


def _square_png(content: bytes) -> bytes:
    """A raster icon fitted, centred, into a transparent square PNG of the Store's size."""
    with Image.open(BytesIO(content), formats=_ICON_DECODERS) as decoded:
        if decoded.width * decoded.height > _ICON_MAX_PIXELS:
            raise ValueError("picture too large")
        decoded.load()
        image = decoded.convert("RGBA")
    scale = _ICON_SIZE / max(image.size)
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    image = image.resize(size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (_ICON_SIZE, _ICON_SIZE), (0, 0, 0, 0))
    canvas.paste(image, ((_ICON_SIZE - size[0]) // 2, (_ICON_SIZE - size[1]) // 2))
    out = BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    return out.getvalue()


async def _icon_png(content: bytes) -> bytes | None:
    """The square icon PNG, or None when the picture does not decode or the icon would be
    larger than the Store accepts."""
    try:
        png = await asyncio.to_thread(_square_png, content)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return png if len(png) <= store_media_limit("icon.png", "icon") else None


async def _icon_image(
    service: Any, head: DeliverableRow, icon: dict[str, Any], name: str
) -> _IconImage | None:
    """The picture the document shows as its icon (a media key of its viewer identity),
    read as the document's own media route serves it: SVG sanitized, a raster as a square
    PNG. None when the icon is not a picture or no longer loads."""
    from cognis.core.deliverable_media import authorized_media_item, load_media_item

    key = icon.get("key")
    if not isinstance(key, str):
        return None
    async with service.factory() as db:
        authorized = await authorized_media_item(db, head, key)
    if authorized is None:
        return None
    item, row = authorized
    content = await load_media_item(service.runtime.artifact_store, key, item, row)
    if content is None:
        return None
    authored = icon.get("alt")
    alt = (authored.strip()[:64] if isinstance(authored, str) else "") or name
    if item["mime_type"] == "image/svg+xml":
        return _IconImage(content, "svg", alt)
    png = await _icon_png(content)
    return _IconImage(png, "png", alt) if png is not None else None


_ICON_PICTURE_TYPES = {"image/png", "image/jpeg", "image/webp"}
_ICON_PICTURE_MAX_BYTES = 16 * 1024 * 1024


async def _chosen_icon(
    service: Any, owner: str, agent_id: str | None, inspection: _Inspection, icon: str
) -> None:
    """Give the app the icon named in the request instead of the document's: a Lucide
    name, or a picture the owner (and the asking agent) can read. Only the app changes.
    Naming a picture here is the explicit choice to show it as the app's icon: for a
    project app that means to every project member, like any picture put into a project
    document, and the plan the owner applies lists it."""
    from cognis.core.artifact_access import artifact_row_unavailable, readable_artifact_ids

    if icon in RICH_ICON_SYMBOLS:
        inspection.icon = icon
        inspection.icon_image = None
        return
    invalid = PackageError(
        422,
        "invalid_request",
        "icon must be a Lucide icon name or a PNG, JPEG or WebP picture (img_... or "
        "art_...) you own that fits a 512 KiB icon.",
        details={"icon": icon},
    )
    if not icon.startswith(("img_", "art_")):
        raise invalid
    async with service.factory() as db:
        row = await db.get(ArtifactRecordRow, icon)
        # The owner's own picture, and one the asking agent may read.
        if agent_id is not None and icon not in await readable_artifact_ids(
            db, [icon], owner_email=owner, agent_id=agent_id
        ):
            row = None
    if (
        row is None
        or row.owner_email != owner
        or artifact_row_unavailable(row)
        or row.mime_type not in _ICON_PICTURE_TYPES
        or row.size_bytes > _ICON_PICTURE_MAX_BYTES
    ):
        raise invalid
    try:
        content, _ = await service.runtime.artifact_store.async_load(
            row.namespace, row.object_id, row.filename
        )
    except FileNotFoundError as exc:
        raise invalid from exc
    png = await _icon_png(content)
    if png is None:
        raise invalid
    inspection.icon_image = _IconImage(png, "png", inspection.name)


async def _require_owners_agent(db: Any, owner: str, agent_id: str | None) -> None:
    if agent_id is None:
        return
    agent = await db.get(Agent, agent_id)
    if agent is None or agent.owner_email != owner:
        raise PackageError(403, "forbidden", REFUSALS["agent_not_owners"])


async def _document(db: Any, owner: str, document_id: str) -> tuple[AdoptedObject, DeliverableRow]:
    from cognis.store.queries import get_deliverable_lineage_head

    try:
        document = await owned_object(db, owner, "rich_document", document_id, lock=False)
    except NotAdoptable as exc:
        if exc.code == "not_found":
            raise PackageError(
                404,
                "document_not_found",
                "An app is made only from one of your own documents.",
            ) from exc
        raise PackageError(422, "adopt_invalid", exc.message) from exc
    head = await get_deliverable_lineage_head(db, document.id)
    assert head is not None
    if await step_draft_open(db, document.id):
        raise PackageError(422, "adopt_invalid", STEP_DRAFT_OPEN)
    if head.format != "rich":
        raise PackageError(
            422,
            "adopt_invalid",
            "Only a Rich document (a report, dashboard or app) becomes an app.",
        )
    return document, head


async def _holding(db: Any, owner: str, lineage: str) -> PackageConfigurationRow | None:
    """The live setup that already holds the document, if any."""
    row: PackageConfigurationRow | None = await db.scalar(
        sa.select(PackageConfigurationRow)
        .join(
            PackageLedgerRow,
            PackageLedgerRow.configuration_id == PackageConfigurationRow.configuration_id,
        )
        .where(
            PackageLedgerRow.resource_id == lineage,
            PackageConfigurationRow.status != "removed",
        )
        .limit(1)
    )
    return row


def _entry_adopts(manifest: Any, lineage: str) -> bool:
    """Whether a release's raw manifest is an app whose entry adopts this document."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("app"), dict):
        return False
    entry = manifest["app"].get("entry")
    return any(
        isinstance(item, dict)
        and item.get("key") == entry
        and item.get("kind") == "rich_document"
        and item.get("adopt") == lineage
        for item in manifest.get("resources") or []
    )


async def _package_identity(
    db: Any, owner: str, lineage: str, name: str
) -> tuple[str, str, str | None]:
    """The package ID, next version and previous source of the app made from ``lineage``.

    The owner's personal package whose newest release adopts this document as its entry
    grows by a patch version; otherwise a new package is named after the app.
    """
    from cognis.store.queries import get_artifact_lineage_head

    publisher = await publisher_id_of(db, owner)
    mine = list(
        await db.scalars(
            sa.select(PackageVersionRow).where(
                PackageVersionRow.source == "instance",
                PackageVersionRow.published_by == owner,
                PackageVersionRow.package_id.startswith(f"{publisher}.", autoescape=True),
            )
        )
    )
    newest: dict[str, PackageVersionRow] = {}
    for row in mine:
        current = newest.get(row.package_id)
        if current is None or version_key(row.version) > version_key(current.version):
            newest[row.package_id] = row
    for package_id, row in sorted(newest.items()):
        if _entry_adopts(row.manifest, lineage):
            major, minor, patch = version_key(row.version)
            previous = None
            sources = [item for item in mine if item.package_id == package_id]
            for release in sorted(
                sources, key=lambda item: version_key(item.version), reverse=True
            ):
                record = (
                    await db.get(ArtifactRecordRow, release.source_artifact_id)
                    if release.source_artifact_id
                    else None
                )
                if record is not None and record.owner_email == owner:
                    head = await get_artifact_lineage_head(
                        db, record.lineage_id or record.artifact_id
                    )
                    previous = head.artifact_id if head is not None else None
                    break
            return package_id, f"{major}.{minor}.{patch + 1}", previous
    taken = set(
        await db.scalars(
            sa.select(PackageVersionRow.package_id).where(
                PackageVersionRow.package_id.startswith(f"{publisher}.", autoescape=True)
            )
        )
    ) | set(await asyncio.to_thread(bundled_packages))
    base = _slug(name)
    candidate, number = f"{publisher}.{base}", 1
    while candidate in taken:
        number += 1
        candidate = f"{publisher}.{base}-{number}"
    return candidate, "1.0.0", None


async def _lineage_refs(
    db: Any, owner: str, data: list[AdoptedObject], document: AdoptedObject
) -> dict[str, str]:
    """Every revision ID of the app's data files and document, to the lineage it is in."""
    artifact = sa.func.coalesce(ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id)
    deliverable = sa.func.coalesce(DeliverableRow.lineage_id, DeliverableRow.deliverable_id)
    refs: dict[str, str] = {}
    if data:
        for revision, lineage in await db.execute(
            sa.select(ArtifactRecordRow.artifact_id, artifact).where(
                ArtifactRecordRow.owner_email == owner, artifact.in_([item.id for item in data])
            )
        ):
            refs[str(revision)] = str(lineage)
    for revision, lineage in await db.execute(
        sa.select(DeliverableRow.deliverable_id, deliverable).where(
            DeliverableRow.owner_email == owner, deliverable == document.id
        )
    ):
        refs[str(revision)] = str(lineage)
    return refs


def _mentions(value: Any, refs: dict[str, str]) -> set[str]:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return {refs[match] for match in _REF.findall(text) if match in refs}


async def _writers(
    db: Any,
    inspection: _Inspection,
    owner: str,
    action_workflows: set[str],
) -> None:
    """Find the workflows and schedules that keep the app's data current (``_writers`` of
    the module docstring) and sort them into adopted, offered and left out."""
    data = [found.item for found in inspection.data]
    refs = await _lineage_refs(db, owner, data, inspection.document)
    titles = {item.id: item.title for item in [*data, inspection.document]}

    def named(lineages: set[str]) -> str:
        return ", ".join(sorted(titles[item] for item in lineages))

    certain: dict[str, str] = {}
    offered: dict[str, str] = {}
    workflow_names: dict[str, str] = {}
    schedule_names: dict[str, str] = {}
    for workflow in await db.scalars(
        sa.select(WorkflowRow)
        .where(WorkflowRow.owner_email == owner, WorkflowRow.is_system.is_(False))
        .order_by(WorkflowRow.workflow_id)
    ):
        workflow_names[workflow.workflow_id] = workflow.name
        definition = _dict(workflow.definition)
        steps = definition.get("steps")
        steps = steps if isinstance(steps, list) else []
        fixed: set[str] = set()
        prose = _mentions({key: value for key, value in definition.items() if key != "steps"}, refs)
        for step in steps:
            found = _mentions(step, refs)
            if isinstance(step, dict) and step.get("type") in _FIXED_STEPS:
                fixed |= found
            else:
                prose |= found
        if workflow.workflow_id in action_workflows:
            certain[workflow.workflow_id] = "The document's actions run it."
        elif fixed:
            certain[workflow.workflow_id] = f"Uses {named(fixed)} in a fixed step."
        elif prose:
            offered[workflow.workflow_id] = f"Mentions {named(prose)} in its instructions."
    schedules_certain: dict[str, str] = {}
    schedules_offered: dict[str, str] = {}
    for schedule in await db.scalars(
        sa.select(Schedule)
        .where(Schedule.created_by == owner)
        .order_by(Schedule.name, Schedule.schedule_id)
    ):
        schedule_names[schedule.schedule_id] = schedule.name
        runs = schedule.workflow_id
        prose = _mentions(
            [schedule.task_template, schedule.description, schedule.on_finish_instructions], refs
        )
        triggers = {refs[item] for item in schedule.trigger_lineages or [] if item in refs}
        if runs in certain:
            schedules_certain[schedule.schedule_id] = f"Runs {workflow_names[runs]}."
        elif runs in offered:
            schedules_offered[schedule.schedule_id] = f"Runs {workflow_names[runs]}, which " + (
                offered[runs][0].lower() + offered[runs][1:]
            )
        elif prose:
            schedules_offered[schedule.schedule_id] = f"Mentions {named(prose)} in its task."
        elif triggers:
            schedules_offered[schedule.schedule_id] = f"Runs when {named(triggers)} changes."
    for kind, chosen, maybe in (
        ("workflow", certain, offered),
        ("schedule", schedules_certain, schedules_offered),
    ):
        for ref, reason in [*chosen.items(), *maybe.items()]:
            try:
                item = await adoptable(
                    db,
                    owner,
                    kind,
                    ref,
                    project_id=inspection.project_id,
                    configuration_id=_configuration_id(inspection),
                )
            except NotAdoptable as exc:
                names = workflow_names if kind == "workflow" else schedule_names
                inspection.left_out.append(
                    PackageAppObject(
                        kind=kind,
                        id=ref,
                        title=names.get(ref) or KIND_NAMES[kind],
                        reason=exc.message,
                    )
                )
                continue
            (inspection.writers if ref in chosen else inspection.optional).append(
                _Found(item, reason)
            )


async def _project_reads(db: Any, head: DeliverableRow, project_id: str) -> bool:
    """Whether every member of the project may open this revision of the document: it
    is in the project and not a managed conversation's own output (``human_content_clause``)."""
    from cognis.store.document_visibility import unmanaged_deliverable_clause

    return head.project_id == project_id and (
        await db.scalar(
            sa.select(DeliverableRow.deliverable_id).where(
                DeliverableRow.deliverable_id == head.deliverable_id,
                unmanaged_deliverable_clause(DeliverableRow),
            )
        )
        is not None
    )


def _configuration_id(inspection: _Inspection) -> str:
    configuration = inspection.configuration
    return configuration.configuration_id if configuration is not None else ""


async def _inspect(service: Any, owner: str, document_id: str, agent_id: str | None) -> _Inspection:
    from cognis.store.deliverable_storage import hydrate_deliverable_payload

    async with service.factory() as db:
        await _require_owners_agent(db, owner, agent_id)
        document, head = await _document(db, owner, document_id)
        holding = await _holding(db, owner, document.id)
        configuration: PackageConfigurationRow | None = None
        if holding is not None:
            release = await db.get(PackageVersionRow, (holding.package_id, holding.package_version))
            if holding.owner_email != owner:
                raise PackageError(
                    409, "already_an_app", "This document is already part of another app."
                )
            if (
                release is None
                or release.published_by != owner
                or not _entry_adopts(release.manifest, document.id)
            ):
                raise PackageError(
                    409,
                    "already_an_app",
                    f"This document is already part of the app {holding.title}.",
                    details={"configuration_id": holding.configuration_id},
                )
            configuration = holding
    await hydrate_deliverable_payload(head, service.runtime.artifact_store)
    payload = _dict(head.rich_payload)
    identity = _dict(_dict(payload.get("metadata")).get("viewer_identity"))
    icon = _dict(identity.get("icon"))
    icon_name = icon.get("name") if isinstance(icon.get("name"), str) else None
    label = identity.get("label") if isinstance(identity.get("label"), str) else None
    name = (label or payload.get("title") or head.title or "App").strip()[:64] or "App"
    accent = identity.get("accent")
    accent = accent if is_color_pin(accent) else "blue"
    project_id = configuration.project_id if configuration is not None else head.project_id
    icon_image = await _icon_image(service, head, icon, name)
    async with service.factory() as db:
        if project_id is not None and not await _project_reads(db, head, project_id):
            # The app's name and ID come from the document: everyone the project app is
            # shown to must be able to open the document itself.
            raise PackageError(
                422,
                "adopt_invalid",
                "Only a document everyone in its project can open becomes a project app.",
            )
        package_id, version, previous = await _package_identity(db, owner, document.id, name)
        inspection = _Inspection(
            document=document,
            name=name,
            icon=icon_name if icon_name in RICH_ICON_SYMBOLS else None,
            accent=str(accent),
            project_id=project_id,
            icon_image=icon_image,
            configuration=configuration,
            package_id=package_id,
            version=version,
            previous_source=previous,
            # Media stay named by their keys in it, which the next revision keeps.
            template={name: value for name, value in payload.items() if name != "media_manifest"},
        )
        seen: set[str] = set()
        for source in _dict(payload.get("data_sources")).values():
            ref = source.get("artifact") if isinstance(source, dict) else None
            if not isinstance(ref, str):
                continue
            try:
                item = await adoptable(
                    db,
                    owner,
                    "data_artifact",
                    ref,
                    project_id=project_id,
                    configuration_id=_configuration_id(inspection),
                )
            except NotAdoptable as exc:
                if exc.code == "not_found":
                    # Someone else's file, shared with the owner: it stays as it is, and
                    # its name is not the owner's to show.
                    inspection.left_out.append(
                        PackageAppObject(
                            kind="data_artifact",
                            id=ref,
                            title=KIND_NAMES["data_artifact"],
                            reason="Not one of your own files, so it stays as it is.",
                        )
                    )
                else:
                    inspection.left_out.append(
                        PackageAppObject(
                            kind="data_artifact",
                            id=ref,
                            title=KIND_NAMES["data_artifact"],
                            reason=exc.message,
                        )
                    )
                continue
            if item.id not in seen:
                seen.add(item.id)
                inspection.data.append(_Found(item, "The document's live data reads it."))
        action_workflows = {
            action["workflow"]
            for action in _dict(payload.get("actions")).values()
            if isinstance(action, dict) and isinstance(action.get("workflow"), str)
        }
        await _writers(db, inspection, owner, action_workflows)
    return inspection


async def preview_app(
    service: Any, owner: str, document_id: str, *, agent_id: str | None = None
) -> PackageMakeAppPreview:
    """What making an app from the document would adopt; reads only."""
    inspection = await _inspect(service, owner, document_id, agent_id)
    adopts = [
        _Found(inspection.document, "The app opens it."),
        *inspection.data,
        *inspection.writers,
    ]
    return PackageMakeAppPreview(**inspection.preview(adopts))


def template_path(package_id: str) -> str:
    """Where an app made from a document keeps the document's template in its source."""
    return f"documents/{package_id.rpartition('.')[2]}.rich.json"


def _package_files(inspection: _Inspection, adopts: list[_Found]) -> dict[str, bytes]:
    """The generated package directory: the canonical package format, adopting only.

    The document's payload is the template of its entry: to change the document later,
    change that file and release a new version (``sources``); the plan updates the same
    document in place.
    """
    resources: list[dict[str, Any]] = []
    template = template_path(inspection.package_id)
    for found in adopts:
        item = found.item
        if item.kind == "rich_document":
            resources.append(
                {"key": ENTRY_KEY, "kind": item.kind, "adopt": item.id, "template": template}
            )
            continue
        if item.kind == "data_artifact":
            key = f"data.f{item.id.removeprefix('art_')[:12]}"
        elif item.kind == "workflow":
            key = f"workflow.w{sha256_12(item.id)}"
        else:
            key = f"schedule.s{item.id.removeprefix('sched_')[:12]}"
        resources.append({"key": key, "kind": item.kind, "adopt": item.id})
    publisher = inspection.package_id.rpartition(".")[0]
    color = STATIC_HUE_COLORS.get(inspection.accent, inspection.accent)
    color = color if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else _ICON_COLOR
    symbol = (
        RICH_ICON_SYMBOLS[inspection.icon]
        if inspection.icon is not None
        else inspection.name[:1].upper()
    )
    picture = inspection.icon_image
    if picture is not None:
        # The document's picture is the app's icon, in the dock and on the Store page.
        app_icon: dict[str, str] = {"image": ICON_IMAGE}
        store_icon = f"media/icon.{picture.extension}"
        icon_files = {
            f"images/{ICON_IMAGE}.{picture.extension}": picture.content,
            store_icon: picture.content,
        }
    else:
        app_icon = {"name": inspection.icon} if inspection.icon else {}
        store_icon = "media/icon.svg"
        icon_files = {store_icon: _icon_svg(symbol, color)}
    manifest = {
        "schema_version": 1,
        "id": inspection.package_id,
        "name": inspection.name,
        "version": inspection.version,
        "publisher": publisher,
        "license": "Proprietary",
        "summary": "Made from your document. It keeps the document and its data where they are.",
        "description_asset": "README.md",
        "changelog_asset": "CHANGELOG.md",
        "app": {
            "icon": app_icon,
            "accent": inspection.accent,
            "category": "productivity",
            "entry": ENTRY_KEY,
        },
        "store": {
            "tagline": f"Your {inspection.name}"[:80],
            "category": "productivity",
            "icon": store_icon,
        },
        **(
            {
                "images": [
                    {
                        "name": ICON_IMAGE,
                        "path": f"images/{ICON_IMAGE}.{picture.extension}",
                        "alt": picture.alt,
                    }
                ]
            }
            if picture is not None
            else {}
        ),
        "config_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "resources": resources,
    }
    today = datetime.now(UTC).date().isoformat()
    readme = (
        f"# {inspection.name}\n\nA personal app made from your document. It adopts the "
        "document, the data its live data reads and the workflows and schedules that keep "
        "that data current, exactly where they are. It never copies or deletes them; "
        "removing the app lets them go as they are.\n\n"
        f"`{template}` is the document as the app keeps it. To change the document, "
        "change that file and release a new version: the plan you approve updates the "
        "same document, as its next revision.\n"
    )
    changelog = (
        f"# Changelog\n\n## [{inspection.version}] - {today}\n\n"
        f"- Adopts {len(resources)} existing "
        f"{'item' if len(resources) == 1 else 'items'} as they are.\n"
    )
    return {
        MANIFEST_FILENAME: (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode(),
        "README.md": readme.encode(),
        "CHANGELOG.md": changelog.encode(),
        template: (json.dumps(inspection.template, indent=2, ensure_ascii=False) + "\n").encode(),
        **icon_files,
    }


def _chosen(inspection: _Inspection, request: PackageMakeAppRequest) -> list[_Found]:
    """The writers to adopt: those found, less ``exclude``, plus the offered ``include``."""
    found = {item.item.id for item in inspection.writers}
    offered = {item.item.id for item in inspection.optional}
    unknown = sorted((set(request.exclude) - found) | (set(request.include) - offered))
    if unknown:
        raise PackageError(
            422,
            "invalid_request",
            "include names only offered workflows and schedules (optional), and exclude "
            "only found ones (adopts).",
            details={"unknown": unknown},
        )
    return [
        *(item for item in inspection.writers if item.item.id not in set(request.exclude)),
        *(item for item in inspection.optional if item.item.id in set(request.include)),
    ]


async def make_app(
    service: Any,
    owner: str,
    request: PackageMakeAppRequest,
    *,
    agent_id: str | None = None,
    creation_origin: str | None = None,
) -> PackageMakeAppResult:
    """Make (or grow) the app of a document and plan its setup for review.

    Writes the package source, publishes an owner-only release, gets it for the owner
    and creates the plan. Nothing is adopted until the plan is applied.
    """
    from cognis.core.artifact_revisions import write_artifact_document
    from cognis.core.packages.live import owner_actor

    inspection = await _inspect(service, owner, request.document_id, agent_id)
    writers = _chosen(inspection, request)
    if request.icon is not None:
        await _chosen_icon(service, owner, agent_id, inspection, request.icon)
    # Getting a package for oneself is the owner's decision (package_install).
    require_consent(agent_id, creation_origin)
    adopts = [_Found(inspection.document, "The app opens it."), *inspection.data, *writers]
    archive = pack_archive(_package_files(inspection, adopts))
    # The owner's own file: Cognis writes it for them, whichever agent asked.
    source, _view = await write_artifact_document(
        session_factory=service.factory,
        artifact_store=service.runtime.artifact_store,
        actor=owner_actor(owner),
        content=archive,
        filename=f"{inspection.package_id}.cognispkg",
        mime_type="application/zip",
        kind="file",
        purpose="user_artifact",
        supersedes=inspection.previous_source,
    )
    published = await service.store.publish(owner, source.artifact_id, "private", [])
    async with service.factory() as db:
        got = await db.scalar(
            sa.select(PackageAudienceRow.audience_id).where(
                PackageAudienceRow.package_id == inspection.package_id,
                PackageAudienceRow.audience_type == "user",
                PackageAudienceRow.audience_ref == owner,
                PackageAudienceRow.removed_at.is_(None),
            )
        )
    if got is None:
        await service.store.install(
            owner,
            inspection.package_id,
            inspection.version,
            "user",
            release_digest=published.report.release_digest,
            agent_id=agent_id,
            creation_origin=creation_origin,
        )
    else:
        # An app that only adopts declares no capabilities, so its update never waits
        # for an OK.
        await service.store.update(
            owner,
            inspection.package_id,
            inspection.version,
            agent_id=agent_id,
            creation_origin=creation_origin,
        )
    configuration = inspection.configuration
    plan = await service.create_plan(
        owner,
        PackagePlanRequest(
            package_id=inspection.package_id,
            action="configure",
            config={},
            configuration_id=(
                configuration.configuration_id if configuration is not None else None
            ),
            # A new version stays in the app's project; only a new app names one.
            project_id=inspection.project_id if configuration is None else None,
        ),
        created_by_agent_id=agent_id,
        creation_origin=creation_origin,
    )
    return PackageMakeAppResult(
        **inspection.preview(adopts),
        source_artifact_id=source.artifact_id,
        plan=plan,
    )
