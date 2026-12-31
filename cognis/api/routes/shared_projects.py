"""Projects of other instances for the people here who take part in them (spec section 12).

The browser of a person here talks only to this instance. The list is answered from here; every
other request is passed on to the project's instance in the person's name, and what comes back
is checked before it is returned. Documents open below ``/api/v1/federation/items``. Not to be
confused with ``federated_projects.py``, whose routes other instances call.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel
from starlette.responses import Response

from cognis.api.common import require_current_user
from cognis.api.foreign_files import FILE_RESPONSES, FOREIGN_HEADERS, ForeignFileResponse
from cognis.core.federation.project_api import MAX_CURSOR_LENGTH
from cognis.core.federation.shared_projects import (
    SharedProjectChats,
    SharedProjectChatView,
    SharedProjectDetail,
    SharedProjectDocuments,
    SharedProjectList,
    SharedProjects,
    SharedProjectTasks,
    SharedProjectTaskView,
)
from cognis.core.federation.sharing import FederationSharing


def _not_kept(response: Response) -> None:
    """Let nobody between here and the reader keep an answer. Files say it themselves."""
    response.headers["Cache-Control"] = FOREIGN_HEADERS["Cache-Control"]


router = APIRouter(
    prefix="/api/v1/federation/projects",
    tags=["federation"],
    dependencies=[Depends(_not_kept)],
)

Cursor = Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)]


class ChatReadRequest(BaseModel):
    """How far the caller read a chat: the time of its last message when they saw it."""

    last_message_at: AwareDatetime


def _projects(request: Request) -> tuple[SharedProjects, str]:
    sharing: FederationSharing = request.app.state.federation_sharing
    return sharing.projects, require_current_user(request).email


@router.get("", response_model=SharedProjectList)
async def list_shared_projects(request: Request, cursor: Cursor = None) -> SharedProjectList:
    """List the projects of other instances that the caller accepted. Asks no other instance."""
    projects, email = _projects(request)
    return await projects.list_projects(email, cursor=cursor)


@router.get("/{project_id}", response_model=SharedProjectDetail)
async def get_shared_project(request: Request, project_id: str) -> SharedProjectDetail:
    """Return a project of another instance with its people and the agents for the caller."""
    projects, email = _projects(request)
    return await projects.detail(email, project_id)


@router.post("/{project_id}/leave", response_model=dict)
async def leave_shared_project(
    request: Request, project_id: str, make_private: bool = False
) -> dict[str, bool]:
    """Leave a project of another instance. Its owner is told.

    ``make_private`` first ends the sharing of the caller's own chats with its agents.
    """
    projects, email = _projects(request)
    await projects.leave(email, project_id, make_private=make_private)
    return {"ok": True}


@router.get("/{project_id}/picture", response_class=Response, responses=FILE_RESPONSES)
async def shared_project_picture(request: Request, project_id: str) -> Response:
    """Return the picture of a project."""
    projects, email = _projects(request)
    return ForeignFileResponse(await projects.picture(email, project_id), inline=True)


@router.get(
    "/{project_id}/agents/{agent_id}/picture", response_class=Response, responses=FILE_RESPONSES
)
async def shared_project_agent_picture(
    request: Request, project_id: str, agent_id: str
) -> Response:
    """Return the picture of an agent of a project."""
    projects, email = _projects(request)
    return ForeignFileResponse(
        await projects.picture(email, project_id, agent_id=agent_id), inline=True
    )


@router.get("/{project_id}/documents", response_model=SharedProjectDocuments)
async def list_shared_project_documents(
    request: Request, project_id: str, cursor: Cursor = None
) -> SharedProjectDocuments:
    """List the documents of a project."""
    projects, email = _projects(request)
    return await projects.documents(email, project_id, cursor=cursor)


@router.get("/{project_id}/chats", response_model=SharedProjectChats)
async def list_shared_project_chats(
    request: Request, project_id: str, cursor: Cursor = None
) -> SharedProjectChats:
    """List the shared chats of a project."""
    projects, email = _projects(request)
    return await projects.chats(email, project_id, cursor=cursor)


@router.get("/{project_id}/chats/{chat_id}", response_model=SharedProjectChatView)
async def get_shared_project_chat(
    request: Request, project_id: str, chat_id: str, before: Cursor = None
) -> SharedProjectChatView:
    """Return messages of a shared chat, the newest ones or those before ``before``."""
    projects, email = _projects(request)
    return await projects.chat(email, project_id, chat_id, before=before)


@router.post("/{project_id}/chats/{chat_id}/read", response_model=dict)
async def mark_shared_project_chat_read(
    request: Request, project_id: str, chat_id: str, body: ChatReadRequest
) -> dict[str, bool]:
    """Mark a shared chat as read for the caller. Personal state, which stays here."""
    projects, email = _projects(request)
    seen: datetime = body.last_message_at
    await projects.mark_read(email, project_id, chat_id, seen)
    return {"ok": True}


@router.get("/{project_id}/tasks", response_model=SharedProjectTasks)
async def list_shared_project_tasks(
    request: Request, project_id: str, cursor: Cursor = None
) -> SharedProjectTasks:
    """List the shared tasks of a project."""
    projects, email = _projects(request)
    return await projects.tasks(email, project_id, cursor=cursor)


@router.get("/{project_id}/tasks/{task_id}", response_model=SharedProjectTaskView)
async def get_shared_project_task(
    request: Request, project_id: str, task_id: str
) -> SharedProjectTaskView:
    """Return a shared task with its results."""
    projects, email = _projects(request)
    return await projects.task(email, project_id, task_id)
