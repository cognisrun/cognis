"""What two instances agree on about a shared document (spec section 10.1).

Used by the routes that serve a document and by the client that reads one, so both sides
of the contract have the same limits.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from cognis.core.speech_models import PodcastLengthEstimate
from cognis.models.rich_actions import ACTION_FILE_MAX_BYTES

DOCUMENTS_PATH = "/federation/v1/documents"
# A document that is shared through a project is ``<grant>-<document>`` where others have only a
# grant, and ``<item>-<document>`` on the instance of the member.
DOCUMENT_SEPARATOR = "-"

# A Rich payload has at most 1 MB; the list of its media comes on top.
MAX_DEFINITION_BYTES = 3 * 1024 * 1024
MAX_DATA_BYTES = 16 * 1024 * 1024
# Text that is shown, some hundred pages. Anything longer is only offered as a download.
MAX_SHOWN_TEXT_BYTES = 1024 * 1024
MAX_SOURCE_BYTES = MAX_DEFINITION_BYTES + 2 * MAX_SHOWN_TEXT_BYTES
# Comments, runs, details and text windows.
MAX_ANSWER_BYTES = 8 * 1024 * 1024
MAX_MEDIA_BYTES = 20 * 1024 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TILE_BYTES = 1024 * 1024

MAX_COMMENT_REQUEST_BYTES = 256 * 1024
MAX_RUN_REQUEST_BYTES = 512 * 1024
MAX_UPLOAD_BYTES = ACTION_FILE_MAX_BYTES


# How long a file is. Next to ``Content-Length``, because a proxy may drop that one and send
# the file in chunks. Without it a file that broke off would look complete.
FILE_LENGTH_HEADER = "Cognis-File-Length"


# One event names the revision of every source of a document.
MAX_EVENT_BYTES = 256 * 1024
# Ends a stream that says much more in its hour than an honest one can.
MAX_STREAM_BYTES = 16 * 1024 * 1024


class DocumentChange(BaseModel):
    """What the event stream of an open document says: that something changed, not what."""

    head_id: str
    # The current revision of the document and of each source that it shows, by lineage.
    heads: dict[str, str | None]
    # Runs that the reader may see have news.
    action_runs_changed: bool = False
    # Somebody wrote or changed something in a discussion that the reader may see.
    comments_changed: bool = False


class AudioEstimates(BaseModel):
    """How long podcasts about a document would be."""

    items: list[PodcastLengthEstimate]


class SharedRevision(BaseModel):
    """One revision of a shared document that its reader can open."""

    content_ref: str
    revision: int
    title: str | None = None
    # The name of the person or agent who made it.
    author: str | None = None
    created_at: datetime | None = None
    is_latest: bool = False


class SharedRevisions(BaseModel):
    """The history of a shared document, the newest revision first."""

    items: list[SharedRevision]


class SharedSource(BaseModel):
    """One revision of a shared document, as its readers show it."""

    content_ref: str
    # Its place in the history of the document. A file that an agent sent has none.
    revision: int = 1
    latest_revision: int = 1
    is_latest: bool = True
    # ``rich``, ``markdown``, ``text``, ``html``, ``pdf``, ``image`` or ``binary``.
    format: str
    mime_type: str
    title: str
    # Null when it is not text, or too long to show.
    content: str | None = None
    rich_payload: dict[str, object] | None = None
