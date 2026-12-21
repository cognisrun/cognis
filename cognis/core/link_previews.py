"""What a link to a Cognis document or app shows: in chat, in other channels and in link previews.

One owner for recognizing Cognis links (``/d/<id>``, ``/library/<kind>/<id>``,
``/apps/<configuration>``, relative or absolute on the instance's public URL) and
bare Cognis IDs (``art_…``, ``conv_…``, ``task_…`` and the other kinds in
``_BARE_REFERENCES``), and for resolving them, in one batch, to the metadata a
person may read. Unreadable, deleted and unknown targets resolve to nothing, so
callers show them as unavailable without telling the two apart.
"""

from __future__ import annotations

import asyncio
import base64
import html
import logging
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import sqlalchemy as sa

from cognis.core.agent_direct import is_agent_direct_context
from cognis.core.deliverable_icon import DeliverableIcon, deliverable_icon
from cognis.core.image_variants import avatar_image_url
from cognis.core.managed_conversations import project_managed_conversation_state
from cognis.core.project_access import can_read_conversation, can_read_task
from cognis.store.content_liveness import (
    deliverable_in_lineage,
    deliverable_live_clause,
)
from cognis.store.library_queries import (
    discoverable_content_clause,
    human_content_clause,
    readable_projects,
)
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    Conversation,
    DeliverableRow,
    ManagedConversationLink,
    ProjectRow,
    Schedule,
    Session,
    StepRun,
    Task,
    WorkflowRow,
)

if TYPE_CHECKING:
    from cognis.api.package_models import AppLinkTarget
    from cognis.core.packages.manifest import LoadedPackage
    from cognis.core.packages.service import PackageService

logger = logging.getLogger(__name__)

# A batch is one chat window's links; more than this is not a chat message.
MAX_LINKS_PER_REQUEST = 100

_DOCUMENT_ID = r"(?:dlv|art)_[0-9a-f]{32}"
_DOCUMENT_PATH = re.compile(rf"^/(?:d|library/(?:deliverable|artifact))/({_DOCUMENT_ID})/?$")
_APP_PATH = re.compile(r"^/apps/(pcfg_[A-Za-z0-9_-]{1,64})/?$")


ObjectKind = Literal[
    "conversation",
    "managed_conversation",
    "session",
    "task",
    "schedule",
    "project",
    "step_run",
    "workflow",
    "draft",
]

# Bare IDs as their generators write them; a token that only looks similar is not one.
_BARE_REFERENCES: tuple[tuple[Literal["document", "app"] | ObjectKind, str], ...] = (
    ("document", r"(?:art|att|img|doc|dlv)_[0-9a-f]{32}|att_message_[0-9a-f]{24}"),
    ("app", r"pcfg_[0-9a-f]{32}"),
    ("draft", r"drf_[0-9a-f]{32}"),
    ("managed_conversation", r"mconv_[0-9a-f]{24}"),
    ("conversation", r"conv_[0-9a-f]{32}"),
    ("session", r"sess_[0-9a-f]{32}"),
    ("task", r"task_(?:sched_)?[0-9a-f]{32}"),
    ("schedule", r"sched_[0-9a-f]{32}"),
    ("project", r"proj_[0-9a-f]{32}"),
    ("step_run", r"sr_[0-9a-f]{32}"),
    ("workflow", r"wf_[0-9a-f]{12}"),
)
_BARE_REFERENCE = {kind: re.compile(pattern) for kind, pattern in _BARE_REFERENCES}


@dataclass(frozen=True)
class CognisLink:
    """A link or bare ID that names a Cognis document (by any revision ID), app or object."""

    kind: Literal["document", "app"] | ObjectKind
    id: str


