"""What members on other instances read of a project here (spec section 12).

Every method asks the grant and then :mod:`cognis.core.project_access` again, so a change of
role, visibility or project holds for the next request. Whatever a person may not see is None,
like something that does not exist.

Only the models of :mod:`cognis.core.federation.project_api` leave, built field by field: a new
column of a task, chat or project stays here until somebody adds it there.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, cast

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.messages import ChatChoice
from cognis.core.a2a_policy import is_a2a_conversation
from cognis.core.federation.access import (
    FederatedAccess,
    GrantAccess,
    SharedType,
    grant_of_caller,
    owners_who_blocked,
)
from cognis.core.federation.documents import ACT, COMMENT
from cognis.core.federation.grants import GrantService
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.people import RemotePerson, remote_authors
from cognis.core.federation.profiles import LocalProfiles, public_accounts
from cognis.core.federation.project_api import (
    MAX_AGENT_DESCRIPTION_LENGTH,
    MAX_AGENTS,
    MAX_DESCRIPTION_LENGTH,
    MAX_FILES,
    MAX_PEOPLE,
    MAX_RESULT_BYTES,
    PAGE_SIZE,
    OwnChats,
    OwnChatsVisibility,
    ProjectAgent,
    ProjectChange,
    ProjectChat,
    ProjectChatPage,
    ProjectChatView,
    ProjectDocument,
    ProjectDocumentPage,
    ProjectFile,
    ProjectLeave,
    ProjectMember,
    ProjectMessage,
    ProjectOverview,
    ProjectPart,
    ProjectPerson,
    ProjectTask,
    ProjectTaskPage,
    ProjectTaskView,
    Role,
)
from cognis.core.federation.projects import (
    document_rights,
    file_may_leave,
    member_of,
    project_document,
    project_resource,
    role_of,
)
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_NAME_LENGTH, MAX_TITLE_LENGTH, clean_line
from cognis.core.project_access import (
    can_read_conversation,
    can_read_task,
    change_conversation_visibility,
    lock_conversation,
    normalize_project_role,
)
from cognis.core.project_readers import RemoteMember
from cognis.core.task_output_presentation import load_task_outputs
from cognis.store.federation_models import A2ATaskRow
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    Conversation,
    DeliverableRow,
    ProjectRow,
    Task,
)
from cognis.store.project_queries import (
    count_project_work,
    list_active_project_grants,
    list_project_artifacts,
    list_project_conversations,
    list_project_deliverables,
    list_project_shared_agents_for_user,
    list_project_tasks,
)
from cognis.store.queries import disabled_user_emails, get_conversation, get_project, get_task

_UNKNOWN = "Someone"


class InvalidCursorError(ValueError):
    """The place in a list that a request names is not one."""


@dataclass(frozen=True, slots=True)
class TranscriptMessage:
    """One message of a chat as a reader may see it, with the IDs of what it shows."""

    message_id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime | None
    # Any revision of a document, with the title that the message has for it.
    files: Sequence[tuple[str, str]] = ()


@dataclass(frozen=True, slots=True)
class TranscriptPage:
    """Some messages, the oldest first, and where the ones before them end."""

    messages: Sequence[TranscriptMessage]
    older: str | None


# Reads messages of a chat before a place, without thinking, tools and notices.
ReadTranscript = Callable[[Conversation, Agent, str | None], Awaitable[TranscriptPage]]


@dataclass(frozen=True, slots=True)
class ProjectState:
    """What a member sees of a project at one moment, only good for comparing."""

    parts: dict[ProjectPart, str]
    # How many chats and tasks there are.
    totals: tuple[int, int]
    # A name for the state of every chat and task at the top of its list, by its ID.
    chats: dict[str, str]
    tasks: dict[str, str]

    def since(self, before: ProjectState | None) -> ProjectChange | None:
        """Say what differs from an earlier moment, or from nothing at all."""
        if before is None:
            return ProjectChange(parts=list(self.parts))
        parts = [part for part, state in self.parts.items() if before.parts[part] != state]
        if not parts:
            return None
        # Something that is gone has no name here, so then the reader looks at everything.
        chats, tasks = (now == old for now, old in zip(self.totals, before.totals, strict=True))
        return ProjectChange(
            parts=parts,
            chat_id=_only(self.chats, before.chats) if chats else None,
            task_id=_only(self.tasks, before.tasks) if tasks else None,
        )


@dataclass(frozen=True, slots=True)
class _Reader:
    """Who asks, checked for one step of a request."""

    access: FederatedAccess
    member: RemoteMember


class ProjectReads:
    """Answers members on other instances. Hold no result: it is true for one request."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        access: GrantAccess,
        grants: GrantService,
        profiles: LocalProfiles,
    ) -> None:
        """``access`` and ``grants`` know who takes part in a project from elsewhere."""
        self._session_factory = session_factory
        self._federation = federation
        self._access = access
        self._grants = grants
        self._profiles = profiles
        self._transcript: ReadTranscript | None = None

    def read_transcripts_with(self, read: ReadTranscript) -> None:
        """Name who reads messages. The event store starts later than this service."""
        self._transcript = read

    # --- Changes ---

    async def project_of(self, origin: InstanceOrigin, username: str, grant_id: str) -> str | None:
        """Return the project in which the person takes part by this grant now."""
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
        return None if reader is None else reader.member.project_id

    async def state(
        self, origin: InstanceOrigin, username: str, grant_id: str
    ) -> ProjectState | None:
        """Name what the person would read now, so that two moments can be compared.

        Of a list the first page counts, because whatever gets a message or a new state comes
        to its top, and how long it is, because what is taken from the project leaves its place
        without that.
        """
        reader = (origin, username, grant_id)
        async with self._session_factory() as session:
            found = await self._reader(session, *reader)
            if found is None:
                return None
            totals = await count_project_work(
                session, found.member.project_id, viewer_email=found.member
            )
        project = await self.overview(*reader)
        documents = await self.documents(*reader, None)
        chats = await self.chats(*reader, None)
        tasks = await self.tasks(*reader, None)
        if project is None or documents is None or chats is None or tasks is None:
            return None
        return ProjectState(
            parts={
                "project": _state(project),
                "documents": _state(documents),
                "chats": f"{_state(chats)} {totals[0]}",
                "tasks": f"{_state(tasks)} {totals[1]}",
            },
            totals=totals,
            chats={chat.chat_id: _state(chat) for chat in chats.items},
            tasks={task.task_id: _state(task) for task in tasks.items},
        )

    # --- The project ---

    async def overview(
        self, origin: InstanceOrigin, username: str, grant_id: str
    ) -> ProjectOverview | None:
        """Describe the project and who is in it."""
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
            if reader is None:
                return None
            project = await get_project(session, reader.member.project_id)
            assert project is not None
            return ProjectOverview(
                name=clean_line(project.name, MAX_TITLE_LENGTH) or "Project",
                description=(project.description or "")[:MAX_DESCRIPTION_LENGTH] or None,
                role=cast(Literal["member", "viewer"], reader.member.role),
                picture=_fingerprint(project.avatar_image_id),
                people=await self._people(session, project),
                agents=await self._agents(session, reader.member),
                created_at=_utc(project.created_at),
            )

    async def picture(self, origin: InstanceOrigin, username: str, grant_id: str) -> bytes | None:
        """Return the project's picture as WebP."""
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
            project = await get_project(session, reader.member.project_id) if reader else None
            if project is None or project.avatar_image_id is None:
                return None
            image_id, owner_email = project.avatar_image_id, project.owner_email
        return await self._profiles.picture(image_id, owner_email)

    async def agent_picture(
        self, origin: InstanceOrigin, username: str, grant_id: str, agent_id: str
    ) -> bytes | None:
        """Return the picture of an agent that the person may use, as WebP."""
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
            found = await self._usable_agents(session, reader.member) if reader is not None else []
            agent = next((agent for agent in found if agent.agent_id == agent_id), None)
            if agent is None or agent.avatar_image_id is None:
                return None
            image_id, owner_email = agent.avatar_image_id, agent.owner_email
        return await self._profiles.picture(image_id, owner_email)

    @staticmethod
    async def _usable_agents(session: AsyncSession, member: RemoteMember) -> list[Agent]:
        """List them by the local rule, without those whose owner blocked the person."""
        rows = await list_project_shared_agents_for_user(
            session, member, project_id=member.project_id
        )
        usable = [
            agent
            for agent, _, _ in rows
            if agent.status == "active"
            and agent.agent_type == "primary"
            and not agent.is_system
            and not agent.hidden
        ]
        blocking = await owners_who_blocked(
            session, member.principal_id, {agent.owner_email for agent in usable}
        )
        return [agent for agent in usable if agent.owner_email not in blocking]

    async def _agents(self, session: AsyncSession, member: RemoteMember) -> list[ProjectAgent]:
        agents = await self._usable_agents(session, member)
        owners = await self._named(session, {agent.owner_email for agent in agents})
        return [
            ProjectAgent(
                agent_id=agent.agent_id,
                name=clean_line(agent.display_name or agent.name, MAX_NAME_LENGTH) or "Agent",
                description=(agent.description or "")[:MAX_AGENT_DESCRIPTION_LENGTH] or None,
                picture=_fingerprint(agent.avatar_image_id),
                owner=owners[agent.owner_email],
            )
            for agent in agents
            if agent.owner_email in owners
        ][:MAX_AGENTS]

    # --- Documents ---

    async def documents(
        self, origin: InstanceOrigin, username: str, grant_id: str, cursor: str | None
    ) -> ProjectDocumentPage | None:
        """List the documents of the project, and those that its shared chats and tasks show."""
        before = _place(cursor)
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
            if reader is None:
                return None
            member = reader.member
            deliverables = await list_project_deliverables(
                session,
                member.project_id,
                viewer_email=member,
                limit=PAGE_SIZE + 1,
                before=before,
            )
            files = await list_project_artifacts(
                session,
                member.project_id,
                viewer_email=member,
                limit=PAGE_SIZE + 1,
                before=before,
                only=file_may_leave(),
            )
            found: list[tuple[datetime, str, DeliverableRow | ArtifactRecordRow]] = sorted(
                [
                    *((_utc(row.created_at), row.deliverable_id, row) for row, _ in deliverables),
                    *((_utc(row.created_at), row.artifact_id, row) for row in files),
                ],
                key=lambda entry: entry[:2],
                reverse=True,
            )
            page = found[:PAGE_SIZE]
            items = await _documents(session, [row for _, _, row in page], member)
        return ProjectDocumentPage(
            items=items,
            next_cursor=_cursor(*page[-1][:2]) if len(found) > PAGE_SIZE else None,
        )

    async def document(
        self, origin: InstanceOrigin, username: str, grant_id: str, document_id: str
    ) -> ProjectDocument | None:
        """Describe one document that the person can read through the project."""
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
            if reader is None:
                return None
            row = await project_document(session, reader.member, document_id)
            if row is None:
                return None
            [document] = await _documents(session, [row], reader.member)
            return document

    # --- Chats ---

    async def chats(
        self, origin: InstanceOrigin, username: str, grant_id: str, cursor: str | None
    ) -> ProjectChatPage | None:
        """List the chats that are shared with the project."""
        before = _place(cursor)
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
            if reader is None:
                return None
            rows = await list_project_conversations(
                session,
                reader.member.project_id,
                viewer_email=reader.member,
                limit=PAGE_SIZE + 1,
                before=before,
                topics_only=True,
            )
            page = rows[:PAGE_SIZE]
            # The list is a query, and opening a chat asks the predicate. Nothing is listed
            # that could not be opened.
            shown = [
                row for row in page if await can_read_conversation(session, row, reader.member)
            ]
            items = await self._chats(session, shown, reader.member)
        last = page[-1] if len(rows) > PAGE_SIZE else None
        return ProjectChatPage(
            items=items,
            next_cursor=None
            if last is None
            else _cursor(_utc(last.last_message_at or last.created_at), last.conversation_id),
        )

    async def chat(
        self,
        origin: InstanceOrigin,
        username: str,
        grant_id: str,
        chat_id: str,
        older: str | None,
    ) -> ProjectChatView | None:
        """Return messages of a shared chat, the newest ones or those before a place."""
        assert self._transcript is not None
        async with self._session_factory() as session:
            found = await self._readable_chat(session, origin, username, grant_id, chat_id)
            if found is None:
                return None
            _, conversation = found
            agent = await session.get(Agent, conversation.agent_id)
            if agent is None:
                return None
        page = await self._transcript(conversation, agent, older)
        async with self._session_factory() as session:
            # Reading the messages took a while, and the chat may be private by now.
            found = await self._readable_chat(session, origin, username, grant_id, chat_id)
            if found is None:
                return None
            reader, conversation = found
            documents = await self._shown_documents(
                session, reader.member, {ref for item in page.messages for ref, _ in item.files}
            )
            [chat] = await self._chats(session, [conversation], reader.member)
        return ProjectChatView(
            chat=chat,
            messages=[
                ProjectMessage(
                    id=item.message_id,
                    role=item.role,
                    content=item.content,
                    created_at=item.created_at,
                    files=[
                        ProjectFile(
                            document_id=documents.get(ref),
                            # The title of what they cannot read is not theirs either.
                            title=(ref in documents and clean_line(title, MAX_TITLE_LENGTH))
                            or "Document",
                        )
                        for ref, title in item.files[:MAX_FILES]
                    ],
                )
                for item in page.messages
            ],
            older_cursor=page.older,
        )

    async def show_chats(
        self,
        origin: InstanceOrigin,
        username: str,
        grant_id: str,
        wanted: OwnChatsVisibility,
    ) -> OwnChats | None:
        """Let the person decide who in the project sees their own chats.

        They name a chat by its context, or by one of their messages. Returns the names of
        those that they have. One for which they chose something later stays as it is.

        Hiding needs no access any more: whoever was removed can still take back what they
        showed, as somebody here can with a chat of theirs.
        """
        choice = ChatChoice(wanted.visibility == "project", wanted.number)
        async with self._session_factory() as session:
            grant = await session.scalar(grant_of_caller(origin, username, grant_id))
            if grant is None or grant.resource_type != SharedType.PROJECT:
                return None
            chats: dict[str, list[str]] = {}
            for name in (A2ATaskRow.context_id, A2ATaskRow.message_id):
                rows = await session.execute(
                    select(A2ATaskRow.conversation_id, name)
                    .where(
                        A2ATaskRow.principal_id == grant.principal_id,
                        A2ATaskRow.project_id == grant.resource_id,
                        name.in_(wanted.chats),
                    )
                    .distinct()
                )
                for chat_id, named in rows.tuples():
                    if chat_id is not None:
                        chats.setdefault(chat_id, []).append(named)
            # In one order, because the row of each stays locked until all are done.
            locked = [await lock_conversation(session, chat_id) for chat_id in sorted(chats)]
            reader = None
            if choice.shared:
                # The access can have ended while this waited, and then the chats were hidden.
                # The grant is locked after the chats, as for the admission of a message.
                reader = await self._reader(session, origin, username, grant_id, lock=True)
                if reader is None:
                    return None
            found: set[str] = set()
            for conversation in locked:
                if conversation is None:
                    continue
                if reader is not None and not await can_read_conversation(
                    session, conversation, reader.member
                ):
                    continue
                found.update(chats[conversation.conversation_id])
                if choice.number < ChatChoice.of(conversation).number:
                    continue
                if conversation.visibility != wanted.visibility:
                    await change_conversation_visibility(
                        session, conversation, visibility=wanted.visibility, by_participant=True
                    )
                choice.keep(conversation)
            await session.commit()
        return OwnChats(chats=sorted(found))

    async def leave(
        self, origin: InstanceOrigin, username: str, grant_id: str, wanted: ProjectLeave
    ) -> ProjectLeave | None:
        """End the person's part in the project, and then hide their chats from it.

        A message is admitted only while its grant is locked and gives access. So after the
        grant ended, no chat is added to those that are hidden here. What stops in between is
        finished by the repetition, which the ended grant still allows.
        """
        async with self._session_factory() as session:
            grant = await session.scalar(grant_of_caller(origin, username, grant_id))
            if grant is None or grant.resource_type != SharedType.PROJECT:
                return None
            theirs = (
                select(A2ATaskRow.conversation_id)
                .join(Conversation, Conversation.conversation_id == A2ATaskRow.conversation_id)
                .where(
                    A2ATaskRow.principal_id == grant.principal_id,
                    A2ATaskRow.project_id == grant.resource_id,
                    Conversation.visibility == "project",
                )
                .distinct()
            )
        if await self._grants.decline(origin, username, grant_id) is None:
            return None
        async with self._session_factory() as session:
            shared = (await session.scalars(theirs)).all()
        for chat_id in shared:
            assert chat_id is not None
            async with self._session_factory() as session:
                conversation = await lock_conversation(session, chat_id)
                if conversation is not None:
                    await change_conversation_visibility(
                        session, conversation, visibility="private", by_participant=True
                    )
                    await session.commit()
        return wanted

    async def _readable_chat(
        self,
        session: AsyncSession,
        origin: InstanceOrigin,
        username: str,
        grant_id: str,
        chat_id: str,
    ) -> tuple[_Reader, Conversation] | None:
        reader = await self._reader(session, origin, username, grant_id)
        row = await get_conversation(session, chat_id) if reader is not None else None
        if (
            reader is None
            or row is None
            or not await can_read_conversation(session, row, reader.member)
        ):
            return None
        return reader, row

    # --- Tasks ---

    async def tasks(
        self, origin: InstanceOrigin, username: str, grant_id: str, cursor: str | None
    ) -> ProjectTaskPage | None:
        """List the tasks that are shared with the project."""
        before = _place(cursor)
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
            if reader is None:
                return None
            rows = await list_project_tasks(
                session,
                reader.member.project_id,
                viewer_email=reader.member,
                limit=PAGE_SIZE + 1,
                before=before,
            )
            page = rows[:PAGE_SIZE]
            items = await self._tasks(session, page)
        return ProjectTaskPage(
            items=items,
            next_cursor=_cursor(_utc(page[-1].updated_at), page[-1].task_id)
            if len(rows) > PAGE_SIZE
            else None,
        )

    async def task(
        self, origin: InstanceOrigin, username: str, grant_id: str, task_id: str
    ) -> ProjectTaskView | None:
        """Return a shared task with its results."""
        async with self._session_factory() as session:
            reader = await self._reader(session, origin, username, grant_id)
            row = await get_task(session, task_id) if reader is not None else None
            if (
                reader is None
                or row is None
                # Actions of documents belong to the document, and are in no list of tasks.
                or row.queue_name == "actions"
                or not await can_read_task(session, row, reader.member)
            ):
                return None
            outputs = await load_task_outputs(session, row)
            refs = sorted(outputs.freshness, key=lambda ref: ref != outputs.output.deliverable_id)
            shown = await self._shown_documents(session, reader.member, refs)
            rows = []
            for document_id in list(dict.fromkeys(shown[ref] for ref in refs if ref in shown)):
                document = await project_document(session, reader.member, document_id)
                if document is not None:
                    rows.append(document)
            documents = await _documents(session, rows, reader.member)
            [task] = await self._tasks(session, [row])
            summary = (row.result_summary or "")[:MAX_RESULT_BYTES] or None
            return ProjectTaskView(
                task=task.model_copy(update={"summary": summary}),
                description=(row.description or "")[:MAX_DESCRIPTION_LENGTH] or None,
                documents=documents[:MAX_FILES],
            )

    # --- Shared parts ---

    async def _reader(
        self,
        session: AsyncSession,
        origin: InstanceOrigin,
        username: str,
        grant_id: str,
        *,
        lock: bool = False,
    ) -> _Reader | None:
        access = await self._access.authorize(session, origin, username, grant_id, lock=lock)
        member = member_of(access) if access is not None else None
        return _Reader(access, member) if access is not None and member is not None else None

    async def _people(self, session: AsyncSession, project: ProjectRow) -> list[ProjectMember]:
        """Name everybody in the project. Accounts here only by name and handle."""
        roles: dict[str, Role] = {project.owner_email: "owner"}
        for grant in await list_active_project_grants(session, project.project_id):
            role = normalize_project_role(grant.permission)
            if grant.grantee_user_email and role in {"viewer", "member", "manager"}:
                roles.setdefault(grant.grantee_user_email, cast(Role, role))
        named = await self._named(session, roles)
        people = [
            ProjectMember(handle=person.handle, name=person.name, role=role)
            for email, role in roles.items()
            if (person := named.get(email)) is not None
        ]
        remote = await self._grants.list_grants(
            session,
            owner_email=project.owner_email,
            resource=project_resource(project.project_id),
            active=MAX_PEOPLE,
        )
        people += [
            ProjectMember(
                handle=grant.person.handle,
                name=clean_line(grant.person.display_name, MAX_NAME_LENGTH) or grant.person.handle,
                role=cast(Role, role_of(grant.capabilities) or "viewer"),
            )
            for grant in remote
        ]
        return people[:MAX_PEOPLE]

    async def _named(
        self, session: AsyncSession, emails: Iterable[str]
    ) -> dict[str, ProjectPerson]:
        """Return what other instances call these accounts, by email address."""
        runtime = self._federation.runtime
        if runtime is None:
            return {}
        named = await public_accounts(session, emails, runtime.local.origin)
        return {
            email: ProjectPerson(handle=handle, name=name)
            for email, (name, handle) in named.items()
        }

    async def _chats(
        self, session: AsyncSession, rows: Sequence[Conversation], member: RemoteMember
    ) -> list[ProjectChat]:
        people = await self._named(session, {row.user_email for row in rows})
        # Chats of people elsewhere belong to the account of the agent's owner.
        guests = await remote_authors(session, rows)
        mine = await _contexts(session, member, [row.conversation_id for row in rows])
        agents = await _agent_names(session, {row.agent_id for row in rows})
        return [
            ProjectChat(
                chat_id=row.conversation_id,
                title=clean_line(row.title or "", MAX_TITLE_LENGTH) or "Conversation",
                author=(
                    _guest(guests.get(row.conversation_id))
                    if is_a2a_conversation(row)
                    else people.get(row.user_email)
                )
                or _nobody(),
                agent_name=agents.get(row.agent_id, "Agent"),
                created_at=_utc(row.created_at),
                last_message_at=None if row.last_message_at is None else _utc(row.last_message_at),
                visibility="project" if row.visibility == "project" else "private",
                is_mine=row.conversation_id in mine,
                context_id=mine.get(row.conversation_id),
            )
            for row in rows
        ]

    async def _tasks(self, session: AsyncSession, rows: Sequence[Task]) -> list[ProjectTask]:
        people = await self._named(session, {row.created_by for row in rows})
        agents = await _agent_names(session, {row.agent_id for row in rows})
        return [
            ProjectTask(
                task_id=row.task_id,
                title=clean_line(row.title or "", MAX_TITLE_LENGTH) or "Task",
                status=row.status,
                author=people.get(row.created_by) or _nobody(),
                agent_name=agents.get(row.agent_id),
                created_at=_utc(row.created_at),
                updated_at=_utc(row.updated_at),
                completed_at=None if row.completed_at is None else _utc(row.completed_at),
            )
            for row in rows
        ]

    async def _shown_documents(
        self, session: AsyncSession, member: RemoteMember, refs: Collection[str]
    ) -> dict[str, str]:
        """Return the documents behind revisions, if the person can read them now."""
        lineages: dict[str, str] = {}
        for row in await session.execute(
            select(DeliverableRow.deliverable_id, DeliverableRow.lineage_id).where(
                DeliverableRow.deliverable_id.in_(refs)
            )
        ):
            lineages[row[0]] = row[1] or row[0]
        for row in await session.execute(
            select(ArtifactRecordRow.artifact_id, ArtifactRecordRow.lineage_id).where(
                ArtifactRecordRow.artifact_id.in_(refs)
            )
        ):
            lineages[row[0]] = row[1] or row[0]
        readable = {
            lineage_id
            for lineage_id in set(lineages.values())
            if await project_document(session, member, lineage_id) is not None
        }
        return {ref: lineage_id for ref, lineage_id in lineages.items() if lineage_id in readable}


