"""Shared documents for people on other instances (docs/specs/08-federation.md, 10.1).

Other instances call these routes for one of their people. They mirror the routes of a
public comment link, with a grant in the place of the link: everything runs on the owner's
authority, for a reader who has what a person here with the same grant has. They take part in
the same discussions, and see only their own action runs and their own chat. Every request is
authorized again, so nothing that was answered before opens anything later.

Every route takes ``revision``, the ID of an older revision, instead of the current one. As for a
person here, an older definition shows the data of today, and running an action asks for the
revision that the reader saw.
"""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from cognis.api.artifact_responses import private_artifact_response
from cognis.api.federation import not_found, verified_request
from cognis.api.held_streams import HeldStreamResponse
from cognis.core.action_fixes import ActionFixes
from cognis.core.audio_context import document_audio_context
from cognis.core.audio_jobs import AudioJobService
from cognis.core.content_access import note_content_access, note_contents_access
from cognis.core.document_chat import DocumentChat
from cognis.core.evaluation_runtime import EvaluationError
from cognis.core.federation.document_api import (
    DOCUMENTS_PATH,
    FILE_LENGTH_HEADER,
    MAX_COMMENT_REQUEST_BYTES,
    MAX_RUN_REQUEST_BYTES,
    MAX_SHOWN_TEXT_BYTES,
    MAX_UPLOAD_BYTES,
    AudioEstimates,
    SharedRevision,
    SharedRevisions,
    SharedSource,
)
from cognis.core.federation.document_events import DocumentEvents
from cognis.core.federation.events import RESOURCE_ID_PATTERN
from cognis.core.federation.identity import FederatedHandle
from cognis.core.federation.instances import as_utc
from cognis.core.federation.profiles import public_name
from cognis.core.federation.projects import document_access, split_reference
from cognis.core.federation.service import FederationService
from cognis.core.federation.sharing import FederationSharing
from cognis.core.federation.wire import load_json_object
from cognis.core.feedback.primitives import Actor, FeedbackError, digest
from cognis.core.feedback.service import FeedbackService
from cognis.core.feedback.sources import SharedRow, SourceEvidence, document_ref
from cognis.core.item_notes import item_notes_shown
from cognis.core.public_document_audio import public_audio_request, visitors_recordings
from cognis.core.rich_actions import RichActions
from cognis.core.rich_custom import (
    CUSTOM_ASSET_HEADERS,
    CustomSourceUnavailable,
    document_custom_asset,
    document_custom_source,
)
from cognis.core.rich_data import data_service
from cognis.core.rich_details import rich_details
from cognis.core.speech_models import AudioJobCreate, AudioJobView
from cognis.models import feedback as dto
from cognis.models.document_chat import DocumentChatMessageRequest, DocumentChatState
from cognis.models.rich_actions import ActionRunRequest, ActionRunResponse, AgentFixRequest
from cognis.models.rich_custom import CustomSourceResponse
from cognis.models.rich_data import RichDefinitionResponse
from cognis.models.rich_quiz import outside_reader_payload
from cognis.store.content_liveness import artifact_row_is_live
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import Agent, DeliverableRow, User
from cognis.store.queries import get_artifact_record

# Between instances, so it is specified there and not in this instance's OpenAPI file.
router = APIRouter(prefix=f"{DOCUMENTS_PATH}/{{grant_id}}", include_in_schema=False)

_STANDALONE = dto.StandaloneFeedbackContext(kind="standalone")
_NOT_STORED = {"Cache-Control": "no-store"}
_MIME_TYPES = {
    "rich": "application/json",
    "markdown": "text/markdown",
    "html": "text/html",
    "pdf": "application/pdf",
}


@dataclass(frozen=True, slots=True)
class DocumentReader:
    """A person on another instance who may read this document now."""

    actor: Actor
    # The origin of their instance.
    instance: str
    owner_email: str
    # The older revision that they ask for. None is the current one.
    revision: str | None
    # The only trustworthy copy of what they sent.
    body: bytes

    def parse[T: BaseModel](self, model: type[T]) -> T:
        """Validate the request body, or refuse it without repeating what it said."""
        try:
            return model.model_validate(load_json_object(self.body))
        except (ValidationError, ValueError):
            raise FeedbackError(422, "invalid_request", "The request is not valid") from None