def parse_cognis_link(href: str, public_base_url: str = "") -> CognisLink | None:
    """Recognize a Cognis document or app link; anything else, external URLs included, is None.

    Relative links always belong to this instance; absolute ones only on
    ``public_base_url`` (scheme and host). The query and fragment do not matter.
    """
    try:
        parts = urlsplit(href.strip())
    except ValueError:
        return None
    if parts.scheme or parts.netloc:
        if not public_base_url:
            return None
        base = urlsplit(public_base_url)
        if (parts.scheme.lower(), parts.netloc.lower()) != (
            base.scheme.lower(),
            base.netloc.lower(),
        ):
            return None
    if match := _DOCUMENT_PATH.match(parts.path):
        return CognisLink("document", match.group(1))
    if match := _APP_PATH.match(parts.path):
        return CognisLink("app", match.group(1))
    return None


def parse_cognis_reference(value: str, public_base_url: str = "") -> CognisLink | None:
    """A bare Cognis ID (``conv_…``, ``art_…``) or a Cognis link; None for anything else."""
    for kind, pattern in _BARE_REFERENCE.items():
        if pattern.fullmatch(value):
            return CognisLink(kind, value)
    return parse_cognis_link(value, public_base_url)


@dataclass(frozen=True)
class ResolvedDocument:
    """The current revision of a linked document the reader may open."""

    kind: Literal["deliverable", "artifact"]
    lineage_id: str
    id: str
    title: str
    format: str
    icon: DeliverableIcon | None


@dataclass(frozen=True)
class AgentFace:
    """How an agent working on an object is shown: its name and avatar."""

    agent_id: str
    name: str
    avatar_url: str | None


@dataclass(frozen=True)
class ResolvedObject:
    """A conversation, task, schedule or other object the reader may open.

    ``status`` is the object's own state word (``running``, ``failed``, ``paused``);
    ``parent_title`` names what a step run or session belongs to. ``open_href`` is
    None for objects without a page of their own (an agent's private draft).
    ``icon`` is a conversation's topic icon (``lucide:<name>`` or None);
    ``agent_main_chat`` marks an agent's main chat, which has no topic.
    """

    kind: ObjectKind
    id: str
    title: str
    open_href: str | None
    status: str | None = None
    agent: AgentFace | None = None
    parent_title: str | None = None
    next_run_at: datetime | None = None
    timezone: str | None = None
    icon: str | None = None
    agent_main_chat: bool = False


def _topic(conversation: Conversation) -> dict[str, Any]:
    """The topic icon fields of a conversation the reader may see."""
    if is_agent_direct_context(conversation.context_type, conversation.context_data):
        return {"agent_main_chat": True}
    return {"icon": conversation.icon}


@dataclass(frozen=True)
class ResolvedLink:
    """What one link shows; ``app`` is set when the link opens an app."""

    link: CognisLink
    document: ResolvedDocument | None
    app: AppLinkTarget | None
    object: ResolvedObject | None = None

    @property
    def label(self) -> str:
        """The app's name, else the document's or object's title."""
        if self.app is not None:
            return self.app.title
        if self.object is not None:
            return self.object.title
        return self.document.title if self.document is not None else ""


async def resolve_links(
    session_factory: Any,
    packages: PackageService | None,
    user_email: str,
    links: Iterable[CognisLink],
    turn_scheduler: Any | None = None,
) -> dict[CognisLink, ResolvedLink]:
    """Resolve links for ``user_email`` in a bounded number of queries; unreadable ones are absent.

    A document resolves to the newest revision of its document the person may
    read in the Library. A document an app the person can read owns opens that app.
    Other objects use the predicate of their own page (conversation, task, ...);
    conversations show their live turn as the turn scheduler sees it.
    """
    wanted = list(dict.fromkeys(links))
    document_ids = [link.id for link in wanted if link.kind == "document"]
    async with session_factory() as db:
        documents = await _readable_documents(db, user_email, document_ids)
        objects = await _readable_objects(
            db,
            user_email,
            [link for link in wanted if link.kind not in ("document", "app")],
            turn_scheduler,
        )
    apps_by_document: dict[str, AppLinkTarget] = {}
    apps: dict[str, AppLinkTarget] = {}
    configuration_ids = [link.id for link in wanted if link.kind == "app"]
    if packages is not None and (documents or configuration_ids):
        apps_by_document, apps = await packages.app_links(
            user_email,
            document_ids={document.lineage_id for document in documents.values()},
            configuration_ids=configuration_ids,
        )
    resolved: dict[CognisLink, ResolvedLink] = {}
    for link in wanted:
        if link.kind == "app":
            if link.id in apps:
                resolved[link] = ResolvedLink(link, None, apps[link.id])
            continue
        if link.kind != "document":
            if (found := objects.get(link)) is not None:
                resolved[link] = ResolvedLink(link, None, None, found)
            continue
        document = documents.get(link.id)
        if document is not None:
            resolved[link] = ResolvedLink(link, document, apps_by_document.get(document.lineage_id))
    return resolved


