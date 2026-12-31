"""Agents outside Cognis that people here added by their Agent Card (spec section 11.5).

The one owner of ``external_agents``. Such an agent belongs to the person who added it: nobody
shared it with them, so what that person confirmed is the whole authority. What they confirmed is
the origin of the card and how this instance authenticates there. Everything else in the card can
change at any time, and does so here once the card is read again:

- a request goes only to an address at the origin of the card;
- a card that asks for another way in than the confirmed one stops the agent until the person
  looked at it, and so does a card that cannot be used any more.

``federation.mode``, the trusted and the blocked instances hold for an external agent by its
origin, as for another Cognis. What the card says is foreign and is cleaned before it is stored.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final, Literal
from weakref import WeakValueDictionary

from pydantic import BaseModel
from sqlalchemy import delete, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.external_credentials import ExternalCredentials, WayInUse
from cognis.core.a2a.reasons import (
    EXTERNAL_REASONS,
    ExternalReason,
    ExternalTaskError,
    Reason,
)
from cognis.core.a2a_remote import EXTERNAL_PREFIX, remote_agent_alias
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.foreign_content import ForeignText
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import (
    InstanceOrigin,
    InvalidIdentityError,
    origin_authority,
    parse_address,
)
from cognis.core.federation.instances import as_utc, utc_now
from cognis.core.federation.policy import FederationState
from cognis.core.federation.service import FederationRuntime, FederationService
from cognis.core.federation.text import MAX_NAME_LENGTH, clean_line
from cognis.core.federation.transport import FederationUnreachableError
from cognis.logging import get_logger
from cognis.providers.a2a.external import (
    WELL_KNOWN_CARD,
    AuthOffer,
    Binding,
    CardProblem,
    Endpoint,
    ExternalCard,
    UnusableCardError,
    parse_card,
)
from cognis.security import RequestRateLimiter
from cognis.store.federation_models import A2ARemoteTaskRow, ExternalAgentRow
from cognis.store.models import User
from cognis.store.queries import lock_user

logger = get_logger(__name__)

MAX_AGENTS: Final = 100
_MAX_DESCRIPTION: Final = 2000
_MAX_CARD_BYTES: Final = 256 * 1024
# How long a card counts. What it asks for is checked again before the next request.
CARD_LIFETIME: Final = timedelta(minutes=10)
# How many cards a person can ask for in a minute.
_CARDS_PER_MINUTE: Final = 30

_PROBLEMS: Final = {
    CardProblem.NOT_A_CARD: "There is no Agent Card at this address. Ask whoever runs the agent "
    "for it. It often ends with /.well-known/agent-card.json.",
    CardProblem.OLD_VERSION: "This agent speaks another version of A2A. Cognis needs version 1.0.",
    CardProblem.BINDING: "This agent takes requests in a way that Cognis does not speak. It needs "
    "HTTP+JSON or JSON-RPC.",
    CardProblem.ENDPOINT_ELSEWHERE: "The card sends requests to another server than its own. "
    "Cognis does not follow that.",
    CardProblem.AUTHENTICATION: "This agent asks for a way to authenticate that Cognis does not "
    "have. Cognis can send a bearer token, an API key in a header, or OAuth client credentials.",
    CardProblem.EXTENSION: "This agent needs an extension of A2A that Cognis does not have.",
}

_ASKS_FOR_MORE: Final = (
    "The agent asks for a way to authenticate that you did not confirm yet. Nothing is sent to "
    "it until you look at it."
)

WayInKind = Literal["none", "bearer", "api_key", "oauth2"]
ExternalStatus = Literal["ready", "review", "unavailable"]
# What a person has to look at: a card that cannot be used, another way in than the confirmed one,
# or a credential that is gone or for another website now.
Review = Literal["card", "way_in", "credential"]


class ExternalSkill(BaseModel):
    """Something that an external agent says it can do."""

    name: str
    description: str


class WayIn(BaseModel):
    """How an external agent wants to know who asks."""

    kind: WayInKind
    # The header that takes an API key.
    header: str | None = None
    # Who gets the client credentials, and what they are for.
    token_url: str | None = None
    scopes: list[str] = []


class ExternalCardView(BaseModel):
    """What the Agent Card says, cleaned. All of it is what the agent claims."""

    name: str
    description: str
    provider: str
    # The host that serves the card and takes every request.
    host: str
    card_url: str
    skills: list[ExternalSkill]
    # Whether the answer can be read while it is written.
    streaming: bool
    # Whether it takes other files than text. Which ones is checked for each message.
    takes_files: bool
    ways_in: list[WayIn]
    # Names exactly what the person saw of the ways in, to confirm it.
    terms: str


class ExternalAgent(BaseModel):
    """An external agent of one person."""

    external_agent_id: str
    # What the person and their agents here call it, to start a conversation with it.
    agent_id: str
    name: str
    # The person's own name for it, if they gave one.
    own_name: str | None
    # ``review``: it asks for something that the person did not confirm, or its card cannot be
    # used. ``unavailable``: federation is off, here or toward its host.
    status: ExternalStatus
    review: Review | None
    # The same in words of this instance.
    problem: str | None
    card: ExternalCardView
    # What the person confirmed, and with which stored credential, never its value.
    way_in: WayIn
    credential: str | None
    client_id: str | None
    local_conversation_id: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Choice:
    """How a person wants to authenticate, of what they saw in the card."""

    # The place in ``ways_in``.
    way_in: int = 0
    # ``$credential:<id>.<field>`` of the token, the key or the client secret.
    credential: str = ""
    # For client credentials: the ID, or a reference to it. The username of the same credential
    # when it is empty.
    client_id: str = ""


@dataclass(frozen=True, slots=True)
class ExternalAccess:
    """Proof that a person may use an external agent now. Get it for every request."""

    external_agent_id: str
    email: str
    name: str
    origin: InstanceOrigin
    # The origin of this instance.
    here: InstanceOrigin
    endpoint: Endpoint
    streaming: bool
    # Media types that it takes, as :func:`takes_type` reads them.
    input_modes: tuple[str, ...]
    # How to authenticate, or None without.
    use: WayInUse | None
    card_read_at: datetime


class ExternalAgents:
    """Adds, changes and finds the external agents of people here."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        credentials: ExternalCredentials,
    ) -> None:
        """``federation`` decides whom this instance works with, and owns the transport."""
        self._session_factory = session_factory
        self._federation = federation
        self.credentials = credentials
        self._reading: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._limiter = RequestRateLimiter(
            read_requests_per_minute=0,
            write_requests_per_minute=_CARDS_PER_MINUTE,
            max_state_entries=10_000,
        )

    # --- For the person ---

    async def preview(self, email: str, url: str) -> ExternalCardView:
        """Read the card at an address and store nothing.

        Raises :class:`FederationSharingError`, as every method for the person.
        """
        origin, target = _card_address(url)
        return _view(origin, target, await self._ask(email, origin, target))

    async def add(
        self,
        email: str,
        url: str,
        *,
        terms: str,
        name: str = "",
        choice: Choice = Choice(),
    ) -> ExternalAgent:
        """Add the agent whose card the person saw. ``terms`` are those of the preview."""
        origin, target = _card_address(url)
        card = await self._seen(email, origin, target, terms)
        access = await self._chosen(email, origin, _offer(card, choice), choice)
        return await self._store(email, origin, target, card, name=name, access=access)

    async def add_by_agent(
        self, email: str, agent_id: str, url: str, *, terms: str, name: str, choice: Choice
    ) -> tuple[ExternalAgent, str | None]:
        """Let the person's own agent add one for them.

        The card can come from somebody who wants a credential of the person, and the agent can
        believe what it says. So the agent decides alone only about a credential that it was
        granted and that belongs there. Everything else waits for the person. Returns also why
        the credential was left out, if it was.
        """
        origin, target = _card_address(url)
        card = await self._seen(email, origin, target, terms)
        access = left_out = None
        if choice.credential.strip() and (offer := _offer(card, choice)) is not None:
            left_out = await self.credentials.why_not_by_agent(
                email, agent_id, origin, offer, choice.credential, choice.client_id
            )
            if left_out is None:
                access = await self._chosen(email, origin, offer, choice)
        added = await self._store(email, origin, target, card, name=name, access=access)
        return added, left_out

    async def _seen(
        self, email: str, origin: InstanceOrigin, target: str, terms: str
    ) -> dict[str, Any]:
        """Read the card, if it still asks for what the person or their agent saw."""
        card = await self._ask(email, origin, target)
        if _terms(origin, card) != terms:
            raise _changed()
        return card

    async def _store(
        self,
        email: str,
        origin: InstanceOrigin,
        target: str,
        card: dict[str, Any],
        *,
        name: str,
        access: dict[str, Any] | None,
    ) -> ExternalAgent:
        now = utc_now()
        row = ExternalAgentRow(
            external_agent_id=f"{EXTERNAL_PREFIX}{uuid.uuid4().hex}",
            owner_email=email,
            name=_own_name(name),
            origin=origin,
            card_target=target,
            card=card,
            card_read_at=now,
            access=access,
            version=1,
            created_at=now,
            updated_at=now,
        )
        async with self._session_factory() as session:
            # One person's requests wait for each other, so none passes the limit.
            user = await lock_user(session, email, no_key=True)
            if user is None or not user.is_active:
                raise _unknown()
            added = (await session.scalars(_of(email))).all()
            if any((other.origin, other.card_target) == (origin, target) for other in added):
                raise _refused(409, "already_added", "You already added this agent.")
            if len(added) >= MAX_AGENTS:
                raise _refused(409, "too_many", f"You can add up to {MAX_AGENTS} external agents.")
            session.add(row)
            await session.commit()
        return await self.get(email, row.external_agent_id)

    async def list_agents(self, email: str) -> list[ExternalAgent]:
        """List a person's external agents by their names."""
        async with self._session_factory() as session:
            state = await self._federation.policy.read_in(session)
            rows = (await session.scalars(_of(email))).all()
            usable = await self.credentials.usable(
                session, email, [(row.origin, _use(row)) for row in rows]
            )
        agents = [_agent(row, state, usable) for row in rows]
        return sorted(agents, key=lambda one: one.name.casefold())

    async def get(self, email: str, external_agent_id: str) -> ExternalAgent:
        """Return one of them as it is stored here."""
        async with self._session_factory() as session:
            state = await self._federation.policy.read_in(session)
            row = await self._own(session, email, external_agent_id)
            usable = await self.credentials.usable(session, email, [(row.origin, _use(row))])
        return _agent(row, state, usable)

    async def confirm(
        self, email: str, external_agent_id: str, *, terms: str, choice: Choice
    ) -> ExternalAgent:
        """Agree to what the card asks for now, or choose another credential for it.

        ``terms`` are those of the card that the person saw.
        """
        async with self._session_factory() as session:
            row = await self._own(session, email, external_agent_id)
        # What is stored comes from this card, so it has to be the one that the person saw.
        if _terms(row.origin, row.card) != terms:
            raise _changed()
        access = await self._chosen(email, row.origin, _offer(row.card, choice), choice)
        async with self._session_factory() as session:
            row = await self._own(session, email, external_agent_id, lock=True)
            # The credential was read meanwhile, and the card can be another one now.
            if _terms(row.origin, row.card) != terms:
                raise _changed()
            _touch(row, access=access)
            await session.commit()
        return await self.get(email, external_agent_id)

    async def _chosen(
        self, email: str, origin: str, offer: AuthOffer | None, choice: Choice
    ) -> dict[str, Any] | None:
        """Return what to store for a choice, or None without authentication."""
        if offer is None:
            return None
        if not choice.credential.strip():
            raise _refused(422, "credential_needed", "Choose a credential for this agent.")
        use = await self.credentials.check(
            email, origin, offer, choice.credential, choice.client_id
        )
        return {**asdict(offer), "credential": use.credential, "client_id": use.client_id}

    async def rename(self, email: str, external_agent_id: str, name: str) -> ExternalAgent:
        """Give it a name of the person's own. An empty one brings that of the card back."""
        async with self._session_factory() as session:
            row = await self._own(session, email, external_agent_id, lock=True)
            _touch(row, name=_own_name(name))
            await session.commit()
        return await self.get(email, external_agent_id)

    async def refresh(self, email: str, external_agent_id: str) -> ExternalAgent:
        """Read the card again now."""
        async with self._session_factory() as session:
            row = await self._own(session, email, external_agent_id)
        try:
            await self._limit(email)
            await self._read_again(row)
        except FederationUnreachableError:
            raise _silent() from None
        return await self.get(email, external_agent_id)

    async def remove(self, email: str, external_agent_id: str) -> None:
        """End the use of an agent. Its conversations stay, and their turns end."""
        async with self._session_factory() as session:
            row = await self._own(session, email, external_agent_id, lock=True)
            _touch(row, removed_at=utc_now(), access=None)
            await session.commit()

    # --- For conversations ---

    async def access(self, email: str, external_agent_id: str) -> ExternalAccess:
        """Return the access that a person has now. Raises :class:`ExternalTaskError`."""
        async with self._session_factory() as session:
            row = await session.scalar(
                _of(email)
                .join(User, User.email == ExternalAgentRow.owner_email)
                .where(
                    ExternalAgentRow.external_agent_id == external_agent_id,
                    User.is_active.is_(True),
                )
            )
            state = await self._federation.policy.read_in(session)
        if row is None:
            raise ExternalTaskError(Reason.ACCESS_ENDED)
        runtime = self._federation.runtime
        if runtime is None or not state.active_toward(InstanceOrigin(row.origin)):
            raise ExternalTaskError(Reason.INACTIVE)
        try:
            return _access(row, runtime.local.origin)
        except ExternalTaskError:
            if _is_fresh(as_utc(row.card_read_at)):
                raise
            # The agent may have repaired its card, so nobody has to look at it.
            try:
                await self._renew(external_agent_id)
            except FederationUnreachableError:
                raise ExternalTaskError(ExternalReason.REVIEW) from None
        return await self.access(email, external_agent_id)

    async def current(self, access: ExternalAccess) -> ExternalAccess:
        """Make sure that the card still says what the access is based on.

        Raises :class:`ExternalTaskError`, and :class:`FederationUnreachableError` when nobody
        can tell.
        """
        if _is_fresh(access.card_read_at):
            return access
        await self._renew(access.external_agent_id)
        return await self.access(access.email, access.external_agent_id)

    async def note_chat(self, external_agent_id: str, conversation_id: str) -> None:
        """Remember the person's latest chat with an agent."""
        async with self._session_factory() as session:
            await session.execute(
                update(ExternalAgentRow)
                .where(ExternalAgentRow.external_agent_id == external_agent_id)
                .values(local_conversation_id=conversation_id)
            )
            await session.commit()

    async def tidy(self, session: AsyncSession) -> None:
        """Forget removed agents that no message refers to any more. Never commits."""
        await session.execute(
            delete(ExternalAgentRow).where(
                ExternalAgentRow.removed_at.is_not(None),
                ~exists().where(
                    A2ARemoteTaskRow.external_agent_id == ExternalAgentRow.external_agent_id
                ),
            )
        )

    # --- The card ---

    async def _ask(self, email: str, origin: InstanceOrigin, target: str) -> dict[str, Any]:
        """Read a card for a person who looks at it. Returns what is kept of it."""
        runtime = self._federation.runtime
        state = await self._federation.policy.read()
        if runtime is None or not state.active:
            raise _refused(404, "federation_inactive", "Federation is not active here.")
        if origin == runtime.local.origin:
            raise _refused(
                422, "own_instance", "This address is this Cognis itself. Use the agent directly."
            )
        if not state.active_toward(origin):
            raise _refused(
                409, "host_not_allowed", "Your administrator does not allow agents on this host."
            )
        await self._limit(email)
        try:
            return await self._fetch(runtime, email, origin, target)
        except UnusableCardError as exc:
            raise _refused(422, exc.problem.value, _PROBLEMS[exc.problem]) from None
        except FederationUnreachableError:
            raise _silent() from None

    async def _limit(self, email: str) -> None:
        if not await self._limiter.allow(user_key=email, path="", method="POST"):
            raise _refused(429, "rate_limited", "Too many addresses at once. Try again later.")

    @staticmethod
    async def _fetch(
        runtime: FederationRuntime, email: str, origin: InstanceOrigin, target: str
    ) -> dict[str, Any]:
        """Read a card and return what is kept of it."""
        answer = await runtime.client.request(
            origin,
            "GET",
            target,
            headers={"Accept": "application/json", "A2A-Version": "1.0"},
            max_response_bytes=_MAX_CARD_BYTES,
        )
        if answer.status == 429 or answer.status >= 500:
            raise FederationUnreachableError
        if answer.status != 200:
            raise UnusableCardError(CardProblem.NOT_A_CARD)
        return await foreign_work(
            email,
            origin,
            lambda: _stored(parse_card(answer.body, origin), origin, runtime.local.origin),
        )

    async def _renew(self, external_agent_id: str) -> None:
        """Read a card that is too old. Whoever waited finds the one that the first one read."""
        async with self._reading.setdefault(external_agent_id, asyncio.Lock()):
            async with self._session_factory() as session:
                row = await session.get(ExternalAgentRow, external_agent_id)
            if row is not None and not _is_fresh(as_utc(row.card_read_at)):
                await self._read_again(row)

    async def _read_again(self, row: ExternalAgentRow) -> None:
        """Store what the card says now, or why it cannot be used."""
        origin = InstanceOrigin(row.origin)
        runtime = self._federation.runtime
        if runtime is None or not await self._federation.policy.is_active_toward(origin):
            raise FederationUnreachableError
        # Taken before the request: what the agent changes while it answers counts from then on.
        now = utc_now()
        values: dict[str, Any]
        try:
            card = await self._fetch(runtime, row.owner_email, origin, row.card_target)
            values = {"card": card, "card_problem": None}
        except UnusableCardError as exc:
            values = {"card_problem": exc.problem.value}
        async with self._session_factory() as session:
            # An older answer must not replace a newer one.
            await session.execute(
                update(ExternalAgentRow)
                .where(
                    ExternalAgentRow.external_agent_id == row.external_agent_id,
                    ExternalAgentRow.card_read_at < now,
                )
                .values(
                    card_read_at=now,
                    version=ExternalAgentRow.version + 1,
                    updated_at=now,
                    **values,
                )
            )
            await session.commit()

    @staticmethod
    async def _own(
        session: AsyncSession, email: str, external_agent_id: str, *, lock: bool = False
    ) -> ExternalAgentRow:
        wanted = _of(email).where(ExternalAgentRow.external_agent_id == external_agent_id)
        row: ExternalAgentRow | None = await session.scalar(
            wanted.with_for_update() if lock else wanted
        )
        if row is None:
            raise _unknown()
        return row


