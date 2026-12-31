"""Managed chats for people on other instances (docs/specs/08-federation.md, 9.2).

Other instances call these routes for one of their people. The chat runs here like one with a
person here, and :class:`cognis.channels.app_contact.AppContactService` decides about both.
Every refusal that depends on who asks is the 404 of a chat that does not exist.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError

from cognis.api.artifact_responses import private_artifact_response
from cognis.api.chat_v2.participant_activity import participant_tool_activity
from cognis.api.common import api_exception
from cognis.api.federation import not_found, verified_request
from cognis.channels.app_contact import AppContactService
from cognis.core.federation.channel_api import (
    CHANNELS_PATH,
    MAX_REPLY_BYTES,
    ChannelActivity,
    ChannelReceipt,
    ChannelReply,
)
from cognis.core.federation.channels import RemoteChannels
from cognis.core.federation.document_api import FILE_LENGTH_HEADER
from cognis.core.federation.events import RESOURCE_ID_PATTERN
from cognis.core.federation.identity import FederatedHandle, origin_authority
from cognis.core.federation.sharing import FederationSharing
from cognis.core.federation.tokens import VerifiedRequest
from cognis.core.federation.wire import load_json_object
from cognis.logging import get_logger
from cognis.tools.executor.definitions import (
    WEB_FETCH_TOOL,
    WEB_SEARCH_TOOL,
    executor_tool_definitions,
)

# Between instances, so it is specified there and not in this instance's OpenAPI file.
router = APIRouter(prefix=f"{CHANNELS_PATH}/{{channel_id}}", include_in_schema=False)
logger = get_logger(__name__)

_NOT_STORED = {"Cache-Control": "no-store"}
_OTHER_TOOL = "tool"
_RUNNING = frozenset({"pending", "running", "waiting"})


@dataclass(frozen=True, slots=True)
class Participant:
    """Who asks. Whether they take part in the chat is for the service to decide."""

    address: str
    # The only trustworthy copy of what they sent.
    body: bytes


def participant(max_body_bytes: int = 0) -> Callable[[Request, str], Awaitable[Participant]]:
    """Build a dependency that proves who asks."""
    verify = verified_request(max_body_bytes=max_body_bytes)

    async def read(request: Request, channel_id: str) -> Participant:
        caller: VerifiedRequest = await verify(request)
        # ``verified_request`` refuses the instance itself as a subject.
        assert isinstance(caller.subject, FederatedHandle)
        if re.fullmatch(RESOURCE_ID_PATTERN, channel_id) is None:
            raise not_found()
        address = FederatedHandle(caller.subject.username, origin_authority(caller.issuer))
        return Participant(str(address), caller.body)

    return read


Reader = Annotated[Participant, Depends(participant())]
Writer = Annotated[Participant, Depends(participant(MAX_REPLY_BYTES))]


def _service(request: Request) -> AppContactService:
    service: AppContactService = request.app.state.app_contact_service
    return service


def _channels(request: Request) -> RemoteChannels:
    sharing: FederationSharing = request.app.state.federation_sharing
    return sharing.channels


async def _call[T](operation: Awaitable[T]) -> T:
    """Refuse like the routes for people here, but without naming what is missing."""
    try:
        return await operation
    except LookupError:
        raise not_found() from None


def _json(value: BaseModel) -> JSONResponse:
    return JSONResponse(value.model_dump(mode="json"), headers=_NOT_STORED)


def _file(response: Response) -> Response:
    response.headers[FILE_LENGTH_HEADER] = response.headers["content-length"]
    return response


@router.get("")
async def view(request: Request, channel_id: str, reader: Reader) -> JSONResponse:
    """Return the chat as this person sees it now."""
    shown = await _call(_service(request).view(channel_id, reader.address))
    activity = await _activity(request, channel_id, reader) if shown.working else []
    return _json(await _call(_channels(request).describe(shown, activity)))


async def _activity(
    request: Request, channel_id: str, reader: Participant
) -> list[ChannelActivity]:
    """Say what kind of tools the running turn uses.

    The name of a tool that the owner connected can tell what they have, so only names that
    every Cognis knows leave this instance.
    """
    exchange = await _service(request).live_exchange(channel_id, reader.address)
    if exchange is None:
        return []
    try:
        calls = await participant_tool_activity(
            request.app, owner_email=exchange.owner_email, conversation_id=exchange.conversation_id
        )
    except Exception:
        # It only decorates the messages, so its event-store read never hides them.
        logger.warning(
            "Activity of a chat with another instance unavailable",
            extra={"extra_data": {"binding_id": channel_id}},
            exc_info=True,
        )
        return []
    known = {
        tool.name for tool in (*executor_tool_definitions(), WEB_FETCH_TOOL, WEB_SEARCH_TOOL)
    } | {
        tool.name
        for tool in request.app.state.tool_registry.list_tools()
        if tool.source.type == "builtin"
    }
    return [
        ChannelActivity(
            name=call.tool_name if call.tool_name in known else _OTHER_TOOL,
            status="failed"
            if call.is_error
            else "running"
            if call.status in _RUNNING
            else "complete",
            started_at=call.created_at,
            duration_ms=call.duration_ms,
        )
        for call in calls
    ]


@router.post("/replies")
async def reply(request: Request, channel_id: str, writer: Writer) -> JSONResponse:
    """Hand a reply to the agent. Repeating it with the same key changes nothing."""
    try:
        wanted = ChannelReply.model_validate(load_json_object(writer.body))
    except (ValidationError, ValueError):
        raise api_exception(422, "invalid_request", "The request is not valid") from None
    if not wanted.content.strip():
        raise api_exception(422, "invalid_request", "The reply is empty")
    try:
        await _call(
            _service(request).reply(
                channel_id, writer.address, wanted.content, wanted.client_message_id
            )
        )
    except ValueError:
        # Its text could come from the turn, which is not for the participant.
        raise api_exception(
            409, "contact_unavailable", "This conversation takes no replies any more"
        ) from None
    return _json(ChannelReceipt(status="accepted"))


@router.post("/end")
async def end(request: Request, channel_id: str, reader: Reader) -> JSONResponse:
    """End the chat, also for reading. Repeatable."""
    await _call(_service(request).end_remotely(channel_id, reader.address))
    return _json(ChannelReceipt(status="ended"))


@router.delete("/queued/{message_id}")
async def withdraw(
    request: Request, channel_id: str, message_id: str, reader: Reader
) -> JSONResponse:
    """Delete a reply that still waits for the running turn."""
    try:
        await _call(_service(request).withdraw_queued(channel_id, reader.address, message_id))
    except ValueError:
        raise api_exception(409, "conflict", "The agent already received this message") from None
    return _json(ChannelReceipt(status="deleted"))


@router.get("/messages/{message_id}/attachments/{attachment_id}")
async def attachment(
    request: Request, channel_id: str, message_id: str, attachment_id: str, reader: Reader
) -> Response:
    """Return a file that was sent with a message."""
    artifact = await _channels(request).attachment(
        reader.address, channel_id, message_id, attachment_id
    )
    if artifact is None:
        raise not_found()
    try:
        content, mime_type = await request.app.state.artifact_store.async_load(
            artifact.namespace, artifact.object_id, artifact.filename
        )
    except FileNotFoundError:
        raise not_found() from None
    return _file(private_artifact_response(content, mime_type, artifact.filename))


@router.get("/avatar")
async def avatar(request: Request, channel_id: str, reader: Reader) -> Response:
    """Return the picture of the agent."""
    picture = await _channels(request).agent_picture(reader.address, channel_id)
    if picture is None:
        raise not_found()
    return _file(Response(picture, media_type="image/webp", headers=_NOT_STORED))
