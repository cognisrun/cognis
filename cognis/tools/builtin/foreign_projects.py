"""Projects of other instances in the project tools (docs/specs/08-federation.md, section 12).

``list_projects`` names them with the ID of the share, ``fit_...``, and the project tools take
that ID. A chat or task in one is ``<project>-<chat>`` or ``<project>-<task>``, a document is
``fed_<project>-<document>``. Everything is asked for in the person's name when a tool needs
it, and comes back cleaned. Like every tool result it is untrusted.

Here the tools need an agent that is assigned to the active project. No agent of this instance
can be assigned to a project of another one, so there the person's own agents read for them,
where their other personal tools work as well.
"""

from __future__ import annotations

import json
from typing import Any, Final, Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.shared_documents import split_item
from cognis.core.federation.shared_projects import (
    SharedProject,
    SharedProjectChat,
    SharedProjectDocument,
    SharedProjectFile,
    SharedProjects,
    SharedProjectTask,
    is_shared_project,
)
from cognis.core.feedback.primitives import FeedbackError
from cognis.models.tool import ToolResult
from cognis.runtime_context import RuntimeAccessContext, current_runtime_access_context
from cognis.tools.builtin.personal import acting_person

MAX_CONTENT_LENGTH: Final = 32_000
_SHORT_CONTENT_LENGTH: Final = 4_000
# Every chat that is searched is a request to the other instance.
_SEARCHED_CHATS: Final = 10
_SNIPPET_LENGTH: Final = 200