def document_reader(
    *needed: Literal["comment", "act"], max_body_bytes: int = 0
) -> Callable[[Request, str], Awaitable[DocumentReader]]:
    """Build a dependency that proves who asks and that they may use the document now.

    404 for everything the caller may not know about. 403 when they may read the document
    but not do this: they know it exists, and their instance should say what is missing.
    ``grant_id`` in the path is a grant for the document, or ``<grant>-<document>`` for one of
    a project that the caller takes part in.
    """
    verify = verified_request(max_body_bytes=max_body_bytes)

    async def read(
        request: Request,
        grant_id: str,
        revision: Annotated[str | None, Query(pattern=RESOURCE_ID_PATTERN)] = None,
    ) -> DocumentReader:
        caller = await verify(request)
        # ``verified_request`` refuses the instance itself as a subject.
        assert isinstance(caller.subject, FederatedHandle)
        if re.fullmatch(RESOURCE_ID_PATTERN, grant_id) is None:
            raise not_found()
        sharing: FederationSharing = request.app.state.federation_sharing
        shared_as, document = split_reference(grant_id)
        async with request.app.state.session_factory() as session:
            access = await document_access(
                session,
                await sharing.access.authorize(
                    session, caller.issuer, caller.subject.username, shared_as
                ),
                document,
            )
        if access is None:
            raise not_found()
        if not access.capabilities.issuperset(needed):
            raise FeedbackError(403, "feedback_forbidden", "The owner does not allow this")
        actor = Actor.federated(
            principal_id=access.principal_id,
            handle=str(access.handle),
            grant_id=grant_id,
        )
        if revision is not None:
            # Here for all routes, also for those that need only the document or a discussion.
            sources = _feedback(request).sources
            async with sources.factory() as session:
                await sources.shared_document(session, actor, revision)
        return DocumentReader(
            actor=actor,
            instance=caller.issuer,
            owner_email=access.owner_email,
            revision=revision,
            body=caller.body,
        )

    return read


Reader = Annotated[DocumentReader, Depends(document_reader())]
# Losing a permission also ends reading what it brought: discussions, runs and their files.
Commenter = Annotated[DocumentReader, Depends(document_reader("comment"))]
Runner = Annotated[DocumentReader, Depends(document_reader("act"))]
CommentAuthor = Annotated[
    DocumentReader,
    Depends(document_reader("comment", max_body_bytes=MAX_COMMENT_REQUEST_BYTES)),
]


Requester = Annotated[
    DocumentReader,
    Depends(document_reader("act", max_body_bytes=MAX_RUN_REQUEST_BYTES)),
]

ThreadChange = dto.ResolutionRequest | dto.ModerationRequest


def _feedback(request: Request) -> FeedbackService:
    feedback: FeedbackService = request.app.state.feedback
    return feedback


def _actions(request: Request) -> RichActions:
    actions: RichActions = request.app.state.rich_actions
    return actions


def _file(response: Response) -> Response:
    """Say how long a file is, so that the other side notices when it breaks off."""
    response.headers[FILE_LENGTH_HEADER] = response.headers["content-length"]
    return response


def _json(value: BaseModel) -> JSONResponse:
    return JSONResponse(value.model_dump(mode="json"), headers=_NOT_STORED)


async def _document(request: Request, reader: DocumentReader) -> SharedRow:
    sources = _feedback(request).sources
    async with sources.factory() as session:
        row = await sources.shared_document(session, reader.actor, reader.revision)
    note_content_access(
        "deliverable" if isinstance(row, DeliverableRow) else "artifact",
        document_ref(row),
        "public",
    )
    return row


async def _rich(request: Request, reader: DocumentReader) -> DeliverableRow:
    """Load the revision of a Rich document that the reader sees."""
    row = await _document(request, reader)
    if isinstance(row, DeliverableRow):
        await hydrate_deliverable_payload(row, request.app.state.artifact_store)
        if row.format == "rich" and isinstance(row.rich_payload, dict):
            return row
    raise not_found()


async def _evidence(request: Request, reader: DocumentReader) -> SourceEvidence:
    """Load the revision of a document of any kind that the reader sees."""
    sources = _feedback(request).sources
    _, source = await sources.shared_revision(reader.actor, reader.revision)
    evidence = await sources.load(reader.owner_email, source)
    ref = source.content_ref
    note_content_access("deliverable" if ref.startswith("dlv_") else "artifact", ref, "public")
    return evidence


# --- Reading ---