async def _readable_documents(
    db: Any, user_email: str, ids: Collection[str]
) -> dict[str, ResolvedDocument]:
    found: dict[str, ResolvedDocument] = {}
    for model, id_column, deliverables in (
        (DeliverableRow, DeliverableRow.deliverable_id, True),
        (ArtifactRecordRow, ArtifactRecordRow.artifact_id, False),
    ):
        requested = [ref for ref in ids if ref.startswith("dlv_") == deliverables]
        if not requested:
            continue
        lineage = sa.func.coalesce(model.lineage_id, id_column)
        # The named revision itself must be one the reader may read: a trashed, expired or
        # forbidden revision must not answer for a readable sibling.
        lineage_of = {
            ref: key
            for ref, key in (
                await db.execute(
                    sa.select(id_column, lineage).where(
                        id_column.in_(requested),
                        # Read by its exact ID: an older revision still counts while it is
                        # live (and, for artifacts, unexpired).
                        discoverable_content_clause(model, exact=True),
                        human_content_clause(model, user_email),
                    )
                )
            ).all()
        }
        if not lineage_of:
            continue
        heads = await db.scalars(
            sa.select(model).where(
                lineage.in_(set(lineage_of.values())),
                discoverable_content_clause(model),
                human_content_clause(model, user_email),
            )
        )
        by_lineage: dict[str, Any] = {}
        for row in heads:
            key = row.lineage_id or getattr(row, id_column.key)
            if key not in by_lineage or row.revision > by_lineage[key].revision:
                by_lineage[key] = row
        for ref, key in lineage_of.items():
            if (row := by_lineage.get(key)) is not None:
                found[ref] = _document(row, key)
    return found


