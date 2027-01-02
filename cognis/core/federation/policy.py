"""Whether federation is active, here and toward another instance (spec section 5.1).

The one owner of that answer. Routes, workers and tools ask it and never read the
settings or the deployment state themselves.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.local import FederationUnavailableReason
from cognis.settings_schema import get_setting_spec
from cognis.store.models import Setting

MODE_KEY = "federation.mode"
ACCESS_KEYS_ENABLED_KEY = "a2a.access_keys_enabled"
TRUSTED_INSTANCES_KEY = "federation.trusted_instances"
BLOCKED_INSTANCES_KEY = "federation.blocked_instances"
_INBOUND_LIMIT_KEY = "federation.inbound_requests_per_minute"
_PRINCIPAL_LIMIT_KEY = "federation.principal_requests_per_minute"
_A2A_AGENT_LIMIT_KEY = "federation.a2a_max_concurrent_tasks_per_agent"
_A2A_PRINCIPAL_LIMIT_KEY = "federation.a2a_tasks_per_principal_per_hour"
_KEYS = (
    MODE_KEY,
    ACCESS_KEYS_ENABLED_KEY,
    TRUSTED_INSTANCES_KEY,
    BLOCKED_INSTANCES_KEY,
    _INBOUND_LIMIT_KEY,
    _PRINCIPAL_LIMIT_KEY,
    _A2A_AGENT_LIMIT_KEY,
    _A2A_PRINCIPAL_LIMIT_KEY,
)


class ProgramRefusal(StrEnum):
    """Why a program with an access key cannot use an agent here now (spec section 11.6)."""

    # The administrator turned access keys off.
    ACCESS_KEYS_DISABLED = "access_keys_disabled"
    # Nobody outside reaches this instance: it has no public HTTPS address.
    NO_PUBLIC_ADDRESS = "no_public_address"
    # The program runs at an origin on the list of blocked instances.
    ORIGIN_BLOCKED = "origin_blocked"


class FederationMode(StrEnum):
    """Who may federate with this instance."""

    OPEN = "open"
    ALLOWLIST = "allowlist"
    OFF = "off"


@dataclass(frozen=True, slots=True)
class FederationState:
    """The settings and the deployment state at one moment."""

    mode: FederationMode
    access_keys_enabled: bool
    trusted: frozenset[InstanceOrigin]
    blocked: frozenset[InstanceOrigin]
    inbound_requests_per_minute: int
    principal_requests_per_minute: int
    a2a_max_concurrent_tasks_per_agent: int
    a2a_tasks_per_principal_per_hour: int
    # Why the deployment cannot federate, whatever the settings say.
    deployment_problem: FederationUnavailableReason | None

    @property
    def unavailable_reason(self) -> FederationUnavailableReason | None:
        """Why federation is not active at all, or None when it is."""
        if self.mode is FederationMode.OFF:
            return FederationUnavailableReason.DISABLED
        return self.deployment_problem

    @property
    def active(self) -> bool:
        """Whether this instance federates with anyone."""
        return self.unavailable_reason is None

    def active_toward(self, origin: InstanceOrigin) -> bool:
        """Whether this instance federates with the one at ``origin``."""
        if not self.active or origin in self.blocked:
            return False
        return self.mode is FederationMode.OPEN or origin in self.trusted

    def program_refusal(self, origin: InstanceOrigin | None) -> ProgramRefusal | None:
        """Why a program with an access key may not use an agent here, or None when it may.

        Access keys are independent of federation (spec section 11.6): neither the mode, the
        trusted list nor this instance's signing key matter. ``origin`` is where the key's owner
        says that the program runs; a blocked one stays refused.
        """
        if not self.access_keys_enabled:
            return ProgramRefusal.ACCESS_KEYS_DISABLED
        if self.deployment_problem is FederationUnavailableReason.NO_PUBLIC_HTTPS_ORIGIN:
            return ProgramRefusal.NO_PUBLIC_ADDRESS
        if origin is not None and origin in self.blocked:
            return ProgramRefusal.ORIGIN_BLOCKED
        return None

    def trusts(self, origin: InstanceOrigin) -> bool:
        """Whether this instance tells the one at ``origin`` more than everybody, and asks it.

        The one rule for directories, packages and logins (spec sections 13.1, 13.2 and 16.2).
        """
        return origin in self.trusted and self.active_toward(origin)

    def shares_directory_with(self, origin: InstanceOrigin) -> bool:
        """Whether this instance lists its people to the one at ``origin``, and asks for theirs."""
        return self.trusts(origin)

    def accepts_logins_from(self, origin: InstanceOrigin) -> bool:
        """Whether the instance at ``origin`` may say who signs in here, in every mode."""
        return self.trusts(origin)

    @property
    def accepts_logins(self) -> bool:
        """Whether any instance may say who signs in here."""
        return any(self.trusts(origin) for origin in self.trusted)


class FederationPolicy:
    """Reads the current state. Nothing is cached, so a change is seen everywhere at once."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        deployment_problem: FederationUnavailableReason | None,
    ) -> None:
        """``deployment_problem`` is fixed until the next start of the controller."""
        self._session_factory = session_factory
        self.deployment_problem = deployment_problem

    async def read(self) -> FederationState:
        """Return the state for one request or one delivery attempt."""
        async with self._session_factory() as session:
            return await self.read_in(session)

    async def read_in(self, session: AsyncSession, *, hold: bool = False) -> FederationState:
        """Return the state for a decision that the caller's transaction makes.

        With ``hold`` nobody changes it before that transaction ends: a change that was
        confirmed is always seen, and one that comes later waits. The caller has locked the
        account before, which on SQLite already keeps all other writers out.
        """
        values: dict[str, Any] = {key: get_setting_spec(key).default for key in _KEYS}
        query = select(Setting.key, Setting.value).where(Setting.key.in_(_KEYS))
        if hold:
            query = query.with_for_update(read=True)
        values.update((await session.execute(query)).tuples().all())
        return FederationState(
            mode=FederationMode(values[MODE_KEY]),
            access_keys_enabled=values[ACCESS_KEYS_ENABLED_KEY],
            trusted=frozenset(values[TRUSTED_INSTANCES_KEY]),
            blocked=frozenset(values[BLOCKED_INSTANCES_KEY]),
            inbound_requests_per_minute=values[_INBOUND_LIMIT_KEY],
            principal_requests_per_minute=values[_PRINCIPAL_LIMIT_KEY],
            a2a_max_concurrent_tasks_per_agent=values[_A2A_AGENT_LIMIT_KEY],
            a2a_tasks_per_principal_per_hour=values[_A2A_PRINCIPAL_LIMIT_KEY],
            deployment_problem=self.deployment_problem,
        )

    async def is_active_toward(self, origin: InstanceOrigin) -> bool:
        """Answer for one instance, for callers that need nothing else."""
        return (await self.read()).active_toward(origin)