@router.get("/source")
async def source(request: Request, reader: Reader) -> JSONResponse:
    """Describe a revision, with its text or Rich payload if it is shown."""
    evidence = await _evidence(request, reader)
    assert isinstance(evidence.source, dto.DocumentSourceRef)
    ref = evidence.source.content_ref
    latest = evidence.revision
    if reader.revision is not None:
        sources = _feedback(request).sources
        async with sources.factory() as session:
            latest = (await sources.shared_document(session, reader.actor)).revision
    content = evidence.text
    if evidence.format == "html" and content is None:
        content = evidence.data.decode("utf-8", errors="replace")
    if content is not None and len(content.encode()) > MAX_SHOWN_TEXT_BYTES:
        content = None
    return _json(
        SharedSource(
            content_ref=ref,
            revision=evidence.revision or 1,
            latest_revision=latest or 1,
            is_latest=ref == evidence.latest_content_ref,
            format=evidence.format,
            mime_type=evidence.mime_type or _MIME_TYPES.get(evidence.format, "text/plain"),
            title=evidence.title or "",
            # The text of a Rich document is only what comments point into.
            content=None if evidence.rich_payload else content,
            rich_payload=outside_reader_payload(evidence.rich_payload)
            if evidence.rich_payload
            else None,
        )
    )


@router.get("/revisions")
async def revisions(request: Request, reader: Reader) -> JSONResponse:
    """List the revisions that the reader can open, the newest first."""
    found = await _feedback(request).sources.shared_revisions(reader.actor)
    async with request.app.state.session_factory() as session:
        made_by = {row.author_agent_id for row in found}
        agents = await session.scalars(select(Agent).where(Agent.agent_id.in_(made_by)))
        names = {agent.agent_id: agent.display_name or agent.name for agent in agents}
        emails = {row.author_email for row in found}
        people = await session.scalars(select(User).where(User.email.in_(emails)))
        # Never the email: people here are known to other instances by their public name.
        names |= {person.email: public_name(person) for person in people}

    return _json(
        SharedRevisions(
            items=[
                SharedRevision(
                    content_ref=document_ref(row),
                    revision=row.revision or 1,
                    title=row.title if isinstance(row, DeliverableRow) else row.filename,
                    author=names.get(row.author_agent_id or row.author_email or "") or None,
                    created_at=as_utc(row.created_at),
                    is_latest=row is found[0],
                )
                for row in found
            ]
        )
    )


@router.get("/definition")
async def definition(request: Request, reader: Reader) -> JSONResponse:
    """Return the definition of a Rich document."""
    head = await _rich(request, reader)
    assert head.rich_payload is not None
    return _json(
        RichDefinitionResponse(
            deliverable_id=head.deliverable_id,
            title=head.title or "",
            rich_payload=outside_reader_payload(head.rich_payload),
        )
    )


@router.get("/details")
async def details(request: Request, reader: Reader) -> JSONResponse:
    """Describe what a Rich document is made of, without access to any of it."""
    head = await _rich(request, reader)
    async with request.app.state.session_factory() as session:
        return _json(await rich_details(session, head, viewer_email=None))


@router.get("/data")
async def data(
    request: Request,
    reader: Reader,
    params: Annotated[str, Query(max_length=16384)] = "{}",
    page: Annotated[str | None, Query(max_length=64)] = None,
) -> JSONResponse:
    """Evaluate the live data of a Rich document for the given parameters."""
    try:
        supplied = load_json_object(params.encode())
    except ValueError:
        raise FeedbackError(422, "invalid_params", "Parameters must be a JSON object") from None
    head = await _rich(request, reader)
    try:
        evaluated = await data_service(request.app.state.session_factory).evaluate(
            head, supplied, page=page
        )
    except EvaluationError as exc:
        if str(exc) == "invalid_page":
            raise FeedbackError(422, "invalid_page", "Unknown document page") from exc
        raise FeedbackError(503, "evaluation_failed", "The data cannot be read now") from exc
    note_contents_access(
        "artifact", (item.artifact_id for item in evaluated.source_vector.values()), "public"
    )
    # A grant for the document alone never includes the private notes on its items.
    member = await _feedback(request).sources.member_identity(reader.actor, document_ref(head))
    federation: FederationService = request.app.state.federation
    assert federation.runtime is not None  # It just proved who asks.
    return _json(
        await item_notes_shown(
            request.app.state.session_factory,
            head,
            evaluated,
            member,
            outside=True,
            origin=federation.runtime.local.origin,
        )
    )