async def _contexts(
    session: AsyncSession, member: RemoteMember, chat_ids: Collection[str]
) -> dict[str, str]:
    """Return the chats that a member began, with what their A2A client calls them."""
    rows = await session.execute(
        select(A2ATaskRow.conversation_id, A2ATaskRow.context_id).where(
            A2ATaskRow.principal_id == member.principal_id,
            A2ATaskRow.project_id == member.project_id,
            A2ATaskRow.conversation_id.in_(chat_ids),
        )
    )
    return {chat_id: context_id for chat_id, context_id in rows.tuples() if chat_id is not None}


async def _agent_names(session: AsyncSession, agent_ids: Collection[str]) -> dict[str, str]:
    rows = await session.execute(
        select(Agent.agent_id, Agent.display_name, Agent.name).where(Agent.agent_id.in_(agent_ids))
    )
    return {
        agent_id: clean_line(display_name or name, MAX_NAME_LENGTH) or "Agent"
        for agent_id, display_name, name in rows.tuples()
    }


async def _documents(
    session: AsyncSession,
    rows: Sequence[DeliverableRow | ArtifactRecordRow],
    member: RemoteMember,
) -> list[ProjectDocument]:
    disabled = await disabled_user_emails(session, [row.owner_email for row in rows])
    return [_document(row, member, disabled) for row in rows]


