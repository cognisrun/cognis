"""Projects of other instances for the people here who take part in them (spec section 12).

A shared project is an incoming item. Its list, title and state are here; everything inside is
asked for when somebody looks, in their name, and nothing of it is kept. A slow or dead
instance therefore delays its own project page and no list.

Whatever arrives is foreign: every text is cleaned like a foreign document before it reaches a
page or an agent. The documents open as :mod:`cognis.core.federation.shared_documents`, under
``<item>-<document>``.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, Collection, Iterable, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Final, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.messages import MAX_CHOICE_NUMBER, ChatChoice
from cognis.core.a2a_remote import (
    REMOTE_CONTEXT_TYPE,
    is_remote_agent_conversation,
    remote_agent_alias,
    remote_agent_of,
)
from cognis.core.federation.document_api import DOCUMENT_SEPARATOR, MAX_MEDIA_BYTES
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.foreign_content import picture_type
from cognis.core.federation.identity import InvalidIdentityError, parse_handle
from cognis.core.federation.incoming import IncomingItem, IncomingItems, ItemStatus
from cognis.core.federation.item_requests import (
    ForeignFile,
    ItemCall,
    ItemRequests,
    checked,
    model_of,
    not_available,
    refusal,
    unusable,
)
from cognis.core.federation.people import RemotePerson
from cognis.core.federation.project_api import (
    MAX_OWN_CHATS,
    MAX_VIEW_BYTES,
    PROJECTS_PATH,
    OwnChats,
    OwnChatsVisibility,
    ProjectAgent,
    ProjectChange,
    ProjectChat,
    ProjectChatPage,
    ProjectChatView,
    ProjectDocument,
    ProjectDocumentPage,
    ProjectLeave,
    ProjectOverview,
    ProjectPerson,
    ProjectTask,
    ProjectTaskPage,
    ProjectTaskView,
)
from cognis.core.federation.project_marks import ProjectMarks
from cognis.core.federation.projects import MEMBER, role_of
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_NAME_LENGTH, MAX_TITLE_LENGTH, clean_line
from cognis.core.federation.wire import load_json_object
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.project_access import change_conversation_visibility, lock_conversation
from cognis.store.federation_models import A2ARemoteTaskRow
from cognis.store.models import Conversation

_ITEM_ID_PREFIX: Final = "fit_"
_MAX_LISTED: Final = 100
# From ``RemoteState`` and ``Reason``, whose module builds on the items here.
_SENDING: Final = "sending"
_CANCELED: Final = "canceled"
_UNAVAILABLE: Final = "remote_agent_unavailable"
# A message without an answer can arrive until this long after its last attempt ended. The
# token of a request is valid for a minute, and a stopped upload goes on for two.
_MAY_ARRIVE: Final = timedelta(minutes=3)
Role = Literal["owner", "manager", "member", "viewer"]


def is_shared_project(project_id: str) -> bool:
    """Whether a project ID names a project of another instance."""
    return project_id.startswith(_ITEM_ID_PREFIX)


class SharedProject(BaseModel):
    """A project of another instance, as far as this one knows it."""

    # The ID of the item. Everything that takes the ID of a project here takes it as well,
    # if it can work with a project of another instance.
    project_id: str
    name: str
    # The host of the other instance. Show it with the name, which is somebody else's choice.
    instance: str
    owner: RemotePerson
    role: Literal["member", "viewer"]
    # False while the other instance cannot be used from here.
    available: bool
    updated_at: datetime


class SharedProjectPerson(BaseModel):
    """Somebody in the project, on whatever instance."""

    # Empty for somebody who has no account there any more.
    handle: str
    name: str
    role: Role | None = None


class SharedProjectAgent(BaseModel):
    """An agent that the person may use in the project."""

    # What the person and their agents here call it, to start a conversation with it.
    agent_id: str
    name: str
    description: str | None = None
    avatar_url: str | None = None
    owner: SharedProjectPerson


class SharedProjectList(BaseModel):
    """Projects of other instances, the most recently changed first."""

    items: list[SharedProject]
    next_cursor: str | None = None


class SharedProjectDetail(SharedProject):
    """The project with what its instance says about it now."""

    description: str | None = None
    avatar_url: str | None = None
    people: list[SharedProjectPerson]
    agents: list[SharedProjectAgent]


class SharedProjectDocument(BaseModel):
    """A document of the project. ``item_id`` opens it like one that was shared alone."""

    item_id: str
    # What an agent reads it by.
    content_ref: str
    kind: Literal["deliverable", "file"]
    title: str
    format: str
    size_bytes: int | None = None
    revision: int
    capabilities: list[str]
    updated_at: datetime


class SharedProjectDocuments(BaseModel):
    """A page of documents, the most recently changed first."""

    items: list[SharedProjectDocument]
    next_cursor: str | None = None


class SharedProjectFile(BaseModel):
    """A document that a message shows."""

    # Null when the person cannot read it.
    item_id: str | None
    title: str


class SharedProjectChat(BaseModel):
    """A chat of the project that somebody shares with everybody in it."""

    chat_id: str
    title: str
    author: SharedProjectPerson
    agent_name: str
    visibility: Literal["private", "project"] = "project"
    # The person wrote it themselves, with an agent of the project.
    is_mine: bool = False
    # Their own chats are on this instance, under this ID.
    conversation_id: str | None = None
    has_unread: bool = False
    created_at: datetime
    last_message_at: datetime | None = None


class SharedProjectChats(BaseModel):
    """A page of chats, the most recently used first."""

    items: list[SharedProjectChat]
    next_cursor: str | None = None


class SharedProjectMessage(BaseModel):
    """One message, cleaned."""

    id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime | None = None
    files: list[SharedProjectFile] = Field(default_factory=list)


class SharedProjectChatView(BaseModel):
    """A chat with some of its messages, the oldest first."""

    chat: SharedProjectChat
    messages: list[SharedProjectMessage]
    older_cursor: str | None = None


class SharedProjectTask(BaseModel):
    """A task of the project that somebody shares with everybody in it."""

    task_id: str
    title: str
    status: str
    author: SharedProjectPerson
    agent_name: str | None = None
    summary: str | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class SharedProjectTasks(BaseModel):
    """A page of tasks, the most recently changed first."""

    items: list[SharedProjectTask]
    next_cursor: str | None = None


class SharedProjectTaskView(BaseModel):
    """A task with what it is about and what came of it."""

    task: SharedProjectTask
    description: str | None = None
    documents: list[SharedProjectDocument]


class SharedProjects(ItemRequests):
    """What a person here can do in the projects of other instances."""

    KIND = "project"
    PATH = PROJECTS_PATH

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        incoming: IncomingItems,
        marks: ProjectMarks,
    ) -> None:
        """``incoming`` decides for every call whether the person has access."""
        super().__init__(federation, incoming)
        self._session_factory = session_factory
        self._marks = marks

    # --- Without asking anybody ---

    async def list_projects(
        self, email: str, *, query: str = "", cursor: str | None = None
    ) -> SharedProjectList:
        """List the projects that a person accepted, the most recently changed first."""
        accepted: tuple[ItemStatus, ...] = ("accepted",)
        try:
            page = await self._incoming.list_items(
                email,
                statuses=accepted,
                kind="project",
                query=query,
                limit=_MAX_LISTED,
                cursor=cursor,
            )
        except FederationSharingError as exc:
            raise FeedbackError(exc.status, exc.code, str(exc)) from exc
        return SharedProjectList(
            items=[_listed(item) for item in page.items], next_cursor=page.next_cursor
        )

    async def every_project(self, email: str, *, query: str = "") -> list[SharedProject]:
        """The same, all of them."""
        page = await self.list_projects(email, query=query)
        found = list(page.items)
        while page.next_cursor is not None:
            page = await self.list_projects(email, query=query, cursor=page.next_cursor)
            found += page.items
        return found

    async def known(self, email: str, project_id: str) -> SharedProject:
        """Return one of them. Raises :class:`FeedbackError` like every other call."""
        item = await self._item(email, project_id)
        if item.kind != self.KIND or item.status != "accepted":
            raise not_available()
        return _listed(item)

    async def may_read(self, email: str, project_id: str) -> bool:
        """Whether, as far as this instance knows, a person takes part. Asks nobody."""
        reference = await self._incoming.resolve(email, project_id)
        return reference is not None and reference.kind == self.KIND

    async def leave(self, email: str, project_id: str, *, make_private: bool = False) -> None:
        """End the person's part in the project. Its owner is told that they left.

        What they shared there stays shared, as when somebody leaves a project here, unless
        ``make_private`` takes it back first.
        """
        await self.known(email, project_id)
        if make_private:
            call = await self._call(email, project_id)
            wanted = ProjectLeave(make_private=True)
            await self._write(call, ProjectLeave, ["leave"], wanted)
            await self._note_left(email, project_id)
        try:
            await self._incoming.decline(email, project_id)
        except FederationSharingError as exc:
            raise FeedbackError(exc.status, exc.code, str(exc)) from exc

    async def _note_left(self, email: str, project_id: str) -> None:
        """Note that the project does not see the person's chats any more."""
        async with self._session_factory() as session:
            shared = await session.scalars(
                select(Conversation.conversation_id)
                .join(
                    A2ARemoteTaskRow,
                    A2ARemoteTaskRow.local_conversation_id == Conversation.conversation_id,
                )
                .where(
                    A2ARemoteTaskRow.item_id == project_id,
                    Conversation.user_email == email,
                    Conversation.visibility == "project",
                )
                .distinct()
            )
            chat_ids = shared.all()
        for chat_id in chat_ids:
            async with self._session_factory() as session:
                conversation = await lock_conversation(session, chat_id)
                if conversation is not None:
                    await change_conversation_visibility(
                        session, conversation, visibility="private", by_participant=True
                    )
                    await session.commit()

    # --- The project ---

    async def detail(self, email: str, project_id: str) -> SharedProjectDetail:
        """Ask for the project, its people and its agents."""
        call = await self._call(email, project_id)
        remote = await self._read(call, ProjectOverview, [])
        listed = _listed(await self._item(email, project_id))
        base = _base(project_id)
        return await checked(
            call,
            lambda: SharedProjectDetail(
                **{
                    **listed.model_dump(),
                    "name": call.line(remote.name, MAX_TITLE_LENGTH) or listed.name,
                    # The project's instance decides, also when its notice did not arrive yet.
                    "role": remote.role,
                    "available": True,
                },
                description=call.text.text(remote.description) if remote.description else None,
                avatar_url=f"{base}/picture?v={remote.picture}" if remote.picture else None,
                people=[_person(person, person.role) for person in remote.people],
                agents=[_agent(call, agent) for agent in remote.agents],
            ),
        )

    async def picture(
        self, email: str, project_id: str, *, agent_id: str | None = None
    ) -> ForeignFile:
        """Return the picture of the project, or of one of its agents."""
        call = await self._call(email, project_id)
        path = ["picture"] if agent_id is None else ["agents", agent_id, "picture"]
        stream, head, length = await self._open(call, path, limit=MAX_MEDIA_BYTES)
        kind = picture_type(head)
        if kind is None:
            await stream.aclose()
            raise not_available()
        return ForeignFile(kind, "picture", length, head, stream)

    async def changes(self, email: str, project_id: str) -> AsyncGenerator[ProjectChange, None]:
        """Yield which parts of an open project changed. Close it.

        Ends when the other side ends it. Raises like every other call when there is none.
        """
        async with aclosing(self._news(await self._call(email, project_id))) as events:
            async for event in events:
                try:
                    yield model_of(ProjectChange, load_json_object(event))
                except ValueError as exc:
                    raise unusable() from exc

    # --- Documents ---

    async def documents(
        self, email: str, project_id: str, *, cursor: str | None = None
    ) -> SharedProjectDocuments:
        """List the documents of the project."""
        call = await self._call(email, project_id)
        remote = await self._read(call, ProjectDocumentPage, ["documents"], _query(cursor=cursor))
        return await checked(
            call,
            lambda: SharedProjectDocuments(
                items=[_document(call, document) for document in remote.items],
                next_cursor=remote.next_cursor,
            ),
        )

    # --- Chats ---

    async def chats(
        self, email: str, project_id: str, *, cursor: str | None = None
    ) -> SharedProjectChats:
        """List the shared chats of the project, with what the person did not read yet."""
        call = await self._call(email, project_id)
        remote = await self._read(call, ProjectChatPage, ["chats"], _query(cursor=cursor))
        read = await self._marks.read_until(project_id, [chat.chat_id for chat in remote.items])
        own = await self._own_chats(email, project_id, remote.items)
        return await checked(
            call,
            lambda: SharedProjectChats(
                items=[_chat(call, chat, read, own) for chat in remote.items],
                next_cursor=remote.next_cursor,
            ),
        )

    async def chat(
        self, email: str, project_id: str, chat_id: str, *, before: str | None = None
    ) -> SharedProjectChatView:
        """Return messages of a chat, the newest ones or those before a place."""
        call = await self._call(email, project_id)
        remote = await self._read(
            call, ProjectChatView, ["chats", chat_id], _query(before=before), limit=MAX_VIEW_BYTES
        )
        if remote.chat.chat_id != chat_id:
            raise unusable()
        read = await self._marks.read_until(project_id, [chat_id])
        if chat_id not in read:
            await self._marks.opened(project_id, chat_id)
        own = await self._own_chats(email, project_id, [remote.chat])
        return await checked(
            call,
            lambda: SharedProjectChatView(
                chat=_chat(call, remote.chat, read, own),
                messages=[
                    SharedProjectMessage(
                        id=message.id,
                        role=message.role,
                        content=call.text.text(message.content),
                        created_at=message.created_at,
                        files=[
                            SharedProjectFile(
                                item_id=None
                                if file.document_id is None
                                else f"{project_id}{DOCUMENT_SEPARATOR}{file.document_id}",
                                title=call.line(file.title, MAX_TITLE_LENGTH) or "Document",
                            )
                            for file in message.files
                        ],
                    )
                    for message in remote.messages
                ],
                older_cursor=remote.older_cursor,
            ),
        )

    async def mark_read(
        self, email: str, project_id: str, chat_id: str, last_message_at: datetime
    ) -> None:
        """Remember how far a person read a chat. The other instance does not learn about it.

        ``last_message_at`` is the one that the chat had when the person saw it, so a message
        that came later stays unread.
        """
        if not await self.may_read(email, project_id) or not await self._marks.mark_read(
            project_id, chat_id, last_message_at
        ):
            raise not_available()

    async def show_chat(
        self,
        email: str,
        conversation_id: str,
        visibility: Literal["private", "project"],
        *,
        project_id: str | None = None,
        final: bool = False,
    ) -> bool:
        """Change who sees a chat that a person has with an agent of a project.

        False when it is no such chat, or one of another project than ``project_id``, and
        nothing was asked. Hold no database session.

        A chat that is shown here as private is private there: sharing is noted here before
        the other instance is asked, and hiding only once it confirmed that. Both sides keep
        the choice with the highest number, whatever arrives first. ``final`` is for a chat that
        goes away: nobody can share it any more, and one that is private needs no request.
        Hiding also works after the access ended.
        """
        chosen = await self._choose(email, conversation_id, visibility, project_id, final=final)
        if chosen is None:
            return False
        item_id, number, was_private = chosen
        if final and was_private:
            return True
        # Whatever is sent from now on carries this choice. What was sent before is found here.
        sent = await self._sent(conversation_id)
        if sent.on_its_way:
            raise _message_on_its_way()
        if sent.chats:
            call = await (self._call if visibility == "project" else self._call_after_all)(
                email, item_id
            )
            if not sent.may_arrive <= await self._show(call, sent.chats, visibility, number):
                raise _message_on_its_way()
        if visibility == "private":
            async with self._session_factory() as session:
                conversation = await lock_conversation(session, conversation_id)
                if conversation is not None and ChatChoice.of(conversation).number == number:
                    await change_conversation_visibility(
                        session, conversation, visibility="private", by_participant=True
                    )
                    await session.commit()
        return True

    async def _call_after_all(self, email: str, item_id: str) -> ItemCall:
        """Do the same as ``_call`` for taking something back, also after the access ended."""
        runtime = self._federation.runtime
        reference = await self._incoming.resolve(email, item_id, ended=True)
        if reference is None or runtime is None or reference.kind != self.KIND:
            raise refusal(await self._item(email, item_id))
        return ItemCall(runtime.client, reference, email, self.PATH)

    async def _choose(
        self,
        email: str,
        conversation_id: str,
        visibility: Literal["private", "project"],
        project_id: str | None,
        *,
        final: bool,
    ) -> tuple[str, int, bool] | None:
        """Write down what the person wants, after everything that they wanted before.

        Returns the project, the number of the choice, and whether the chat was shown as
        private. None when it is no such chat.
        """
        async with self._session_factory() as session:
            conversation = await session.get(Conversation, conversation_id)
            if (
                conversation is None
                or conversation.user_email != email
                or conversation.status == "deleted"
                or conversation.context_type != REMOTE_CONTEXT_TYPE
                or not is_remote_agent_conversation(conversation)
            ):
                return None
            agent = remote_agent_of(conversation)
            if agent.project_name is None or project_id not in {None, agent.item_id}:
                return None
            conversation = await lock_conversation(session, conversation_id)
            if conversation is None:
                return None
            last = ChatChoice.of(conversation).number
            if last == MAX_CHOICE_NUMBER and visibility == "project":
                raise FeedbackError(
                    409,
                    "being_deleted",
                    "You began to delete this conversation, so it cannot be shared any more.",
                )
            was_private = conversation.visibility == "private"
            if visibility == "project":
                await change_conversation_visibility(
                    session, conversation, visibility=visibility, by_participant=True
                )
            # The time as well, in case that something else wrote an older state of the row.
            number = (
                MAX_CHOICE_NUMBER
                if final or last == MAX_CHOICE_NUMBER
                else max(last + 1, time.time_ns() // 1_000_000)
            )
            ChatChoice(visibility == "project", number).keep(conversation)
            await session.commit()
        return agent.item_id, number, was_private

    async def _sent(self, conversation_id: str) -> _Sent:
        """Name everything by which the other instance can know a chat."""
        row = A2ARemoteTaskRow
        async with self._session_factory() as session:
            # In one statement: the answer to a message moves it from one kind to the other.
            rows = await session.execute(
                select(
                    row.context_id, row.message_id, row.state, row.error_code, row.updated_at
                ).where(row.local_conversation_id == conversation_id)
            )
            sent = list(rows.tuples())
        messages = [entry[1:] for entry in sent if entry[0] is None]
        since = datetime.now(UTC) - _MAY_ARRIVE
        return _Sent(
            chats=frozenset(context_id or message_id for context_id, message_id, _, _, _ in sent),
            on_its_way=any(state == _SENDING for _, state, _, _ in messages),
            may_arrive=frozenset(
                message_id
                for message_id, state, error, ended_at in messages
                if (state == _CANCELED or error == _UNAVAILABLE) and _utc(ended_at) > since
            ),
        )

    async def _show(
        self,
        call: ItemCall,
        chats: Collection[str],
        visibility: Literal["private", "project"],
        number: int,
    ) -> set[str]:
        """Apply a choice there. Returns the chats that the person has there."""
        found: set[str] = set()
        for names in batched(sorted(chats), MAX_OWN_CHATS):
            answer = await self._write(
                call,
                OwnChats,
                ["own-chats", "visibility"],
                OwnChatsVisibility(chats=list(names), visibility=visibility, number=number),
                method="PUT",
            )
            found.update(answer.chats)
        return found

    async def _own_chats(
        self, email: str, project_id: str, chats: Iterable[ProjectChat]
    ) -> Mapping[str, str]:
        """Return the person's own chats here, by what they are called in their messages."""
        contexts = [chat.context_id for chat in chats if chat.is_mine and chat.context_id]
        if not contexts:
            return {}
        async with self._session_factory() as session:
            rows = await session.execute(
                select(A2ARemoteTaskRow.context_id, A2ARemoteTaskRow.local_conversation_id)
                .join(
                    Conversation,
                    Conversation.conversation_id == A2ARemoteTaskRow.local_conversation_id,
                )
                .where(
                    A2ARemoteTaskRow.item_id == project_id,
                    A2ARemoteTaskRow.context_id.in_(contexts),
                    Conversation.user_email == email,
                    Conversation.status != "deleted",
                )
            )
            return {context: chat for context, chat in rows.tuples() if context and chat}

    # --- Tasks ---

    async def tasks(
        self, email: str, project_id: str, *, cursor: str | None = None
    ) -> SharedProjectTasks:
        """List the shared tasks of the project."""
        call = await self._call(email, project_id)
        remote = await self._read(call, ProjectTaskPage, ["tasks"], _query(cursor=cursor))
        return await checked(
            call,
            lambda: SharedProjectTasks(
                items=[_task(call, task) for task in remote.items],
                next_cursor=remote.next_cursor,
            ),
        )

    async def task(self, email: str, project_id: str, task_id: str) -> SharedProjectTaskView:
        """Return a task with its results."""
        call = await self._call(email, project_id)
        remote = await self._read(call, ProjectTaskView, ["tasks", task_id])
        if remote.task.task_id != task_id:
            raise unusable()
        return await checked(
            call,
            lambda: SharedProjectTaskView(
                task=_task(call, remote.task),
                description=call.text.text(remote.description) if remote.description else None,
                documents=[_document(call, document) for document in remote.documents],
            ),
        )

    # --- Rules ---

    async def _refused(
        self, call: ItemCall, status: int, body: bytes, *, part: bool
    ) -> FeedbackError:
        """Tell a project that ended from a chat, task or document that is not there."""
        if status in {403, 404}:
            return await self._refused_in_project(call, call.item.item_id, status, body)
        return await super()._refused(call, status, body, part=part)


def _base(project_id: str) -> str:
    return f"/api/v1/federation/projects/{project_id}"


def _query(**wanted: str | None) -> dict[str, str]:
    return {name: value for name, value in wanted.items() if value is not None}


def _listed(item: IncomingItem) -> SharedProject:
    return SharedProject(
        project_id=item.item_id,
        name=item.title or "Project",
        instance=item.owner.instance,
        owner=item.owner,
        # Whatever a later version may offer, here the person can then only read.
        role="member" if role_of(item.capabilities) == MEMBER else "viewer",
        available=item.available,
        updated_at=item.updated_at,
    )


def _person(person: ProjectPerson, role: Role | None = None) -> SharedProjectPerson:
    """Clean a name. A handle that is none is left out, so that nobody writes to it."""
    try:
        handle = str(parse_handle(person.handle)) if person.handle else ""
    except InvalidIdentityError:
        handle = ""
    return SharedProjectPerson(
        handle=handle,
        name=clean_line(person.name, MAX_NAME_LENGTH) or handle or "Someone",
        role=role,
    )


def _agent(call: ItemCall, agent: ProjectAgent) -> SharedProjectAgent:
    item_id = call.item.item_id
    return SharedProjectAgent(
        agent_id=remote_agent_alias(item_id, agent.agent_id),
        name=call.line(agent.name, MAX_NAME_LENGTH) or "Agent",
        description=call.text.text(agent.description) if agent.description else None,
        avatar_url=f"{_base(item_id)}/agents/{agent.agent_id}/picture?v={agent.picture}"
        if agent.picture
        else None,
        owner=_person(agent.owner),
    )


def _document(call: ItemCall, document: ProjectDocument) -> SharedProjectDocument:
    item_id = f"{call.item.item_id}{DOCUMENT_SEPARATOR}{document.document_id}"
    return SharedProjectDocument(
        item_id=item_id,
        content_ref=f"fed_{item_id}",
        kind=document.kind,
        title=call.line(document.title, MAX_TITLE_LENGTH) or "Document",
        format=clean_line(document.format, 100),
        size_bytes=document.size_bytes,
        revision=document.revision,
        capabilities=sorted({"act", "comment"}.intersection(document.capabilities)),
        updated_at=document.updated_at,
    )


def _chat(
    call: ItemCall, chat: ProjectChat, read: Mapping[str, datetime], own: Mapping[str, str]
) -> SharedProjectChat:
    seen = read.get(chat.chat_id)
    return SharedProjectChat(
        chat_id=chat.chat_id,
        title=call.line(chat.title, MAX_TITLE_LENGTH) or "Conversation",
        author=_person(chat.author),
        agent_name=call.line(chat.agent_name, MAX_NAME_LENGTH) or "Agent",
        visibility=chat.visibility,
        is_mine=chat.is_mine,
        conversation_id=own.get(chat.context_id) if chat.context_id else None,
        # As here: a chat that somebody never opened is new to them.
        has_unread=not chat.is_mine
        and chat.last_message_at is not None
        and (seen is None or _utc(chat.last_message_at) > seen),
        created_at=chat.created_at,
        last_message_at=chat.last_message_at,
    )


def _task(call: ItemCall, task: ProjectTask) -> SharedProjectTask:
    return SharedProjectTask(
        task_id=task.task_id,
        title=call.line(task.title, MAX_TITLE_LENGTH) or "Task",
        status=task.status,
        author=_person(task.author),
        agent_name=call.line(task.agent_name, MAX_NAME_LENGTH) if task.agent_name else None,
        summary=call.text.text(task.summary) if task.summary else None,
        created_at=task.created_at,
        updated_at=task.updated_at,
        completed_at=task.completed_at,
    )


@dataclass(frozen=True, slots=True)
class _Sent:
    """What went out from a chat with an agent of a project."""

    # Its contexts, and the IDs of messages whose context is not known here.
    chats: frozenset[str]
    # Whether a message is being sent that begins the chat there.
    on_its_way: bool
    # Messages that nobody waits for any more, but which can still arrive.
    may_arrive: frozenset[str]


def _message_on_its_way() -> FeedbackError:
    return FeedbackError(
        409,
        "message_on_its_way",
        "It is not known yet whether the first message arrived. Try again in a few minutes.",
    )


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