@router.get("/events")
async def events(request: Request, reader: Reader) -> Response:
    """Say when a document, its data or its discussions change, while the reader has it open.

    There is one stream for a document, about its current revision.
    """
    changes: DocumentEvents = request.app.state.federated_document_events
    ref = document_ref(await _document(request, reader))
    stream = await changes.open(reader.actor, reader.instance, ref)
    return HeldStreamResponse(stream, stream.parts(), stream.close)


@router.get("/custom-sources/{artifact_id}")
async def custom_source(request: Request, reader: Reader, artifact_id: str) -> JSONResponse:
    """Return the HTML of a custom block, if the document declares it."""
    head = await _rich(request, reader)
    state = request.app.state
    try:
        found = await document_custom_source(
            state.session_factory, state.artifact_store, head, artifact_id
        )
    except CustomSourceUnavailable:
        raise not_found() from None
    note_content_access("artifact", artifact_id, "public")
    return _json(CustomSourceResponse(artifact_id=artifact_id, source=found))


@router.get("/custom-assets/{artifact_id}")
async def custom_asset(request: Request, reader: Reader, artifact_id: str) -> Response:
    """Return an image or font of a custom block, if the document declares it."""
    head = await _rich(request, reader)
    state = request.app.state
    try:
        mime_type, content = await document_custom_asset(
            state.session_factory, state.artifact_store, head, artifact_id
        )
    except CustomSourceUnavailable:
        raise not_found() from None
    note_content_access("artifact", artifact_id, "public")
    return _file(Response(content, media_type=mime_type, headers=CUSTOM_ASSET_HEADERS))


@router.get("/media/{media_key}")
async def media(request: Request, reader: Reader, media_key: str, w: str | None = None) -> Response:
    """Return one image or file of a Rich document."""
    from cognis.api.routes.deliverables import _media_response

    head = await _rich(request, reader)
    return _file(await _media_response(request, head, media_key, cache_control="no-store", width=w))


@router.get("/map-tiles/{z}/{x}/{y}.png")
async def map_tile(request: Request, reader: Reader, z: int, x: int, y: int) -> Response:
    """Return a tile of the base map for a document with a map."""
    from cognis.api.routes.deliverables import _map_tile_response

    head = await _rich(request, reader)
    return await _map_tile_response(request, head, z, x, y, expires_at=int(time.time()))


@router.get("/source/bytes")
async def source_bytes(request: Request, reader: Reader) -> Response:
    """Return the bytes of an artifact."""
    evidence = await _evidence(request, reader)
    if evidence.mime_type is None:
        raise FeedbackError(422, "unsupported_format", "Download this document in a format")
    return _file(
        private_artifact_response(evidence.data, evidence.mime_type, evidence.title or "file")
    )


@router.get("/source/download")
async def source_download(
    request: Request,
    reader: Reader,
    format: Literal["original", "pdf", "html", "markdown"] = "original",
) -> Response:
    """Return an artifact, or a deliverable exported as PDF, HTML or Markdown."""
    from cognis.api.routes.deliverables import (
        _cached_pdf,
        _for_link_reader,
        _single_html_response,
    )

    if format == "original":
        return await source_bytes(request, reader)
    evidence = await _evidence(request, reader)
    assert isinstance(evidence.source, dto.DocumentSourceRef)
    ref = evidence.source.content_ref
    if not ref.startswith("dlv_"):
        raise FeedbackError(422, "unsupported_format", "Download the original file")
    async with request.app.state.session_factory() as session:
        row = await session.get(DeliverableRow, ref)
    if row is None:
        raise not_found()
    await hydrate_deliverable_payload(row, request.app.state.artifact_store)
    if format == "html":
        shown = _for_link_reader(row)
        return _file(await _single_html_response(request, shown, cache_control="no-store"))
    if format == "pdf":
        content = await _cached_pdf(request, row, access_scope="federated")
        return _file(private_artifact_response(content, "application/pdf", "document.pdf"))
    markdown = (row.content or "").encode()
    return _file(private_artifact_response(markdown, "text/markdown", "document.md"))


