"""The way in for programs with an access key: who asks, and how often they may be wrong.

Beside :class:`FederationGate`, which proves other instances by their signature, and independent
of it: keys work in every federation mode and without this instance's federation key, unless
the administrator turned them off (``a2a.access_keys_enabled``). Whatever is
wrong with a key gets the same answer: a key that is missing, unknown, expired or revoked, one of
another agent, an agent that does not exist, and an owner who is disabled.

Wrong keys are counted for the address they come from and for the key they claim to be. Whoever
reached a limit is refused before the key is looked at, so a right one is refused as well for the
rest of the minute. A key that is only outdated reaches its own limit long before that of its
address, and so does not lock out the others there.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.access_keys import AccessKeys, KeyCaller, claimed_key
from cognis.core.a2a.agents import RemoteAgents
from cognis.core.federation.gate import (
    CLIENT_FACTOR,
    FederationInactiveError,
    FederationRateLimitedError,
    RateLimit,
)
from cognis.core.federation.key_source import client_network
from cognis.core.federation.policy import FederationPolicy, ProgramRefusal
from cognis.core.federation.tokens import FederationAuthError

WRONG_PER_ADDRESS: Final = 60
WRONG_PER_KEY: Final = 10


class KeyGate:
    """Admits requests of programs. The limits are those of one replica."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        policy: FederationPolicy,
        keys: AccessKeys,
        agents: RemoteAgents,
    ) -> None:
        """``keys`` says whose a key is, and ``agents`` what it allows."""
        self._session_factory = session_factory
        self._policy = policy
        self._keys = keys
        self._agents = agents
        self._clients = RateLimit("program_client")
        self._wrong_from = RateLimit("access_key_address")
        self._wrong_for = RateLimit("access_key")
        self._programs = RateLimit("program")

    async def admit(self, presented: str, agent_id: str, *, client_ip: str) -> KeyCaller:
        """Return the program that may use the agent now.

        Raises :class:`FederationInactiveError` while no key can work here, so the routes do
        not exist, :class:`FederationRateLimitedError`, and :class:`FederationAuthError`, which
        is the same for every other reason.
        """
        state = await self._policy.read()
        if state.program_refusal(None) in (
            ProgramRefusal.ACCESS_KEYS_DISABLED,
            ProgramRefusal.NO_PUBLIC_ADDRESS,
        ):
            raise FederationInactiveError
        address, claimed = client_network(client_ip), claimed_key(presented)
        await self._clients.check(address, CLIENT_FACTOR * state.inbound_requests_per_minute)
        if await self._wrong_from.is_reached(address, WRONG_PER_ADDRESS) or (
            claimed and await self._wrong_for.is_reached(claimed, WRONG_PER_KEY)
        ):
            raise FederationRateLimitedError
        caller = await self._keys.authenticate(presented)
        if caller is None or not await self._may_use(caller, agent_id):
            await self._wrong_from.count(address, WRONG_PER_ADDRESS)
            if claimed:
                await self._wrong_for.count(claimed, WRONG_PER_KEY)
            raise FederationAuthError
        await self._programs.check(caller.access_key_id, state.principal_requests_per_minute)
        await self._keys.note_use(caller)
        return caller

    async def _may_use(self, caller: KeyCaller, agent_id: str) -> bool:
        async with self._session_factory() as session:
            return await self._agents.authorize(session, caller, agent_id) is not None
