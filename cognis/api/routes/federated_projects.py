"""Projects for members on other instances (docs/specs/08-federation.md, section 12).

Other instances call these routes for one of their people. Every refusal that depends on who
asks is the 404 of something that does not exist: a project, chat, task or document of somebody
else, a private one and an unknown one look the same. Documents are read, commented and used
below ``DOCUMENTS_PATH``.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from cognis.api.common import api_exception
from cognis.api.federation import not_found, verified_request
from cognis.api.held_streams import HeldStreamResponse
from cognis.core.federation.document_api import FILE_LENGTH_HEADER
from cognis.core.federation.events import RESOURCE_ID_PATTERN
from cognis.core.federation.identity import FederatedHandle, InstanceOrigin
from cognis.core.federation.project_api import (
    MAX_CURSOR_LENGTH,
    PROJECTS_PATH,
    OwnChatsVisibility,
    ProjectLeave,
)
from cognis.core.federation.project_events import ProjectEvents
from cognis.core.federation.project_reads import InvalidCursorError, ProjectReads
from cognis.core.federation.sharing import FederationSharing
from cognis.core.federation.tokens import VerifiedRequest
from cognis.core.federation.wire import load_json_object

# Between instances, so it is specified there and not in this instance's OpenAPI file.
router = APIRouter(prefix=f"{PROJECTS_PATH}/{{grant_id}}", include_in_schema=False)

_MAX_CHOICE_BYTES = 32 * 1024
_NOT_STORED = {"Cache-Control": "no-store"}

Member = tuple[InstanceOrigin, str, str]
Cursor = Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)]


async def _member(
    grant_id: str, caller: Annotated[VerifiedRequest, Depends(verified_request())]
) -> Member:
    """Prove who asks. What they may read is for :class:`ProjectReads` to decide."""
    # ``verified_request`` refuses the instance itself as a subject.
    assert isinstance(caller.subject, FederatedHandle)
    if re.fullmatch(RESOURCE_ID_PATTERN, grant_id) is None:
        raise not_found()
    return caller.issuer, caller.subject.username, grant_id


Reader = Annotated[Member, Depends(_member)]


def _reads(request: Request) -> ProjectReads:
    sharing: FederationSharing = request.app.state.federation_sharing
    return sharing.project_reads


async def _json[T: BaseModel](answer: Awaitable[T | None]) -> JSONResponse:
    try:
        value = await answer
    except InvalidCursorError:
        raise api_exception(422, "invalid_request", "The cursor is not valid") from None
    if value is None:
        raise not_found()
    return JSONResponse(value.model_dump(mode="json"), headers=_NOT_STORED)


def _webp(content: bytes | None) -> Response:
    if content is None:
        raise not_found()
    return Response(
        content,
        media_type="image/webp",
        headers={**_NOT_STORED, FILE_LENGTH_HEADER: str(len(content))},
    )


@router.get("")
async def overview(request: Request, reader: Reader) -> JSONResponse:
    """Describe the project, who is in it, and the agents that the person may use."""
    return await _json(_reads(request).overview(*reader))


@router.get("/picture")
async def picture(request: Request, reader: Reader) -> Response:
    """Return the picture of the project."""
    return _webp(await _reads(request).picture(*reader))


@router.get("/agents/{agent_id}/picture")
async def agent_picture(request: Request, reader: Reader, agent_id: str) -> Response:
    """Return the picture of an agent that the person may use in the project."""
    return _webp(await _reads(request).agent_picture(*reader, agent_id))


@router.get("/events")
async def events(request: Request, reader: Reader) -> Response:
    """Say which parts of the project change, while the person has it open."""
    changes: ProjectEvents = request.app.state.federated_project_events
    stream = await changes.open(*reader)
    if stream is None:
        raise not_found()
    return HeldStreamResponse(stream, stream.parts(), stream.close)


@router.get("/documents")
async def documents(request: Request, reader: Reader, cursor: Cursor = None) -> JSONResponse:
    """List the documents of the project."""
    return await _json(_reads(request).documents(*reader, cursor))


@router.get("/documents/{document_id}")
async def document(request: Request, reader: Reader, document_id: str) -> JSONResponse:
    """Describe one document."""
    return await _json(_reads(request).document(*reader, document_id))


@router.get("/chats")
async def chats(request: Request, reader: Reader, cursor: Cursor = None) -> JSONResponse:
    """List the chats that are shared with the project."""
    return await _json(_reads(request).chats(*reader, cursor))


@router.get("/chats/{chat_id}")
async def chat(
    request: Request, reader: Reader, chat_id: str, before: Cursor = None
) -> JSONResponse:
    """Return messages of a shared chat, the newest ones or those before a place."""
    return await _json(_reads(request).chat(*reader, chat_id, before))


Choice = Annotated[VerifiedRequest, Depends(verified_request(max_body_bytes=_MAX_CHOICE_BYTES))]


def _choice[T: BaseModel](model: type[T], caller: VerifiedRequest) -> T:
    try:
        return model.model_validate(load_json_object(caller.body))
    except ValueError:
        raise api_exception(422, "invalid_request", "The choice is not valid") from None


@router.put("/own-chats/visibility")
async def show_chats(request: Request, grant_id: str, caller: Choice) -> JSONResponse:
    """Change who in the project sees chats that the caller has with its agents."""
    reader = await _member(grant_id, caller)
    return await _json(_reads(request).show_chats(*reader, _choice(OwnChatsVisibility, caller)))


@router.post("/leave")
async def leave(request: Request, grant_id: str, caller: Choice) -> JSONResponse:
    """End the caller's access and hide their chats from the project. Repeatable."""
    reader = await _member(grant_id, caller)
    return await _json(_reads(request).leave(*reader, _choice(ProjectLeave, caller)))


@router.get("/tasks")
async def tasks(request: Request, reader: Reader, cursor: Cursor = None) -> JSONResponse:
    """List the tasks that are shared with the project."""
    return await _json(_reads(request).tasks(*reader, cursor))


@router.get("/tasks/{task_id}")
async def task(request: Request, reader: Reader, task_id: str) -> JSONResponse:
    """Return a shared task with its results."""
    return await _json(_reads(request).task(*reader, task_id))
