"""Shared export preparation and bounded visual inspection of authorized output."""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
from typing import Any

from cognis.core.deliverable_media import resolve_deliverable_media
from cognis.rendering.deliverables import (
    DeliverableRenderError,
    render_pdf_bytes,
    render_standalone_html,
)
from cognis.rendering.render_worker import RenderWorkerError, run_render_worker
from cognis.rendering.rich_visuals import MediaReference, MediaResolver, ResolvedMedia

PREVIEW_POLICY = "rich-preview-v10-first4-1280x1800-6MiB"
PREVIEW_MAX_PAGES = 4
PREVIEW_MAX_WIDTH = 1280
PREVIEW_MAX_HEIGHT = 1800
PREVIEW_MAX_IMAGE_BYTES = 6 * 1024 * 1024
# Four pages took 0.4-0.8 s, also for a 187-page PDF; the deadline includes the wait
# for the slot and the child's start, and a killed child frees the slot.
PREVIEW_RASTER_TIMEOUT_SECONDS = 15.0
_RASTER_SLOT = asyncio.Semaphore(1)


async def embedded_media_resolver(
    row: Any,
    *,
    artifact_store: Any,
    session_factory: Any,
    require_all: bool,
    embedded: list[str] | None = None,
) -> MediaResolver:
    """Share current authorized media between exported and inspected output.

    ``embedded`` collects the artifact revisions of the media the renderer embeds.
    """
    payload = row.rich_payload
    resolved_media: dict[str, ResolvedMedia] = {}
    artifact_refs: dict[str, str] = {}
    if isinstance(payload, dict):
        for key in payload.get("media_manifest", {}):
            async with session_factory() as db:
                resolved = await resolve_deliverable_media(db, artifact_store, row, key)
            if resolved is None:
                if require_all:
                    raise ValueError(f"Deliverable media is unavailable: {key}")
                continue
            content, entry, _ = resolved
            if entry.get("artifact_ref"):
                artifact_refs[key] = str(entry["artifact_ref"])
            mime = str(entry["mime_type"])
            resolved_media[key] = ResolvedMedia(
                src=f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}",
                mime_type=mime,
                filename=entry.get("filename"),
            )

    def resolve(reference: MediaReference, target: str) -> ResolvedMedia | None:
        media = (
            resolved_media.get(reference.ref_id)
            if target == "pdf" or (require_all and target == "html")
            else None
        )
        if media is not None and embedded is not None and reference.ref_id in artifact_refs:
            embedded.append(artifact_refs[reference.ref_id])
        return media

    return resolve


async def live_rich_payload(
    row: Any,
    *,
    session_factory: Any,
    params: dict[str, Any] | None = None,
    viewer_email: str | None = None,
    embedded: list[str] | None = None,
) -> dict[str, Any] | None:
    """The Rich payload as a reader sees it now.

    A live document (one with ``data_sources``) evaluates its bindings at read time,
    as its viewer does; the rows stored with a revision are a snapshot of its last
    write. The PDF, page previews and text forms read this.
    The caller has authorized the row and closed its database session.
    """
    payload: dict[str, Any] | None = row.rich_payload
    if payload is None or not payload.get("data_sources"):
        return payload
    from cognis.core.rich_data import (
        DOCUMENT_EVALUATION_TIMEOUT_SECONDS,
        data_service,
        evaluated_payload,
    )

    evaluation = await data_service(session_factory).evaluate(
        row,
        params or {},
        timeout=DOCUMENT_EVALUATION_TIMEOUT_SECONDS,
        viewer_email=viewer_email,
    )
    if embedded is not None:
        embedded.extend(source.artifact_id for source in evaluation.source_vector.values())
    return evaluated_payload(payload, evaluation)


async def current_text(row: Any, *, session_factory: Any, viewer_email: str | None = None) -> str:
    """A deliverable's text as a reader sees it now (see ``live_rich_payload``)."""
    if row.format != "rich" or not (row.rich_payload or {}).get("data_sources"):
        content: str = row.content
        return content
    from cognis.core.deliverable_authoring import rich_document_text

    payload = await live_rich_payload(
        row, session_factory=session_factory, viewer_email=viewer_email
    )
    return rich_document_text(payload or {}, title=row.title)


async def prepare_deliverable_html(
    row: Any,
    *,
    artifact_store: Any,
    session_factory: Any,
    require_all: bool = True,
    params: dict[str, Any] | None = None,
    page_media_resolver: MediaResolver | None = None,
    embedded: list[str] | None = None,
) -> str:
    """Prepare canonical PDF HTML outside the event loop.

    A hosted page passes `page_media_resolver` so its favicon and link preview
    point at the media route instead of embedded bytes. ``embedded`` collects the
    artifact revisions (data sources and media) the output embeds, so a caller
    serving it to a reader can count them once the export succeeded.
    """
    if (row.rich_payload or {}).get("data_sources"):
        payload = await live_rich_payload(
            row, session_factory=session_factory, params=params, embedded=embedded
        )
        row = copy.copy(row)
        row.rich_payload = payload
    resolver = await embedded_media_resolver(
        row,
        artifact_store=artifact_store,
        session_factory=session_factory,
        require_all=require_all,
        embedded=embedded,
    )
    from cognis.rendering.rich_math import prepare

    return await asyncio.to_thread(
        render_standalone_html,
        row,
        math_page=await prepare(row),
        media_resolver=resolver,
        render_target="pdf",
        page_media_resolver=page_media_resolver,
    )


async def _raster_pages(pdf: bytes) -> tuple[list[bytes], int]:
    try:
        result, images = await run_render_worker(
            "raster",
            pdf,
            timeout=PREVIEW_RASTER_TIMEOUT_SECONDS,
            slot=_RASTER_SLOT,
            options={
                "max_pages": PREVIEW_MAX_PAGES,
                "max_width": PREVIEW_MAX_WIDTH,
                "max_height": PREVIEW_MAX_HEIGHT,
                "max_image_bytes": PREVIEW_MAX_IMAGE_BYTES,
            },
        )
    except TimeoutError as exc:
        raise DeliverableRenderError("raster_timeout") from exc
    except RenderWorkerError as exc:
        if exc.category == "image_budget_exceeded":
            raise RuntimeError("Rendered preview exceeds the bounded page-image budget.") from exc
        raise DeliverableRenderError(f"raster_failed: {exc.category}") from exc
    return images, int(result["total"])


async def render_deliverable_preview(
    row: Any,
    *,
    artifact_store: Any,
    session_factory: Any,
    cache: bool = True,
) -> tuple[list[bytes], int]:
    """Render at most four page images off-loop, caching the canonical PDF."""
    # Resolve media before cache lookup so deleted or changed media cannot leak
    # through an older cached preview.
    html = await prepare_deliverable_html(
        row,
        artifact_store=artifact_store,
        session_factory=session_factory,
    )
    digest = hashlib.sha256(
        f"{row.deliverable_id}:{PREVIEW_POLICY}:".encode() + html.encode()
    ).hexdigest()
    object_id = f"{row.deliverable_id}-{digest}"
    if not cache:
        pdf = (await render_pdf_bytes(html)).content
    else:
        try:
            pdf, _ = await artifact_store.async_load(
                "deliverable_previews", object_id, "preview.pdf"
            )
        except FileNotFoundError:
            pdf = (await render_pdf_bytes(html)).content
            await artifact_store.async_save(
                "deliverable_previews",
                object_id,
                "preview.pdf",
                pdf,
                content_type="application/pdf",
            )
    return await _raster_pages(pdf)
