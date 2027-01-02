"""Access keys: how a program outside Cognis uses one agent here (spec section 11.6).

The one owner of ``agent_access_keys``. The owner of an agent issues a key for it and gives it to
a program that speaks A2A. The key is the program's whole identity: a principal of its own, with
its own limits, conversations and memories. It is no person, nobody finds it, and it opens
nothing but the A2A routes of its one agent.

Issuing and showing are two steps. A key that an agent issues for its person has no secret yet:
the secret is made when the person looks at it, once, so no model, log or event ever has it.
Only its hash is stored. SHA-256 is enough, because the secret has 256 random bits.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from pydantic import BaseModel
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a_policy import (
    ACCESS_KEY_PREFIX,
    FEDERATION_STEP_PROFILE_ID,
    read_exposure,
    storable_profile,
)
from cognis.core.federation.access import FederatedAccess, GrantAccess, SharedResource, SharedType
from cognis.core.federation.destinations import PrivateDestinations, usable_federation_origin
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.instances import affected_rows, as_utc, utc_now
from cognis.core.federation.policy import FederationPolicy, FederationState, ProgramRefusal
from cognis.core.federation.text import MAX_NAME_LENGTH, clean_line
from cognis.core.federation.workers import wake_after_commit
from cognis.core.runtime import ExecutorConfigurationError, require_explicit_executor
from cognis.core.step_profiles import StepProfileRegistry, StepProfileUnavailableError
from cognis.store.federation_models import AgentAccessKeyRow
from cognis.store.models import Agent
from cognis.store.queries import lock_resource_share_transition

# What a presented key starts with. A request token of another instance never does.
SECRET_PREFIX: Final = "cak_"
MAX_KEYS: Final = 50
_SECRET: Final = re.compile(r"cak_([0-9a-f]{32})_[A-Za-z0-9_-]{43}")
# Compared with when there is no such key, so that this takes the same steps.
_NO_HASH: Final = "0" * 64
# How exact the time of the last use is.
_USE_NOTED_EVERY: Final = timedelta(minutes=5)

KeyStatus = Literal["active", "not_shown", "expired", "unavailable"]


@dataclass(frozen=True, slots=True)
class KeyCaller:
    """A program that proved to have a key. That authorizes nothing yet."""

    access_key_id: str

    @property
    def person(self) -> str:
        """What the limits of one caller count."""
        return self.access_key_id

    @property
    def place(self) -> str:
        """What the limits of everybody at one place count. A program is a place of its own."""
        return self.access_key_id


class AccessKey(BaseModel):
    """A key as its owner sees it. The secret is not part of it."""

    access_key_id: str
    agent_id: str
    name: str
    # ``not_shown``: nobody has the secret yet. ``unavailable``: it does not work at the moment,
    # for the reason in ``unavailable_reason``.
    status: KeyStatus
    unavailable_reason: ProgramRefusal | None = None
    step_profile_id: str
    returns_documents: bool
    # Where the program runs, for push notifications.
    origin: str | None
    expires_at: datetime | None
    last_used_at: datetime | None
    created_at: datetime


class AccessKeys:
    """Issues, shows, lists and revokes keys, and says what one allows now."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        policy: FederationPolicy,
        access: GrantAccess,
        step_profiles: StepProfileRegistry,
        *,
        own_origin: InstanceOrigin | None,
        private_destinations: PrivateDestinations,
    ) -> None:
        """``access`` has the live rules about whether an agent can work for others.

        ``private_destinations`` are the local hosts that the operator allows.
        """
        self._session_factory = session_factory
        self._policy = policy
        self._access = access
        self._step_profiles = step_profiles
        self._own_origin = own_origin
        self._private_destinations = private_destinations

    # --- For the owner ---

    async def issue(
        self,
        owner_email: str,
        agent_id: str,
        *,
        name: str,
        expires_at: datetime | None = None,
        step_profile_id: str | None = None,
        returns_documents: bool | None = None,
        origin: str | None = None,
    ) -> AccessKey:
        """Create a key that nobody can use before :meth:`show`.

        What is left out is what people on other instances get from this agent. Raises
        :class:`FederationSharingError`, as every method for the owner.
        """
        name = clean_line(name, MAX_NAME_LENGTH)
        if not name:
            raise _invalid("Name the program that gets this key.")
        now = utc_now()
        if expires_at is not None and (expires_at.tzinfo is None or expires_at <= now):
            raise _invalid("The key has to expire in the future.")
        place = self._parse_origin(origin)
        await self._require_keys()
        async with self._session_factory() as session:
            await self._owned(session, owner_email, agent_id)
            exposure = await read_exposure(session, agent_id)
        assert exposure is not None
        try:
            profile = await storable_profile(
                self._step_profiles, step_profile_id or exposure.step_profile_id
            )
        except StepProfileUnavailableError as exc:
            raise _invalid(exc.message) from exc
        row = AgentAccessKeyRow(
            access_key_id=f"{ACCESS_KEY_PREFIX}{uuid.uuid4().hex}",
            agent_id=agent_id,
            owner_email=owner_email,
            name=name,
            step_profile_id=profile,
            returns_documents=(
                exposure.returns_documents if returns_documents is None else returns_documents
            ),
            origin=place,
            expires_at=expires_at,
            created_at=now,
        )
        async with self._session_factory() as session:
            # Archiving the agent waits for this, or the other way round.
            await lock_resource_share_transition(
                session, resource_type="agent", resource_id=agent_id
            )
            agent = await self._owned(session, owner_email, agent_id)
            if agent.status == "archived":
                raise _unknown()
            try:
                require_explicit_executor(agent.execution)
            except ExecutorConfigurationError as exc:
                raise _refused(400, "executor_configuration_invalid", str(exc)) from exc
            issued = await session.scalar(
                select(func.count()).select_from(AgentAccessKeyRow).where(*_live(agent_id))
            )
            if (issued or 0) >= MAX_KEYS:
                raise _refused(409, "too_many", f"An agent can have up to {MAX_KEYS} keys.")
            session.add(row)
            await session.commit()
        return _described(row, await self._policy.read())

    async def show(self, owner_email: str, agent_id: str, access_key_id: str) -> str:
        """Make the secret of a key and return it, the first time only."""
        await self._require_keys()
        secret = f"{SECRET_PREFIX}{access_key_id.removeprefix(ACCESS_KEY_PREFIX)}_" + (
            secrets.token_urlsafe(32)
        )
        async with self._session_factory() as session:
            await self._owned(session, owner_email, agent_id)
            shown = await session.execute(
                update(AgentAccessKeyRow)
                .where(
                    AgentAccessKeyRow.access_key_id == access_key_id,
                    AgentAccessKeyRow.owner_email == owner_email,
                    *_live(agent_id),
                    AgentAccessKeyRow.secret_hash.is_(None),
                )
                .values(secret_hash=_hash(secret))
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        if not affected_rows(shown):
            raise _refused(
                409,
                "already_shown",
                "This key was shown before and cannot be shown again. Revoke it and issue another "
                "one.",
            )
        return secret

    async def list_keys(
        self, owner_email: str, agent_id: str
    ) -> tuple[list[AccessKey], ProgramRefusal | None]:
        """List the keys that were not revoked, the newest first.

        Also says why no key works here at the moment, or None.
        """
        async with self._session_factory() as session:
            await self._owned(session, owner_email, agent_id)
            state = await self._policy.read_in(session)
            rows = await session.scalars(
                select(AgentAccessKeyRow)
                .where(AgentAccessKeyRow.owner_email == owner_email, *_live(agent_id))
                .order_by(
                    AgentAccessKeyRow.created_at.desc(), AgentAccessKeyRow.access_key_id.desc()
                )
            )
            return [_described(row, state) for row in rows], state.program_refusal(None)

    async def revoke(self, owner_email: str, agent_id: str, access_key_id: str) -> None:
        """End a key for good. Repeating it changes nothing."""
        async with self._session_factory() as session:
            await self._owned(session, owner_email, agent_id)
            row = await session.scalar(
                select(AgentAccessKeyRow)
                .where(
                    AgentAccessKeyRow.access_key_id == access_key_id,
                    AgentAccessKeyRow.agent_id == agent_id,
                    AgentAccessKeyRow.owner_email == owner_email,
                )
                .with_for_update()
            )
            if row is None:
                raise _refused(404, "not_found", "This access key does not exist.")
            if row.revoked_at is None:
                row.revoked_at = utc_now()
                row.secret_hash = None
                # Whoever follows a task hears that at once.
                await wake_after_commit(session)
            await session.commit()

    @staticmethod
    async def _owned(session: AsyncSession, owner_email: str, agent_id: str) -> Agent:
        agent = await session.get(Agent, agent_id)
        if agent is None or agent.owner_email != owner_email:
            raise _unknown()
        return agent

    async def _require_keys(self) -> None:
        refusal = (await self._policy.read()).program_refusal(None)
        if refusal is ProgramRefusal.ACCESS_KEYS_DISABLED:
            raise _refused(409, refusal.value, "Access keys are turned off on this Cognis.")
        if refusal is ProgramRefusal.NO_PUBLIC_ADDRESS:
            raise _refused(
                409,
                refusal.value,
                "This Cognis has no public HTTPS address, so no program could reach it.",
            )

    def _parse_origin(self, value: str | None) -> InstanceOrigin | None:
        if value is None or not value.strip():
            return None
        origin = usable_federation_origin(value.strip(), self._private_destinations)
        if origin is None:
            raise _invalid(
                "Enter the address of the program as https://host. It cannot be a local one."
            )
        if origin == self._own_origin:
            raise _invalid("This is the address of this Cognis, not of a program elsewhere.")
        return origin

    # --- For the program ---

    async def authenticate(self, presented: str) -> KeyCaller | None:
        """Return whose key this is, or None. Whether it allows anything is another question."""
        access_key_id = claimed_key(presented)
        async with self._session_factory() as session:
            stored = await session.scalar(
                select(AgentAccessKeyRow.secret_hash).where(
                    AgentAccessKeyRow.access_key_id == access_key_id
                )
            )
        matches = hmac.compare_digest(_hash(presented), stored or _NO_HASH)
        return KeyCaller(access_key_id) if access_key_id and stored and matches else None

    async def authorize(
        self, session: AsyncSession, caller: KeyCaller, agent_id: str, *, lock: bool = False
    ) -> FederatedAccess | None:
        """Decide whether the program may use the agent now. None means no, for every reason.

        ``RemoteAgents.authorize`` asks this for every request and every turn.
        """
        statement = (
            select(AgentAccessKeyRow)
            .where(
                AgentAccessKeyRow.access_key_id == caller.access_key_id,
                AgentAccessKeyRow.secret_hash.is_not(None),
                *_live(agent_id),
            )
            .execution_options(populate_existing=True)
        )
        key = await session.scalar(statement.with_for_update() if lock else statement)
        if key is None or _has_expired(key):
            return None
        if _refusal(key, await self._policy.read_in(session)) is not None:
            return None
        resource = SharedResource(SharedType.AGENT, agent_id)
        title = await self._access.title(session, resource, key.owner_email)
        if title is None:
            return None
        return FederatedAccess(
            grant_id=key.access_key_id,
            grant_version=1,
            principal_id=key.access_key_id,
            handle=key.name,
            owner_email=key.owner_email,
            resource=resource,
            title=title,
            capabilities=frozenset(),
        )

    async def note_use(self, caller: KeyCaller) -> None:
        """Remember for the owner that the key is in use."""
        now = utc_now()
        async with self._session_factory() as session:
            noted = await session.execute(
                update(AgentAccessKeyRow)
                .where(
                    AgentAccessKeyRow.access_key_id == caller.access_key_id,
                    or_(
                        AgentAccessKeyRow.last_used_at.is_(None),
                        AgentAccessKeyRow.last_used_at < now - _USE_NOTED_EVERY,
                    ),
                )
                .values(last_used_at=now)
                .execution_options(synchronize_session=False)
            )
            if affected_rows(noted):
                await session.commit()


async def revoke_keys_of_agents(session: AsyncSession, agent_ids: Iterable[str]) -> None:
    """End every key of agents that are being archived. Never commits."""
    ended = await session.execute(
        update(AgentAccessKeyRow)
        .where(AgentAccessKeyRow.agent_id.in_(list(agent_ids)), _not_revoked())
        .values(revoked_at=utc_now(), secret_hash=None)
        .execution_options(synchronize_session=False)
    )
    if affected_rows(ended):
        await wake_after_commit(session)


def claimed_key(presented: str) -> str:
    """Return the ID that a presented key names, or nothing if it cannot be one."""
    match = _SECRET.fullmatch(presented)
    return f"{ACCESS_KEY_PREFIX}{match[1]}" if match else ""


# ------------------------------------------------------------------------------- helpers


def _not_revoked() -> Any:
    return AgentAccessKeyRow.revoked_at.is_(None)


def _live(agent_id: str) -> tuple[Any, Any]:
    return AgentAccessKeyRow.agent_id == agent_id, _not_revoked()


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _has_expired(key: AgentAccessKeyRow) -> bool:
    return key.expires_at is not None and as_utc(key.expires_at) <= utc_now()


def _refusal(key: AgentAccessKeyRow, state: FederationState) -> ProgramRefusal | None:
    return state.program_refusal(None if key.origin is None else InstanceOrigin(key.origin))


def _described(key: AgentAccessKeyRow, state: FederationState) -> AccessKey:
    status: KeyStatus = "active"
    refusal = None
    if _has_expired(key):
        status = "expired"
    elif (refusal := _refusal(key, state)) is not None:
        status = "unavailable"
    elif key.secret_hash is None:
        status = "not_shown"
    return AccessKey(
        access_key_id=key.access_key_id,
        agent_id=key.agent_id,
        name=key.name,
        status=status,
        unavailable_reason=refusal,
        step_profile_id=key.step_profile_id or FEDERATION_STEP_PROFILE_ID,
        returns_documents=key.returns_documents,
        origin=key.origin,
        expires_at=None if key.expires_at is None else as_utc(key.expires_at),
        last_used_at=None if key.last_used_at is None else as_utc(key.last_used_at),
        created_at=as_utc(key.created_at),
    )


def _refused(status: int, code: str, message: str) -> FederationSharingError:
    return FederationSharingError(status, code, message)


def _invalid(message: str) -> FederationSharingError:
    return _refused(400, "validation_error", message)


def _unknown() -> FederationSharingError:
    return _refused(404, "not_found", "Agent not found")
