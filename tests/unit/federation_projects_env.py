"""A project on one application and its members on others.

Next to everything that members on other instances may read stands something that never leaves
the project's instance. Its text has :data:`SECRET` in it, so a test can search whatever does
leave.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.federation.identity import parse_handle
from cognis.core.federation.transport import FederationResponse
from cognis.store.models import (
    Agent,
    Conversation,
    DeliverableRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackageVersionRow,
    Schedule,
    StepRun,
    Task,
)
from cognis.store.project_queries import upsert_project_agent
from cognis.store.queries import (
    create_conversation,
    create_executor,
    create_project,
    create_project_source,
    get_agent,
)
from tests.unit.federation_documents_env import Person
from tests.unit.scripted_services import Chunk, ModelRequest, Services, call, say

SECRET = "PRIVATE"
QUESTION = "When do we plant the beans?"
ANSWER = "In the middle of May."


def _uses_a_tool_and_thinks(request: ModelRequest) -> list[Chunk]:
    if request.tool_results:
        return [say(ANSWER)]
    thought = {"choices": [{"delta": {"reasoning_content": f"{SECRET} thought"}}]}
    return [thought, call("get_current_datetime", timezone=f"{SECRET} argument")]


async def equip(session: AsyncSession, person: Person) -> Agent:
    """Let somebody's agent answer with the scripted model."""
    agent = await get_agent(session, person.agent_id)
    assert agent is not None
    executor = await create_executor(
        session,
        name=f"{SECRET} executor of {person.name}",
        owner_email=person.email,
        enabled_tools=[],
        enabled_tool_groups=[],
        config={},
    )
    agent.execution = {"executor_id": executor.executor_id}
    agent.name = f"{person.name.capitalize()}'s gardener"
    agent.system_prompt = f"{SECRET} prompt"
    agent.llm_config = {"provider_id": "test", "model": "test-model"}
    agent.capabilities = {"memory_backend": "none", "guardrails_backend": "none"}
    return agent


