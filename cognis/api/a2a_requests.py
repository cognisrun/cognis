"""How the A2A routes get their requests: signed by another instance, or with an access key."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Request

from cognis.api.common import api_exception
from cognis.api.federation import federation_service, not_found, rate_limited, verified_request
from cognis.api.proxy import trusted_client_ip
from cognis.core.a2a.access_keys import SECRET_PREFIX, KeyCaller
from cognis.core.a2a.agents import Caller
from cognis.core.a2a.key_gate import KeyGate
from cognis.core.federation.gate import FederationInactiveError, FederationRateLimitedError
from cognis.core.federation.identity import FederatedHandle
from cognis.core.federation.tokens import FederationAuthError, read_body

_BEARER = "bearer "


@dataclass(frozen=True, slots=True)
class A2ARequest:
    """A request whose sender is proven, with the only trustworthy copy of its body."""

    caller: Caller | KeyCaller
    body: bytes


@dataclass(frozen=True, slots=True)
class ProgramRequest:
    """The same, for what only programs with an access key can ask."""

    caller: KeyCaller
    body: bytes


def a2a_request(*, max_body_bytes: int = 0) -> Callable[[Request, str], Awaitable[A2ARequest]]:
    """Build the dependency that says who asks for an agent.

    A request without an access key is answered as before there were any, also one that has
    nothing to prove who sent it.
    """
    signed = verified_request(max_body_bytes=max_body_bytes)

    async def admit(request: Request, agent_id: str) -> A2ARequest:
        presented = _access_key(request)
        if presented is not None:
            program = await _admit_program(request, presented, agent_id, max_body_bytes)
            return A2ARequest(program.caller, program.body)
        verified = await signed(request)
        # ``verified_request`` refuses the instance itself as a subject.
        assert isinstance(verified.subject, FederatedHandle)
        return A2ARequest(Caller(verified.issuer, verified.subject.username), verified.body)

    return admit


def program_request(
    *, max_body_bytes: int = 0
) -> Callable[[Request, str], Awaitable[ProgramRequest]]:
    """Build the same for a path that does not exist for anybody without a key."""

    async def admit(request: Request, agent_id: str) -> ProgramRequest:
        presented = _access_key(request)
        if presented is None:
            raise not_found()
        return await _admit_program(request, presented, agent_id, max_body_bytes)

    return admit


async def _admit_program(
    request: Request, presented: str, agent_id: str, max_body_bytes: int
) -> ProgramRequest:
    request.state.has_access_key = True
    runtime = federation_service(request).runtime
    if runtime is None:
        raise not_found()
    gate: KeyGate = request.app.state.a2a_key_gate
    try:
        caller = await gate.admit(
            runtime.gate, presented, agent_id, client_ip=trusted_client_ip(request)
        )
    except FederationInactiveError:
        raise not_found() from None
    except FederationAuthError:
        raise unauthorized() from None
    except FederationRateLimitedError:
        raise rate_limited() from None
    # Read only for somebody who may send it.
    body = await read_body(request.stream(), max_body_bytes)
    if body is None:
        raise api_exception(413, "payload_too_large", "The request is too large")
    return ProgramRequest(caller, body)


def unauthorized() -> Exception:
    """The answer to whoever cannot prove who they are, whatever is wrong."""
    return api_exception(401, "unauthorized", "Unauthorized")


def _access_key(request: Request) -> str | None:
    """Return the key that the request presents, or None if it presents something else."""
    values = request.headers.getlist("authorization")
    if len(values) != 1 or not values[0].lower().startswith(_BEARER):
        return None
    presented = values[0][len(_BEARER) :].strip()
    return presented if presented.startswith(SECRET_PREFIX) else None