async def _readable_objects(
    db: Any, user_email: str, links: Collection[CognisLink], turn_scheduler: Any | None
) -> dict[CognisLink, ResolvedObject]:
    """Each object through the same rule as its own page: missing and unreadable look alike."""
    ids: dict[str, list[str]] = {}
    for link in links:
        ids.setdefault(link.kind, []).append(link.id)

    async def rows(model: Any, column: Any, kind: str, *where: Any) -> list[Any]:
        if not ids.get(kind):
            return []
        return list(await db.scalars(sa.select(model).where(column.in_(ids[kind]), *where)))

    found: list[ResolvedObject] = []
    agent_rows: dict[str, list[int]] = {}

    def add(item: ResolvedObject, agent_id: str | None) -> None:
        if agent_id:
            agent_rows.setdefault(agent_id, []).append(len(found))
        found.append(item)

    # Managed conversations: the link names its target, readable as that conversation.
    managed = await rows(
        ManagedConversationLink, ManagedConversationLink.link_id, "managed_conversation"
    )
    conversation_ids = set(ids.get("conversation", [])) | {
        link.target_conversation_id for link in managed
    }
    sessions = await rows(Session, Session.session_id, "session", Session.user_email == user_email)
    conversation_ids |= {row.conversation_id for row in sessions if row.conversation_id}
    conversations = {
        row.conversation_id: row
        for row in (
            await db.scalars(
                sa.select(Conversation).where(Conversation.conversation_id.in_(conversation_ids))
            )
            if conversation_ids
            else []
        )
        if await can_read_conversation(db, row, user_email)
    }
    # The same live state the sidebar shows: the scheduler's, cluster-wide.
    running = (
        await turn_scheduler.durable_running_turn_states(list(conversations), session=db)
        if turn_scheduler is not None and conversations
        else {}
    )
    for conversation_id in ids.get("conversation", []):
        if (conversation := conversations.get(conversation_id)) is not None:
            add(
                ResolvedObject(
                    kind="conversation",
                    id=conversation_id,
                    title=conversation.title or "Untitled conversation",
                    open_href=f"/chat/{conversation_id}",
                    status=str(live.get("status") or "running")
                    if (live := running.get(conversation_id))
                    else conversation.status
                    if conversation.status != "active"
                    else None,
                    **_topic(conversation),
                ),
                conversation.agent_id,
            )
    for link in managed:
        target = conversations.get(link.target_conversation_id)
        if target is None or link.user_email != user_email:
            continue
        projection = project_managed_conversation_state(
            link,
            scheduler_active_turn_id=(running.get(target.conversation_id) or {}).get("turn_id"),
        )
        add(
            ResolvedObject(
                kind="managed_conversation",
                id=link.link_id,
                title=link.title or target.title or "Untitled conversation",
                open_href=f"/chat/{target.conversation_id}",
                status=projection.turn_state
                if projection.conversation_state == "open"
                else "closed",
                **_topic(target),
            ),
            link.target_agent_id,
        )
    for session in sessions:
        parent = conversations.get(session.conversation_id or "")
        if parent is None:
            continue
        add(
            ResolvedObject(
                kind="session",
                id=session.session_id,
                title=parent.title or "Untitled conversation",
                open_href=f"/chat/{parent.conversation_id}",
                status=session.status,
            ),
            session.agent_id,
        )

    for task in await rows(Task, Task.task_id, "task"):
        if await can_read_task(db, task, user_email):
            add(
                ResolvedObject(
                    kind="task",
                    id=task.task_id,
                    title=task.title or "Untitled task",
                    open_href=f"/tasks/{task.task_id}",
                    status=task.status,
                ),
                task.agent_id,
            )
    for schedule in await rows(
        Schedule, Schedule.schedule_id, "schedule", Schedule.created_by == user_email
    ):
        add(
            ResolvedObject(
                kind="schedule",
                id=schedule.schedule_id,
                title=schedule.name or "Untitled schedule",
                open_href=f"/schedules/{schedule.schedule_id}",
                status=None if schedule.enabled else "paused",
                next_run_at=_utc(schedule.next_fire_at) if schedule.enabled else None,
                timezone=schedule.timezone,
            ),
            schedule.agent_id,
        )
    for project in await rows(
        ProjectRow,
        ProjectRow.project_id,
        "project",
        ProjectRow.project_id.in_(readable_projects(user_email)),
    ):
        add(
            ResolvedObject(
                kind="project",
                id=project.project_id,
                title=project.name or "Untitled project",
                open_href=f"/projects/{project.project_id}",
                status=project.status if project.status != "active" else None,
            ),
            None,
        )
    if ids.get("step_run"):
        for step, task in (
            await db.execute(
                sa.select(StepRun, Task)
                .join(Task, Task.task_id == StepRun.task_id)
                .where(StepRun.step_run_id.in_(ids["step_run"]), Task.created_by == user_email)
            )
        ).all():
            add(
                ResolvedObject(
                    kind="step_run",
                    id=step.step_run_id,
                    title=step.step_name,
                    open_href=f"/tasks/{task.task_id}",
                    status=step.status,
                    parent_title=task.title or "Untitled task",
                ),
                step.agent_id,
            )
    for workflow in await rows(
        WorkflowRow,
        WorkflowRow.workflow_id,
        "workflow",
        sa.or_(WorkflowRow.is_system.is_(True), WorkflowRow.owner_email == user_email),
    ):
        add(
            ResolvedObject(
                kind="workflow",
                id=workflow.workflow_id,
                title=workflow.name or "Untitled workflow",
                # The workflows page cannot open one workflow by its ID.
                open_href=None,
                status="archived" if workflow.archived_at is not None else None,
            ),
            None,
        )
    # Drafts (drf_) stay unavailable: only the agent writing one may read it, never a person.

    if agent_rows:
        agents = {
            row.agent_id: row
            for row in await db.scalars(sa.select(Agent).where(Agent.agent_id.in_(agent_rows)))
        }
        for agent_id, positions in agent_rows.items():
            if (agent := agents.get(agent_id)) is None:
                continue
            face = AgentFace(
                agent_id=agent_id,
                name=agent.display_name or agent.name,
                avatar_url=(
                    avatar_image_url(agent.avatar_image_id)
                    if agent.avatar_image_id
                    else agent.avatar_url
                ),
            )
            for index in positions:
                # An agent's main chat has no topic of its own: it is named after the agent.
                title = face.name if found[index].agent_main_chat else found[index].title
                found[index] = replace(found[index], agent=face, title=title)
    return {CognisLink(item.kind, item.id): item for item in found}


