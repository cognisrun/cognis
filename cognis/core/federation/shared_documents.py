"""Reading documents that people on other instances shared with people here (spec 10.2, 10.3).

Every call asks the owner's instance, as the recipient, and keeps nothing, so whatever ends
the access applies to the next call. What comes back is checked with this instance's own
models and passes :mod:`cognis.core.federation.foreign_content` before anybody sees it.

Nothing is repeated here. An action whose answer got lost is submitted again by the person,
with the same idempotency key, and the owner's instance then returns the first run.

When the document changes, every window that a person has open on it reads again at the same
moment. Those requests become one: whoever asks for something that is being read already waits
for that answer. It is gone as soon as they have it. Only one person's windows share one, and
what this instance knows about their access is checked for each of them. The owner's instance
checked it for the first one, so a request that comes a moment later is asked again.
"""

from __future__ import annotations

import asyncio
import copy
import mimetypes
import re
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import aclosing
from dataclasses import dataclass, replace
from typing import Any, Final, Literal, cast

from pydantic import BaseModel

from cognis.core.federation.document_api import (
    DOCUMENT_SEPARATOR,
    DOCUMENTS_PATH,
    MAX_ANSWER_BYTES,
    MAX_DATA_BYTES,
    MAX_DEFINITION_BYTES,
    MAX_FILE_BYTES,
    MAX_MEDIA_BYTES,
    MAX_SHOWN_TEXT_BYTES,
    MAX_SOURCE_BYTES,
    MAX_TILE_BYTES,
    AudioEstimates,
    DocumentChange,
    SharedRevision,
    SharedRevisions,
    SharedSource,
)
from cognis.core.federation.foreign_content import (
    foreign_data,
    foreign_definition,
    picture_type,
    sound_type,
)
from cognis.core.federation.identity import parse_handle
from cognis.core.federation.incoming import (
    IncomingItem,
    IncomingItems,
    ItemChoices,
    ItemKind,
    ItemReference,
)
from cognis.core.federation.item_requests import (
    DOCUMENT_ID,
    FILE_TIMEOUT,
    ForeignFile,
    ItemCall,
    ItemRequests,
    checked,
    download_type,
    model_of,
    not_available,
    parse,
    unavailable,
    unusable,
)
from cognis.core.federation.project_api import PROJECTS_PATH, ProjectDocument
from cognis.core.federation.project_marks import DocumentChoices, ProjectMarks
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_TITLE_LENGTH, clean_line
from cognis.core.federation.transport import FederationUnreachableError
from cognis.core.federation.wire import load_json_object
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.rich_custom import asset_type
from cognis.core.speech_models import (
    AudioJobCreate,
    AudioJobView,
    DocumentAudioContext,
    PodcastLengthEstimate,
)
from cognis.models import feedback as dto
from cognis.models.document_chat import DocumentChatMessageRequest, DocumentChatState
from cognis.models.rich_actions import (
    ActionFileRef,
    ActionFix,
    ActionRunRequest,
    ActionRunResponse,
    ActionRunsResponse,
    AgentFixRequest,
)
from cognis.models.rich_custom import CUSTOM_ARTIFACT_MAX_BYTES, CustomSourceResponse
from cognis.models.rich_data import DeliverableDataResponse, RichDefinitionResponse
from cognis.models.rich_details import RichDetailsResponse

# A reference that an agent uses for an accepted document, followed by its item ID.
CONTENT_REF_PREFIX: Final = "fed_"
# Of a file in the answer of a remote agent, instead of an item: ``<message>.<file>``.
ANSWER_FILE_PREFIX: Final = "a2ar_"

ExportFormat = Literal["original", "pdf", "html", "markdown"]

_FORMATS = {
    "rich": "application/json",
    "markdown": "text/markdown",
    "text": "text/plain",
    "html": "text/html",
    "pdf": "application/pdf",
    "image": "image/png",
    "binary": "application/octet-stream",
}
# What names a recording and its parts, which become part of an address here.
_PART = re.compile(r"[A-Za-z0-9_\-]{1,128}")
_SOUND = re.compile(r"audio/[a-z0-9.+\-]{1,40}")
# Texts that the viewer shows in their own way.
_TEXTS = frozenset({"text/markdown", "text/csv", "text/vnd.mermaid"})
# As much as the attachments that agents can inspect.
MAX_AGENT_BYTES = MAX_MEDIA_BYTES
_EXTENSIONS: dict[str, str] = {"pdf": ".pdf", "html": ".html", "markdown": ".md"}


@dataclass(frozen=True, slots=True)
class SharedContent:
    """The whole content of a document, for the recipient's agent."""

    item: IncomingItem
    filename: str
    # ``application/octet-stream`` for text as well.
    mime_type: str
    content: bytes


@dataclass(frozen=True, slots=True)
class AnswerFile:
    """A file that belongs to the answer of a remote agent (section 11.4).

    It opens like a shared document that has nothing but its content.
    """

    # The share that gave access to the agent, which decides about the file as well.
    item_id: str
    file_id: str
    # Where the other instance serves it.
    path: str
    # Cleaned, as the person saw it.
    name: str


