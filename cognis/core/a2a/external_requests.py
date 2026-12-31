"""Requests to external agents, through the transport of the federation (spec section 11.5).

What :meth:`RemoteTasks._request` is for a shared agent: one place that sends, and that knows
where to. A request goes to the origin of the agent's card and nowhere else. Before each one the
card is checked, unless it was read a few minutes ago, and then the access.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, Final

import httpx

from cognis.core.a2a.external_agents import ExternalAccess, ExternalAgents
from cognis.core.a2a.messages import MAX_FILE_BYTES, MAX_REQUEST_BYTES, Operation
from cognis.core.a2a.reasons import ExternalTaskError, Reason
from cognis.core.federation.document_api import FILE_LENGTH_HEADER
from cognis.core.federation.events import ResourceType
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import origin_authority
from cognis.core.federation.incoming import IncomingItem, ItemReference
from cognis.core.federation.people import RemotePerson
from cognis.core.federation.service import FederationService
from cognis.core.federation.shared_documents import ExternalAnswerFile
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationResponse,
    FederationStream,
    FederationUnreachableError,
)
from cognis.core.feedback.primitives import FeedbackError
from cognis.providers.a2a import external as protocol
from cognis.providers.a2a.client import InvalidAnswerError

# An answer has its files inside.
_MAX_ANSWER_BYTES: Final = MAX_REQUEST_BYTES
_FILE_SECONDS: Final = 60.0


class ExternalRequests:
    """Sends what this instance asks of external agents."""

    def __init__(self, agents: ExternalAgents, federation: FederationService) -> None:
        """``agents`` decides about the access."""
        self.agents = agents
        self._federation = federation

    async def request(
        self,
        access: ExternalAccess,
        operation: Operation,
        *,
        task_id: str = "",
        body: bytes = b"",
        seconds: float,
    ) -> FederationResponse:
        """Send one request and return the answer as the HTTP+JSON binding gives it.

        Raises :class:`ExternalTaskError` when the access ended or changed, and
        :class:`FederationUnreachableError`, which says whether something can have arrived.
        """
        client = self._client()
        for renew in (False, True):
            access, credential = await self._prepared(access, renew=renew)
            method, target, content = access.endpoint.request(operation, task_id=task_id, body=body)
            answer = await client.request(
                access.origin,
                method,
                target,
                body=content,
                headers={**protocol.HEADERS, **credential},
                max_response_bytes=_MAX_ANSWER_BYTES,
                timeout=seconds,
                read_timeout=seconds,
                # An agent without tasks answers a message when its work is done.
                held=operation is Operation.SEND,
            )
            # A token can end before its time. Whoever is refused did not get the request.
            if answer.status != 401 or access.use is None or access.use.offer.kind != "oauth2":
                break
        status, result = await foreign_work(
            access.email, access.origin, access.endpoint.answer, answer.status, answer.body
        )
        return FederationResponse(status, answer.headers, result)

    async def open_events(
        self, access: ExternalAccess, task_id: str, *, max_response_bytes: int, silence: float
    ) -> FederationStream:
        """Start to listen to what happens with a task. Raises like :meth:`request`."""
        client = self._client()
        access, credential = await self._prepared(access)
        method, target, content = access.endpoint.request(Operation.SUBSCRIBE, task_id=task_id)
        return await client.open_events(
            access.origin,
            target,
            method=method,
            body=content,
            headers={**protocol.HEADERS, "Accept": "text/event-stream", **credential},
            max_response_bytes=max_response_bytes,
            silence=silence,
        )

    async def file(
        self,
        email: str,
        external_agent_id: str,
        task_id: str,
        file_id: str,
        *,
        name: str,
        kept: Callable[[], Awaitable[bytes | None]] | None = None,
    ) -> ExternalAnswerFile:
        """Return a file of an answer that the person got, to be read from the agent.

        ``kept`` reads one that is here instead. Raises :class:`FeedbackError` when the agent
        cannot be used any more.
        """
        access = await self._access_to_file(email, external_agent_id)
        host = origin_authority(access.origin)
        return ExternalAnswerFile(
            item_id=external_agent_id,
            file_id=file_id,
            path="",
            name=name,
            item=IncomingItem(
                item_id=external_agent_id,
                kind="agent",
                title=access.name,
                status="accepted",
                available=True,
                owner=RemotePerson(
                    target_ref="", handle="", display_name=access.name, instance=host
                ),
                capabilities=[],
                local_conversation_id=None,
                created_at=access.card_read_at,
                updated_at=access.card_read_at,
            ),
            reference=ItemReference(
                item_id=external_agent_id,
                origin=access.origin,
                here=access.here,
                resource_type=ResourceType.GRANT,
                remote_id=task_id,
                kind="agent",
                reader=None,
                capabilities=frozenset(),
            ),
            client=_FileReader(
                kept or partial(self.read_file, email, external_agent_id, task_id, file_id)
            ),
        )

    async def read_file(
        self, email: str, external_agent_id: str, task_id: str, file_id: str
    ) -> bytes | None:
        """Ask the agent for the task again and take the file out of it. None if it is gone."""
        access = await self._access_to_file(email, external_agent_id)
        try:
            answer = await self.request(
                access, Operation.GET, task_id=task_id, seconds=_FILE_SECONDS
            )
            if answer.status != 200:
                return None
            found = await foreign_work(
                email, access.origin, access.endpoint.find_file, answer.body, file_id
            )
            if found is None or found.target is None:
                return None if found is None else found.content
            # An address of the agent's own origin. Nothing is fetched from anywhere else.
            access, credential = await self._prepared(access)
            served = await self._client().request(
                access.origin,
                "GET",
                found.target,
                headers=credential,
                max_response_bytes=MAX_FILE_BYTES,
                timeout=_FILE_SECONDS,
                read_timeout=_FILE_SECONDS,
            )
        except ExternalTaskError as exc:
            raise _refused(exc) from None
        except (FederationUnreachableError, InvalidAnswerError):
            raise FeedbackError(
                503,
                "temporarily_unavailable",
                "The external agent does not answer at the moment. Try again later.",
            ) from None
        return served.body if served.status == 200 else None

    async def _access_to_file(self, email: str, external_agent_id: str) -> ExternalAccess:
        try:
            return await self.agents.access(email, external_agent_id)
        except ExternalTaskError as exc:
            raise _refused(exc) from None

    async def _prepared(
        self, access: ExternalAccess, *, renew: bool = False
    ) -> tuple[ExternalAccess, dict[str, str]]:
        """Return the access of this moment and the headers that prove who asks.

        What fails here is another request than the one that is prepared.
        """
        try:
            access = await self.agents.current(access)
            if access.use is None:
                return access, {}
            return access, await self.agents.credentials.headers(
                access.email, access.external_agent_id, access.origin, access.use, renew=renew
            )
        except FederationUnreachableError as exc:
            raise FederationUnreachableError(unsent=True) from exc

    def _client(self) -> FederationHttpClient:
        if self._federation.runtime is None:
            raise FederationUnreachableError(unsent=True)
        return self._federation.runtime.client


class _FileReader:
    """One file of an answer, for whoever shows the documents of other instances."""

    def __init__(self, read: Callable[[], Awaitable[bytes | None]]) -> None:
        self._read = read

    async def open_stream(self, *_: Any, max_response_bytes: int, **__: Any) -> FederationStream:
        """Return the whole file as the answer of another instance would come."""
        content = await self._read()
        response = httpx.Response(
            404 if content is None else 200,
            headers={FILE_LENGTH_HEADER: str(len(content or b""))},
            stream=httpx.ByteStream(content or b""),
        )
        return FederationStream(response, max_response_bytes, _FILE_SECONDS, contextlib.nullcontext)


def _refused(error: ExternalTaskError) -> FeedbackError:
    ended = error.reason is Reason.ACCESS_ENDED
    return FeedbackError(410 if ended else 409, str(error.code), str(error))