def _utc(value: datetime | None) -> datetime | None:
    """SQLite hands back naive timestamps; Cognis stores UTC."""
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _document(row: Any, lineage_id: str) -> ResolvedDocument:
    if isinstance(row, DeliverableRow):
        return ResolvedDocument(
            kind="deliverable",
            lineage_id=lineage_id,
            id=row.deliverable_id,
            title=row.title or "Untitled",
            format=row.format,
            icon=deliverable_icon(
                row.deliverable_id, (row.render_metadata or {}).get("viewer_identity")
            ),
        )
    return ResolvedDocument(
        kind="artifact",
        lineage_id=lineage_id,
        id=row.artifact_id,
        title=row.filename,
        format=row.mime_type,
        icon=None,
    )


def link_subtitle(resolved: ResolvedLink, link_text: str | None) -> str | None:
    """The second line of a reference: the link's own text, else the document title.

    Nothing that only repeats the name, or a URL, is shown.
    """
    label = resolved.label.strip()
    for candidate in (
        link_text,
        resolved.document.title if resolved.app is not None and resolved.document else None,
    ):
        text = " ".join((candidate or "").split())
        if text and text.casefold() != label.casefold() and not _looks_like_url(text):
            return text
    return None


def _looks_like_url(text: str) -> bool:
    return text.startswith(("http://", "https://", "/")) or bool(re.fullmatch(_DOCUMENT_ID, text))


