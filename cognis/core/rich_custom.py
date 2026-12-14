"""Author-scoped source and asset artifacts of custom blocks.

A custom block may name an exact `text/html` artifact revision instead of
inline source, and exact image and font revisions as `assets`. Like a data
source, each is authorized against the authoring agent and conversation on every
read, never against the viewer. A source reaches the viewer as JSON; an asset as
inert bytes of its detected type that the viewer hands to the sandboxed frame
when the view asks for it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterator
from typing import Any

from cognis.core.rich_sources import resolve_sources
from cognis.models.deliverable import RichPayloadValidationError
from cognis.models.rich_custom import (
    CUSTOM_ARTIFACT_MAX_BYTES,
    CUSTOM_ARTIFACT_MIME_TYPES,
    CUSTOM_ASSET_MIME_TYPES,
)
from cognis.rendering.rich_pages import rich_block_roots

# Prologue items an SVG file may start with: XML declaration, comments, doctype.
_PROLOGUE = ((b"<?", b"?>"), (b"<!--", b"-->"), (b"<!", b">"))


def _is_svg(content: bytes) -> bool:
    """Whether the first element after the prologue is `<svg`; one linear pass."""
    head = content[:4096].removeprefix(b"\xef\xbb\xbf")
    position = 0
    while True:
        while head[position : position + 1].isspace():
            position += 1
        for opening, closing in _PROLOGUE:
            if head.startswith(opening, position):
                end = head.find(closing, position + len(opening))
                if end < 0:
                    return False
                position = end + len(closing)
                break
        else:
            after = head[position + 4 : position + 5]
            return head.startswith(b"<svg", position) and (after.isspace() or after in (b">", b"/"))


class CustomSourceUnavailable(LookupError):
    """The document declares no such source or asset, or its author lost access to it."""


def asset_type(content: bytes) -> str | None:
    """The asset type of these bytes by their signature, or None when not supported."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    if content[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    if content.startswith(b"wOF2"):
        return "font/woff2"
    if _is_svg(content):
        return "image/svg+xml"
    return None


def custom_blocks(payload: dict[str, Any]) -> Iterator[tuple[dict[str, Any], str]]:
    """Yield `(block, path)` for every custom block of a payload, in document order."""

    def visit(blocks: list[Any], path: str) -> Iterator[tuple[dict[str, Any], str]]:
        for index, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            block_path = f"{path}[{index}]"
            if block.get("type") == "custom":
                yield block, block_path
            for key in ("blocks", "children", "items"):
                if isinstance(block.get(key), list):
                    yield from visit(block[key], f"{block_path}.{key}")

    for blocks, path in rich_block_roots(payload):
        yield from visit(blocks, path)