# ------------------------------------------------------------------------------- helpers


def _is_fresh(card_read_at: datetime) -> bool:
    return utc_now() - card_read_at < CARD_LIFETIME


def _of(email: str) -> Any:
    return select(ExternalAgentRow).where(
        ExternalAgentRow.owner_email == email, ExternalAgentRow.removed_at.is_(None)
    )


def _touch(row: ExternalAgentRow, **values: Any) -> None:
    for name, value in values.items():
        setattr(row, name, value)
    row.version += 1
    row.updated_at = utc_now()


def _own_name(name: str) -> str | None:
    return clean_line(name, MAX_NAME_LENGTH) or None


def _card_address(url: str) -> tuple[InstanceOrigin, str]:
    """Return where a card is. A bare host stands for the usual place."""
    address = url.strip()
    try:
        # People write a host as it stands on a page, without the scheme.
        origin, target = parse_address(address if "://" in address else f"https://{address}")
    except InvalidIdentityError:
        raise _refused(
            422, "invalid_address", "Enter the address of an Agent Card. It begins with https://."
        ) from None
    return origin, target if target not in {"", "/"} else WELL_KNOWN_CARD


def _stored(card: ExternalCard, origin: InstanceOrigin, here: InstanceOrigin) -> dict[str, Any]:
    """Return what is kept of a card, cleaned."""
    foreign = ForeignText(origin, here=here)

    def line(value: str, limit: int) -> str:
        return foreign.text(clean_line(value, limit))

    return {
        "name": line(card.name, MAX_NAME_LENGTH) or origin_authority(origin),
        "description": line(card.description, _MAX_DESCRIPTION),
        "provider": line(card.provider, MAX_NAME_LENGTH),
        "version": line(card.version, 64),
        "skills": [
            [line(name, MAX_NAME_LENGTH), line(description, 500)]
            for name, description in card.skills
        ],
        "streaming": card.streaming,
        "input_modes": list(card.input_modes),
        "endpoint": {
            "binding": card.endpoint.binding.value,
            "path": card.endpoint.path,
            "tenant": card.endpoint.tenant,
        },
        "open": card.is_open,
        "offers": [asdict(offer) for offer in card.auth],
    }