@dataclass(frozen=True, slots=True)
class ExternalAnswerFile(AnswerFile):
    """The same of an external agent (section 11.5), for which there is no incoming item."""

    # What stands for the item.
    item: IncomingItem
    reference: ItemReference
    # Takes the place of the federation's client, and reads this file whatever it is asked for.
    client: Any


# Finds such a file by the reference that the answer has for it, for the person who got it.
FindAnswerFile = Callable[[str, str], Awaitable[AnswerFile | None]]


@dataclass(frozen=True, slots=True)
class _RevisionCall(ItemCall):
    """A request about an older revision of the document, which every part of it names."""

    revision: str

    def target(self, path: Sequence[str], query: Mapping[str, Any] | Sequence[Any] = ()) -> str:
        """Build the request path. The owner's instance decides about the revision again."""
        asked = query.items() if isinstance(query, Mapping) else query
        # Not ``super()``: the class that ``slots`` makes is another one than this.
        return ItemCall.target(self, path, [*asked, ("revision", self.revision)])


@dataclass(frozen=True, slots=True)
class _AnswerFileCall(ItemCall):
    """A request about such a file, whose content is all there is at ``path``."""

    file: AnswerFile

    def target(self, path: Sequence[str], query: Mapping[str, Any] | Sequence[Any] = ()) -> str:
        """Return the path of the file. Nothing else of a document exists for it."""
        if list(path) not in (["source", "bytes"], ["source", "download"]):
            raise not_available()
        return self.path