@dataclass
class Garden:
    """What alice has in her project, by the IDs of her instance."""

    alice: Person
    # Has an account next to alice, and manages the project.
    dora: Person
    services: Services
    project_id: str = ""
    # Another project of hers, with the same people except the ones from elsewhere.
    other_id: str = ""
    shared: dict[str, str] = field(default_factory=dict)
    # Nobody on another instance may learn of these.
    hidden: dict[str, str] = field(default_factory=dict)

    @property
    def app(self) -> Any:
        return self.alice.home.app

    # --- Preparation ---

    async def plant(self) -> Garden:
        """Create the project with one thing of each kind that is shared, and one that is not."""
        async with self.app.state.session_factory() as session:
            for person in (self.alice, self.dora):
                await equip(session, person)
            for name in ("Garden", f"{SECRET} plans"):
                project = await create_project(
                    session,
                    owner_email=self.alice.email,
                    name=name,
                    description="Beans and *kale*",
                    instructions=f"{SECRET} instructions",
                    metadata={"note": f"{SECRET} setting"},
                )
                await create_project_source(
                    session,
                    project_id=project.project_id,
                    name=f"{SECRET} source",
                    local_path=f"/{SECRET}/path",
                )
                if name == "Garden":
                    self.project_id = project.project_id
                else:
                    self.other_id = project.project_id
            await session.commit()
        await self.alice.ask(
            "POST",
            f"/projects/{self.project_id}/grants",
            json={"grantee_user_email": self.dora.email, "permission": "manager"},
        )
        await self._documents()
        await self._tasks()
        await self._chats()
        await self._schedule()
        return self

    async def chat(
        self, person: Person, title: str, visibility: str, project_id: str | None = None
    ) -> str:
        """Create a chat of somebody here in the project."""
        async with self.app.state.session_factory() as session:
            row = await create_conversation(
                session, person.email, person.agent_id, "web", title=title
            )
            row.project_id = project_id or self.project_id
            row.visibility = visibility
            row.last_message_at = datetime.now(UTC)
            await session.commit()
        return row.conversation_id

    async def say(self, chat_id: str, text: str, person: Person | None = None) -> None:
        """Let somebody here write in their chat, and wait for the answer."""
        before = len(self.services.model.requests)
        key = uuid.uuid4().hex
        person = person or self.alice
        await person.ask(
            "PUT",
            f"/chat/v2/conversations/{chat_id}/messages/{key}",
            json={"client_message_id": key, "content": text},
        )
        from tests.unit.federation_channels_env import soon

        async def answered() -> bool:
            snapshot = await person.ask("GET", f"/chat/v2/conversations/{chat_id}/snapshot")
            messages = [item for item in snapshot["timeline"]["items"] if item["kind"] == "message"]
            return (
                len(self.services.model.requests) > before
                and bool(messages)
                and messages[-1]["role"] == "assistant"
            )

        await soon(answered)

    async def _chats(self) -> None:
        self.services.model.answer = _uses_a_tool_and_thinks
        for name, visibility in (("shared", "project"), ("private", "private")):
            title = "Planting" if name == "shared" else f"{SECRET} chat"
            chat_id = await self.chat(self.alice, title, visibility)
            (self.shared if name == "shared" else self.hidden)["chat"] = chat_id
        await self.say(self.shared["chat"], QUESTION)
        await self.say(self.hidden["chat"], f"{SECRET} question")
        self.hidden["other chat"] = await self.chat(
            self.alice, f"{SECRET} elsewhere", "project", self.other_id
        )

    async def document(self, title: str, project_id: str | None, **rich: Any) -> str:
        """Publish a document of alice's, in a project or outside of all."""
        blocks = [{"type": "markdown", "content": f"About {title}"}]
        return await self.alice.publish(
            {"title": title, "blocks": blocks, **rich}, project_id=project_id
        )

    async def _documents(self) -> None:
        self.shared["document"] = await self.document("Bed plan", self.project_id)
        self.hidden["own document"] = await self.document(f"{SECRET} diary", None)
        self.hidden["other document"] = await self.document(f"{SECRET} list", self.other_id)
        self.hidden["app document"] = await self.document(f"{SECRET} app", self.project_id)
        now = datetime.now(UTC)
        async with self.app.state.session_factory() as session:
            session.add(
                PackageVersionRow(
                    package_id="example.personal",
                    version="1.0.0",
                    manifest={"app": {"personal_only": True}},
                    source="bundled",
                    content_hash="0" * 64,
                    created_at=now,
                )
            )
            session.add(
                PackageConfigurationRow(
                    configuration_id="cfg_personal",
                    package_id="example.personal",
                    package_version="1.0.0",
                    owner_email=self.alice.email,
                    project_id=self.project_id,
                    title=f"{SECRET} setup",
                    config={},
                    status="active",
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add(
                PackageLedgerRow(
                    configuration_id="cfg_personal",
                    resource_key="page",
                    kind="rich_document",
                    resource_id=self.hidden["app document"],
                    applied_at=now,
                )
            )
            await session.commit()

    async def task(self, title: str, visibility: str, project_id: str | None = None) -> str:
        """Create a finished task of alice's with a result."""
        now = datetime.now(UTC)
        task_id = f"task_{uuid.uuid4().hex}"
        result = await self.document(f"Result of {title}", None)
        async with self.app.state.session_factory() as session:
            session.add(
                Task(
                    task_id=task_id,
                    title=title,
                    description=f"Do this: {title}",
                    status="completed",
                    created_by=self.alice.email,
                    agent_id=self.alice.agent_id,
                    project_id=project_id or self.project_id,
                    visibility=visibility,
                    result_summary=f"Done: {title}",
                    result_data={"note": f"{SECRET} data"},
                    working_directory=f"/{SECRET}/directory",
                    created_at=now,
                    completed_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            step = StepRun(
                step_run_id=f"step_{uuid.uuid4().hex}",
                task_id=task_id,
                step_name=f"{SECRET} step",
                step_type="run",
                agent_id=self.alice.agent_id,
                status="completed",
                started_at=now,
            )
            session.add(step)
            await session.flush()
            row = await session.get(DeliverableRow, result)
            assert row is not None
            row.step_run_id, row.conversation_id = step.step_run_id, None
            await session.commit()
        self.shared.setdefault("result", result)
        return task_id

    async def _tasks(self) -> None:
        self.shared["task"] = await self.task("Order seeds", "project")
        self.hidden["task"] = await self.task(f"{SECRET} task", "private")
        self.hidden["other task"] = await self.task(f"{SECRET} errand", "project", self.other_id)

    async def _schedule(self) -> None:
        async with self.app.state.session_factory() as session:
            session.add(
                Schedule(
                    schedule_id="sch_garden",
                    name=f"{SECRET} schedule",
                    created_by=self.alice.email,
                    agent_id=self.alice.agent_id,
                    project_id=self.project_id,
                    schedule_type="cron",
                    cron_expr="0 8 * * *",
                    task_template={"title": f"{SECRET} template"},
                )
            )
            await session.commit()

    async def assign(
        self,
        person: Person,
        *,
        shared: bool = True,
        remote: bool | None = None,
        project_id: str | None = None,
    ) -> None:
        """Let an agent of somebody here work in the project, or in another one."""
        async with self.app.state.session_factory() as session:
            await upsert_project_agent(
                session,
                project_id=project_id or self.project_id,
                agent_id=person.agent_id,
                added_by=person.email,
                shared_with_members=shared,
                **({} if remote is None else {"shared_with_remote_members": remote}),
            )
            await session.commit()

    async def show(self, chat_id: str, visibility: str) -> None:
        """Change who sees a chat, as its author does it."""
        async with self.app.state.session_factory() as session:
            row = await session.get(Conversation, chat_id)
            assert row is not None
            author = row.user_email
        person = self.alice if author == self.alice.email else self.dora
        await person.ask("PATCH", f"/conversations/{chat_id}", json={"visibility": visibility})

    # --- Sharing ---

    async def add(self, person: Person, role: str = "member") -> str:
        """Add somebody from another instance as the sharing tab does it. Returns the grant."""
        grant = await self.alice.ask(
            "POST",
            f"/projects/{self.project_id}/grants",
            json={"grantee_user_email": person.handle, "permission": role},
        )
        grant_id: str = grant["grant_id"]
        return grant_id

    async def change_role(self, grant_id: str, role: str) -> None:
        await self.alice.ask(
            "PATCH", f"/projects/{self.project_id}/grants/{grant_id}", json={"permission": role}
        )

    async def remove(self, grant_id: str) -> None:
        await self.alice.ask("DELETE", f"/projects/{self.project_id}/grants/{grant_id}")


@dataclass
class Member:
    """Somebody on another instance who takes part in the project."""

    person: Person
    garden: Garden
    grant_id: str
    # The project's ID on their own instance.
    project_id: str

    async def call(self, method: str, path: str = "", **options: Any) -> httpx.Response:
        """Use the project through the member's own instance, as their browser does."""
        return await self.person.call(
            method, f"/federation/projects/{self.project_id}{path}", **options
        )

    async def ask(self, path: str = "", **options: Any) -> Any:
        response = await self.call("GET", path, **options)
        assert response.is_success, response.text
        return response.json()

    async def send(
        self, target: str, *, method: str = "GET", body: Any = None, as_: Person | None = None
    ) -> FederationResponse:
        """Send what the member's instance could send, whatever it believes itself."""
        asker = as_ or self.person
        return await asker.home.federation.runtime.client.request(
            self.garden.alice.home.origin,
            method,
            f"/federation/v1/{target}",
            subject=parse_handle(asker.handle),
            body=b"" if body is None else json.dumps(body).encode(),
            headers={} if body is None else {"Content-Type": "application/json"},
            max_response_bytes=16 * 1024 * 1024,
        )

    async def status(self, path: str = "", *, as_: Person | None = None) -> int:
        answer = await self.send(f"projects/{self.grant_id}{path}", as_=as_)
        return answer.status

    async def everything(self) -> str:
        """Read every answer that the project's instance has for this person."""
        answers = []
        seen = []
        for start in ("", "/documents", "/chats", "/tasks"):
            answer = await self.send(f"projects/{self.grant_id}{start}")
            assert answer.status == 200, (start, answer.status)
            answers.append(answer.body.decode())
            listed = json.loads(answer.body)
            assert listed.get("next_cursor") is None
            for item in listed.get("items", []):
                name = {"/documents": "document_id", "/chats": "chat_id", "/tasks": "task_id"}
                seen.append((start, item[name[start]]))
        for start, item_id in seen:
            answer = await self.send(f"projects/{self.grant_id}{start}/{item_id}")
            assert answer.status == 200, (start, item_id, answer.status)
            answers.append(answer.body.decode())
        return "\n".join(answers)
