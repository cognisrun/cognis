"""``fed_<item_id>`` in the artifact tools: documents that somebody on another instance shared.

Only the recipient's own agent can use such a reference, where the person's other personal
tools work as well (docs/specs/08-federation.md, 10.3). The content comes from the owner's
instance for every call and is not stored here. Like every tool result it is untrusted.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.shared_documents import SharedContent, SharedDocuments
from cognis.core.feedback.primitives import FeedbackError
from cognis.models.artifact import ArtifactKind, AttachmentRef
from cognis.models.tool import ToolResult
from cognis.runtime_context import current_runtime_access_context
from cognis.tools.builtin.personal import acting_person

FOREIGN_CONTENT_TOOLS: Final = ("artifact_read", "artifact_get_content")

# Renders a text for ``artifact_read``, and analyzes a picture or PDF.
TextRenderer = Callable[[str], str]
Analyzer = Callable[[AttachmentRef, bytes], Awaitable[ToolResult]]


async def read_foreign_document(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    documents: SharedDocuments | None,
    session_factory: async_sessionmaker[AsyncSession] | None,
    render: TextRenderer,
    analyze: Analyzer,
) -> ToolResult:
    """Answer an artifact tool for a ``fed_`` reference."""
    ref = str(arguments["artifact_id"]).strip()
    if tool_name not in FOREIGN_CONTENT_TOOLS:
        return _error(
            f"{ref} is a document on another Cognis instance. Use artifact_read or "
            "artifact_get_content for its content, and incoming_shares for its details."
        )
    if any(arguments.get(name) for name in ("query", "rendered", "latest", "revision")):
        return _error("Documents of other Cognis instances have only their current content.")
    if documents is None or session_factory is None:
        return _error("Documents of other Cognis instances are not available.")
    try:
        email = await acting_person(session_factory, current_runtime_access_context.get())
        shared = await documents.content(email, ref)
    except (FeedbackError, ValueError) as exc:
        return _error(str(exc))
    text = _text(shared)
    facts: dict[str, Any] = {
        "content_ref": ref,
        "filename": shared.filename,
        "mime_type": shared.mime_type if text is None else "text/plain",
        "size_bytes": len(shared.content),
        "owner": shared.item.owner.handle,
        "instance": shared.item.owner.instance,
    }
    if tool_name == "artifact_get_content":
        if text is None:
            return _error("The content is binary. Use artifact_read to inspect it.")
        payload = {**facts, "title": shared.item.title, "content": text}
        return ToolResult(output=_json(payload), metadata=facts)
    if text is None:
        kind = _KINDS.get(shared.mime_type.split("/", 1)[0], ArtifactKind.FILE)
        if shared.mime_type == "application/pdf":
            kind = ArtifactKind.PDF
        if kind is ArtifactKind.FILE:
            return _error("This kind of file cannot be read here. The person can download it.")
        return await analyze(
            AttachmentRef(
                artifact_id=ref,
                kind=kind,
                mime_type=shared.mime_type,
                filename=shared.filename,
                size_bytes=len(shared.content),
                url=None,
            ),
            shared.content,
        )
    if arguments.get("output_schema") is not None:
        return _error("output_schema requires an image or PDF.")
    return ToolResult(output=render(text), metadata=facts)


_KINDS = {"image": ArtifactKind.IMAGE}


def _text(shared: SharedContent) -> str | None:
    if shared.mime_type != "application/octet-stream" or b"\x00" in shared.content:
        return None
    try:
        return shared.content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _json(payload: dict[str, Any]) -> str:
    from cognis import json_codec as json

    return str(json.dumps(payload, ensure_ascii=False))


def _error(message: str) -> ToolResult:
    return ToolResult(output=message, is_error=True)