class SharedDocuments(ItemRequests):
    """What a person here can do with the documents in their incoming items."""

    KIND = "document"
    PATH = DOCUMENTS_PATH

    def __init__(
        self, federation: FederationService, incoming: IncomingItems, marks: ProjectMarks
    ) -> None:
        """``incoming`` decides for every call whether the person has access."""
        super().__init__(federation, incoming)
        self._marks = marks
        self._find_answer_file: FindAnswerFile | None = None
        self._reading: dict[tuple[Any, ...], _Reading] = {}
        # How long after a request began others may join it.
        self.together_seconds = 1.0
        self._revision: str | None = None

    def at(self, revision: str | None) -> SharedDocuments:
        """Return the same for one revision, by the ID that its owner's instance gave it.

        None is the current one. Everything that applies to that applies to an older one.
        """
        if revision is not None and DOCUMENT_ID.fullmatch(revision) is None:
            raise not_available()
        there = copy.copy(self)
        there._revision = revision
        return there

    def _check_answer(self, content_ref: str) -> None:
        """Refuse an answer about something else than the revision that was asked for."""
        _check_revision(content_ref)
        if self._revision not in (None, content_ref):
            raise unusable()

    def serve_answer_files(self, find: FindAnswerFile) -> None:
        """Name who knows the files of remote agents, which open like documents."""
        self._find_answer_file = find

    # --- Asking once for several windows ---

    async def _together[T](
        self, call: ItemCall, what: tuple[Any, ...], read: Callable[[], Awaitable[T]]
    ) -> T:
        """Read something, or wait for the same person's request for it that is under way."""
        key = (call.item.item_id, self._revision, *what)
        now = asyncio.get_running_loop().time()
        reading = self._reading.get(key)
        if reading is None or now - reading.began > self.together_seconds:
            reading = _Reading(asyncio.ensure_future(read()), now)
            self._reading[key] = reading
        reading.waiting += 1
        try:
            return cast(T, await asyncio.shield(reading.task))
        finally:
            reading.waiting -= 1
            if not reading.waiting:
                reading.task.cancel()
            if self._reading.get(key) is reading and (reading.task.done() or not reading.waiting):
                del self._reading[key]

    def read_again(self, item_id: str) -> None:
        """Let nobody join a request that began before now, because something changed."""
        for key in [key for key in self._reading if key[0] == item_id]:
            del self._reading[key]

    async def _write[T: BaseModel](
        self,
        call: ItemCall,
        model: type[T],
        path: Sequence[str],
        wanted: BaseModel,
        *,
        method: str = "POST",
        query: Any = (),
    ) -> T:
        try:
            return await super()._write(call, model, path, wanted, method=method, query=query)
        finally:
            self.read_again(call.item.item_id)

    # --- Hearing about changes ---

    async def may_read(self, email: str, item_id: str) -> bool:
        """Whether, as far as this instance knows, a person has a document. Asks nobody."""
        shared, document_id = split_item(item_id)
        reference = await self._incoming.resolve(email, shared)
        return reference is not None and reference.kind == (
            self.KIND if document_id is None else "project"
        )

    async def changes(self, email: str, item_id: str) -> AsyncGenerator[DocumentChange, None]:
        """Yield what the owner's instance says about an open document. Close it.

        Ends when the other side ends it. Raises like every other call when there is none.
        """
        async with aclosing(self._news(await self._call(email, item_id))) as events:
            async for event in events:
                yield _change(event)

    # --- Reading ---

    async def revisions(self, email: str, item_id: str) -> SharedRevisions:
        """List the revisions that the person can open, the newest first."""
        call = await self._call(email, item_id)
        remote = await self._read(call, SharedRevisions, ["revisions"])

        def line(value: str | None, limit: int) -> str | None:
            return call.line(value, limit) if value else None

        def clean(item: SharedRevision) -> SharedRevision:
            _check_revision(item.content_ref)
            return item.model_copy(
                update={
                    "title": line(item.title, MAX_TITLE_LENGTH),
                    "author": line(item.author, 200),
                }
            )

        return await checked(
            call, lambda: SharedRevisions(items=[clean(item) for item in remote.items])
        )

    async def source(self, email: str, item_id: str) -> SharedSource:
        """Return a revision, with its text or Rich definition if it is shown."""
        call = await self._call(email, item_id)
        if isinstance(call, _AnswerFileCall):
            # Not together with others: all files of an agent have the item of the agent.
            return await self._answer_source(call)
        return await self._together(call, ("source",), lambda: self._source(call))

    async def _source(self, call: ItemCall) -> SharedSource:
        remote = await self._read(call, SharedSource, ["source"], limit=MAX_SOURCE_BYTES)
        mime_type = _FORMATS.get(remote.format)
        if mime_type is None:
            raise unusable()
        self._check_answer(remote.content_ref)

        def clean() -> SharedSource:
            payload = remote.rich_payload
            content = remote.content
            if content is not None and len(content.encode()) > MAX_SHOWN_TEXT_BYTES:
                content = None
            return SharedSource(
                content_ref=remote.content_ref,
                revision=remote.revision,
                latest_revision=remote.latest_revision,
                is_latest=remote.is_latest,
                format=remote.format,
                mime_type=remote.mime_type
                if remote.format == "text" and remote.mime_type in _TEXTS
                else mime_type,
                title=call.line(remote.title, MAX_TITLE_LENGTH) or "Shared document",
                # HTML stays as it is, because it is shown only in a frame that cannot act.
                content=content
                if content is None or remote.format == "html"
                else call.text.text(content),
                rich_payload=foreign_definition(payload, call.text)
                if remote.format == "rich" and payload is not None
                else None,
            )

        cleaned = await checked(call, clean)
        if cleaned.format == "rich" and cleaned.rich_payload is None:
            raise unusable()
        return cleaned

    async def definition(self, email: str, item_id: str) -> RichDefinitionResponse:
        """Return the definition of a Rich document."""
        call = await self._call(email, item_id)
        return await self._together(call, ("definition",), lambda: self._definition(call))

    async def _definition(self, call: ItemCall) -> RichDefinitionResponse:
        remote = await self._read(
            call, RichDefinitionResponse, ["definition"], limit=MAX_DEFINITION_BYTES
        )
        self._check_answer(remote.deliverable_id)
        return await checked(
            call,
            lambda: RichDefinitionResponse(
                deliverable_id=remote.deliverable_id,
                title=call.line(remote.title, MAX_TITLE_LENGTH) or "Shared document",
                rich_payload=foreign_definition(remote.rich_payload, call.text),
            ),
        )

    async def details(self, email: str, item_id: str) -> RichDetailsResponse:
        """Describe what a Rich document is made of."""
        call = await self._call(email, item_id)
        remote = await self._read(call, RichDetailsResponse, ["details"])
        cleaned = await self._clean(call, remote)
        return cleaned.model_copy(update={"can_view_source": False, "source": None})

    async def data(
        self, email: str, item_id: str, *, params: str, page: str | None
    ) -> DeliverableDataResponse:
        """Evaluate the live data for the given parameters, a JSON object."""
        call = await self._call(email, item_id)
        return await self._together(
            call, ("data", params, page), lambda: self._data(call, params, page)
        )

    async def _data(self, call: ItemCall, params: str, page: str | None) -> DeliverableDataResponse:
        query = {"params": params} | ({} if page is None else {"page": page})
        remote = await self._read(
            call, DeliverableDataResponse, ["data"], query, limit=MAX_DATA_BYTES
        )
        return await checked(
            call,
            lambda: model_of(
                DeliverableDataResponse, foreign_data(remote.model_dump(mode="json"), call.text)
            ),
        )

    async def custom_source(
        self, email: str, item_id: str, artifact_id: str
    ) -> CustomSourceResponse:
        """Return the code of a custom view, which runs only in its sandboxed frame."""
        call = await self._call(email, item_id)
        remote = await self._read(
            call, CustomSourceResponse, ["custom-sources", artifact_id], part=True
        )
        if len(remote.source.encode()) > CUSTOM_ARTIFACT_MAX_BYTES:
            raise unusable()
        return CustomSourceResponse(artifact_id=artifact_id, source=remote.source)

    # --- Files ---

    async def media(
        self, email: str, item_id: str, media_key: str, *, width: str | None
    ) -> ForeignFile:
        """Return one picture or attached PDF of a Rich document."""
        call = await self._call(email, item_id)
        query = {"w": width} if width is not None and width.isascii() and width.isdigit() else {}
        stream, head, length = await self._open(
            call, ["media", media_key], query, limit=MAX_MEDIA_BYTES
        )
        return await self._picture(call, stream, head, length, "media")

    async def source_bytes(self, email: str, item_id: str) -> ForeignFile:
        """Return an artifact that is shown as a picture or PDF."""
        call = await self._call(email, item_id)
        stream, head, length = await self._open(
            call, ["source", "bytes"], limit=MAX_FILE_BYTES, whole=True
        )
        return await self._picture(call, stream, head, length, "document")

    async def download(self, email: str, item_id: str, format: ExportFormat) -> ForeignFile:
        """Return the original file, or an export, to be saved and never to be shown."""
        call = await self._call(email, item_id)
        stream, head, length = await self._open(
            call, ["source", "download"], {"format": format}, limit=MAX_FILE_BYTES, whole=True
        )
        if isinstance(call, _AnswerFileCall):
            return ForeignFile(download_type(head), call.file.name, length, head, stream)
        title = (await self._item(email, item_id)).title or "document"
        extension = _EXTENSIONS.get(format, "")
        name = title if title.lower().endswith(extension) else title + extension
        return ForeignFile(download_type(head), name, length, head, stream)

    async def run_file(
        self, email: str, item_id: str, run_id: str, artifact_id: str
    ) -> ForeignFile:
        """Return a file of one of the person's own action runs."""
        run = await self.run(email, item_id, run_id)
        call = await self._call(email, item_id)
        names = await checked(
            call,
            lambda: {file["artifact_id"]: file.get("filename") for file in _files(run.inputs)},
        )
        if artifact_id not in names:
            raise not_available()
        stream, head, length = await self._open(
            call, ["action-runs", run_id, "files", artifact_id], limit=MAX_FILE_BYTES
        )
        name = names[artifact_id]
        name = clean_line(name, 240) if isinstance(name, str) else ""
        return ForeignFile(download_type(head), name or "file", length, head, stream)

    async def custom_asset(self, email: str, item_id: str, artifact_id: str) -> ForeignFile:
        """Return a picture or font for a custom view."""
        call = await self._call(email, item_id)
        stream, head, length = await self._open(
            call, ["custom-assets", artifact_id], limit=CUSTOM_ARTIFACT_MAX_BYTES
        )
        kind = asset_type(head)
        if kind is None:
            await stream.aclose()
            raise not_available()
        return ForeignFile(kind, "asset", length, head, stream)

    async def map_tile(self, email: str, item_id: str, z: int, x: int, y: int) -> bytes:
        """Return a PNG tile of the map that the owner's instance uses."""
        call = await self._call(email, item_id)
        answer = await self._send(
            call,
            "GET",
            call.target(["map-tiles", str(z), str(x), f"{y}.png"]),
            limit=MAX_TILE_BYTES,
            part=True,
        )
        if asset_type(answer.body) != "image/png":
            raise not_available()
        return answer.body

    # --- Comments ---

    async def resolve(self, email: str, item_id: str) -> dto.ResolvedFeedbackSource:
        """Describe a revision for comments, with a token that binds them to it."""
        call = await self._call(email, item_id)
        remote = await self._read(call, dto.ResolvedFeedbackSource, ["sources", "resolve"])
        self._check_answer(_document_of(remote.source))
        if remote.latest_content_ref is not None:
            _check_revision(remote.latest_content_ref)
        return remote.model_copy(
            update={
                "title": None
                if remote.title is None
                else call.line(remote.title, MAX_TITLE_LENGTH),
                # Only the owner can do more than this, whatever the other side says.
                "capabilities": dto.FeedbackCapabilities(
                    read=True, comment=remote.capabilities.comment, act=remote.capabilities.act
                ),
            }
        )

    async def scoped_text(
        self, email: str, item_id: str, wanted: dto.ScopedTextRequest
    ) -> dto.ScopedCanonicalFeedbackText:
        """Return text that comments point into. It is compared with the page, never shown."""
        call = await self._call(email, item_id)
        if not isinstance(wanted.source, dto.DocumentSourceRef):
            raise not_available()
        query = {
            "content_ref": wanted.source.content_ref,
            "scope": wanted.scope.model_dump_json(),
            "start": wanted.start,
            "limit": wanted.limit,
        }
        return await self._read(
            call, dto.ScopedCanonicalFeedbackText, ["sources", "text"], query, part=True
        )

    async def threads(self, email: str, item_id: str, *, cursor: str | None) -> dto.ThreadPage:
        """List the discussions about the document."""
        call = await self._call(email, item_id)

        async def read() -> dto.ThreadPage:
            query = {} if cursor is None else {"cursor": cursor}
            page = await self._read(call, dto.ThreadPage, ["threads"], query)
            items = await checked(call, lambda: [_thread(call, item) for item in page.items])
            return page.model_copy(update={"items": items})

        return await self._together(call, ("threads", cursor), read)

    async def thread(self, email: str, item_id: str, thread_id: str) -> dto.FeedbackThread:
        """Return one discussion."""
        call = await self._call(email, item_id)
        thread = await self._read(call, dto.FeedbackThread, ["threads", thread_id], part=True)
        return await checked(call, _thread, call, thread)

    async def create_thread(
        self, email: str, item_id: str, wanted: dto.PublicThreadCreateRequest
    ) -> dto.FeedbackThread:
        """Start a discussion."""
        call = await self._call(email, item_id)
        thread = await self._write(call, dto.FeedbackThread, ["threads"], wanted)
        return await checked(call, _thread, call, thread)

    async def reply(
        self, email: str, item_id: str, thread_id: str, wanted: dto.PublicEntryCreateRequest
    ) -> dto.EntryVersion:
        """Reply in a discussion."""
        call = await self._call(email, item_id)
        path = ["threads", thread_id, "entries"]
        entry = await self._write(call, dto.EntryVersion, path, wanted)
        return await checked(call, _entry, call, entry)

    async def edit(
        self, email: str, item_id: str, entry_id: str, wanted: dto.PublicEntryEditRequest
    ) -> dto.EntryVersion:
        """Change something that the person wrote."""
        call = await self._call(email, item_id)
        path = ["entries", entry_id]
        entry = await self._write(call, dto.EntryVersion, path, wanted, method="PUT")
        return await checked(call, _entry, call, entry)

    async def change_thread(
        self,
        email: str,
        item_id: str,
        thread_id: str,
        wanted: dto.ResolutionRequest | dto.ModerationRequest,
    ) -> dto.FeedbackThread:
        """Resolve, reopen or remove a discussion that the person started."""
        call = await self._call(email, item_id)
        change = "resolution" if isinstance(wanted, dto.ResolutionRequest) else "moderation"
        path = ["threads", thread_id, change]
        thread = await self._write(call, dto.FeedbackThread, path, wanted)
        return await checked(call, _thread, call, thread)

    # --- Actions ---

    async def runs(
        self,
        email: str,
        item_id: str,
        *,
        mine: bool = False,
        limit: int | None = None,
        cursor: str | None = None,
        actions: Sequence[str] = (),
    ) -> ActionRunsResponse:
        """List the person's own action runs."""
        call = await self._call(email, item_id)
        query: list[tuple[str, Any]] = [("action", name) for name in actions]
        query += [("mine", "true")] if mine else []
        query += [] if limit is None else [("limit", limit)]
        query += [] if cursor is None else [("cursor", cursor)]
        remote = await self._read(call, ActionRunsResponse, ["action-runs"], query)
        page = await self._clean(call, remote)
        items = [_run(*run) for run in zip(remote.items, page.items, strict=True)]
        return page.model_copy(update={"items": items, "can_inspect": False, "work_origin": None})

    async def run(self, email: str, item_id: str, run_id: str) -> ActionRunResponse:
        """Return one of the person's own action runs."""
        call = await self._call(email, item_id)
        remote = await self._read(call, ActionRunResponse, ["action-runs", run_id], part=True)
        run = _run(remote, await self._clean(call, remote))
        if run.completed_at is not None:
            # What is being read since before it ended may lack what it changed.
            self.read_again(item_id)
        return run

    async def fix_state(self, email: str, item_id: str, run_id: str) -> ActionFix:
        """Say whether the person asked for a fix of one of their failed runs."""
        call = await self._call(email, item_id)
        path = ["action-runs", run_id, "fix"]
        return _fix(await self._read(call, ActionFix, path, part=True))

    async def request_fix(
        self, email: str, item_id: str, run_id: str, wanted: AgentFixRequest
    ) -> ActionFix:
        """Comment on one of the person's failed runs, for the owner."""
        call = await self._call(email, item_id)
        return _fix(await self._write(call, ActionFix, ["action-runs", run_id, "fix"], wanted))

    async def start_run(
        self, email: str, item_id: str, deliverable_id: str, name: str, wanted: ActionRunRequest
    ) -> ActionRunResponse:
        """Run an action of the document on the owner's instance."""
        call = await self._call(email, item_id)
        remote = await self._write(
            call,
            ActionRunResponse,
            ["actions", name, "runs"],
            wanted,
            query={"deliverable_id": deliverable_id},
        )
        return _run(remote, await self._clean(call, remote))

    async def upload(
        self,
        email: str,
        item_id: str,
        *,
        deliverable_id: str,
        action: str,
        input_name: str,
        idempotency_key: str,
        filename: str,
        slot: int,
        mime_type: str,
        content: bytes,
    ) -> ActionFileRef:
        """Hand over a file for an action that the person is about to run."""
        call = await self._call(email, item_id)
        query = {
            "deliverable_id": deliverable_id,
            "idempotency_key": idempotency_key,
            "filename": filename,
            "slot": slot,
        }
        answer = await self._send(
            call,
            "POST",
            call.target(["actions", action, "uploads", input_name], query),
            limit=MAX_ANSWER_BYTES,
            body=content,
            headers={"Content-Type": mime_type},
            timeout=FILE_TIMEOUT,
        )
        stored = await checked(call, parse, ActionFileRef, answer)
        return stored.model_copy(update={"filename": call.line(stored.filename, 240)})

    # --- Chat ---

    async def chat(self, email: str, item_id: str) -> DocumentChatState:
        """Return the person's own chat with the document, which is at the owner's instance."""
        call = await self._call(email, item_id)

        async def read() -> DocumentChatState:
            return await self._chat(call, await self._read(call, DocumentChatState, ["chat"]))

        return await self._together(call, ("chat",), read)

    async def send_message(
        self, email: str, item_id: str, deliverable_id: str, wanted: DocumentChatMessageRequest
    ) -> DocumentChatState:
        """Write to the document's agent. After a lost answer, repeat it with the same ID."""
        call = await self._call(email, item_id)
        state = await self._write(
            call,
            DocumentChatState,
            ["chat", "messages"],
            wanted,
            query={"deliverable_id": deliverable_id},
        )
        return await self._chat(call, state)

    async def _chat(self, call: ItemCall, state: DocumentChatState) -> DocumentChatState:
        cleaned = await self._clean(call, state)
        # A picture would load from the owner's instance, and a conversation of this ID could
        # be one of this instance.
        return cleaned.model_copy(update={"conversation_id": None, "agent_avatar_url": None})

    # --- Listening ---

    async def audio(self, email: str, item_id: str) -> DocumentAudioContext:
        """Say whether the person can listen to the document, with the recordings there are."""
        call = await self._call(email, item_id)
        context = await self._clean(call, await self._read(call, DocumentAudioContext, ["audio"]))
        jobs = await checked(call, lambda: [self._recording(item_id, job) for job in context.jobs])
        return context.model_copy(update={"can_cancel": False, "jobs": jobs})

    async def audio_estimates(self, email: str, item_id: str) -> list[PodcastLengthEstimate]:
        """Estimate how long a podcast about the document would be."""
        call = await self._call(email, item_id)
        return (await self._read(call, AudioEstimates, ["audio", "estimates"], part=True)).items

    async def record(self, email: str, item_id: str, wanted: AudioJobCreate) -> AudioJobView:
        """Ask for a recording, which the owner's instance makes."""
        call = await self._call(email, item_id)
        job = await self._write(call, AudioJobView, ["audio"], wanted)
        return await checked(call, self._recording, item_id, await self._clean(call, job))

    async def recording(self, email: str, item_id: str, job_id: str) -> AudioJobView:
        """Return a recording and how far it is."""
        call = await self._call(email, item_id)
        job = await self._read(call, AudioJobView, ["audio", job_id], part=True)
        return await checked(call, self._recording, item_id, await self._clean(call, job))

    async def recording_part(
        self, email: str, item_id: str, job_id: str, artifact_id: str
    ) -> ForeignFile:
        """Return the sound of one part of a recording."""
        call = await self._call(email, item_id)
        stream, head, length = await self._open(
            call, ["audio", job_id, "parts", artifact_id], limit=MAX_FILE_BYTES
        )
        kind = sound_type(head)
        if kind is None:
            await stream.aclose()
            raise not_available()
        return ForeignFile(kind, "recording", length, head, stream)

    def _recording(self, item_id: str, job: AudioJobView) -> AudioJobView:
        """Let the parts be loaded here, whatever address the owner's instance gave them."""
        names = [job.job_id, *(part.artifact_id for part in job.parts)]
        if any(_PART.fullmatch(name) is None for name in names):
            raise unusable()
        base = f"/api/v1/federation/items/{item_id}/document/audio/{job.job_id}/parts"
        which = f"?revision={self._revision}" if self._revision else ""
        parts = [
            part.model_copy(
                update={
                    "audio_url": f"{base}/{part.artifact_id}{which}",
                    # What it really is, its address says when somebody loads it.
                    "content_type": part.content_type
                    if _SOUND.fullmatch(part.content_type)
                    else "audio/mpeg",
                }
            )
            for part in job.parts
        ]
        return job.model_copy(
            update={"parts": parts, "script_url": None, "script_artifact_id": None}
        )

    # --- For agents ---

    async def content(self, email: str, content_ref: str) -> SharedContent:
        """Read what a ``fed_`` reference names: a deliverable as Markdown, a file as it is."""
        item_id = content_ref.removeprefix(CONTENT_REF_PREFIX)
        try:
            file = await self.download(email, item_id, "markdown")
        except FeedbackError as exc:
            if exc.code != "unsupported_format":
                raise
            file = await self.download(email, item_id, "original")
        content = bytearray()
        try:
            async for part in file.parts():
                content += part
                if len(content) > MAX_AGENT_BYTES:
                    raise FeedbackError(
                        413, "content_too_large", "This document is too large to read here."
                    )
        except FederationUnreachableError as exc:
            raise unavailable() from exc
        finally:
            await file.aclose()
        return SharedContent(
            item=await self._item(email, item_id),
            filename=file.filename,
            mime_type=file.mime_type,
            content=bytes(content),
        )

    # --- Files in the answers of remote agents ---

    async def answer_item(self, email: str, reference: str) -> IncomingItem:
        """Describe a file of a remote agent like a document that was shared alone."""
        file = await self._find(email, reference)
        if isinstance(file, ExternalAnswerFile):
            shared = file.item
        else:
            shared = await super()._item(email, file.item_id)
        return shared.model_copy(
            update={
                "item_id": reference,
                "kind": "document",
                "title": file.name,
                "capabilities": [],
                "local_conversation_id": None,
                "agent_id": None,
                # These belong to the agent.
                "starred": False,
                "custom_views_allowed": False,
            }
        )

    async def _find(self, email: str, reference: str) -> AnswerFile:
        find = self._find_answer_file
        file = await find(email, reference) if find is not None else None
        if file is None:
            raise not_available()
        return file

    # --- Documents of projects ---

    async def project_item(self, email: str, reference: str) -> IncomingItem:
        """Describe a document of a shared project like one that was shared alone.

        Asks the project's instance, because nothing about its documents is kept here.
        """
        item_id, document_id = split_item(reference)
        if document_id is None:
            raise not_available()
        call = await super()._call(email, item_id, shared_as="project")
        call = replace(call, path=PROJECTS_PATH)
        remote = await self._read(call, ProjectDocument, ["documents", document_id])
        chosen = await self._marks.choices(item_id, document_id)
        return _in_project(
            await super()._item(email, item_id),
            reference,
            title=call.line(remote.title, MAX_TITLE_LENGTH) or "Document",
            capabilities=sorted({"act", "comment"}.intersection(remote.capabilities)),
            choices=chosen,
        )

    async def choose(self, email: str, reference: str, choices: ItemChoices) -> IncomingItem:
        """Store what a person decided for themselves about a document of a project."""
        document = await self.project_item(email, reference)
        item_id, document_id = split_item(reference)
        assert document_id is not None
        chosen = DocumentChoices(
            document.starred if choices.starred is None else choices.starred,
            document.custom_views_allowed
            if choices.custom_views_allowed is None
            else choices.custom_views_allowed,
        )
        await self._marks.choose(item_id, document_id, chosen, document.title)
        return document.model_copy(
            update={
                "starred": chosen.starred,
                "custom_views_allowed": chosen.custom_views_allowed,
            }
        )

    async def starred(self, email: str, query: str = "") -> list[IncomingItem]:
        """List the starred documents of projects like the starred ones that were shared alone.

        Asks nobody, so a document can be gone when it is opened.
        """
        projects: dict[str, IncomingItem] = {}
        found = []
        for item_id, document_id, title in await self._marks.starred(email, query):
            if item_id not in projects:
                projects[item_id] = await super()._item(email, item_id)
            found.append(
                _in_project(
                    projects[item_id],
                    f"{item_id}{DOCUMENT_SEPARATOR}{document_id}",
                    title=title,
                    capabilities=[],
                    choices=DocumentChoices(starred=True),
                )
            )
        return found

    async def _item(self, email: str, item_id: str) -> IncomingItem:
        if item_id.startswith(ANSWER_FILE_PREFIX):
            return await self.answer_item(email, item_id)
        if split_item(item_id)[1] is not None:
            return await self.project_item(email, item_id)
        return await super()._item(email, item_id)

    async def _call(
        self, email: str, item_id: str, *, shared_as: ItemKind | None = None
    ) -> ItemCall:
        shared, document_id = split_item(item_id)
        if document_id is not None:
            if DOCUMENT_ID.fullmatch(document_id) is None:
                raise not_available()
            call = await ItemRequests._call(self, email, shared, shared_as="project")
            named = f"{call.item.remote_id}{DOCUMENT_SEPARATOR}{document_id}"
            call = replace(call, item=replace(call.item, item_id=item_id, remote_id=named))
        elif not item_id.startswith(ANSWER_FILE_PREFIX):
            call = await super()._call(email, item_id, shared_as=shared_as)
        else:
            file = await self._find(email, item_id)
            if isinstance(file, ExternalAnswerFile):
                return _AnswerFileCall(file.client, file.reference, email, file.path, file)
            call = await super()._call(email, file.item_id, shared_as="agent")
            return _AnswerFileCall(call.client, call.item, email, file.path, file)
        if self._revision is None:
            return call
        return _RevisionCall(call.client, call.item, email, call.path, self._revision)

    async def _refused(
        self, call: ItemCall, status: int, body: bytes, *, part: bool
    ) -> FeedbackError:
        if isinstance(call, _RevisionCall) and status == 404 and not part:
            refused = await self._refused_document(call, 404, b"", part=False)
            if refused.status == 410:
                return refused
            # The document is still shared, and the owner removed this revision of it.
            return FeedbackError(404, "revision_not_found", "This revision is not available.")
        return await self._refused_document(call, status, body, part=part)

    async def _refused_document(
        self, call: ItemCall, status: int, body: bytes, *, part: bool
    ) -> FeedbackError:
        project_id, document_id = split_item(call.item.item_id)
        if status in {403, 404} and (document_id is not None or call.item.kind == "project"):
            if status == 404 and part:
                return not_available()
            return await self._refused_in_project(call, project_id, status, body)
        if not isinstance(call, _AnswerFileCall) or status not in {403, 404}:
            return await super()._refused(call, status, body, part=part)
        if isinstance(call.file, ExternalAnswerFile):
            return not_available()
        # Both say the same about a file, and their explanation does not matter.
        refused = await super()._refused(call, 404, b"", part=part)
        # As long as the agent is shared, its owner removed the file.
        return refused if refused.status == 410 else not_available()

    async def _answer_source(self, call: _AnswerFileCall) -> SharedSource:
        """Decide from the content how a file is shown. What the other side says is ignored."""
        stream, head, length = await self._open(
            call, ["source", "download"], limit=MAX_FILE_BYTES, whole=True
        )
        content = bytearray(head)
        try:
            shown = length <= MAX_SHOWN_TEXT_BYTES and _shown_as(head) == "text"
            while shown and (part := await stream.read()):
                content += part
        except FederationUnreachableError as exc:
            raise unavailable() from exc
        finally:
            await stream.aclose()
        format, text = _shown_as(head), None
        if shown and len(content) == length:
            text = _decoded(bytes(content))
        mime_type = _FORMATS[format]
        if format == "text":
            named = mimetypes.guess_type(call.file.name)[0] or ""
            if text is None:
                format, mime_type = "binary", _FORMATS["binary"]
            elif named in {"text/html", "text/markdown"}:
                format, mime_type = named.removeprefix("text/"), named
            elif named in _TEXTS:
                mime_type = named
        return SharedSource(
            content_ref=call.file.file_id,
            format=format,
            mime_type=mime_type,
            title=call.file.name,
            content=text
            if text is None or format == "html"
            else await checked(call, call.text.text, text),
        )