def _offers(card: dict[str, Any]) -> list[AuthOffer]:
    return [AuthOffer(**{**offer, "scopes": tuple(offer["scopes"])}) for offer in card["offers"]]


def _offer(card: dict[str, Any], choice: Choice) -> AuthOffer | None:
    """Return the chosen way in, or None for the one without authentication."""
    ways: list[AuthOffer | None] = [*([None] if card["open"] else []), *_offers(card)]
    if not 0 <= choice.way_in < len(ways):
        raise _refused(422, "unknown_way_in", "The agent does not offer this way in.")
    return ways[choice.way_in]


def _terms(origin: str, card: dict[str, Any]) -> str:
    asked = json.dumps([origin, card["open"], card["offers"]], sort_keys=True)
    return hashlib.sha256(asked.encode()).hexdigest()[:32]


def _way_in(offer: AuthOffer | None) -> WayIn:
    if offer is None:
        return WayIn(kind="none")
    return WayIn(
        kind=offer.kind,
        header=offer.header or None,
        token_url=offer.token_url or None,
        scopes=list(offer.scopes),
    )


def _view(origin: str, target: str, card: dict[str, Any]) -> ExternalCardView:
    ways_in = [_way_in(offer) for offer in _offers(card)]
    text_only = {"text", "text/plain", "text/markdown", "application/json"}
    return ExternalCardView(
        name=card["name"],
        description=card["description"],
        provider=card["provider"],
        host=origin_authority(InstanceOrigin(origin)),
        card_url=f"{origin}{target}",
        skills=[ExternalSkill(name=name, description=text) for name, text in card["skills"]],
        streaming=card["streaming"],
        takes_files=not set(card["input_modes"]) <= text_only,
        ways_in=[_way_in(None), *ways_in] if card["open"] else ways_in,
        terms=_terms(origin, card),
    )


