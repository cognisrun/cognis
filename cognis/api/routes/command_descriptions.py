"""Thin HTTP adapters for generated command descriptions (``core/command_descriptions.py``)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from cognis.api.common import api_exception, forbid_mutation_for_viewer, require_current_user
from cognis.core.command_descriptions import CommandDescriptionError, CommandDescriptionService

router = APIRouter(prefix="/api/v1/command-descriptions", tags=["command-descriptions"])

ScopeId = Annotated[str | None, Field(default=None, max_length=512)]


class CommandDescriptionRequest(BaseModel):
    """One shell call and the view it is shown in: its conversation, session or task step."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: ScopeId
    session_id: ScopeId
    step_run_id: ScopeId
    call_id: str = Field(min_length=1, max_length=512)
    command: str = Field(min_length=1, max_length=20_000)


class CommandDescription(BaseModel):
    """The stored description of one call."""

    call_id: str
    description: str


class CommandDescriptionList(BaseModel):
    """Stored descriptions of one conversation by call ID."""

    conversation_id: str
    descriptions: dict[str, str]


def _service(request: Request) -> CommandDescriptionService:
    service: CommandDescriptionService = request.app.state.command_descriptions
    return service


@router.get("", response_model=CommandDescriptionList)
async def list_command_descriptions(
    request: Request,
    conversation_id: str | None = Query(default=None, max_length=512),
    session_id: str | None = Query(default=None, max_length=512),
    step_run_id: str | None = Query(default=None, max_length=512),
) -> CommandDescriptionList:
    """Return what was generated for the calls of one conversation."""
    user = require_current_user(request)
    try:
        conversation, found = await _service(request).list(
            user_email=user.email,
            conversation_id=conversation_id,
            session_id=session_id,
            step_run_id=step_run_id,
        )
    except CommandDescriptionError as exc:
        raise api_exception(exc.status, exc.code, exc.message) from exc
    return CommandDescriptionList(conversation_id=conversation, descriptions=found)


@router.post("", response_model=CommandDescription)
async def describe_command(
    request: Request, payload: CommandDescriptionRequest
) -> CommandDescription:
    """Describe one command; a repeated request returns the stored description."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    try:
        description = await _service(request).describe(
            user_email=user.email,
            call_id=payload.call_id,
            command=payload.command,
            conversation_id=payload.conversation_id,
            session_id=payload.session_id,
            step_run_id=payload.step_run_id,
        )
    except CommandDescriptionError as exc:
        raise api_exception(exc.status, exc.code, exc.message) from exc
    return CommandDescription(call_id=payload.call_id, description=description)
