"""Real turns of an agent that works for somebody else, on executors that a test plays.

The application, its database, turn admission, the agent loop, tool routing and the
WebSocket transport of executors are real (see ``a2a_env``). A :class:`Machine` is an
executor process: it answers on a socket and remembers what reached it.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import threading
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update

from cognis.core.events import EventType
from cognis.models.session import ConversationContext
from cognis.models.task import WorkOrigin
from cognis.models.tool import ExecutorCapabilities
from cognis.store import queries
from cognis.store.models import (
    Agent,
    Conversation,
    DirectTurnRequestRow,
    ExecutorRow,
    ManagedChannelBinding,
    ManagedConversationLink,
    SkillRow,
    StepProfileRow,
    Task,
)
from cognis.store.step_profiles import bump_step_profile_revision
from cognis.tools.executor.definitions import executor_tool_definitions
from tests.unit.a2a_env import BOB, OWNER, Chunk, Controller, ModelRequest, call, message, say

COLLEAGUE = "carol@example.com"
AUDIENCES = ("shared", "federated", "contacts")
TOOLS = ("bash", "read", "bash_output", "python_execute", "artifact_save")
_CATALOG = [
    tool.model_dump(mode="json") for tool in executor_tool_definitions() if tool.name in TOOLS
]
# What a controller does with every connected executor, whoever works. It reads the
# running commands of all of them for the activity list of each person.
_HOUSEKEEPING = {
    "tool.list",
    "executor.configure",
    "executor.config.apply",
    "lsp.status",
    "shell.background_status",
}


class _Socket:
    """The controller's end of an executor's WebSocket."""

    def __init__(self, machine: Machine) -> None:
        self._machine = machine
        self._inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._replies: set[asyncio.Task[None]] = set()

    async def send_text(self, text: str) -> None:
        await self.send_json(json.loads(text))

    async def send_json(self, frame: dict[str, Any]) -> None:
        if "method" not in frame:
            return
        reply = asyncio.create_task(self._reply(frame))
        self._replies.add(reply)
        reply.add_done_callback(self._replies.discard)

    async def _reply(self, frame: dict[str, Any]) -> None:
        result = await self._machine.handle(frame["method"], frame.get("params") or {})
        if "id" in frame:
            self._inbox.put_nowait({"jsonrpc": "2.0", "id": frame["id"], "result": result})

    async def receive_json(self) -> dict[str, Any] | None:
        return await self._inbox.get()

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self._inbox.put_nowait(None)


class Machine:
    """One executor of alice, and everything that a controller asked it to do."""

    def __init__(self, executor_id: str) -> None:
        self.executor_id = executor_id
        self.reached: list[tuple[str, dict[str, Any]]] = []
        # While set, a running command does not end.
        self.busy: threading.Event | None = None
        self.running = threading.Event()

    @property
    def ran(self) -> list[str]:
        """The tools of the model that it ran."""
        return [
            params["tool_name"]
            for method, params in self.reached
            if method == "tool.execute" and params["tool_name"] in TOOLS
        ]

    async def handle(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Answer one request as an executor process does."""
        if method == "tool.list":
            return {"tools": _CATALOG, "catalog_notifications": True}
        if method in _HOUSEKEEPING:
            return {"shells": []}
        self.reached.append((method, params))
        if method == "tool.execute" and params["tool_name"] not in TOOLS:
            # The controller looks for the instructions of a project first.
            return {"output": "{}", "is_error": False}
        if method == "tool.execute":
            self.running.set()
            while self.busy is not None and not self.busy.is_set():
                await asyncio.sleep(0.02)
            return {"output": f"done by {self.executor_id}", "is_error": False}
        if method == "tool.result_fetch":
            return {"state": "unknown"}
        if method == "skill.assets.prepare":
            manifest = [
                {**asset, "version_id": params["version_id"], "local_path": "/work/helper.txt"}
                for asset in params["assets"]
            ]
            for asset in manifest:
                asset.pop("content_b64")
            return {
                "skill_id": params["skill_id"],
                "version_id": params["version_id"],
                "asset_manifest": manifest,
            }
        return {}

    async def connect(self, controller: Controller) -> None:
        """Come online at a controller."""

        async def register() -> None:
            provider = controller.app.state.providers.executor.websocket
            provider.register_connection(
                self.executor_id,
                _Socket(self),  # type: ignore[arg-type]
                ExecutorCapabilities(tools=list(TOOLS)),
                metadata={"hostname": self.executor_id, "platform": "linux", "home": "/work"},
            )
            # The process said who it is when it became ready.
            connection = provider.get_local_connection(self.executor_id)
            connection.executor_instance_id = f"instance-{self.executor_id}"

        await controller.do(register())
        await self._observed(controller, "active")

    async def disconnect(self, controller: Controller) -> None:
        """Go offline, as the owner sees it too."""

        async def unregister() -> None:
            provider = controller.app.state.providers.executor.websocket
            connection = provider.get_local_connection(self.executor_id)
            provider.unregister_connection(self.executor_id)
            await connection.close()

        await controller.do(unregister())
        await self._observed(controller, "offline")

    async def _observed(self, controller: Controller, state: str) -> None:
        await controller.change(
            lambda session: session.execute(
                update(ExecutorRow)
                .where(ExecutorRow.executor_id == self.executor_id)
                .values(runtime_state=state, last_observed_at=datetime.now(UTC))
            )
        )