def _document(
    row: DeliverableRow | ArtifactRecordRow, member: RemoteMember, disabled: Collection[str]
) -> ProjectDocument:
    # The same rule as in ``projects.document_access``, which decides about every use.
    rights = document_rights(row, disabled) if row.project_id == member.project_id else ()
    capabilities = [right for right in (COMMENT, ACT) if right in rights]
    if isinstance(row, DeliverableRow):
        return ProjectDocument(
            document_id=row.lineage_id or row.deliverable_id,
            kind="deliverable",
            title=clean_line(row.title or "", MAX_TITLE_LENGTH) or "Document",
            format=row.format,
            revision=row.revision,
            capabilities=capabilities,
            updated_at=_utc(row.created_at),
        )
    return ProjectDocument(
        document_id=row.lineage_id or row.artifact_id,
        kind="file",
        title=clean_line(row.filename, MAX_TITLE_LENGTH) or "File",
        format=row.mime_type,
        size_bytes=row.size_bytes,
        revision=row.revision,
        capabilities=capabilities,
        updated_at=_utc(row.created_at),
    )


def _state(shown: BaseModel) -> str:
    return hashlib.sha256(shown.model_dump_json().encode()).hexdigest()


def _only(now: dict[str, str], before: dict[str, str]) -> str | None:
    """Return the one item that is different, if there is exactly one and none came or went."""
    if now.keys() != before.keys():
        return None
    changed = [item_id for item_id, state in now.items() if before[item_id] != state]
    return changed[0] if len(changed) == 1 else None


def _guest(person: RemotePerson | None) -> ProjectPerson | None:
    if person is None:
        return None
    name = clean_line(person.display_name, MAX_NAME_LENGTH) or person.handle
    return ProjectPerson(handle=person.handle, name=name)


def _nobody() -> ProjectPerson:
    """Whoever wrote something and has no active account here any more."""
    return ProjectPerson(handle="", name=_UNKNOWN)


def _fingerprint(image_id: str | None) -> str | None:
    return hashlib.sha256(image_id.encode()).hexdigest()[:16] if image_id else None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _cursor(at: datetime, item_id: str) -> str:
    return f"{at.isoformat()}|{item_id}"


def _place(cursor: str | None) -> tuple[datetime, str] | None:
    """Read a cursor. It is an ordering boundary and no grant, so nobody has to sign it."""
    if cursor is None:
        return None
    at, _, item_id = cursor.partition("|")
    try:
        return datetime.fromisoformat(at), item_id
    except ValueError:
        raise InvalidCursorError from None
