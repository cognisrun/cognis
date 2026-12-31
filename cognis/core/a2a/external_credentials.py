"""How this instance proves to an external agent who asks (spec section 11.5).

What is stored for an agent is a reference to a credential of the person, never its value. The
value is read for every request, so a revoked credential ends the use at once. It leaves only
together with an :class:`ExternalAccess`, which holds what the person confirmed: a request to the
agent goes to the origin of its card, and client credentials go to the token endpoint that the
person saw. Neither follows a redirect.

Tokens are kept in the memory of this process only.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Any, Final
from urllib.parse import quote_plus, urlencode
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.reasons import ExternalReason, ExternalTaskError, Reason
from cognis.core.credential_management import BUILTIN_SOURCE
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.identity import InstanceOrigin, origin_authority, parse_address
from cognis.core.federation.service import FederationService
from cognis.core.federation.transport import FederationUnreachableError
from cognis.core.value_references import (
    ResolvedValue,
    ValueReferenceError,
    ValueReferenceResolver,
    credential_reference_error,
    parse_reference,
)
from cognis.logging import get_logger
from cognis.login_binding import UnreadableSiteError, admitting_binding, login_bindings
from cognis.models.agent import AgentDefinition
from cognis.models.credential import CredentialAccessError, credential_state_error
from cognis.providers.a2a.external import AuthOffer
from cognis.store.models import CredentialRow
from cognis.store.queries import get_agent
from cognis.value_refs import ValueReference

logger = get_logger(__name__)

# Whatever is outside could end a header and begin another one.
_HEADER_VALUE: Final = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?")
_TOKEN: Final = re.compile(r"[\x21-\x7e]{1,16384}")
_MAX_TOKEN_BYTES: Final = 64 * 1024
_TOKEN_SECONDS: Final = 20.0
# A token is renewed this long before it ends, and is never trusted longer than an hour.
_TOKEN_MARGIN: Final = 60.0
_LONGEST_TOKEN: Final = 3600.0
_DEFAULT_TOKEN: Final = 300.0
_MAX_TOKENS: Final = 1000


@dataclass(frozen=True, slots=True)
class WayInUse:
    """What a person confirmed for one agent: how, and with which stored credential."""

    offer: AuthOffer
    # ``$credential:<id>.<field>`` of the token, the key or the client secret.
    credential: str
    # For client credentials: the ID itself or a reference to it.
    client_id: str = ""

    def receiver(self, origin: str) -> str:
        """Return who gets the values: the token endpoint, or the agent at ``origin``."""
        return self.offer.token_url or origin

    def credentials(self) -> list[ValueReference]:
        """Return the stored credentials of which something is sent."""
        named = (parse_reference(value) for value in (self.credential, self.client_id))
        return [one for one in named if one is not None and one.kind == "credential"]


@dataclass(frozen=True, slots=True)
class _Token:
    value: str
    # Of everything that it was made with, so that a changed credential makes another one.
    made_with: str
    until: float


class ExternalCredentials:
    """Checks the credential that a person chooses, and reads it for each request."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        secrets: Any,
        credentials: Any,
        federation: FederationService,
    ) -> None:
        """``secrets`` and ``credentials`` are the stores; ``federation`` sends and decides."""
        self._session_factory = session_factory
        self._secrets = secrets
        self._credentials = credentials
        self._federation = federation
        self._tokens: dict[str, _Token] = {}
        self._asking: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def check(
        self, email: str, origin: str, offer: AuthOffer, credential: str, client_id: str
    ) -> WayInUse:
        """Return what to store for a credential that a person chose.

        Raises :class:`FederationSharingError` when it cannot be used there.
        """
        reference = _credential_reference(credential, "Choose a stored credential.")
        if offer.kind == "oauth2":
            client_id = client_id.strip() or f"$credential:{reference.name}.username"
            if (named := _reference(client_id)) is not None and named.kind != "credential":
                # Nothing would say where it belongs.
                raise _unusable("The client ID can come only from a stored credential.")
        else:
            client_id = ""
        use = WayInUse(offer, reference.label, client_id)
        try:
            await self._read(email, origin, use)
        except ValueReferenceError as exc:
            raise _unusable(exc.message) from None
        except ExternalTaskError:
            raise _unusable("The value of this credential cannot be sent.") from None
        return use

    async def why_not_by_agent(
        self,
        email: str,
        agent_id: str,
        origin: InstanceOrigin,
        offer: AuthOffer,
        credential: str,
        client_id: str,
    ) -> str | None:
        """Return why an agent of the person cannot choose a credential, or None if it can.

        Whoever chooses it decides where its value goes. So the agent needs a grant for it, and
        without one it learns nothing about the credential: this raises
        :class:`FederationSharingError`. And the credential has to be bound to everybody who
        gets something: the agent outside, and with OAuth also the token endpoint. The agent
        outside gets only a token then, but a card can name the token endpoint of somebody else.
        Reads no value.
        """
        references = [_credential_reference(credential, "Choose a stored credential.")]
        if offer.kind == "oauth2":
            named = _reference(client_id)
            references += [named] if named is not None else []
        async with self._session_factory() as session:
            row = await get_agent(session, agent_id)
        if row is None or row.owner_email != email or row.status != "active":
            raise _unusable("This agent may not use this credential.")
        # The grants as they are stored now.
        agent = AgentDefinition(
            agent_id=row.agent_id,
            owner_email=email,
            name=row.name,
            permissions=row.permissions or {},
        )
        for reference in references:
            if reference.kind != "credential":
                raise _unusable(f"Use a credential instead of {reference.label}.")
            try:
                await self._credentials.authorize_ref(
                    reference.label, agent=agent, user_email=email
                )
            except CredentialAccessError as exc:
                if exc.code != "credential_not_allowed":
                    raise _unusable(
                        credential_reference_error(exc, what=reference.description).message
                    ) from None
                raise _unusable(
                    f"This agent has no access to {reference.label}. Leave the credential out: "
                    "the person can choose one on the Agents page."
                ) from None
        for reference in references:
            record = await self._credentials.get_credential(reference.name, email)
            try:
                bindings = await self._credentials.site_bindings(record) if record else []
            except UnreadableSiteError:
                bindings = []
            except CredentialAccessError as exc:
                raise _unusable(
                    credential_reference_error(exc, what=reference.description).message
                ) from None
            for place in filter(None, (origin, offer.token_url)):
                if admitting_binding(bindings, place) is None:
                    host = origin_authority(parse_address(place)[0])
                    return (
                        f"{reference.label} was not used, because it is not bound to {host}. "
                        "The person can choose a credential for this agent on the Agents page."
                    )
        return None

    @staticmethod
    async def usable(
        session: AsyncSession, email: str, uses: Iterable[tuple[str, WayInUse | None]]
    ) -> set[tuple[str, str]]:
        """Return the receivers and IDs of the credentials that can still go there.

        ``uses`` are the origins of agents and what was confirmed for them. Reads no value.
        For one that is linked to a vault only the vault knows all of its websites.
        """
        named = {
            (use.receiver(origin), reference.name)
            for origin, use in uses
            if use is not None
            for reference in use.credentials()
        }
        if not named:
            return set()
        rows = await session.scalars(
            select(CredentialRow).where(
                CredentialRow.user_email == email,
                CredentialRow.credential_id.in_({name for _, name in named}),
            )
        )
        there = {
            row.credential_id: (row.metadata_json or {}) if row.source == BUILTIN_SOURCE else {}
            for row in rows
            if credential_state_error(row, credential_id=row.credential_id) is None
        }
        return {
            (receiver, name)
            for receiver, name in named
            if name in there and not _is_for_another_site(there[name], receiver)
        }

    async def headers(
        self,
        email: str,
        external_agent_id: str,
        origin: str,
        use: WayInUse,
        *,
        renew: bool = False,
    ) -> dict[str, str]:
        """Return what a request to the agent needs. ``renew`` asks for another token.

        Raises :class:`ExternalTaskError`, and :class:`FederationUnreachableError` when the
        credential or the token cannot be had at the moment.
        """
        try:
            client_id, secret = await self._read(email, origin, use)
        except ValueReferenceError as exc:
            if exc.transient:
                raise FederationUnreachableError(unsent=True) from None
            raise ExternalTaskError(ExternalReason.CREDENTIAL) from None
        match use.offer.kind:
            case "api_key":
                return {use.offer.header: secret}
            case "bearer":
                return {"Authorization": f"Bearer {secret}"}
        token = await self._token(external_agent_id, use.offer, client_id, secret, renew=renew)
        return {"Authorization": f"Bearer {token}"}

    async def _read(self, email: str, origin: str, use: WayInUse) -> tuple[str, str]:
        """Return the client ID, if there is one, and the secret."""
        resolver = ValueReferenceResolver(secrets=self._secrets, credentials=self._credentials)
        reference = parse_reference(use.credential)
        assert reference is not None
        value = await self._resolved(resolver, email, origin, use, reference)
        client_id = use.client_id
        if (named := parse_reference(client_id)) is not None:
            client_id = (await self._resolved(resolver, email, origin, use, named)).text
        if _HEADER_VALUE.fullmatch(value.text) is None:
            raise ExternalTaskError(ExternalReason.CREDENTIAL)
        resolver.record_use(value, owner_email=email)
        return client_id, value.text

    async def _resolved(
        self,
        resolver: ValueReferenceResolver,
        email: str,
        origin: str,
        use: WayInUse,
        reference: ValueReference,
    ) -> ResolvedValue:
        """Read a value that may go to the receiver.

        Another value for another website can be stored under the same ID at any time, also as a
        new credential while a vault is asked. So the website has to be that of what was read.
        """
        before = await self._credentials.get_credential(reference.name, email)
        value = await resolver.resolve(reference, owner_email=email)
        if value.resolution is not None:
            record = await self._credentials.get_credential(reference.name, email)
            if (
                before is None
                or record is None
                or record.created_at != before.created_at
                # The resolver reads a value once, which can be before both looks.
                or not record.version == before.version == value.resolution.version
            ):
                raise ValueReferenceError(
                    "value_changed", f"{reference.label} was just changed.", transient=True
                )
            websites = value.resolution.linked_websites
            if _is_for_another_site(record.metadata, use.receiver(origin), websites):
                raise ValueReferenceError(
                    "value_not_allowed", f"{reference.label} is for another website."
                )
        return value

    # --- OAuth 2.0 client credentials (RFC 6749, 4.4) ---

    async def _token(
        self,
        external_agent_id: str,
        offer: AuthOffer,
        client_id: str,
        secret: str,
        *,
        renew: bool,
    ) -> str:
        made_with = hashlib.sha256(
            json.dumps([offer.token_url, offer.scopes, client_id, secret]).encode()
        ).hexdigest()
        before = self._tokens.get(external_agent_id)
        async with self._asking.setdefault(external_agent_id, asyncio.Lock()):
            kept = self._tokens.get(external_agent_id)
            # Whoever waited for another request takes the token that it got.
            if (
                kept is not None
                and kept.made_with == made_with
                and monotonic() < kept.until
                and (not renew or kept is not before)
            ):
                return kept.value
            self._tokens.pop(external_agent_id, None)
            token = await self._ask(offer, client_id, secret, made_with)
            if len(self._tokens) >= _MAX_TOKENS:
                self._tokens.clear()
            self._tokens[external_agent_id] = token
            return token.value

    async def _ask(self, offer: AuthOffer, client_id: str, secret: str, made_with: str) -> _Token:
        origin, target = parse_address(offer.token_url)
        runtime = self._federation.runtime
        # The administrator's rules hold for whoever gets the client credentials as well.
        if runtime is None or not await self._federation.policy.is_active_toward(origin):
            raise ExternalTaskError(Reason.INACTIVE)
        form = {"grant_type": "client_credentials"}
        if offer.scopes:
            form["scope"] = " ".join(offer.scopes)
        pair = f"{quote_plus(client_id)}:{quote_plus(secret)}".encode()
        basic = {"Authorization": f"Basic {base64.b64encode(pair).decode()}"}
        # Every server has to take the first way, and some take only the second one.
        for headers, body in (
            (basic, form),
            ({}, {**form, "client_id": client_id, "client_secret": secret}),
        ):
            try:
                answer = await runtime.client.request(
                    origin,
                    "POST",
                    target or "/",
                    body=urlencode(body).encode(),
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept": "application/json",
                        **headers,
                    },
                    max_response_bytes=_MAX_TOKEN_BYTES,
                    timeout=_TOKEN_SECONDS,
                )
            except FederationUnreachableError as exc:
                raise FederationUnreachableError(unsent=True) from exc
            if answer.status not in {400, 401}:
                break
        if answer.status == 429 or answer.status >= 500:
            raise FederationUnreachableError(unsent=True)
        if answer.status != 200:
            # Never what the server says about it, which can quote the request.
            logger.info(
                "A token endpoint refused the credential of an external agent",
                extra={"extra_data": {"instance": origin, "status": answer.status}},
            )
            raise ExternalTaskError(ExternalReason.CREDENTIAL)
        return _parse_token(answer.body, made_with)