@router.get("/sources/resolve")
async def resolve(request: Request, reader: Reader) -> JSONResponse:
    """Describe the current revision for comments, with a token that binds them to it."""
    sources = _feedback(request).sources
    _, current = await sources.shared_revision(reader.actor, reader.revision)
    resolved = await sources.resolve(
        reader.actor, dto.ResolveSourceRequest(source=current, context=_STANDALONE)
    )
    return _json(resolved.model_copy(update={"lineage_id": None}))


@router.get("/sources/text")
async def text(
    request: Request,
    reader: Reader,
    content_ref: str,
    scope: Annotated[str, Query(max_length=6000)],
    start: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> JSONResponse:
    """Return the text that a comment can point into."""
    try:
        wanted = dto.ScopedTextRequest.model_validate(
            {
                "source": {"kind": "document", "content_ref": content_ref},
                "context": {"kind": "standalone"},
                "scope": load_json_object(scope.encode()),
                "start": start,
                **({} if limit is None else {"limit": limit}),
            }
        )
    except (ValidationError, ValueError):
        raise FeedbackError(422, "invalid_request", "The request is not valid") from None
    return _json(await _feedback(request).sources.scoped_text(reader.actor, wanted))


# --- Comments ---


@router.get("/threads")
async def threads(
    request: Request,
    reader: Commenter,
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> JSONResponse:
    """List the discussions about the document, also those about older revisions."""
    feedback = _feedback(request)
    subject_id, _ = await feedback.sources.shared_revision(reader.actor, reader.revision)
    return _json(await feedback.threads.list(reader.actor, subject_id, cursor=cursor, limit=limit))


@router.get("/threads/{thread_id}")
async def thread(request: Request, reader: Commenter, thread_id: str) -> JSONResponse:
    """Return one discussion."""
    return _json(await _feedback(request).threads.thread(reader.actor, thread_id))


@router.post("/threads")
async def create_thread(request: Request, reader: CommentAuthor) -> JSONResponse:
    """Start a discussion. Repeating a creation key changes nothing."""
    wanted = reader.parse(dto.PublicThreadCreateRequest)
    feedback = _feedback(request)
    await feedback.public.rate(reader.actor, "comment", 60)
    return _json(
        await feedback.threads.create(
            reader.actor,
            dto.ThreadCreateRequest(
                creation_key=wanted.creation_key,
                context=_STANDALONE,
                anchor=wanted.anchor,
                body=wanted.body,
            ),
        )
    )


@router.post("/threads/{thread_id}/entries")
async def reply(request: Request, reader: CommentAuthor, thread_id: str) -> JSONResponse:
    """Reply in a discussion."""
    wanted = reader.parse(dto.PublicEntryCreateRequest)
    feedback = _feedback(request)
    await feedback.public.rate(reader.actor, "comment", 60)
    return _json(
        await feedback.threads.reply(
            reader.actor,
            thread_id,
            dto.EntryCreateRequest(**wanted.model_dump(), context=_STANDALONE),
        )
    )


@router.put("/entries/{entry_id}")
async def edit(request: Request, reader: CommentAuthor, entry_id: str) -> JSONResponse:
    """Change something that the reader wrote."""
    wanted = reader.parse(dto.PublicEntryEditRequest)
    feedback = _feedback(request)
    await feedback.public.rate(reader.actor, "comment", 60)
    return _json(
        await feedback.threads.edit(
            reader.actor, entry_id, dto.EntryEditRequest(**wanted.model_dump())
        )
    )


async def _change_thread(
    request: Request, reader: DocumentReader, thread_id: str, change: ThreadChange
) -> JSONResponse:
    feedback = _feedback(request)
    await feedback.public.rate(reader.actor, "comment", 60)
    return _json(await feedback.threads.change_thread(reader.actor, thread_id, change))


@router.post("/threads/{thread_id}/resolution")
async def resolution(request: Request, reader: CommentAuthor, thread_id: str) -> JSONResponse:
    """Resolve or reopen a discussion that the reader started."""
    return await _change_thread(request, reader, thread_id, reader.parse(dto.ResolutionRequest))


@router.post("/threads/{thread_id}/moderation")
async def moderation(request: Request, reader: CommentAuthor, thread_id: str) -> JSONResponse:
    """Remove a discussion that the reader started. Only the owner can do more."""
    return await _change_thread(request, reader, thread_id, reader.parse(dto.ModerationRequest))


# --- Actions ---


def _run(run: ActionRunResponse, reader: DocumentReader) -> ActionRunResponse:
    """Return a run without IDs of what the owner's instance did for it."""
    return run.model_copy(
        update={
            "triggered_by": reader.actor.label,
            "task_id": None,
            "submission_id": None,
            "conversation_id": None,
        }
    )


@router.post("/actions/{name}/runs")
async def run_action(
    request: Request,
    reader: Requester,
    name: str,
    deliverable_id: str,
) -> JSONResponse:
    """Run an action of the document. Repeating an idempotency key returns the same run."""
    wanted = reader.parse(ActionRunRequest)
    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    run = await _actions(request).run(reader.actor, subject_id, deliverable_id, name, wanted)
    return _json(_run(run, reader))


@router.get("/action-runs")
async def action_runs(
    request: Request,
    reader: Runner,
    mine: bool = False,
    limit: Annotated[int | None, Query(ge=1, le=50)] = None,
    cursor: Annotated[str | None, Query(max_length=128)] = None,
    action: Annotated[list[str] | None, Query(max_length=128)] = None,
) -> JSONResponse:
    """List the reader's own runs."""
    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    page = await _actions(request).list(
        reader.actor, subject_id, mine=mine, limit=limit, cursor=cursor, action_names=action or ()
    )
    return _json(page.model_copy(update={"items": [_run(run, reader) for run in page.items]}))


@router.get("/action-runs/{run_id}")
async def action_run(request: Request, reader: Runner, run_id: str) -> JSONResponse:
    """Return one of the reader's own runs."""
    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    return _json(_run(await _actions(request).get(reader.actor, subject_id, run_id), reader))


@router.get("/action-runs/{run_id}/fix")
async def fix_state(request: Request, reader: Runner, run_id: str) -> JSONResponse:
    """Say whether the reader asked for a fix of one of their own failed runs."""
    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    return _json(await ActionFixes(_actions(request)).state(reader.actor, subject_id, run_id))


@router.post("/action-runs/{run_id}/fix")
async def request_fix(
    request: Request,
    reader: Annotated[
        DocumentReader,
        Depends(document_reader("act", "comment", max_body_bytes=MAX_COMMENT_REQUEST_BYTES)),
    ],
    run_id: str,
) -> JSONResponse:
    """Comment on one of the reader's own failed runs. The owner decides who fixes it."""
    wanted = reader.parse(AgentFixRequest)
    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    fixes = ActionFixes(_actions(request))
    return _json(await fixes.request(reader.actor, subject_id, run_id, wanted.body))


@router.post("/actions/{name}/uploads/{input_name}")
async def upload(
    request: Request,
    reader: Annotated[
        DocumentReader,
        Depends(document_reader("act", max_body_bytes=MAX_UPLOAD_BYTES)),
    ],
    name: str,
    input_name: str,
    deliverable_id: str,
    idempotency_key: Annotated[str, Query(min_length=1, max_length=128)],
    filename: Annotated[str, Query(min_length=1, max_length=240)],
    slot: Annotated[int, Query(ge=0, le=9)] = 0,
) -> JSONResponse:
    """Take a file for an action that the reader is about to run."""

    async def chunks() -> AsyncIterator[bytes]:
        yield reader.body

    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    return _json(
        await _actions(request).upload(
            reader.actor,
            subject_id,
            deliverable_id,
            name,
            input_name,
            idempotency_key,
            filename,
            request.headers.get("content-type", "application/octet-stream"),
            len(reader.body),
            chunks(),
            slot,
        )
    )


@router.get("/action-runs/{run_id}/files/{artifact_id}")
async def action_file(request: Request, reader: Runner, run_id: str, artifact_id: str) -> Response:
    """Return a file of one of the reader's own runs."""
    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    file, content = await _actions(request).file_content(
        reader.actor, subject_id, run_id, artifact_id
    )
    return _file(private_artifact_response(content, file.mime_type, file.filename))


# --- Listening ---
#
# As for guests with a comment link, the owner's instance makes a recording on the owner's
# account, and everybody from outside who listens to this revision hears the same few
# recordings. What people here made for themselves stays theirs.


async def _heard(request: Request, reader: DocumentReader) -> tuple[AudioJobService, str]:
    """Return the audio service and the revision that the reader listens to."""
    _, source = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    return request.app.state.audio_jobs, source.content_ref


def _recording(job: AudioJobView) -> AudioJobView:
    """Leave out addresses that work without asking whether the reader still has access."""
    parts = [part.model_copy(update={"audio_url": ""}) for part in job.parts]
    return job.model_copy(update={"parts": parts, "script_url": None, "script_artifact_id": None})


@router.get("/audio")
async def audio(request: Request, reader: Reader) -> JSONResponse:
    """Say whether the current revision can be listened to, with the recordings there are."""
    service, ref = await _heard(request, reader)
    context = await document_audio_context(service, reader.owner_email, ref, can_mutate=True)
    shared = await visitors_recordings(service, reader.owner_email, ref)
    jobs = [_recording(job) for job in shared]
    # Somebody else may be waiting for the same recording.
    return _json(context.model_copy(update={"can_cancel": False, "jobs": jobs}))


@router.get("/audio/estimates")
async def audio_estimates(request: Request, reader: Reader) -> JSONResponse:
    """Estimate how long a podcast about the current revision takes."""
    service, ref = await _heard(request, reader)
    try:
        lengths = await service.estimates(reader.owner_email, ref)
    except ValueError as exc:
        raise FeedbackError(422, "invalid_source", "This document cannot be read out") from exc
    return _json(AudioEstimates(items=lengths))


@router.post("/audio")
async def record(
    request: Request,
    reader: Annotated[
        DocumentReader, Depends(document_reader(max_body_bytes=MAX_COMMENT_REQUEST_BYTES))
    ],
) -> JSONResponse:
    """Make a recording of the current revision, or return the one that there is."""
    wanted = reader.parse(AudioJobCreate)
    evidence = await _evidence(request, reader)
    assert isinstance(evidence.source, dto.DocumentSourceRef)
    await _feedback(request).public.rate(reader.actor, "audio", 6)
    service: AudioJobService = request.app.state.audio_jobs
    try:
        admitted = public_audio_request(
            evidence.source.content_ref, evidence.content_digest, wanted
        )
        job = await service.create(reader.owner_email, admitted)
    except ValueError as exc:
        raise FeedbackError(
            409, "invalid_audio_options", "This recording cannot be made now"
        ) from exc
    return _json(_recording(job))


async def _job(request: Request, reader: DocumentReader, job_id: str) -> AudioJobView:
    service, ref = await _heard(request, reader)
    for job in await visitors_recordings(service, reader.owner_email, ref):
        if job.job_id == job_id:
            return job
    raise not_found()


@router.get("/audio/{job_id}")
async def recording(request: Request, reader: Reader, job_id: str) -> JSONResponse:
    """Return a recording of the current revision."""
    return _json(_recording(await _job(request, reader, job_id)))


@router.get("/audio/{job_id}/parts/{artifact_id}")
async def recording_part(
    request: Request, reader: Reader, job_id: str, artifact_id: str
) -> Response:
    """Return the sound of one part of a recording."""
    job = await _job(request, reader, job_id)
    if artifact_id not in {part.artifact_id for part in job.parts}:
        raise not_found()
    async with request.app.state.session_factory() as session:
        row = await get_artifact_record(session, artifact_id)
    if row is None or not artifact_row_is_live(row):
        raise not_found()
    store = request.app.state.artifact_store
    content, _ = await store.async_load(row.namespace, row.object_id, row.filename)
    return _file(private_artifact_response(content, row.mime_type, "recording"))


# --- Chat ---


def _chat(state: DocumentChatState) -> JSONResponse:
    """Return the reader's own chat without IDs of what the owner's instance keeps for it."""
    items = [item.model_copy(update={"id": digest(item.id.encode())[:32]}) for item in state.items]
    return _json(
        state.model_copy(update={"items": items, "conversation_id": None, "agent_avatar_url": None})
    )


@router.get("/chat")
async def chat_state(request: Request, reader: Reader) -> JSONResponse:
    """Describe the document's chat. Who may run the actions of the document may use it."""
    chat: DocumentChat = request.app.state.document_chat
    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    return _chat(await chat.state(reader.actor, subject_id))


@router.post("/chat/messages")
async def send_chat_message(
    request: Request, reader: Requester, deliverable_id: str
) -> JSONResponse:
    """Take a message to the chat's agent. Repeating a message ID starts nothing again."""
    wanted = reader.parse(DocumentChatMessageRequest)
    chat: DocumentChat = request.app.state.document_chat
    subject_id, _ = await _feedback(request).sources.shared_revision(reader.actor, reader.revision)
    return _chat(await chat.send(reader.actor, subject_id, deliverable_id, wanted))
