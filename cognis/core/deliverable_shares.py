"""What a signed public deliverable link opens: the shared document and its media."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.content_access import note_content_access
from cognis.core.deliverable_links import (
    DeliverableShareUnavailable,
    verify_deliverable_share_token,
)
from cognis.core.deliverable_media import authorized_media_item, load_media_item
from cognis.store.content_liveness import deliverable_row_is_readable
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import DeliverableRow
from cognis.store.queries import (
    deliverable_lineage_key,
    get_deliverable,
    get_deliverable_lineage_head,
)

_SHARE_MEDIA_PATH = re.compile(
    r"^/api/v1/deliverables/share/([^/]+)/media/(media_(?:[0-9a-f]{24}|[0-9a-f]{32}))$"
)


async def public_deliverable_head(
    session: AsyncSession, deliverable_id: str
) -> DeliverableRow | None:
    """The newest live revision a public link to ``deliverable_id`` shows, or None.

    Links name the revision they were created from, but outside viewers always see the
    latest version; the head must belong to the same owner. The payload is not hydrated.
    """
    from cognis.core.packages.privacy import personal_setup

    row = await get_deliverable(session, deliverable_id)
    if row is None or not deliverable_row_is_readable(row) or await personal_setup(session, row):
        return None
    head = await get_deliverable_lineage_head(session, deliverable_lineage_key(row))
    if (
        head is not None
        and head.deliverable_id != row.deliverable_id
        and head.owner_email == row.owner_email
    ):
        return head
    return row


@dataclass(frozen=True)
class SharedMedia:
    """One image or PDF of a publicly shared deliverable."""

    content: bytes
    mime_type: str
    filename: str


class SharedMediaUnavailable(ValueError):
    """A share-media link of this instance that no longer opens anything."""


@dataclass(frozen=True)
class ShareMediaReference:
    """What a deliverable share-media URL names."""

    token: str
    media_key: str
    # A sized variant (``?w=``): a downscaled image, or a PNG of a PDF's first page.
    sized: bool


def share_media_reference(url: str) -> ShareMediaReference | None:
    """The share-media item a URL names, whatever its host; None for other URLs."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    match = _SHARE_MEDIA_PATH.match(parts.path)
    if match is None:
        return None
    return ShareMediaReference(
        token=unquote(match.group(1)),
        media_key=match.group(2),
        sized="w" in parse_qs(parts.query),
    )


async def load_shared_media(
    session_factory: Any, artifact_store: Any, reference: ShareMediaReference
) -> SharedMedia | None:
    """Bytes a public share link serves, read in-process; None when the token is not ours.

    The token is a bearer capability anyone holding the link can use over HTTP, so
    reading it here grants nothing the link does not. A signature this instance did
    not make returns None; an expired link or a removed document or image raises
    SharedMediaUnavailable. A sized image is returned in full; a sized PDF, which the
    link serves as a first-page picture, is refused rather than read as the whole PDF.
    """
    media_key = reference.media_key
    try:
        deliverable_id, expires_at = verify_deliverable_share_token(
            artifact_store, reference.token, allow_expired=True
        )
    except DeliverableShareUnavailable:
        return None
    if expires_at < int(time.time()):
        raise SharedMediaUnavailable("the share link has expired")
    async with session_factory() as session:
        row = await public_deliverable_head(session, deliverable_id)
        if row is None:
            raise SharedMediaUnavailable("the shared document is no longer available")
        try:
            await hydrate_deliverable_payload(row, artifact_store)
        except FileNotFoundError as exc:
            raise SharedMediaUnavailable("the shared document is no longer available") from exc
        authorized = await authorized_media_item(session, row, media_key)
    if authorized is None:
        raise SharedMediaUnavailable("the shared image is no longer available")
    item, artifact = authorized
    if reference.sized and item.get("mime_type") == "application/pdf":
        raise SharedMediaUnavailable(
            "the link is a page preview of a PDF; read the shared PDF without the w parameter"
        )
    content = await load_media_item(artifact_store, media_key, item, artifact)
    if content is None:
        raise SharedMediaUnavailable("the shared image is no longer available")
    note_content_access("deliverable", row.deliverable_id, "public")
    note_content_access("artifact", artifact.artifact_id, "public")
    return SharedMedia(
        content=content,
        mime_type=str(item["mime_type"]),
        filename=str(item.get("filename") or media_key),
    )
