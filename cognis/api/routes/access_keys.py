"""Access keys of an agent, for its owner (docs/specs/08-federation.md, 11.6).

What a program does with a key is in ``a2a.py``.
"""

from __future__ import annotations

from collections.abc import Awaitable
from datetime import datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from cognis.api.common import (
    api_exception,
    forbid_mutation_for_viewer,
    require_current_user,
    require_session_user,
)
from cognis.core.a2a.access_keys import AccessKey, AccessKeys
from cognis.core.a2a.messages import agent_path
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.policy import ProgramRefusal
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_NAME_LENGTH

router = APIRouter(prefix="/api/v1/agents/{agent_id}/access-keys", tags=["federation"])


class AccessKeyPage(BaseModel):
    """The keys of an agent that were not revoked."""

    keys: list[AccessKey]
    # Where a program with a key finds the agent. Null while this instance has no public address.
    card_url: str | None
    # Why no key of this instance works at the moment (``access_keys_disabled``,
    # ``no_public_address``), or null. A key's own status may still be ``unavailable`` because
    # its origin is blocked.
    unavailable_reason: ProgramRefusal | None = None


class IssueAccessKeyRequest(BaseModel):
    """A new key. What is left out is what people on other instances get from the agent."""

    name: str = Field(max_length=MAX_NAME_LENGTH, description="The program that gets the key.")
    expires_at: datetime | None = None
    step_profile_id: str | None = Field(default=None, max_length=255)
    returns_documents: bool | None = None
    origin: str | None = Field(
        default=None,
        max_length=300,
        description="Where the program runs, as https://host. Push notifications go only there.",
    )


class AccessKeySecret(BaseModel):
    """The key itself. This is the only answer that ever has it."""

    secret: str
    card_url: str


def _keys(request: Request) -> AccessKeys:
    keys: AccessKeys = request.app.state.access_keys
    return keys


def _card_url(request: Request, agent_id: str) -> str | None:
    federation: FederationService = request.app.state.federation
    if federation.public_origin is None:
        return None
    return f"{federation.public_origin}{agent_path(agent_id)}/agent-card.json"


async def _call[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except FederationSharingError as exc:
        raise api_exception(exc.status, exc.code, str(exc)) from exc


@router.get("", response_model=AccessKeyPage)
async def list_access_keys(request: Request, agent_id: str) -> AccessKeyPage:
    """List the keys of an agent, without their secrets."""
    owner = require_current_user(request).email
    keys, refusal = await _call(_keys(request).list_keys(owner, agent_id))
    return AccessKeyPage(
        keys=keys, card_url=_card_url(request, agent_id), unavailable_reason=refusal
    )


@router.post("", response_model=AccessKey, status_code=201)
async def issue_access_key(
    request: Request, agent_id: str, body: IssueAccessKeyRequest
) -> AccessKey:
    """Issue a key for one program. It works once its secret was shown."""
    forbid_mutation_for_viewer(request)
    owner = require_current_user(request).email
    return await _call(
        _keys(request).issue(
            owner,
            agent_id,
            name=body.name,
            expires_at=body.expires_at,
            step_profile_id=body.step_profile_id,
            returns_documents=body.returns_documents,
            origin=body.origin,
        )
    )


@router.post("/{access_key_id}/secret", response_model=AccessKeySecret)
async def show_access_key(
    request: Request, response: Response, agent_id: str, access_key_id: str
) -> AccessKeySecret:
    """Show the secret of a key, once. Only for a person who is signed in, not for an API key."""
    forbid_mutation_for_viewer(request)
    owner = require_session_user(request).email
    secret = await _call(_keys(request).show(owner, agent_id, access_key_id))
    card_url = _card_url(request, agent_id)
    # Nobody gets a secret while this instance has no public address.
    assert card_url is not None
    response.headers["Cache-Control"] = "no-store"
    return AccessKeySecret(secret=secret, card_url=card_url)


@router.delete("/{access_key_id}", response_model=dict)
async def revoke_access_key(request: Request, agent_id: str, access_key_id: str) -> dict[str, bool]:
    """Revoke a key. What the program had running is stopped."""
    forbid_mutation_for_viewer(request)
    owner = require_current_user(request).email
    await _call(_keys(request).revoke(owner, agent_id, access_key_id))
    return {"ok": True}
