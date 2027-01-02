"""Tells a program with an access key that something changed about its task (spec 11.6).

The one owner of ``a2a_pushes``. A push says which task it is and its state, and nothing of its
content: the program asks for that with its key. It goes to an address at the origin that the
owner registered with the key, over the transport of the federation, and never anywhere else.

A row is one address of one task. It is sent the newest state only, at least once, and goes
away when the task is over and that was delivered, when nobody took it for about an hour, or
when the key does not allow anything any more. The program can always ask for the task instead.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from time import monotonic
from typing import Any, Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.access_keys import KeyCaller
from cognis.core.a2a.agents import RemoteAgents
from cognis.core.a2a.messages import TaskState
from cognis.core.a2a.tasks import A2ATasks, Refusal, TaskRefusedError
from cognis.core.a2a.turns import OPEN_STATES
from cognis.core.federation.identity import InstanceOrigin, InvalidIdentityError, parse_address
from cognis.core.federation.instances import dialect_insert, utc_now
from cognis.core.federation.service import FederationService
from cognis.core.federation.transport import FederationUnreachableError
from cognis.core.federation.workers import describe_error, wake_after_commit
from cognis.logging import get_logger
from cognis.providers.a2a.pushes import render_push
from cognis.store.federation_models import A2APushRow, A2ATaskRow, AgentAccessKeyRow

logger = get_logger(__name__)

MAX_PER_TASK: Final = 5
_AT_ONCE: Final = 16
# So that the slow server of one program does not hold up the others.
_AT_ONCE_PER_KEY: Final = 4
_SECONDS: Final = 10.0
_MAX_ANSWER_BYTES: Final = 64 * 1024
_FIRST_WAIT: Final = timedelta(seconds=10)
_LONGEST_WAIT: Final = timedelta(minutes=10)
# With the waits this is a little more than an hour.
_ENOUGH_ATTEMPTS: Final = 12
# How late a lost wake-up or an ended wait is noticed.
_INTERVAL: Final = 10.0

_VALUE: Final = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]{0,8190}[\x21-\x7e])?")
_SCHEME: Final = re.compile(r"[A-Za-z][A-Za-z0-9._~+/-]{0,63}")
_CONFIG_ID: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._:~-]{0,99}")

# An address: the IDs of its task and of itself.
type _Address = tuple[str, str]


@dataclass(frozen=True, slots=True)
class PushTarget:
    """Where a program wants to hear about a task, and how it recognizes the sender."""

    url: str
    config_id: str = ""
    # Values of the program, sent back to it with every push.
    token: str = ""
    scheme: str = ""
    credentials: str = ""


@dataclass(frozen=True, slots=True)
class PushConfig:
    """An address that was stored. What the program gave with it is never shown again."""

    task_id: str
    config_id: str
    url: str


@dataclass(frozen=True, slots=True)
class _Push:
    """One push about the state that a task has now."""

    task_id: str
    config_id: str
    origin: InstanceOrigin
    target: str
    values: Sequence[str] = field(repr=False)
    context_id: str
    state: str
    version: int
    # Tells this address from one that replaces it.
    sealed: bytes


class PushSealer:
    """Encrypts what a program wants to get back, for one address of one task."""

    def __init__(self, secret: bytes) -> None:
        """``secret`` is the same for all controllers of the instance."""
        self._cipher = AESGCM(
            HKDF(
                algorithm=hashes.SHA256(), length=32, salt=None, info=b"cognis/a2a-push/v1"
            ).derive(secret)
        )

    def seal(self, values: Sequence[str], place: str) -> bytes:
        """Encrypt the values, to be opened at the same place only."""
        nonce = os.urandom(12)
        return nonce + self._cipher.encrypt(nonce, json.dumps(values).encode(), place.encode())

    def open(self, sealed: bytes, place: str) -> list[str] | None:
        """Return the values, or None when they were not sealed for this place here."""
        try:
            content = self._cipher.decrypt(sealed[:12], sealed[12:], place.encode())
        except InvalidTag:
            return None
        values: list[str] = json.loads(content)
        return values


class Pushes:
    """Keeps the addresses that programs give for their tasks, and sends to them."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        agents: RemoteAgents,
        tasks: A2ATasks,
        sealer: PushSealer,
    ) -> None:
        """``agents`` decides about the access before every push, and ``tasks`` whose a task is."""
        self._session_factory = session_factory
        self._federation = federation
        self._agents = agents
        self._tasks = tasks
        self._sealer = sealer
        self._changed = asyncio.Event()

    # --- For the program ---

    async def check(self, caller: KeyCaller, wanted: PushTarget) -> None:
        """Refuse an address that nothing may be sent to. Raises :class:`TaskRefusedError`."""
        origin = await self.origin(caller)
        if origin is None:
            raise TaskRefusedError(Refusal.PUSH_NOT_SUPPORTED)
        try:
            place, _ = parse_address(wanted.url)
        except InvalidIdentityError:
            place = None
        values = (wanted.token, wanted.credentials)
        if (
            place != origin
            or not all(_VALUE.fullmatch(value) for value in values if value)
            or (bool(wanted.credentials) and not _SCHEME.fullmatch(wanted.scheme))
            or (bool(wanted.config_id) and not _CONFIG_ID.fullmatch(wanted.config_id))
        ):
            raise TaskRefusedError(Refusal.PUSH_ELSEWHERE)

    async def origin(self, caller: KeyCaller) -> InstanceOrigin | None:
        """Return where the program runs, as the owner of the key registered it.

        None also while this instance cannot send anything to programs.
        """
        if self._federation.program_client is None:
            return None
        async with self._session_factory() as session:
            return await _origin_of(session, caller)

    async def set(
        self, caller: KeyCaller, agent_id: str, task_id: str, wanted: PushTarget
    ) -> PushConfig:
        """Store an address for a task, or replace the one with the same ID.

        Raises :class:`TaskRefusedError`. The first push says how the task is now.
        """
        await self.check(caller, wanted)
        await self._tasks.look(caller, agent_id, task_id)
        origin, target = parse_address(wanted.url)
        config_id = wanted.config_id or uuid.uuid4().hex
        values = {
            "target": target or "/",
            "sealed": self._sealer.seal(
                [wanted.token, wanted.scheme, wanted.credentials], _place(task_id, config_id)
            ),
            "sent_version": 0,
            "attempts": 0,
            "next_at": utc_now(),
            "access_key_id": caller.access_key_id,
        }
        async with self._session_factory() as session:
            # Requests about one task wait for each other, so none passes the limit.
            await session.execute(
                update(A2ATaskRow)
                .where(A2ATaskRow.task_id == task_id)
                .values(version=A2ATaskRow.version)
                .execution_options(synchronize_session=False)
            )
            others = await session.scalar(
                select(func.count())
                .select_from(A2APushRow)
                .where(A2APushRow.task_id == task_id, A2APushRow.config_id != config_id)
            )
            if (others or 0) >= MAX_PER_TASK:
                raise TaskRefusedError(Refusal.TOO_MANY_PUSHES)
            await session.execute(
                dialect_insert(session, A2APushRow)
                .values(task_id=task_id, config_id=config_id, created_at=utc_now(), **values)
                .on_conflict_do_update(index_elements=["task_id", "config_id"], set_=values)
            )
            await wake_after_commit(session)
            await session.commit()
        return PushConfig(task_id, config_id, f"{origin}{target or '/'}")

    async def list_for(self, caller: KeyCaller, agent_id: str, task_id: str) -> list[PushConfig]:
        """List the addresses of a task."""
        await self._tasks.look(caller, agent_id, task_id)
        async with self._session_factory() as session:
            origin = await _origin_of(session, caller)
            rows = await session.scalars(
                select(A2APushRow)
                .where(A2APushRow.task_id == task_id)
                .order_by(A2APushRow.created_at, A2APushRow.config_id)
            )
            return [PushConfig(task_id, row.config_id, f"{origin}{row.target}") for row in rows]

    async def get(
        self, caller: KeyCaller, agent_id: str, task_id: str, config_id: str
    ) -> PushConfig:
        """Return one of them."""
        for config in await self.list_for(caller, agent_id, task_id):
            if config.config_id == config_id:
                return config
        raise TaskRefusedError(Refusal.TASK_NOT_FOUND)

    async def delete(self, caller: KeyCaller, agent_id: str, task_id: str, config_id: str) -> None:
        """Forget one of them. Repeating it changes nothing."""
        await self._tasks.look(caller, agent_id, task_id)
        async with self._session_factory() as session:
            await session.execute(_delete(task_id, config_id))
            await session.commit()

    # --- Sending ---

    def wake(self) -> None:
        """Look now. Called when a task or an address was committed."""
        self._changed.set()

    async def run(self) -> None:
        """Send until cancelled. Run it with a lease."""
        jobs: dict[_Address, tuple[str, asyncio.Task[None]]] = {}
        # When each key had its last turn.
        served: dict[str, float] = {}
        try:
            while True:
                self._changed.clear()
                jobs = {address: job for address, job in jobs.items() if not job[1].done()}
                busy = Counter(key for key, _ in jobs.values())
                due = await self._due(busy, served) if len(jobs) < _AT_ONCE else {}
                # Nobody gets a second one while somebody else waits for the first.
                for number in range(_AT_ONCE_PER_KEY):
                    for key, addresses in due.items():
                        new = next((one for one in addresses if one not in jobs), None)
                        if new is None or busy[key] > number or len(jobs) >= _AT_ONCE:
                            continue
                        busy[key] += 1
                        served[key] = monotonic()
                        job = asyncio.create_task(self._send(*new))
                        job.add_done_callback(lambda _: self._changed.set())
                        jobs[new] = key, job
                try:
                    async with asyncio.timeout(_INTERVAL):
                        await self._changed.wait()
                except TimeoutError:
                    pass
        finally:
            for _, job in jobs.values():
                job.cancel()
            await asyncio.gather(*(job for _, job in jobs.values()), return_exceptions=True)

    async def _due(self, busy: Counter[str], served: dict[str, float]) -> dict[str, list[_Address]]:
        """Return the oldest due pushes of the keys whose turn it is, among them those on their way.

        Asked for each key on its own, so it does not matter how many another one has.
        """
        due = (
            select(A2APushRow.task_id, A2APushRow.config_id)
            .join(A2ATaskRow, A2ATaskRow.task_id == A2APushRow.task_id)
            .where(A2APushRow.sent_version < A2ATaskRow.version, A2APushRow.next_at <= utc_now())
            .order_by(A2APushRow.next_at)
        )
        key = AgentAccessKeyRow.access_key_id
        # Not EXISTS, for which PostgreSQL reads all pushes of everybody. What was told already is
        # passed over: only open tasks have such rows, and an agent works on few at once.
        oldest = due.with_only_columns(A2APushRow.next_at).where(A2APushRow.access_key_id == key)
        async with self._session_factory() as session:
            waiting = await session.scalars(
                select(key).where(oldest.limit(1).scalar_subquery().is_not(None))
            )
            keys = sorted(waiting, key=lambda key: (busy[key], served.get(key, 0.0)))
            found = {}
            for access_key_id in [key for key in keys if busy[key] < _AT_ONCE_PER_KEY][:_AT_ONCE]:
                rows = await session.execute(
                    due.where(A2APushRow.access_key_id == access_key_id).limit(_AT_ONCE_PER_KEY)
                )
                found[access_key_id] = [(task_id, config_id) for task_id, config_id in rows]
            return found

    async def _send(self, task_id: str, config_id: str) -> None:
        """Send one push, and note how that went. Never raises."""
        push: _Push | None = None
        try:
            push = await self._read(task_id, config_id)
            if push is not None:
                await self._post(push)
        except Exception as exc:
            logger.error(
                "A push about a task failed unexpectedly",
                extra={"extra_data": {"task_id": task_id, **describe_error(exc)}},
            )
            await self._failed(task_id, config_id, push.sealed if push is not None else None)

    async def _read(self, task_id: str, config_id: str) -> _Push | None:
        """Return what has to be sent now, or None when nothing has to be."""
        async with self._session_factory() as session:
            push = await session.get(A2APushRow, (task_id, config_id))
            task = await session.get(A2ATaskRow, task_id)
            if push is None or task is None or task.access_key_id is None:
                return None
            caller = KeyCaller(task.access_key_id)
            # Asked before every push, so whatever ends the access ends them as well.
            access = await self._agents.authorize(session, caller, task.agent_id)
            origin = await _origin_of(session, caller)
            values = self._sealer.open(push.sealed, _place(task_id, config_id))
            if access is None or origin is None or values is None:
                await session.execute(
                    _delete(task_id, config_id).where(A2APushRow.sealed == push.sealed)
                )
                await session.commit()
                return None
            return _Push(
                task_id,
                config_id,
                origin=origin,
                target=push.target,
                values=values,
                context_id=task.context_id,
                state=task.state,
                version=task.version,
                sealed=push.sealed,
            )

    async def _post(self, push: _Push) -> None:
        client = self._federation.program_client
        token, scheme, credentials = push.values
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-A2A-Notification-Token"] = token
        if credentials:
            headers["Authorization"] = f"{scheme} {credentials}"
        try:
            if client is None:
                # Stays so until the next start: the HTTPS context could not be loaded.
                raise FederationUnreachableError(unsent=True)
            answer = await client.request(
                push.origin,
                "POST",
                push.target,
                body=render_push(push.task_id, push.context_id, TaskState(push.state)),
                headers=headers,
                max_response_bytes=_MAX_ANSWER_BYTES,
                timeout=_SECONDS,
            )
            delivered = 200 <= answer.status < 300
        except FederationUnreachableError:
            delivered = False
        if delivered:
            await self._delivered(push)
        else:
            await self._failed(push.task_id, push.config_id, push.sealed)

    async def _delivered(self, push: _Push) -> None:
        this = (
            A2APushRow.task_id == push.task_id,
            A2APushRow.config_id == push.config_id,
            # Not an address that replaced this one meanwhile: each is sealed with its own nonce.
            A2APushRow.sealed == push.sealed,
        )
        async with self._session_factory() as session:
            await session.execute(
                delete(A2APushRow).where(*this)
                if push.state not in OPEN_STATES
                else update(A2APushRow)
                .where(*this)
                .values(sent_version=push.version, attempts=0, next_at=utc_now())
            )
            await session.commit()

    async def _failed(self, task_id: str, config_id: str, sealed: bytes | None) -> None:
        async with self._session_factory() as session:
            push = await session.get(A2APushRow, (task_id, config_id), with_for_update=True)
            if push is None or (sealed is not None and push.sealed != sealed):
                return
            push.attempts += 1
            push.next_at = utc_now() + min(_FIRST_WAIT * 2 ** (push.attempts - 1), _LONGEST_WAIT)
            if push.attempts >= _ENOUGH_ATTEMPTS:
                await session.delete(push)
            await session.commit()


# ------------------------------------------------------------------------------- helpers


def _place(task_id: str, config_id: str) -> str:
    return f"{task_id} {config_id}"


def _delete(task_id: str, config_id: str) -> Any:
    return delete(A2APushRow).where(
        A2APushRow.task_id == task_id, A2APushRow.config_id == config_id
    )


async def _origin_of(session: AsyncSession, caller: KeyCaller) -> InstanceOrigin | None:
    origin = await session.scalar(
        select(AgentAccessKeyRow.origin).where(
            AgentAccessKeyRow.access_key_id == caller.access_key_id
        )
    )
    return None if origin is None else InstanceOrigin(origin)