class ForeignProjects:
    """Answers the project tools for projects of other instances."""

    def __init__(
        self,
        projects: SharedProjects,
        session_factory: async_sessionmaker[AsyncSession],
        access: RuntimeAccessContext | None = None,
    ) -> None:
        """``projects`` asks the other instances.

        ``access`` says who runs, for tools that the agent loop answers itself. Handlers of
        the router have it in their context.
        """
        self._projects = projects
        self._session_factory = session_factory
        self._access = access

    async def _person(self) -> str:
        return await acting_person(
            self._session_factory, self._access or current_runtime_access_context.get()
        )

    async def list_projects(self, *, query: str, status: str) -> list[dict[str, Any]]:
        """List them next to the projects here. Asks no other instance."""
        if status != "active":
            return []
        try:
            email = await self._person()
        except ValueError:
            # Somebody else's agent, or work for somebody else: they do not see these.
            return []
        return [_project(item) for item in await self._projects.every_project(email, query=query)]

    async def get_project(self, project_id: str) -> dict[str, Any]:
        """Return the project, who is in it, and the agents that the person may use."""
        detail = await self._projects.detail(await self._person(), project_id)
        return {
            **_project(detail),
            "description": detail.description,
            "people": [person.model_dump() for person in detail.people],
            # ``agent_id`` starts a conversation with agent_conversation_create.
            "agents": [
                {
                    "agent_id": agent.agent_id,
                    "name": agent.name,
                    "description": agent.description,
                    "owner": agent.owner.model_dump(exclude={"role"}),
                }
                for agent in detail.agents
            ],
        }

    async def list_people(self, project_id: str) -> list[dict[str, Any]]:
        """Return who is in the project, by name and handle."""
        detail = await self._projects.detail(await self._person(), project_id)
        return [person.model_dump() for person in detail.people]

    async def list_chats(self, project_id: str, cursor: str | None) -> dict[str, Any]:
        """List the shared chats of the project."""
        page = await self._projects.chats(await self._person(), project_id, cursor=cursor)
        return {
            "project_id": project_id,
            "items": [_chat(project_id, chat) for chat in page.items],
            "next_cursor": page.next_cursor,
        }

    async def read_chat(
        self, reference: str, *, before: str | None, limit: int, shortened: bool
    ) -> dict[str, Any]:
        """Return messages of a shared chat, the newest ones or those before a place."""
        project_id, chat_id = _inside(reference)
        view = await self._projects.chat(await self._person(), project_id, chat_id, before=before)
        messages = view.messages[-limit:]
        older = messages[0].id if len(messages) < len(view.messages) else view.older_cursor
        most = _SHORT_CONTENT_LENGTH if shortened else MAX_CONTENT_LENGTH
        return {
            "conversation_id": reference,
            **_chat(project_id, view.chat),
            "events": [
                {
                    "kind": f"{message.role}_message",
                    "role": message.role,
                    "ts": message.created_at.isoformat() if message.created_at else None,
                    "content": message.content[:most],
                    "content_truncated": len(message.content) > most,
                    "documents": [_shown(file) for file in message.files],
                    "anchor": message.id,
                }
                for message in messages
            ],
            "ordering": "chronological",
            "page": {"next_cursor": None, "prev_cursor": older},
        }

    async def search_chats(self, project_id: str, text: str, cursor: str | None) -> dict[str, Any]:
        """Look for words in the titles and newest messages of some shared chats."""
        email = await self._person()
        place, skip = _search_place(cursor)
        page = await self._projects.chats(email, project_id, cursor=place)
        words = text.casefold().split()
        matches = []
        for chat in page.items[skip : skip + _SEARCHED_CHATS]:
            found = []
            if _has(chat.title, words):
                found.append({"kind": "title", "snippet": chat.title[:_SNIPPET_LENGTH]})
            view = await self._projects.chat(email, project_id, chat.chat_id)
            found += [
                {
                    "kind": f"{message.role}_message",
                    "snippet": _snippet(message.content, words),
                    "anchor": message.id,
                }
                for message in view.messages
                if _has(message.content, words)
            ]
            if found:
                matches.append({**_chat(project_id, chat), "matches": found[:5]})
        searched = skip + _SEARCHED_CHATS
        following = (
            json.dumps([place, searched])
            if searched < len(page.items)
            else json.dumps([page.next_cursor, 0])
            if page.next_cursor
            else None
        )
        return {
            "matches": matches,
            "next_cursor": following,
            "backend": {"mode_used": "lexical", "scope": "project_recent_messages"},
        }

    async def list_tasks(self, project_id: str, cursor: str | None) -> dict[str, Any]:
        """List the shared tasks of the project."""
        page = await self._projects.tasks(await self._person(), project_id, cursor=cursor)
        return {
            "items": [_task(project_id, task) for task in page.items],
            "next_cursor": page.next_cursor,
        }

    async def get_task(self, reference: str) -> dict[str, Any]:
        """Return a shared task with its results."""
        project_id, task_id = _inside(reference)
        view = await self._projects.task(await self._person(), project_id, task_id)
        return {
            **_task(project_id, view.task),
            "summary": (view.task.summary or "")[:MAX_CONTENT_LENGTH] or None,
            "description": (view.description or "")[:MAX_CONTENT_LENGTH] or None,
            "documents": [_document(document) for document in view.documents],
        }

    async def list_documents(
        self, project_id: str, *, query: str | None, limit: int
    ) -> list[dict[str, Any]]:
        """List documents of the project, the most recently changed first."""
        email = await self._person()
        words = (query or "").casefold().split()
        found: list[dict[str, Any]] = []
        cursor: str | None = None
        # A search looks through as much as a list of the longest length would.
        for _ in range(4):
            page = await self._projects.documents(email, project_id, cursor=cursor)
            found += [_document(item) for item in page.items if _has(item.title, words)]
            cursor = page.next_cursor
            if len(found) >= limit or cursor is None:
                break
        return found[:limit]

    async def show_chat(
        self, conversation_id: str, project_id: str, visibility: Literal["private", "project"]
    ) -> bool:
        """Share a chat of the person with the project that has its agent, or stop it."""
        return await self._projects.show_chat(
            await self._person(), conversation_id, visibility, project_id=project_id
        )

    async def leave(self, project_id: str, *, make_private: bool) -> dict[str, Any]:
        """End the person's part in the project."""
        await self._projects.leave(await self._person(), project_id, make_private=make_private)
        return {"ok": True, "project_id": project_id}


