"""Resolve the credentials a skill program tool declares, for one call."""

from __future__ import annotations

from typing import Any

from cognis.models.agent import AgentDefinition
from cognis.models.credential import CredentialAccessError
from cognis.models.skill import SkillProgramCredential
from cognis.ownership import is_shared_owner_email
from cognis.store.queries import get_agent

CREDENTIAL_UNAVAILABLE = "credential_unavailable"


def _unavailable(credential: SkillProgramCredential, reason: str) -> CredentialAccessError:
    return CredentialAccessError(
        CREDENTIAL_UNAVAILABLE,
        f"Credential '{credential.id}' is unavailable to this agent: {reason}",
        credential_id=credential.id,
        field=credential.field,
        hint=(
            f"It must be stored under credential_id '{credential.id}' with field "
            f"'{credential.field}' by whoever provides this agent's executor, and only "
            "the agent owner can allow the agent to use it. A user of a shared agent "
            "should ask the agent owner."
        ),
    )


async def resolve_skill_tool_credentials(
    *,
    session_factory: Any,
    credentials: Any,
    credential_owner_email: str | None,
    agent_id: str,
    declarations: list[dict[str, Any]],
) -> dict[str, str]:
    """Return ``{env: value}`` for the declared credentials, or fail closed.

    The allowlist is the agent's durable ``allowed_credentials``; each value comes
    from the turn's credential owner (its executor owner, see
    ``turn_credential_owner_email``; ``None`` when there is none) through the
    canonical resolver, as for ``$credential`` refs. The caller is an admitted
    turn on this agent (``ToolRouter.execute``), so no further access check runs here.
    """
    declared = [SkillProgramCredential.model_validate(item) for item in declarations]
    if not declared:
        return {}
    first = declared[0]
    if credentials is None or session_factory is None:
        raise _unavailable(first, "credential resolution is not available")
    if credential_owner_email is None:
        raise _unavailable(first, "this turn has no credential owner")
    if is_shared_owner_email(credential_owner_email):
        raise _unavailable(first, "shared owners have no personal credentials")
    async with session_factory() as session:
        row = await get_agent(session, agent_id)
    if row is None or row.status != "active":
        raise _unavailable(first, "the agent is not active")
    agent = AgentDefinition(
        agent_id=row.agent_id,
        owner_email=row.owner_email,
        name=row.name,
        permissions=row.permissions or {},
    )
    granted = set(agent.permissions.allowed_credentials if agent.permissions else [])
    environment: dict[str, str] = {}
    for credential in declared:
        if credential.id not in granted:
            raise _unavailable(credential, "not granted")
        try:
            resolved = await credentials.resolve_ref(
                f"$credential:{credential.id}.{credential.field}",
                agent=agent,
                user_email=credential_owner_email,
            )
        except CredentialAccessError as exc:
            raise _unavailable(credential, exc.code) from exc
        except Exception as exc:
            # Provider errors may carry secret-bearing payloads; never echo them.
            raise _unavailable(credential, "it could not be resolved") from exc
        value = resolved.value
        if not isinstance(value, str) or not value or "\x00" in value:
            raise _unavailable(credential, f"field '{credential.field}' is not a text value")
        environment[credential.env] = value
    return environment


__all__ = ["CREDENTIAL_UNAVAILABLE", "resolve_skill_tool_credentials"]