def custom_source_artifacts(payload: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Yield `(source_artifact, path)` for every custom block of a payload."""
    for block, path in custom_blocks(payload):
        if isinstance(block.get("source_artifact"), str):
            yield block["source_artifact"], f"{path}.source_artifact"


def custom_asset_artifacts(payload: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Yield `(artifact_id, path)` for every asset of every custom block of a payload."""
    for block, path in custom_blocks(payload):
        assets = block.get("assets")
        for name, artifact_id in assets.items() if isinstance(assets, dict) else ():
            if isinstance(artifact_id, str):
                yield artifact_id, f"{path}.assets.{name}"


async def _authorized_rows(
    session_factory: Any,
    artifact_ids: list[str],
    *,
    owner_email: str,
    agent_id: str | None,
    conversation_id: str | None,
) -> dict[str, Any]:
    """Authorize exact revisions for the author, as pinned data sources are."""
    if not artifact_ids:
        return {}
    try:
        async with session_factory() as session:
            return await resolve_sources(
                session,
                {ref: {"artifact": ref, "pinned": ref} for ref in artifact_ids},
                owner_email=owner_email,
                agent_id=agent_id,
                conversation_id=conversation_id,
            )
    except RichPayloadValidationError as exc:
        raise CustomSourceUnavailable("artifact is not accessible to the author") from exc


async def _owned_rows(
    session_factory: Any,
    artifact_ids: list[str],
    *,
    owner_email: str,
    allowed: Collection[str] | None = None,
) -> dict[str, Any]:
    """Authorize exact revisions for a person authoring their own document: their own
    files that any agent could still read (live, not expired), and at write time only
    the ones the publisher vouches for (``allowed``)."""
    from cognis.core.artifact_access import artifact_row_unavailable
    from cognis.store.queries import get_artifact_record

    rows: dict[str, Any] = {}
    async with session_factory() as session:
        for artifact_id in artifact_ids:
            row = await get_artifact_record(session, artifact_id)
            if (
                (allowed is not None and artifact_id not in allowed)
                or row is None
                or row.owner_email != owner_email
                or artifact_row_unavailable(row)
            ):
                raise CustomSourceUnavailable("artifact is not accessible to the author")
            rows[artifact_id] = row
    return rows


async def _load_bytes(artifact_store: Any, row: Any) -> bytes:
    try:
        loaded = await artifact_store.async_load(row.namespace, row.object_id, row.filename)
    except FileNotFoundError as exc:
        raise CustomSourceUnavailable("artifact bytes are missing") from exc
    content: bytes = loaded[0]
    if len(content) != int(row.size_bytes or 0) or (
        row.content_hash and hashlib.sha256(content).hexdigest() != row.content_hash
    ):
        raise CustomSourceUnavailable("artifact bytes do not match their metadata")
    return content


async def load_custom_source(
    session_factory: Any,
    artifact_store: Any,
    artifact_id: str,
    *,
    owner_email: str,
    agent_id: str | None,
    conversation_id: str | None,
) -> str:
    """Authorize one exact revision for the author and return its HTML text."""
    row = (
        await _authorized_rows(
            session_factory,
            [artifact_id],
            owner_email=owner_email,
            agent_id=agent_id,
            conversation_id=conversation_id,
        )
    )[artifact_id]
    mime_type = str(row.mime_type).split(";", 1)[0].strip().lower()
    size = int(row.size_bytes or 0)
    if mime_type not in CUSTOM_ARTIFACT_MIME_TYPES or not 0 < size <= CUSTOM_ARTIFACT_MAX_BYTES:
        raise CustomSourceUnavailable(
            f"source artifact must be text/html of 1..{CUSTOM_ARTIFACT_MAX_BYTES} bytes"
        )
    try:
        return (await _load_bytes(artifact_store, row)).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CustomSourceUnavailable("source artifact is not UTF-8 text") from exc


_ASSET_TYPES = "a PNG, JPEG, GIF, WebP, AVIF or SVG image or a WOFF2 font"
# Asset bytes are served as themselves on the API origin. An SVG opened directly must not
# run script there or be sniffed into something else.
CUSTOM_ASSET_HEADERS = {
    # Access is checked on every read, so no copy may be served from a cache afterwards.
    "Cache-Control": "no-store",
    "Content-Disposition": "attachment",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


_AUTHORIZE_BATCH = 500


async def _asset_content(artifact_store: Any, row: Any) -> tuple[str, bytes]:
    """Bytes of an asset and the type they are served as, detected from the bytes."""
    content = await _load_bytes(artifact_store, row)
    kind = asset_type(content)
    if kind is None:
        raise CustomSourceUnavailable(f"asset must be {_ASSET_TYPES}")
    return kind, content


async def _check_asset(artifact_store: Any, row: Any) -> None:
    """Reject an asset whose stored type and bytes are no supported image or font.

    A supported stored type is enough at write time, so a large asset is not read just to
    publish the document; serving detects the type from the bytes and refuses a mismatch.
    """
    if str(row.mime_type).split(";", 1)[0].strip().lower() not in CUSTOM_ASSET_MIME_TYPES:
        await _asset_content(artifact_store, row)


async def authorize_custom_sources(
    session_factory: Any,
    artifact_store: Any,
    payload: dict[str, Any],
    *,
    owner_email: str,
    agent_id: str | None,
    conversation_id: str | None,
    own_files: Collection[str] | None = None,
) -> None:
    """Reject a write whose custom source or asset artifacts the author cannot publish.

    ``own_files``: a person publishes their own document (no conversation); its assets
    are exactly these files of theirs (an app's own pictures). Sources stay
    authorized for ``agent_id``.
    """

    async def authorized(artifact_ids: list[str]) -> dict[str, Any]:
        if own_files is not None:
            return await _owned_rows(
                session_factory, artifact_ids, owner_email=owner_email, allowed=own_files
            )
        return await _authorized_rows(
            session_factory,
            artifact_ids,
            owner_email=owner_email,
            agent_id=agent_id,
            conversation_id=conversation_id,
        )

    for block, path in custom_blocks(payload):
        # The payload is already validated: assets map names to art_ IDs.
        assets: dict[str, str] = block.get("assets") or {}
        # Authorized in batches that keep each query's bind parameters bounded; only a
        # refused batch is narrowed down per asset, to name the asset.
        ids = sorted(set(assets.values()))
        rows: dict[str, Any] = {}
        try:
            for start in range(0, len(ids), _AUTHORIZE_BATCH):
                rows.update(await authorized(ids[start : start + _AUTHORIZE_BATCH]))
        except CustomSourceUnavailable:
            pass
        for name, artifact_id in assets.items():
            try:
                row = rows.get(artifact_id) or (await authorized([artifact_id]))[artifact_id]
                await _check_asset(artifact_store, row)
            except CustomSourceUnavailable as exc:
                raise RichPayloadValidationError(
                    reason="custom_asset_unavailable",
                    path=f"{path}.assets.{name}",
                    expected=(
                        f"published {_ASSET_TYPES} accessible to the authoring agent "
                        f"and conversation: {exc}"
                    ),
                ) from exc
    for artifact_id, path in custom_source_artifacts(payload):
        try:
            await load_custom_source(
                session_factory,
                artifact_store,
                artifact_id,
                owner_email=owner_email,
                agent_id=agent_id,
                conversation_id=conversation_id,
            )
        except CustomSourceUnavailable as exc:
            raise RichPayloadValidationError(
                reason="custom_source_unavailable",
                path=path,
                expected=(
                    "published text/html artifact (UTF-8, at most "
                    f"{CUSTOM_ARTIFACT_MAX_BYTES} bytes) accessible to the authoring agent "
                    f"and conversation: {exc}"
                ),
            ) from exc


async def document_custom_asset(
    session_factory: Any, artifact_store: Any, row: Any, artifact_id: str
) -> tuple[str, bytes]:
    """Return `(type, bytes)` of a declared custom asset of an already authorized document."""
    payload = getattr(row, "rich_payload", None) or {}
    if artifact_id not in {ref for ref, _path in custom_asset_artifacts(payload)}:
        raise CustomSourceUnavailable("the document declares no such custom asset")
    if (
        row.author_agent_id is None
        and row.author_email == row.owner_email
        and row.conversation_id is None
        and row.step_run_id is None
    ):
        # The owner published this revision without a conversation or task (an app's
        # document): its write admitted only files the publisher vouched for.
        owned = await _owned_rows(session_factory, [artifact_id], owner_email=row.owner_email)
        return await _asset_content(artifact_store, owned[artifact_id])
    asset = (
        await _authorized_rows(
            session_factory,
            [artifact_id],
            owner_email=row.author_email or row.owner_email,
            agent_id=row.author_agent_id or row.owner_agent_id,
            conversation_id=row.conversation_id,
        )
    )[artifact_id]
    return await _asset_content(artifact_store, asset)


async def document_custom_source(
    session_factory: Any, artifact_store: Any, row: Any, artifact_id: str
) -> str:
    """Return a declared custom source of an already authorized document."""
    payload = getattr(row, "rich_payload", None) or {}
    if artifact_id not in {ref for ref, _path in custom_source_artifacts(payload)}:
        raise CustomSourceUnavailable("the document declares no such custom source")
    return await load_custom_source(
        session_factory,
        artifact_store,
        artifact_id,
        owner_email=row.author_email or row.owner_email,
        agent_id=row.author_agent_id or row.owner_agent_id,
        conversation_id=row.conversation_id,
    )
