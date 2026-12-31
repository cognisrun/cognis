"""The external agents of a person: agents outside Cognis (docs/specs/08-federation.md, 11.5)."""

from __future__ import annotations

from collections.abc import Awaitable

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from cognis.api.common import api_exception, forbid_mutation_for_viewer, require_current_user
from cognis.core.a2a.external_agents import (
    Choice,
    ExternalAgent,
    ExternalAgents,
    ExternalCardView,
)
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.text import MAX_NAME_LENGTH

router = APIRouter(prefix="/api/v1/external-agents", tags=["federation"])


class ExternalAgentPage(BaseModel):
    """All external agents of the caller."""

    agents: list[ExternalAgent]


class CardAddress(BaseModel):
    """Where an Agent Card is."""

    url: str = Field(
        max_length=2048,
        description="Address of the Agent Card. A bare host means its well-known place.",
    )


class WayInChoice(BaseModel):
    """What the person confirmed after they saw the card."""

    terms: str = Field(max_length=64, description="`terms` of the card that was shown.")
    way_in: int = Field(default=0, ge=0, le=20, description="Index in `ways_in` of the card.")
    credential: str = Field(
        default="",
        max_length=500,
        description="`$credential:<id>.<field>` of the token, the key or the client secret.",
    )
    client_id: str = Field(
        default="",
        max_length=500,
        description=(
            "For OAuth client credentials: the ID or a `$credential:` reference to it. The "
            "username of the chosen credential when it is empty."
        ),
    )

    def choice(self) -> Choice:
        """Return it for the service."""
        return Choice(self.way_in, self.credential, self.client_id)


class AddExternalAgentRequest(CardAddress, WayInChoice):
    """A new external agent."""

    name: str = Field(default="", max_length=MAX_NAME_LENGTH)


class ChangeExternalAgentRequest(BaseModel):
    """The person's own name for an agent. Empty for the name in its card."""

    name: str = Field(max_length=MAX_NAME_LENGTH)


def _agents(request: Request) -> ExternalAgents:
    agents: ExternalAgents = request.app.state.external_agents
    return agents


def _person(request: Request) -> str:
    forbid_mutation_for_viewer(request)
    return require_current_user(request).email


async def _call[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except FederationSharingError as exc:
        raise api_exception(exc.status, exc.code, str(exc)) from exc


@router.get("", response_model=ExternalAgentPage)
async def list_external_agents(request: Request) -> ExternalAgentPage:
    """List the caller's external agents."""
    email = require_current_user(request).email
    return ExternalAgentPage(agents=await _call(_agents(request).list_agents(email)))


@router.post("/preview", response_model=ExternalCardView)
async def preview_external_agent(request: Request, body: CardAddress) -> ExternalCardView:
    """Read an Agent Card and store nothing."""
    return await _call(_agents(request).preview(_person(request), body.url))


@router.post("", response_model=ExternalAgent, status_code=201)
async def add_external_agent(request: Request, body: AddExternalAgentRequest) -> ExternalAgent:
    """Add the agent of a previewed card. Answers 409 `card_changed` when it changed since."""
    return await _call(
        _agents(request).add(
            _person(request), body.url, terms=body.terms, name=body.name, choice=body.choice()
        )
    )


@router.get("/{external_agent_id}", response_model=ExternalAgent)
async def get_external_agent(request: Request, external_agent_id: str) -> ExternalAgent:
    """Return one external agent as it is stored here."""
    email = require_current_user(request).email
    return await _call(_agents(request).get(email, external_agent_id))


@router.patch("/{external_agent_id}", response_model=ExternalAgent)
async def change_external_agent(
    request: Request, external_agent_id: str, body: ChangeExternalAgentRequest
) -> ExternalAgent:
    """Rename an external agent for the caller."""
    return await _call(_agents(request).rename(_person(request), external_agent_id, body.name))


@router.put("/{external_agent_id}/way-in", response_model=ExternalAgent)
async def confirm_external_agent(
    request: Request, external_agent_id: str, body: WayInChoice
) -> ExternalAgent:
    """Agree to what the card asks for now, or choose another credential."""
    return await _call(
        _agents(request).confirm(
            _person(request), external_agent_id, terms=body.terms, choice=body.choice()
        )
    )


@router.post("/{external_agent_id}/refresh", response_model=ExternalAgent)
async def refresh_external_agent(request: Request, external_agent_id: str) -> ExternalAgent:
    """Read the card again now."""
    return await _call(_agents(request).refresh(_person(request), external_agent_id))


@router.delete("/{external_agent_id}", response_model=dict)
async def remove_external_agent(request: Request, external_agent_id: str) -> dict[str, bool]:
    """Remove an external agent. Conversations with it stay readable."""
    await _call(_agents(request).remove(_person(request), external_agent_id))
    return {"ok": True}