async def foreign_document_list(
    arguments: dict[str, Any],
    *,
    projects: SharedProjects | None,
    session_factory: async_sessionmaker[AsyncSession] | None,
    limit: int,
) -> ToolResult:
    """Answer ``artifact_list_recent`` and ``artifact_search`` for a project elsewhere."""
    if projects is None or session_factory is None:
        return ToolResult(output="Projects of other instances are not available.", is_error=True)
    others = {"kind", "purpose", "conversation_id", "session_id", "created_after", "created_before"}
    if any(arguments.get(name) for name in others):
        return ToolResult(
            output="In a project of another Cognis instance, documents are found by query only.",
            is_error=True,
        )
    try:
        items = await ForeignProjects(projects, session_factory).list_documents(
            str(arguments["project_id"]).strip(),
            query=str(arguments.get("query") or ""),
            limit=limit,
        )
    except (FeedbackError, ValueError) as exc:
        return ToolResult(output=str(exc), is_error=True)
    return ToolResult(
        output=json.dumps({"items": items}, ensure_ascii=False),
        metadata={"items": items, "count": len(items)},
    )


def _inside(reference: str) -> tuple[str, str]:
    project_id, item_id = split_item(reference)
    if not is_shared_project(project_id) or item_id is None:
        raise ValueError(f"{reference} names nothing in a project of another Cognis instance")
    return project_id, item_id


def _project(project: SharedProject) -> dict[str, Any]:
    return {
        "project_id": project.project_id,
        "name": project.name,
        "instance": project.instance,
        "owner": {"name": project.owner.display_name, "handle": project.owner.handle},
        "caller_role": project.role,
        "is_shared_with_me": True,
        "available": project.available,
        "status": "active",
    }


def _chat(project_id: str, chat: SharedProjectChat) -> dict[str, Any]:
    return {
        "conversation_id": f"{project_id}-{chat.chat_id}",
        "title": chat.title,
        "author": chat.author.model_dump(exclude={"role"}),
        "agent_name": chat.agent_name,
        "visibility": chat.visibility,
        "last_message_at": chat.last_message_at.isoformat() if chat.last_message_at else None,
        # The person's own chat, where they continue it.
        **({"own_conversation_id": chat.conversation_id} if chat.conversation_id else {}),
    }


def _task(project_id: str, task: SharedProjectTask) -> dict[str, Any]:
    return {
        "task_id": f"{project_id}-{task.task_id}",
        "title": task.title,
        "status": task.status,
        "author": task.author.model_dump(exclude={"role"}),
        "agent_name": task.agent_name,
        "updated_at": task.updated_at.isoformat(),
    }


def _document(document: SharedProjectDocument) -> dict[str, Any]:
    return {
        "artifact_id": document.content_ref,
        "filename": document.title,
        "kind": document.kind,
        "format": document.format,
        "size_bytes": document.size_bytes,
        "revision": document.revision,
        "created_at": document.updated_at.isoformat(),
    }


def _shown(file: SharedProjectFile) -> dict[str, Any]:
    reference = f"fed_{file.item_id}" if file.item_id is not None else None
    return {"artifact_id": reference, "title": file.title}


def _has(text: str, words: list[str]) -> bool:
    folded = text.casefold()
    return all(word in folded for word in words)


def _snippet(text: str, words: list[str]) -> str:
    at = max(text.casefold().find(words[0]) if words else 0, 0)
    return text[max(at - _SNIPPET_LENGTH // 4, 0) :][:_SNIPPET_LENGTH]


def _search_place(cursor: str | None) -> tuple[str | None, int]:
    if cursor is None:
        return None, 0
    try:
        place, skip = json.loads(cursor)
    except (TypeError, ValueError):
        raise ValueError("The cursor is not one that search_conversations returned") from None
    if not (place is None or isinstance(place, str)) or not isinstance(skip, int) or skip < 0:
        raise ValueError("The cursor is not one that search_conversations returned")
    return place, skip