# A Markdown link ``[text](url "title")`` or an autolink ``<url>``; image links are left alone.
_MARKDOWN_LINK = re.compile(
    r"(?<!!)\[(?P<text>(?:\\.|[^\[\]\\])*)\]\((?P<href>[^()\s]+)(?:\s+\"[^\"]*\")?\)"
    r"|<(?P<auto>https?://[^>\s]+)>"
)
_BARE_URL = re.compile(r"(?<![(<\w/])(?P<bare>https?://[^\s<>()\[\]]+[^\s<>()\[\].,;:!?'\"])")
_RELATIVE = re.compile(
    rf"(?<![\w/(<\[])(?P<relative>/(?:d|library/(?:deliverable|artifact))/{_DOCUMENT_ID}|/apps/pcfg_[A-Za-z0-9_-]{{1,64}})(?![\w/])"
)
_CODE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`", re.DOTALL)


def cognis_links_in_text(text: str, public_base_url: str) -> list[CognisLink]:
    """Every Cognis link a channel message names, outside code."""
    links: list[CognisLink] = []
    for _start, _end, href, _text in _link_spans(text):
        if (link := parse_cognis_link(href, public_base_url)) is not None:
            links.append(link)
    return links


def rewrite_cognis_links(
    text: str, public_base_url: str, resolved: dict[CognisLink, ResolvedLink]
) -> str:
    """Write each resolved Cognis link as ``Name — subtitle: <absolute URL>``.

    Channels without chat chips still show what a link opens instead of a bare
    URL. Unresolved links and code stay exactly as written.
    """
    pieces: list[str] = []
    cursor = 0
    for start, end, href, link_text in _link_spans(text):
        link = parse_cognis_link(href, public_base_url)
        target = resolved.get(link) if link is not None else None
        if target is None:
            continue
        url = href if urlsplit(href).netloc else f"{public_base_url}{href}"
        subtitle = link_subtitle(target, link_text)
        label = f"{target.label} — {subtitle}" if subtitle else target.label
        pieces.append(text[cursor:start])
        pieces.append(f"{label}: {url}")
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _link_spans(text: str) -> list[tuple[int, int, str, str | None]]:
    code = [match.span() for match in _CODE.finditer(text)]

    def in_code(position: int) -> bool:
        return any(start <= position < end for start, end in code)

    spans: list[tuple[int, int, str, str | None]] = []
    for match in _MARKDOWN_LINK.finditer(text):
        if in_code(match.start()):
            continue
        if match.group("auto"):
            spans.append((match.start(), match.end(), match.group("auto"), None))
        else:
            label = re.sub(r"\\(.)", r"\1", match.group("text"))
            spans.append((match.start(), match.end(), match.group("href"), label))
    taken = [(start, end) for start, end, _href, _text in spans]

    def free(start: int) -> bool:
        return not in_code(start) and not any(a <= start < b for a, b in taken)

    for pattern, group in ((_BARE_URL, "bare"), (_RELATIVE, "relative")):
        for match in pattern.finditer(text):
            if free(match.start()):
                spans.append((match.start(), match.end(), match.group(group), None))
                taken.append(match.span())
    return sorted(spans)


# Unauthenticated link previews (Open Graph) of a document link. A crawler has no
# session, so a preview tells only what the app's package says about itself: its
# name and Store icon. The document's title, the setup's own name, the owner and
# any content stay private; a document outside an app gets no preview at all.

PREVIEW_ICON_SIZE = 512
_PREVIEW_ICON_TIMEOUT_SECONDS = 15.0
_PREVIEW_ICON_SLOT = asyncio.Semaphore(1)
_PREVIEW_ICON_CACHE_SIZE = 64
_preview_icons: dict[tuple[str, str], bytes | None] = {}


@dataclass(frozen=True)
class PublicPreview:
    """The public facts of the app a document link opens."""

    document_id: str
    app_name: str
    has_icon: bool


async def public_preview(
    session_factory: Any, packages: PackageService, document_id: str
) -> PublicPreview | None:
    """The preview of a live document an app owns; None for anything else."""
    app = await _public_app(session_factory, packages, document_id)
    if app is None:
        return None
    manifest = app.manifest
    return PublicPreview(
        document_id=document_id,
        app_name=manifest.name,
        has_icon=manifest.store is not None and bool(manifest.store.icon),
    )


async def public_preview_icon(
    session_factory: Any, packages: PackageService, document_id: str
) -> bytes | None:
    """The app's Store icon as a square PNG, as link previews need (most refuse SVG)."""
    app = await _public_app(session_factory, packages, document_id)
    if app is None or app.manifest.store is None or not app.manifest.store.icon:
        return None
    key = (app.manifest.id, app.manifest.version)
    if key not in _preview_icons:
        png = await _icon_png(app)
        if len(_preview_icons) >= _PREVIEW_ICON_CACHE_SIZE:
            _preview_icons.pop(next(iter(_preview_icons)))
        _preview_icons[key] = png
    return _preview_icons[key]


async def _public_app(
    session_factory: Any, packages: PackageService, document_id: str
) -> LoadedPackage | None:
    if not re.fullmatch(_DOCUMENT_ID, document_id) or not document_id.startswith("dlv_"):
        return None
    async with session_factory() as db:
        lineage = await db.scalar(
            sa.select(
                sa.func.coalesce(DeliverableRow.lineage_id, DeliverableRow.deliverable_id)
            ).where(DeliverableRow.deliverable_id == document_id)
        )
        live = lineage is not None and await db.scalar(
            sa.select(DeliverableRow.deliverable_id)
            .where(deliverable_in_lineage(lineage), deliverable_live_clause())
            .limit(1)
        )
    if not live:
        return None
    found = await packages.public_app_of_document(lineage)
    return found[1] if found is not None else None


async def _icon_png(package: LoadedPackage) -> bytes | None:
    from cognis.core.packages.manifest import ManifestError, read_store_media

    store = package.manifest.store
    assert store is not None and store.icon
    try:
        content, content_type = await asyncio.to_thread(
            read_store_media, package.files, store.icon, "icon"
        )
    except ManifestError:
        logger.warning(
            "link preview: package icon unreadable",
            extra={"extra_data": {"package_id": package.manifest.id}},
        )
        return None
    if content_type == "image/png":
        return content
    return await _rasterize_svg(content, package.manifest.id)


async def _rasterize_svg(svg: bytes, package_id: str) -> bytes | None:
    """Render a sanitized SVG icon to a PNG in the bounded render children."""
    from cognis.rendering.deliverables import DeliverableRenderError, render_pdf_bytes
    from cognis.rendering.render_worker import RenderWorkerError, run_render_worker

    size = PREVIEW_ICON_SIZE
    page = (
        "<!doctype html><html><head><style>"
        f"@page{{size:{size}px {size}px;margin:0}}html,body{{margin:0}}"
        f"img{{display:block;width:{size}px;height:{size}px}}"
        "</style></head><body>"
        f'<img src="data:image/svg+xml;base64,{base64.b64encode(svg).decode("ascii")}" alt="">'
        "</body></html>"
    )
    try:
        pdf = await render_pdf_bytes(page)
        _result, images = await run_render_worker(
            "raster",
            pdf.content,
            timeout=_PREVIEW_ICON_TIMEOUT_SECONDS,
            slot=_PREVIEW_ICON_SLOT,
            options={
                "max_pages": 1,
                "max_width": size + 1,
                "max_height": size + 1,
                "max_image_bytes": 2 * 1024 * 1024,
            },
        )
    except (DeliverableRenderError, RenderWorkerError, TimeoutError) as exc:
        logger.warning(
            "link preview: icon rasterization failed",
            extra={"extra_data": {"package_id": package_id, "error": type(exc).__name__}},
        )
        return None
    return images[0]


async def document_page_head(
    session_factory: Any, packages: PackageService | None, path: str, public_base_url: str
) -> str | None:
    """The link preview tags of a ``/d/<document>`` page, or None to keep the default page."""
    match = re.fullmatch(rf"/d/({_DOCUMENT_ID})/?", path)
    if match is None or packages is None:
        return None
    preview = await public_preview(session_factory, packages, match.group(1))
    return preview_head(preview, public_base_url) if preview is not None else None


def preview_head(preview: PublicPreview, public_base_url: str) -> str:
    """The ``<head>`` tags of a link preview: the app's name and icon, nothing else."""
    name = html.escape(preview.app_name, quote=True)
    url = html.escape(f"{public_base_url}/d/{preview.document_id}", quote=True)
    tags = [
        f"<title>{name}</title>",
        '<meta property="og:site_name" content="Cognis">',
        '<meta property="og:type" content="website">',
        f'<meta property="og:title" content="{name}">',
        f'<meta property="og:url" content="{url}">',
    ]
    if preview.has_icon:
        image = html.escape(
            f"{public_base_url}/api/v1/public/link-previews/{preview.document_id}/icon.png",
            quote=True,
        )
        tags += [
            f'<meta property="og:image" content="{image}">',
            f'<meta property="og:image:width" content="{PREVIEW_ICON_SIZE}">',
            f'<meta property="og:image:height" content="{PREVIEW_ICON_SIZE}">',
            f'<meta property="og:image:alt" content="{name}">',
            '<meta name="twitter:card" content="summary">',
        ]
    return "\n    ".join(tags)