def _use(row: ExternalAgentRow) -> WayInUse | None:
    """Return what the person agreed to."""
    if row.access is None:
        return None
    offer = AuthOffer(
        kind=row.access["kind"],
        header=row.access["header"],
        token_url=row.access["token_url"],
        scopes=tuple(row.access["scopes"]),
    )
    return WayInUse(offer, row.access["credential"], row.access["client_id"])


def _use_now(row: ExternalAgentRow) -> WayInUse | None:
    """Return how to authenticate now: within what the card asks and the person confirmed.

    None without authentication. Raises :class:`ExternalTaskError` when they do not agree.
    """
    if row.card_problem is not None:
        raise ExternalTaskError(ExternalReason.REVIEW)
    confirmed = _use(row)
    if confirmed is not None:
        for asked in _offers(row.card):
            if confirmed.offer.covers(asked):
                # Never more than it asks for.
                return replace(confirmed, offer=replace(confirmed.offer, scopes=asked.scopes))
    if row.card["open"]:
        # It does not ask any more, so nothing is sent.
        return None
    raise ExternalTaskError(ExternalReason.REVIEW)


def _access(row: ExternalAgentRow, here: InstanceOrigin) -> ExternalAccess:
    use = _use_now(row)
    origin = InstanceOrigin(row.origin)
    place = row.card["endpoint"]
    return ExternalAccess(
        external_agent_id=row.external_agent_id,
        email=row.owner_email,
        name=row.name or row.card["name"],
        origin=origin,
        here=here,
        endpoint=Endpoint(origin, Binding(place["binding"]), place["path"], place["tenant"]),
        streaming=row.card["streaming"],
        input_modes=tuple(row.card["input_modes"]),
        use=use,
        card_read_at=as_utc(row.card_read_at),
    )