def script(*steps: Chunk | Callable[[], Chunk]) -> Callable[[ModelRequest], list[Chunk]]:
    """A model that takes these steps in every turn, one after each tool result."""

    def answer(request: ModelRequest) -> list[Chunk]:
        step = steps[min(len(request.tool_results), len(steps) - 1)]
        return [step() if callable(step) else step]

    return answer


_commands = itertools.count()


def run_command(**arguments: Any) -> Chunk:
    """The model runs a shell command, another one each time: a repetition is not sent."""
    command = f"hostname # {next(_commands)}"
    return call("bash", command=command, description="Show the host name", **arguments)


DONE = say("Done.")


@dataclass
class Crew:
    """Alice's agent with its executors, and the people it works for."""

    controller: Controller
    agent_id: str
    machines: dict[str, Machine] = field(default_factory=dict)
    conversations: dict[str, str] = field(default_factory=dict)
    contexts: dict[str, str] = field(default_factory=dict)
    # The remote person's task in each conversation.
    asked: dict[str, str] = field(default_factory=dict)
    # What went wrong in turns, as the people in the conversation are told.
    errors: list[dict[str, Any]] = field(default_factory=list)

    def __getitem__(self, name: str) -> Machine:
        return self.machines[name]

    @classmethod
    async def hire(cls, controller: Controller, *executors: str) -> Crew:
        """Create the agent. Its normal executor is ``home``."""
        unique = uuid.uuid4().hex[:8]
        crew = cls(controller, f"agent-{unique}")
        for name in executors:
            crew.machines[name] = Machine(f"{name}-{unique}")

        async def create(session: Any) -> None:
            for name, machine in crew.machines.items():
                await queries.create_executor(
                    session,
                    executor_id=machine.executor_id,
                    name=name,
                    executor_type="websocket",
                    labels={"place": f"{name}-{unique}"},
                    owner_email=OWNER,
                    config={},
                )
                await session.execute(
                    update(ExecutorRow)
                    .where(ExecutorRow.executor_id == machine.executor_id)
                    .values(observed_tools=_CATALOG, observed_tool_names=list(TOOLS))
                )
            if await session.get(StepProfileRow, "commands") is None:
                everything = ["read", "write", "privileged"]
                session.add(
                    StepProfileRow(
                        profile_id="commands",
                        name="Commands",
                        mode="hard",
                        config={
                            "matrix": {
                                group: everything
                                for group in ("shell", "filesystem", "development", "system")
                            },
                            "tool_overrides": {
                                "include": [*TOOLS, "skill_load"],
                                "exclude": [],
                            },
                        },
                    )
                )
                await session.flush()
                await bump_step_profile_revision(session, updated_by=OWNER)

        await controller.change(create)
        await controller.add_agent(
            crew.agent_id,
            BOB,
            profile="commands",
            execution={"executor_id": crew["home"].executor_id},
            capabilities={"memory_backend": "none", "guardrails_backend": "none"},
            permissions={
                "can_delegate": True,
                "delegation": {"enabled": True, "primary": {"max_managed_depth": 2}},
            },
        )
        for machine in crew.machines.values():
            await machine.connect(controller)

        async def failed(event: Any) -> None:
            crew.errors.append(event.data)

        controller.app.state.event_bus.subscribe(EventType.TURN_ERROR, failed)
        return crew

    async def set_rules(self, *rules: dict[str, Any], controller: Controller | None = None) -> None:
        """Alice sets the rules, or removes them."""

        async def write(session: Any) -> None:
            agent = await session.get(Agent, self.agent_id)
            agent.execution = {**agent.execution, "executor_rules": list(rules)}

        await (controller or self.controller).change(write)

    def edit_at_send(
        self,
        monkeypatch: pytest.MonkeyPatch,
        edit: Callable[[], Awaitable[None]],
        *,
        after: int,
    ) -> None:
        """Alice's edit commits while the controller records that it sends a call.

        ``after`` is the number of calls that ``isolated`` ran before.
        """
        loop = self.controller.app.state.agent_loop
        record = loop._bind_tool_dispatch_fence
        edited = False

        async def slow(*arguments: Any, **options: Any) -> None:
            nonlocal edited
            await record(*arguments, **options)
            sending = options["dispatch_state"] == "dispatching"
            if sending and not edited and len(self["isolated"].ran) == after:
                edited = True
                await edit()

        monkeypatch.setattr(loop, "_bind_tool_dispatch_fence", slow)

    def rule(self, audience: str, name: str, *additional: str) -> dict[str, Any]:
        """A rule that sends an audience to an executor."""
        return {
            "when": {"audience": [audience]},
            "executor_id": self[name].executor_id,
            "additional_executors": [
                {"executor_id": self[other].executor_id} for other in additional
            ],
        }

    async def add_skill(self) -> str:
        """Alice writes a skill with a file that goes to the executor when it loads."""
        content = b"A list of plants.\n"
        skill_id = f"skill_{uuid.uuid4().hex[:12]}"
        await self.controller.do(
            self.controller.app.state.artifact_store.async_save(
                "skills", skill_id, "plants.txt", content, "text/plain", OWNER
            )
        )

        async def create(session: Any) -> None:
            await queries.create_skill(
                session,
                skill_id=skill_id,
                name="Plants",
                instructions="Read plants.txt.",
                owner_email=OWNER,
            )
            version = await queries.create_skill_version(
                session,
                skill_id=skill_id,
                version_number=1,
                content_hash="1" * 64,
                instructions="Read plants.txt.",
            )
            skill = await session.get(SkillRow, skill_id)
            skill.current_version_id = version.version_id
            await queries.create_skill_asset(
                session,
                skill_version_id=version.version_id,
                filename="plants.txt",
                artifact_object_id=skill_id,
                content_hash=hashlib.sha256(content).hexdigest(),
                size_bytes=len(content),
                content_type="text/plain",
            )
            agent = await session.get(Agent, self.agent_id)
            agent.skills = {"items": [{"skill_id": skill_id}]}

        await self.controller.change(create)
        return skill_id

    async def conversation(self, audience: str) -> str:
        """The conversation of a person whom the agent works for, by ID."""
        if audience not in self.conversations:
            if audience == "federated":
                raise AssertionError("a remote person opens the conversation with a message")
            user = COLLEAGUE if audience == "shared" else OWNER
            if audience == "shared":
                await self._share_with_colleague()
            context_type = "agent_work" if audience == "contacts" else "web"
            conversation, _ = await self.controller.do(
                self.controller.app.state.session_manager.create_conversation_with_root_session(
                    user_email=user,
                    agent_id=self.agent_id,
                    context=ConversationContext(type=context_type),
                )
            )
            if audience == "contacts":
                await self._open_channel(conversation.conversation_id)
            self.conversations[audience] = conversation.conversation_id
        return self.conversations[audience]

    async def _share_with_colleague(self) -> None:
        async def share(session: Any) -> None:
            if await queries.get_user(session, COLLEAGUE) is None:
                await queries.create_user(session, COLLEAGUE, "Carol", "!", role="user")
            await queries.create_agent_grant(
                session,
                agent_id=self.agent_id,
                grantee_user_email=COLLEAGUE,
                executor_scope="owner_executor",
                granted_by=OWNER,
            )

        await self.controller.change(share)

    async def _open_channel(self, conversation_id: str) -> None:
        """Make the conversation the agent's side of a managed channel with somebody."""
        tools = [
            *(f"builtin:{name}" for name in TOOLS),
            "builtin:switch_executor",
            "builtin:skill_load",
            "builtin:agent_conversation_create",
            "builtin:delegate",
        ]
        grant = {"tool_ids": tools, "explicit_tool_allowlist": tools}

        async def open_(session: Any) -> None:
            controller = await queries.create_conversation(session, OWNER, self.agent_id, "web")
            account_id = f"account-{self.agent_id}"
            await queries.create_channel_account(
                session,
                account_id=account_id,
                channel_type="signal",
                display_name="Signal",
                agent_id=self.agent_id,
                user_email=OWNER,
            )
            link = await queries.create_managed_conversation_link(
                session,
                user_email=OWNER,
                controller_agent_id=self.agent_id,
                controller_conversation_id=controller.conversation_id,
                controller_session_id=None,
                target_agent_id=self.agent_id,
                target_conversation_id=conversation_id,
                target_session_id=None,
                title="A plumber",
                kind="channel",
                depth_limit=2,
                completion_policy="explicit",
                creation_policy_snapshot=grant,
            )
            session.add(
                ManagedChannelBinding(
                    binding_id=f"binding-{self.agent_id}",
                    link_id=link.link_id,
                    user_email=OWNER,
                    account_id=account_id,
                    channel_type="signal",
                    chat_id="chat-1",
                    thread_key="",
                    sender_id="sender-1",
                    active_route_key=f"{OWNER}:{account_id}:chat-1:",
                    state="waiting_external",
                    version=1,
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                    objective="Find a date.",
                    explicit_tool_allowlist=tools,
                )
            )
            target = await session.get(Conversation, conversation_id)
            target.context_data = {
                **(target.context_data or {}),
                "kind": "agent_work",
                "controller_agent_id": self.agent_id,
                "controller_conversation_id": controller.conversation_id,
                "managed_conversation_kind": "channel",
                "managed_creation_policy_snapshot": grant,
                "link_id": link.link_id,
                "assistant_delivery_mode": "final_only",
            }

        await self.controller.change(open_)

    async def bind_channel_turn(self) -> None:
        """Record the running turn on the channel, as the delivery of a reply does."""
        conversation_id = self.conversations["contacts"]
        [turn] = await self.controller.rows(
            DirectTurnRequestRow,
            DirectTurnRequestRow.conversation_id == conversation_id,
            DirectTurnRequestRow.terminal_at.is_(None),
        )
        await self.controller.change(
            lambda session: session.execute(
                update(ManagedConversationLink)
                .where(ManagedConversationLink.target_conversation_id == conversation_id)
                .values(turn_state="running", active_turn_id=turn.turn_id)
            )
        )

    async def begin(
        self,
        audience: str,
        text: str = "Which host is this?",
        *,
        controller: Controller | None = None,
    ) -> str:
        """Somebody of the audience writes to the agent. Returns the conversation."""
        here = controller or self.controller
        if audience == "federated":
            context = self.contexts.get(audience)
            sent = await here.send(
                self.agent_id,
                message(uuid.uuid4().hex, text, **({"context_id": context} if context else {})),
            )
            self.contexts[audience] = sent.context_id
            conversation_id = (await here.task(sent.task_id)).conversation_id
            assert conversation_id is not None
            self.asked[conversation_id] = sent.task_id
            self.conversations[audience] = conversation_id
            return conversation_id
        conversation_id = await self.conversation(audience)
        error = await here.do(
            here.app.state.turn_scheduler.submit_turn(
                conversation_id, text, user_email=COLLEAGUE if audience == "shared" else OWNER
            )
        )
        assert error is None, error
        return conversation_id

    async def turn(self, audience: str, text: str = "Which host is this?") -> dict[str, Any]:
        """A whole turn for somebody. Returns its outcome."""
        return await self.ended(await self.begin(audience, text))

    async def ended(
        self, conversation_id: str, *, controller: Controller | None = None
    ) -> dict[str, Any]:
        """Wait until the last turn of a conversation is over."""
        here = controller or self.controller
        async with asyncio.timeout(60):
            while True:
                turns = await here.rows(
                    DirectTurnRequestRow, DirectTurnRequestRow.conversation_id == conversation_id
                )
                last = max(turns, key=lambda turn: turn.admission_order, default=None)
                if last is not None and last.terminal_at is not None:
                    break
                await asyncio.sleep(0.05)
        if conversation_id in self.asked:
            await here.ended(self.agent_id, self.asked[conversation_id])
        return {"status": last.status, **(last.outcome or {})}

    async def finished(self, task_id: str) -> Task:
        """Wait until a task stops."""
        async with asyncio.timeout(60):
            while True:
                [row] = await self.controller.rows(Task, Task.task_id == task_id)
                if row.status in {"completed", "failed", "paused"}:
                    return row
                await asyncio.sleep(0.1)

    async def submit_task(self, audience: str, **fields: Any) -> Any:
        """The turn of a conversation creates a task, as ``create_task`` does."""
        conversation_id = self.conversations[audience]
        return await self.controller.do(
            self.controller.app.state.task_queue.submit(
                created_by=COLLEAGUE if audience == "shared" else OWNER,
                agent_id=self.agent_id,
                title="Look at the host",
                description="Which host is this?",
                source_type="agent",
                source_ref=conversation_id,
                origin=WorkOrigin(type="chat", id=conversation_id),
                **fields,
            )
        )