def _parse_token(body: bytes, made_with: str) -> _Token:
    try:
        answer = json.loads(body)
        token, kind = answer["access_token"], answer.get("token_type", "bearer")
        lifetime = float(answer.get("expires_in") or _DEFAULT_TOKEN)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise ExternalTaskError(ExternalReason.CREDENTIAL) from None
    if (
        not isinstance(token, str)
        or _TOKEN.fullmatch(token) is None
        or str(kind).lower() != "bearer"
    ):
        raise ExternalTaskError(ExternalReason.CREDENTIAL)
    # One that lives shorter than the margin serves the request that it was asked for.
    usable = max(0.0, min(lifetime, _LONGEST_TOKEN) - _TOKEN_MARGIN)
    return _Token(token, made_with, monotonic() + usable)


def _reference(value: str) -> ValueReference | None:
    try:
        return parse_reference(value)
    except ValueReferenceError as exc:
        raise _unusable(exc.message) from None


def _is_for_another_site(
    metadata: Mapping[str, Any], url: str, websites: Iterable[str] = ()
) -> bool:
    """Return whether a credential names sites, and ``url`` is none of them."""
    try:
        bindings = login_bindings(metadata, websites)
    except UnreadableSiteError:
        return True
    return bool(bindings) and admitting_binding(bindings, url) is None


def _credential_reference(value: str, missing: str) -> ValueReference:
    try:
        reference = parse_reference(value.strip())
    except ValueReferenceError as exc:
        raise _unusable(exc.message) from None
    if reference is None or reference.kind != "credential" or reference.prefix:
        raise _unusable(missing)
    return reference


def _unusable(message: str) -> FederationSharingError:
    return FederationSharingError(422, "credential_unusable", message)