def _review(
    row: ExternalAgentRow, usable: set[tuple[str, str]]
) -> tuple[Review | None, str | None]:
    """Return what the person has to look at before the agent can be used again."""
    if row.card_problem is not None:
        return "card", _PROBLEMS[CardProblem(row.card_problem)]
    try:
        use = _use_now(row)
    except ExternalTaskError:
        return "way_in", _ASKS_FOR_MORE
    if use is not None and any(
        (use.receiver(row.origin), stored.name) not in usable for stored in use.credentials()
    ):
        return "credential", EXTERNAL_REASONS[ExternalReason.CREDENTIAL]
    return None, None


def _agent(
    row: ExternalAgentRow, state: FederationState, usable: set[tuple[str, str]]
) -> ExternalAgent:
    review, problem = _review(row, usable)
    status: ExternalStatus = "ready" if review is None else "review"
    if not state.active_toward(InstanceOrigin(row.origin)):
        status = "unavailable"
    confirmed = _use(row)
    return ExternalAgent(
        external_agent_id=row.external_agent_id,
        agent_id=remote_agent_alias(row.external_agent_id),
        name=row.name or row.card["name"],
        own_name=row.name,
        status=status,
        review=review,
        problem=problem,
        card=_view(row.origin, row.card_target, row.card),
        way_in=_way_in(None if confirmed is None else confirmed.offer),
        credential=None if confirmed is None else confirmed.credential,
        client_id=None if confirmed is None else confirmed.client_id or None,
        local_conversation_id=row.local_conversation_id,
        created_at=as_utc(row.created_at),
        updated_at=as_utc(row.updated_at),
    )


def _refused(status: int, code: str, message: str) -> FederationSharingError:
    return FederationSharingError(status, code, message)


def _unknown() -> FederationSharingError:
    return _refused(404, "not_found", "This external agent does not exist.")


def _silent() -> FederationSharingError:
    return _refused(503, "agent_unreachable", "This address does not answer. Try again later.")


def _changed() -> FederationSharingError:
    return _refused(
        409, "card_changed", "The agent changed what it asks for. Look at it again and confirm it."
    )