def _in_project(
    project: IncomingItem,
    reference: str,
    *,
    title: str,
    capabilities: list[str],
    choices: DocumentChoices,
) -> IncomingItem:
    return project.model_copy(
        update={
            "item_id": reference,
            "kind": "document",
            "title": title,
            "capabilities": capabilities,
            "starred": choices.starred,
            "custom_views_allowed": choices.custom_views_allowed,
        }
    )


def split_item(item_id: str) -> tuple[str, str | None]:
    """Return the item that a reference names, and the document if the item is a project."""
    shared, _, document_id = item_id.partition(DOCUMENT_SEPARATOR)
    return shared, document_id or None


def _shown_as(head: bytes) -> str:
    """Tell from the first bytes whether a file is a picture, a PDF, or perhaps a text."""
    if head.startswith(b"%PDF-"):
        return "pdf"
    picture = picture_type(head) is not None or asset_type(head) == "image/svg+xml"
    return "image" if picture else "text"


def _decoded(content: bytes) -> str | None:
    if b"\0" in content:
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


@dataclass(eq=False, slots=True)
class _Reading:
    """A request that is under way, and how many wait for its answer."""

    task: asyncio.Future[Any]
    began: float
    waiting: int = 0


def _change(event: bytes) -> DocumentChange:
    """Read an event. It has IDs in it and nothing else."""
    try:
        change = model_of(DocumentChange, load_json_object(event))
    except ValueError as exc:
        raise unusable() from exc
    named = {change.head_id, *change.heads, *(ref for ref in change.heads.values() if ref)}
    if any(DOCUMENT_ID.fullmatch(name) is None for name in named):
        raise unusable()
    return change


def _fix(fix: ActionFix) -> ActionFix:
    """Say how far it is. Only the owner sends work to an agent, and it stays there."""
    return ActionFix(state=fix.state, can_send=False, thread_id=fix.thread_id)


def _run(remote: ActionRunResponse, cleaned: ActionRunResponse) -> ActionRunResponse:
    """Say who started it by their exact handle. The page shows it as plain text."""
    who = _handle(remote.triggered_by) or cleaned.triggered_by
    return cleaned.model_copy(update={"triggered_by": who})


def _entry(call: ItemCall, entry: dto.EntryVersion) -> dto.EntryVersion:
    """Clean a comment. Its author has no picture, because that would load from there."""
    label = entry.author.label
    author = dto.Attribution(
        kind=entry.author.kind,
        label=_handle(label) or call.line(label, 200) or "Somebody",
        handle=_handle(entry.author.handle),
        is_self=entry.author.is_self,
        disabled=entry.author.disabled,
    )
    body = call.text.text(entry.body)
    return entry.model_copy(update={"body": body, "author": author, "delivery": []})


def _handle(value: str | None) -> str | None:
    """Keep a handle as it is or not at all, because a changed one would name somebody else."""
    try:
        return None if value is None else str(parse_handle(value))
    except ValueError:
        return None


def _check_revision(content_ref: str) -> None:
    """Refuse what is no ID of a revision, because the page makes a link of it."""
    if DOCUMENT_ID.fullmatch(content_ref) is None:
        raise unusable()


def _document_of(source: dto.FeedbackSourceRef) -> str:
    """Return the revision that comments are about. Refuse everything else."""
    if not isinstance(source, dto.DocumentSourceRef):
        raise unusable()
    _check_revision(source.content_ref)
    return source.content_ref


def _anchor(call: ItemCall, anchor: dto.FeedbackAnchor) -> dto.FeedbackAnchor:
    """Clean what a comment points at. The page shows the text that it quotes."""
    _document_of(anchor.source)
    locator, clean = anchor.locator, call.text.text
    changed: dict[str, Any] = {}
    if isinstance(locator, dto.DiffLocator):
        changed["quote"] = None if locator.quote is None else clean(locator.quote)
    elif (found := getattr(locator, "range", None)) is not None:
        quoted = {name: clean(getattr(found, name)) for name in ("exact", "prefix", "suffix")}
        changed["range"] = found.model_copy(update=quoted)
    return anchor.model_copy(update={"locator": locator.model_copy(update=changed)})


def _thread(call: ItemCall, thread: dto.FeedbackThread) -> dto.FeedbackThread:
    placement = thread.placement
    if placement is not None and placement.anchor is not None:
        placement = placement.model_copy(update={"anchor": _anchor(call, placement.anchor)})
    return thread.model_copy(
        update={
            "anchor": _anchor(call, thread.anchor),
            "placement": placement,
            "entries": [_entry(call, item) for item in thread.entries],
        }
    )


def _files(value: Any) -> Iterator[dict[str, Any]]:
    """Find the uploaded files in the inputs of a run."""
    if isinstance(value, dict):
        if isinstance(value.get("artifact_id"), str):
            yield value
        else:
            for item in value.values():
                yield from _files(item)
    elif isinstance(value, list):
        for item in value:
            yield from _files(item)
