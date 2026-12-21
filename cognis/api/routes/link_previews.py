"""Chat references to Cognis documents, apps and objects, and their public link previews.

``POST /api/v1/link-previews`` resolves a batch of links and bare IDs for the
signed-in reader (the chat's chips). ``GET /api/v1/public/link-previews/<document>/icon.png`` is the public Open
Graph image of a document an app owns: only the app package's own icon.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from cognis.api.common import api_exception, require_current_user
from cognis.api.package_models import AppLinkTarget
from cognis.core.deliverable_icon import DeliverableIcon
from cognis.core.link_previews import (
    MAX_LINKS_PER_REQUEST,
    ObjectKind,
    ResolvedLink,
    parse_cognis_reference,
    public_preview_icon,
    resolve_links,
)

router = APIRouter(tags=["links"])


class LinkPreviewRequest(BaseModel):
    """Links as they appear in messages: relative paths or absolute URLs of this instance,
    or bare Cognis IDs (``conv_…``, ``art_…``)."""

    links: list[str] = Field(max_length=MAX_LINKS_PER_REQUEST)


class LinkPreviewDocument(BaseModel):
    """The current revision of a linked document the reader may open."""

    kind: Literal["deliverable", "artifact"]
    id: str
    lineage_id: str
    title: str
    format: str
    icon: DeliverableIcon | None = None


class LinkPreviewAgent(BaseModel):
    """The agent working on a linked object."""

    agent_id: str
    name: str
    avatar_url: str | None = None


class LinkPreviewObject(BaseModel):
    """A linked conversation, task, schedule or other object the reader may open."""

    kind: ObjectKind
    id: str
    title: str
    status: str | None = None
    agent: LinkPreviewAgent | None = None
    parent_title: str | None = None
    next_run_at: datetime | None = None
    timezone: str | None = None
    icon: str | None = Field(
        default=None, description="A conversation's topic icon (`lucide:<name>`), if it has one."
    )
    agent_main_chat: bool = Field(
        default=False, description="The conversation is an agent's main chat, which has no topic."
    )


class LinkPreviewItem(BaseModel):
    """What one link shows. ``available`` is false for unknown, deleted and unreadable targets."""

    link: str
    available: bool
    kind: Literal["app", "document"] | ObjectKind | None = None
    open_href: str | None = None
    app: AppLinkTarget | None = None
    document: LinkPreviewDocument | None = None
    object: LinkPreviewObject | None = None


class LinkPreviewResponse(BaseModel):
    """One item per requested link that names a Cognis document or app, in request order."""

    items: list[LinkPreviewItem]


def public_base_url(request: Request) -> str:
    """The instance's public URL, else the URL this request reached."""
    config = getattr(request.app.state, "config", None)
    explicit = str(getattr(config, "public_base_url", "") or "")
    return (explicit or str(request.base_url)).rstrip("/")


@router.post("/api/v1/link-previews", response_model=LinkPreviewResponse)
async def resolve_link_previews(request: Request, body: LinkPreviewRequest) -> LinkPreviewResponse:
    """Resolve what a batch of links and IDs names, as the reader may see it."""
    user = require_current_user(request)
    base = public_base_url(request)
    parsed = [(href, parse_cognis_reference(href, base)) for href in body.links]
    links = [link for _href, link in parsed if link is not None]
    resolved = await resolve_links(
        request.app.state.session_factory,
        getattr(request.app.state, "package_service", None),
        user.email,
        links,
        getattr(request.app.state, "turn_scheduler", None),
    )
    return LinkPreviewResponse(
        items=[_item(href, resolved.get(link)) for href, link in parsed if link is not None]
    )


def _item(href: str, resolved: ResolvedLink | None) -> LinkPreviewItem:
    if resolved is None:
        return LinkPreviewItem(link=href, available=False)
    if (found := resolved.object) is not None:
        return LinkPreviewItem(
            link=href,
            available=True,
            kind=found.kind,
            open_href=found.open_href,
            object=LinkPreviewObject(
                kind=found.kind,
                id=found.id,
                title=found.title,
                status=found.status,
                agent=LinkPreviewAgent(
                    agent_id=found.agent.agent_id,
                    name=found.agent.name,
                    avatar_url=found.agent.avatar_url,
                )
                if found.agent is not None
                else None,
                parent_title=found.parent_title,
                next_run_at=found.next_run_at,
                timezone=found.timezone,
                icon=found.icon,
                agent_main_chat=found.agent_main_chat,
            ),
        )
    document = resolved.document
    app = resolved.app
    # Opened from a message, the document page records the chat as where closing returns to;
    # no ``from=apps`` marker, so the chat stays the current section.
    if document is None:
        assert app is not None
        open_href = (
            f"/d/{app.entry.id}" if app.entry is not None else f"/apps/{app.configuration_id}"
        )
    elif document.id.startswith(("dlv_", "art_")):
        # The readable head: the lineage's first revision may be in Trash or expired.
        open_href = f"/d/{document.id}"
    else:
        # Attachments and images (att_, img_, doc_) have no document page; the Library opens them.
        open_href = f"/library/artifact/{document.id}"
    return LinkPreviewItem(
        link=href,
        available=True,
        kind="app" if app is not None else "document",
        open_href=open_href,
        app=app,
        document=LinkPreviewDocument(
            kind=document.kind,
            id=document.id,
            lineage_id=document.lineage_id,
            title=document.title,
            format=document.format,
            icon=document.icon,
        )
        if document is not None
        else None,
    )


@router.get("/api/v1/public/link-previews/{document_id}/icon.png")
async def link_preview_icon(request: Request, document_id: str) -> Response:
    """The public preview image of a document an app owns: the app package's icon."""
    packages = getattr(request.app.state, "package_service", None)
    png = (
        await public_preview_icon(request.app.state.session_factory, packages, document_id)
        if packages is not None
        else None
    )
    if png is None:
        raise api_exception(404, "not_found", "No preview image")
    return Response(
        png,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )
