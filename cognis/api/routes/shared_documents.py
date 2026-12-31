"""Documents of other instances for the people here they are shared with (spec section 10.2).

The browser of a person here talks only to this instance. Every request is passed on to the
owner's instance in the person's name, and what comes back is checked before it is returned.
Not to be confused with ``federated_documents.py``, whose routes other instances call.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from starlette.responses import Response

from cognis.api.common import can_mutate, forbid_mutation_for_viewer, require_current_user
from cognis.api.foreign_files import (
    FILE_RESPONSES,
    FOREIGN_HEADERS,
    ForeignFileResponse,
    playable,
)
from cognis.core.federation.document_api import MAX_UPLOAD_BYTES, SharedRevisions, SharedSource
from cognis.core.federation.item_requests import DOCUMENT_ID
from cognis.core.federation.shared_documents import ExportFormat, SharedDocuments
from cognis.core.federation.sharing import FederationSharing
from cognis.core.feedback.primitives import FeedbackError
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
from cognis.models.rich_custom import CustomSourceResponse
from cognis.models.rich_data import DeliverableDataResponse, RichDefinitionResponse
from cognis.models.rich_details import RichDetailsResponse


def _not_kept(response: Response) -> None:
    """Let nobody between here and the reader keep an answer. Files say it themselves."""
    response.headers["Cache-Control"] = FOREIGN_HEADERS["Cache-Control"]


def _which(
    request: Request,
    revision: Annotated[
        str | None,
        Query(
            pattern=f"^{DOCUMENT_ID.pattern}$",
            description="An older revision of the document. Without it the current one.",
        ),
    ] = None,
) -> None:
    """Every request can be about an older revision."""
    request.state.shared_revision = revision


router = APIRouter(
    prefix="/api/v1/federation/items/{item_id}/document",
    tags=["federation"],
    dependencies=[Depends(_not_kept), Depends(_which)],
)


def _documents(request: Request) -> tuple[SharedDocuments, str]:
    sharing: FederationSharing = request.app.state.federation_sharing
    documents = sharing.documents.at(request.state.shared_revision)
    return documents, require_current_user(request).email


# --- Reading ---


@router.get("/revisions", response_model=SharedRevisions)
async def revisions(request: Request, item_id: str) -> SharedRevisions:
    """List the revisions of a document that the caller can open, the newest first."""
    documents, email = _documents(request)
    return await documents.revisions(email, item_id)


@router.get("/source", response_model=SharedSource)
async def source(request: Request, item_id: str) -> SharedSource:
    """Return a revision of a document, with its text or Rich definition."""
    documents, email = _documents(request)
    return await documents.source(email, item_id)


@router.get("/definition", response_model=RichDefinitionResponse)
async def definition(request: Request, item_id: str) -> RichDefinitionResponse:
    """Return the definition of a Rich document."""
    documents, email = _documents(request)
    return await documents.definition(email, item_id)


@router.get("/details", response_model=RichDetailsResponse)
async def details(request: Request, item_id: str) -> RichDetailsResponse:
    """Describe what a Rich document is made of."""
    documents, email = _documents(request)
    return await documents.details(email, item_id)


@router.get("/data", response_model=DeliverableDataResponse)
async def data(
    request: Request,
    item_id: str,
    params: Annotated[str, Query(max_length=16384)] = "{}",
    page: Annotated[str | None, Query(max_length=64)] = None,
) -> DeliverableDataResponse:
    """Evaluate the live data of a Rich document. ``params`` is a JSON object."""
    documents, email = _documents(request)
    return await documents.data(email, item_id, params=params, page=page)


@router.get("/custom-sources/{artifact_id}", response_model=CustomSourceResponse)
async def custom_source(request: Request, item_id: str, artifact_id: str) -> CustomSourceResponse:
    """Return the code of a custom view, for its sandboxed frame."""
    documents, email = _documents(request)
    return await documents.custom_source(email, item_id, artifact_id)


# --- Files ---


@router.get("/custom-assets/{artifact_id}", response_class=Response, responses=FILE_RESPONSES)
async def custom_asset(request: Request, item_id: str, artifact_id: str) -> Response:
    """Return a picture or font of a custom view."""
    documents, email = _documents(request)
    return ForeignFileResponse(await documents.custom_asset(email, item_id, artifact_id))


@router.get("/media/{media_key}", response_class=Response, responses=FILE_RESPONSES)
async def media(request: Request, item_id: str, media_key: str, w: str | None = None) -> Response:
    """Return a picture or attached PDF of a Rich document."""
    documents, email = _documents(request)
    file = await documents.media(email, item_id, media_key, width=w)
    return ForeignFileResponse(file, inline=True)


@router.get("/map-tiles/{z}/{x}/{y}.png", response_class=Response, responses=FILE_RESPONSES)
async def map_tile(request: Request, item_id: str, z: int, x: int, y: int) -> Response:
    """Return a tile of the base map of a document."""
    documents, email = _documents(request)
    tile = await documents.map_tile(email, item_id, z, x, y)
    return Response(tile, media_type="image/png", headers=FOREIGN_HEADERS)


@router.get("/source/bytes", response_class=Response, responses=FILE_RESPONSES)
async def source_bytes(request: Request, item_id: str) -> Response:
    """Return a document that is a picture or PDF, to be shown."""
    documents, email = _documents(request)
    return ForeignFileResponse(await documents.source_bytes(email, item_id), inline=True)


@router.get("/source/download", response_class=Response, responses=FILE_RESPONSES)
async def download(request: Request, item_id: str, format: ExportFormat = "original") -> Response:
    """Return the original file, or an export of the document, to be saved."""
    documents, email = _documents(request)
    return ForeignFileResponse(await documents.download(email, item_id, format))


# --- Comments ---


@router.get("/sources/resolve", response_model=dto.ResolvedFeedbackSource)
async def resolve(request: Request, item_id: str) -> dto.ResolvedFeedbackSource:
    """Describe a revision and what the caller may do with it."""
    documents, email = _documents(request)
    resolved = await documents.resolve(email, item_id)
    if can_mutate(request):
        return resolved
    reading = dto.FeedbackCapabilities(read=True)
    return resolved.model_copy(update={"capabilities": reading})


@router.post("/sources/text", response_model=dto.ScopedCanonicalFeedbackText)
async def scoped_text(
    request: Request, item_id: str, body: dto.ScopedTextRequest
) -> dto.ScopedCanonicalFeedbackText:
    """Return the text that a comment can point into."""
    documents, email = _documents(request)
    return await documents.scoped_text(email, item_id, body)


@router.get("/threads", response_model=dto.ThreadPage)
async def threads(
    request: Request, item_id: str, cursor: Annotated[str | None, Query(max_length=1024)] = None
) -> dto.ThreadPage:
    """List the discussions about the document."""
    documents, email = _documents(request)
    return await documents.threads(email, item_id, cursor=cursor)


@router.get("/threads/{thread_id}", response_model=dto.FeedbackThread)
async def thread(request: Request, item_id: str, thread_id: str) -> dto.FeedbackThread:
    """Return one discussion."""
    documents, email = _documents(request)
    return await documents.thread(email, item_id, thread_id)


@router.post("/threads", response_model=dto.FeedbackThread)
async def create_thread(
    request: Request, item_id: str, body: dto.PublicThreadCreateRequest
) -> dto.FeedbackThread:
    """Start a discussion. Repeating a creation key changes nothing."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.create_thread(email, item_id, body)


@router.post("/threads/{thread_id}/entries", response_model=dto.EntryVersion)
async def reply(
    request: Request, item_id: str, thread_id: str, body: dto.PublicEntryCreateRequest
) -> dto.EntryVersion:
    """Reply in a discussion."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.reply(email, item_id, thread_id, body)


@router.put("/entries/{entry_id}", response_model=dto.EntryVersion)
async def edit(
    request: Request, item_id: str, entry_id: str, body: dto.PublicEntryEditRequest
) -> dto.EntryVersion:
    """Change a comment of the caller."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.edit(email, item_id, entry_id, body)


@router.post("/threads/{thread_id}/resolution", response_model=dto.FeedbackThread)
async def resolution(
    request: Request, item_id: str, thread_id: str, body: dto.ResolutionRequest
) -> dto.FeedbackThread:
    """Resolve or reopen a discussion that the caller started."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.change_thread(email, item_id, thread_id, body)


@router.post("/threads/{thread_id}/moderation", response_model=dto.FeedbackThread)
async def moderation(
    request: Request, item_id: str, thread_id: str, body: dto.ModerationRequest
) -> dto.FeedbackThread:
    """Remove a discussion that the caller started."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.change_thread(email, item_id, thread_id, body)


# --- Actions ---


@router.get("/action-runs", response_model=ActionRunsResponse)
async def action_runs(
    request: Request,
    item_id: str,
    mine: bool = False,
    limit: Annotated[int | None, Query(ge=1, le=50)] = None,
    cursor: Annotated[str | None, Query(max_length=128)] = None,
    action: Annotated[list[Annotated[str, Query(max_length=128)]] | None, Query()] = None,
) -> ActionRunsResponse:
    """List the caller's runs of the document's actions."""
    documents, email = _documents(request)
    page = await documents.runs(
        email, item_id, mine=mine, limit=limit, cursor=cursor, actions=action or ()
    )
    return page if can_mutate(request) else page.model_copy(update={"can_act": False})


@router.get("/action-runs/{run_id}", response_model=ActionRunResponse)
async def action_run(request: Request, item_id: str, run_id: str) -> ActionRunResponse:
    """Return one of the caller's runs."""
    documents, email = _documents(request)
    return await documents.run(email, item_id, run_id)


@router.get("/action-runs/{run_id}/fix", response_model=ActionFix)
async def fix_state(request: Request, item_id: str, run_id: str) -> ActionFix:
    """Say whether the caller asked for a fix of one of their failed runs."""
    documents, email = _documents(request)
    return await documents.fix_state(email, item_id, run_id)


@router.post("/action-runs/{run_id}/fix", response_model=ActionFix)
async def request_fix(
    request: Request, item_id: str, run_id: str, body: AgentFixRequest
) -> ActionFix:
    """Comment on one of the caller's failed runs. The owner decides who fixes it."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.request_fix(email, item_id, run_id, body)


@router.post("/actions/{name}/runs", response_model=ActionRunResponse)
async def run_action(
    request: Request,
    item_id: str,
    name: str,
    body: ActionRunRequest,
    deliverable_id: Annotated[str, Query(max_length=64)],
) -> ActionRunResponse:
    """Run an action. After a lost answer, repeat it with the same idempotency key."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.start_run(email, item_id, deliverable_id, name, body)


@router.post("/actions/{name}/uploads/{input_name}", response_model=ActionFileRef)
async def upload(
    request: Request,
    item_id: str,
    name: str,
    input_name: str,
    deliverable_id: Annotated[str, Query(max_length=64)],
    idempotency_key: Annotated[str, Query(min_length=1, max_length=128)],
    filename: Annotated[str, Query(min_length=1, max_length=240)],
    slot: Annotated[int, Query(ge=0, le=9)] = 0,
) -> ActionFileRef:
    """Hand over a file for an action that the caller is about to run."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    # The signature of the request to the owner covers the file, so it must be complete.
    content = bytearray()
    async for chunk in _within_limit(request):
        content += chunk
    return await documents.upload(
        email,
        item_id,
        deliverable_id=deliverable_id,
        action=name,
        input_name=input_name,
        idempotency_key=idempotency_key,
        filename=filename,
        slot=slot,
        mime_type=request.headers.get("content-type", "application/octet-stream"),
        content=bytes(content),
    )


@router.get(
    "/action-runs/{run_id}/files/{artifact_id}", response_class=Response, responses=FILE_RESPONSES
)
async def action_file(request: Request, item_id: str, run_id: str, artifact_id: str) -> Response:
    """Return a file that the caller gave to one of their runs."""
    documents, email = _documents(request)
    return ForeignFileResponse(await documents.run_file(email, item_id, run_id, artifact_id))


# --- Listening ---


@router.get("/audio", response_model=DocumentAudioContext)
async def audio(request: Request, item_id: str) -> DocumentAudioContext:
    """Say whether the caller can listen to the document, with the recordings there are."""
    documents, email = _documents(request)
    context = await documents.audio(email, item_id)
    return context if can_mutate(request) else context.model_copy(update={"can_generate": False})


@router.get("/audio/estimates", response_model=list[PodcastLengthEstimate])
async def audio_estimates(request: Request, item_id: str) -> list[PodcastLengthEstimate]:
    """Estimate how long a podcast about the document would be."""
    documents, email = _documents(request)
    return await documents.audio_estimates(email, item_id)


@router.post("/audio", response_model=AudioJobView)
async def record(request: Request, item_id: str, body: AudioJobCreate) -> AudioJobView:
    """Ask for a recording of the document. The owner's instance makes it."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.record(email, item_id, body)


@router.get("/audio/{job_id}", response_model=AudioJobView)
async def recording(request: Request, item_id: str, job_id: str) -> AudioJobView:
    """Return a recording of the document and how far it is."""
    documents, email = _documents(request)
    return await documents.recording(email, item_id, job_id)


@router.get(
    "/audio/{job_id}/parts/{artifact_id}", response_class=Response, responses=FILE_RESPONSES
)
async def recording_part(request: Request, item_id: str, job_id: str, artifact_id: str) -> Response:
    """Return the sound of one part of a recording."""
    documents, email = _documents(request)
    file = await documents.recording_part(email, item_id, job_id, artifact_id)
    return await playable(file, request.headers.get("range"))


# --- Chat ---


@router.get("/chat", response_model=DocumentChatState)
async def chat_state(request: Request, item_id: str) -> DocumentChatState:
    """Return the caller's own chat with a document that has one."""
    documents, email = _documents(request)
    state = await documents.chat(email, item_id)
    if can_mutate(request) or not state.available:
        return state
    return state.model_copy(update={"can_chat": False, "reason": "not_permitted"})


@router.post("/chat/messages", response_model=DocumentChatState)
async def send_chat_message(
    request: Request,
    item_id: str,
    body: DocumentChatMessageRequest,
    deliverable_id: Annotated[str, Query(max_length=64)],
) -> DocumentChatState:
    """Write to the document's agent. After a lost answer, repeat it with the same ID."""
    documents, email = _documents(request)
    forbid_mutation_for_viewer(request)
    return await documents.send_message(email, item_id, deliverable_id, body)


async def _within_limit(request: Request) -> AsyncIterator[bytes]:
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > MAX_UPLOAD_BYTES:
            raise FeedbackError(
                413,
                "file_too_large",
                f"A file for another Cognis can have {MAX_UPLOAD_BYTES // 1024**2} MB at most.",
            )
        yield chunk
