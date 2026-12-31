"""Agent credential grants and who provides a turn's credentials."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.logging import get_logger
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.credential import (
    USER_ONLY_CREDENTIAL_KINDS,
    CredentialAccessError,
    CredentialGrantError,
    credential_use_error,
)
from cognis.ownership import SYSTEM_USER_EMAIL, is_shared_owner_email
from cognis.store import credential_store_locks
from cognis.store.models import Agent, Secret, SystemAgentOverride
from cognis.store.queries import get_agent, update_agent, update_agent_if_updated_at

__all__ = [
    "CREDENTIAL_ACCESS_ALREADY_ALLOWED",
    "CREDENTIAL_ACCESS_GRANTED",
    "CREDENTIAL_ACCESS_NOT_ALLOWED",
    "CREDENTIAL_EXECUTOR_NOT_ALLOWED",
    "CREDENTIAL_OWNER_CHANGED",
    "CREDENTIAL_OWNER_MUST_PROVIDE",
    "CREDENTIAL_OWNER_UNAVAILABLE",
    "CREDENTIAL_OWNER_UNRECORDED",
    "CREDENTIAL_UNAVAILABLE",
    "CREDENTIAL_UNUSABLE_NOT_ALLOWED_BY_OWNER",
    "DISPATCH_CREDENTIAL_OWNER_KEY",
    "CredentialGrantError",
    "credential_assignment_metadata",
    "current_credential_grants",
    "grant_credential_to_agent",
    "grant_credential_to_agent_definition",
    "remove_credential_grants",
    "remove_secret_grants",
    "safe_credential_error",
    "settle_requested_credential_access",
    "turn_credential_owner_email",
    "update_credential_assignment",
]

CREDENTIAL_ACCESS_GRANTED = "granted"
CREDENTIAL_ACCESS_ALREADY_ALLOWED = "already_allowed"
CREDENTIAL_ACCESS_NOT_ALLOWED = "not_allowed"
CREDENTIAL_UNUSABLE_NOT_ALLOWED_BY_OWNER = "not_allowed_by_agent_owner"
CREDENTIAL_OWNER_MUST_PROVIDE = "owner_must_provide"
CREDENTIAL_OWNER_UNAVAILABLE = "credential_owner_unavailable"
CREDENTIAL_UNAVAILABLE = "credential_unavailable"
CREDENTIAL_EXECUTOR_NOT_ALLOWED = "credential_executor_not_allowed"
CREDENTIAL_OWNER_CHANGED = "credential_owner_changed"
CREDENTIAL_OWNER_UNRECORDED = "credential_owner_unrecorded"
# Runtime metadata of a settlement of an earlier dispatch: the credential owner
# that dispatch was sent under, ``None`` when it was not recorded.
DISPATCH_CREDENTIAL_OWNER_KEY = "dispatch_credential_owner_email"

logger = get_logger(__name__)

# The only texts a credential failure shows. Provider messages and exception
# text never reach a tool result: they can quote stored payloads.
_SAFE_CREDENTIAL_ERRORS = {
    "credential_not_allowed": "Credential '{credential_id}' is not allowed for this agent.",
    "credential_not_found": "Credential '{credential_id}' was not found.",
    "credential_inactive": "Credential '{credential_id}' is not active.",
    "credential_expired": "Credential '{credential_id}' has expired.",
    "credential_field_not_found": "Credential '{credential_id}' has no field '{field}'.",
    "credential_invalid": "Credential '{credential_id}' is not valid for this use.",
    "auth_challenge_missing_response": (
        "Authentication challenge did not provide the requested response."
    ),
    "credential_externally_managed": (
        "Credential '{credential_id}' is managed by an external source and cannot be changed."
    ),
    "credential_source_item_missing": (
        "The external source item of credential '{credential_id}' is missing."
    ),
    "credential_field_not_allowed": (
        "Credential '{credential_id}' field '{field}' is not allowed by its source."
    ),
    "credential_field_required": "Credential '{credential_id}' needs a field reference.",
    "credential_source_unavailable": (
        "The external source of credential '{credential_id}' is unavailable."
    ),
    CREDENTIAL_OWNER_UNAVAILABLE: (
        "This turn has no credential owner: the agent's executor scope is not resolved."
    ),
    CREDENTIAL_UNAVAILABLE: "Credential '{credential_id}' could not be resolved.",
}


def turn_credential_owner_email(
    runtime_info: Mapping[str, Any], *, acting_user_email: str, agent_owner_email: str
) -> str | None:
    """Return whose credential store a turn uses, or ``None`` when nobody's may be used.

    Credentials follow the same rule as secrets: whoever provides the executor
    provides them. Executor scope resolution records that owner as
    ``executor_owner_email`` (the agent owner under ``owner_executor``, the acting
    user otherwise) and the eligibility refresh keeps it current. Without a
    resolved owner only the agent owner's own turn falls back to their store; a
    shared agent then has no credential owner and credential use fails closed.
    """

    owner = runtime_info.get("executor_owner_email")
    if isinstance(owner, str) and owner:
        return owner
    return acting_user_email if acting_user_email == agent_owner_email else None


def safe_credential_error(
    exc: BaseException,
    *,
    operation: str,
    credential_id: str | None,
    field: str | None = None,
) -> CredentialAccessError:
    """Normalize a failure at the credential boundary to a fixed code and text.

    Known codes keep their meaning; anything else is ``credential_unavailable``.
    The original is logged with the operation, credential ID and class only.
    """

    code = (
        exc.code
        if isinstance(exc, CredentialAccessError) and exc.code in _SAFE_CREDENTIAL_ERRORS
        else CREDENTIAL_UNAVAILABLE
    )
    logger.warning(
        "credential: %s failed",
        operation,
        extra={
            "extra_data": {
                "operation": operation,
                "credential_id": credential_id,
                "error_class": type(exc).__name__,
                "code": code,
            }
        },
    )
    return CredentialAccessError(
        code,
        _SAFE_CREDENTIAL_ERRORS[code].format(credential_id=credential_id or "", field=field or ""),
        credential_id=credential_id,
        field=field
        if code in {"credential_field_not_found", "credential_field_not_allowed"}
        else None,
    )


def credential_assignment_metadata(credential: Any, *, owner_email: str) -> dict[str, Any]:
    """Project only identity and policy fields, never secret payload or metadata."""
    if credential is None or credential.user_email != owner_email:
        raise CredentialGrantError("Credential not found or not owned")
    return {
        "credential_id": credential.credential_id,
        "kind": credential.kind,
        "scope": credential.scope,
        "agent_id": credential.agent_id,
        "status": credential.status,
        "expires_at": credential.expires_at.isoformat() if credential.expires_at else None,
    }


async def update_credential_assignment(
    session: AsyncSession,
    *,
    agent_id: str,
    owner_email: str,
    credential: Any,
    grant: bool,
    expected_updated_at: str,
) -> dict[str, Any]:
    """Change only the allowlist using CAS; cancellation rolls back the caller transaction.

    Values are never resolved. Scope/status remain enforced at every use by the
    provider, including when they change after this metadata check.
    A revision conflict requires a fresh read, not an automatic retry.
    """
    metadata = credential_assignment_metadata(credential, owner_email=owner_email)
    row = await get_agent(session, agent_id)
    if row is None or row.owner_email != owner_email or row.is_system:
        raise CredentialGrantError("Agent not found or not owned")
    try:
        expected = datetime.fromisoformat(expected_updated_at)
    except (TypeError, ValueError) as exc:
        raise CredentialGrantError("expected_updated_at must be an ISO-8601 timestamp") from exc
    actual = row.updated_at
    if expected.tzinfo is None:
        expected = expected.replace(tzinfo=UTC)
    if actual.tzinfo is None:
        actual = actual.replace(tzinfo=UTC)
    if expected != actual:
        raise CredentialGrantError("Credential assignment conflict; re-read and retry")
    if grant:
        if credential.kind in USER_ONLY_CREDENTIAL_KINDS:
            raise CredentialGrantError("This credential kind cannot be assigned to an agent")
        if credential.scope not in {"user", "agent"}:
            raise CredentialGrantError("Unsupported credential scope")
        if credential.scope == "agent" and credential.agent_id != agent_id:
            raise CredentialGrantError("Credential agent scope does not match")
        if credential.status != "active" or credential.revoked_at is not None:
            raise CredentialGrantError("Credential is inactive")
        expires_at = credential.expires_at
        if expires_at is not None:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at <= datetime.now(UTC):
                raise CredentialGrantError("Credential is expired")
    permissions = dict(row.permissions or {})
    allowed = list(permissions.get("allowed_credentials") or [])
    credential_id = credential.credential_id
    changed = (credential_id not in allowed) if grant else (credential_id in allowed)
    if grant and changed:
        allowed.append(credential_id)
    elif not grant:
        allowed = [item for item in allowed if item != credential_id]
    permissions["allowed_credentials"] = allowed
    # CAS even for a no-op: a concurrent opposite operation must not report success.
    if not await update_agent_if_updated_at(
        session,
        agent_id,
        expected_updated_at=row.updated_at,
        updates={"permissions": permissions},
    ):
        raise CredentialGrantError("Credential assignment conflict; re-read and retry")
    await session.refresh(row)
    return {
        "agent_id": agent_id,
        "credential": metadata,
        "assigned": grant,
        "changed": changed,
        "updated_at": row.updated_at.isoformat(),
    }


def grant_credential_to_agent_definition(
    agent: AgentDefinition,
    credential_id: str,
    *,
    kind: str,
) -> bool:
    """Grant a credential to an in-memory agent definition."""

    if kind in USER_ONLY_CREDENTIAL_KINDS:
        raise CredentialGrantError("This credential kind cannot be assigned to an agent")
    normalized_id = credential_id.strip()
    if not normalized_id:
        return False
    permissions = agent.permissions or AgentPermissions()
    allowed = list(permissions.allowed_credentials or [])
    if normalized_id in allowed:
        agent.permissions = permissions
        return False
    allowed.append(normalized_id)
    agent.permissions = permissions.model_copy(update={"allowed_credentials": allowed})
    return True


async def grant_credential_to_agent(
    session: AsyncSession,
    *,
    agent_id: str,
    credential_id: str,
    owner_email: str | None = None,
) -> bool:
    """Persistently grant a credential ID to an agent's allowed credentials.

    With ``owner_email`` the grant is written only while that owner's credential exists:
    its row is locked first, the lock ``delete_credential`` takes, so a deletion that
    commits between storing and granting is not undone by a late grant. Returns False
    when nothing was granted. Raises ``CredentialGrantError`` for a credential of a
    user-only kind (checked by ``update_agent`` against the agent owner's credential).
    """

    normalized_id = credential_id.strip()
    if not agent_id or not normalized_id:
        return False
    # Lock order credential -> agent, as in deletion and every grant transaction.
    if owner_email is not None and not await credential_store_locks.lock_credential(
        session, user_email=owner_email, credential_id=normalized_id
    ):
        return False
    # Lock and re-read the row: the allowlist is a JSON document, so merging into
    # a stale copy would drop a concurrent grant. Callers granting several agents
    # in one transaction must go in sorted `agent_id` order. SQLite ignores the
    # lock; its writers are serialized per transaction.
    row = (
        await session.execute(
            select(Agent)
            .where(Agent.agent_id == agent_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    if owner_email is not None and row.owner_email != owner_email:
        return False

    permissions_json: dict[str, Any] = dict(row.permissions or {})
    raw_allowed = permissions_json.get("allowed_credentials")
    allowed = [str(item) for item in raw_allowed] if isinstance(raw_allowed, list) else []
    if normalized_id in allowed:
        return False

    allowed.append(normalized_id)
    permissions_json["allowed_credentials"] = allowed
    await update_agent(session, agent_id, updates={"permissions": permissions_json})
    return True


async def settle_requested_credential_access(
    session_factory: Callable[[], AsyncSession] | None,
    credentials: Any,
    *,
    agent: AgentDefinition,
    credential_id: str,
    acting_user_email: str,
    kind: str,
    persisted_by_resolution: bool,
) -> dict[str, Any]:
    """Apply a just-stored ``request_credential`` result and describe its usability.

    The caller has stored the credential in the acting user's store, who is the
    turn's credential owner. Only the agent owner may widen the agent's allowlist,
    in the database and in the running definition; a grantee using their own
    executor keeps the credential in their own store and the agent can use it only
    when the owner already allowed its ID. Usability then follows the resolver's
    own rule (``credential_use_error``). The returned fields are content-free.
    """

    if agent.owner_email == acting_user_email:
        changed = grant_credential_to_agent_definition(agent, credential_id, kind=kind)
        if persisted_by_resolution:
            persisted = changed
        elif session_factory is None:
            # A router without metadata persistence grants for this run only.
            persisted = False
        else:
            async with session_factory() as db_session:
                persisted = await grant_credential_to_agent(
                    db_session,
                    agent_id=agent.agent_id,
                    credential_id=credential_id,
                    owner_email=acting_user_email,
                )
                if persisted:
                    await db_session.commit()
        granted = changed or persisted
        status = CREDENTIAL_ACCESS_GRANTED if granted else CREDENTIAL_ACCESS_ALREADY_ALLOWED
        permissions_updated = persisted
    else:
        allowed = agent.permissions.allowed_credentials if agent.permissions else []
        status = (
            CREDENTIAL_ACCESS_ALREADY_ALLOWED
            if credential_id.strip() in allowed
            else CREDENTIAL_ACCESS_NOT_ALLOWED
        )
        permissions_updated = False
    fields: dict[str, Any] = {
        "credential_agent_access": status,
        "agent_permissions_updated": permissions_updated,
    }
    if status == CREDENTIAL_ACCESS_NOT_ALLOWED:
        reason: str | None = CREDENTIAL_UNUSABLE_NOT_ALLOWED_BY_OWNER
    else:
        try:
            record = await credentials.get_credential(credential_id, acting_user_email)
        except Exception as exc:
            reason = safe_credential_error(
                exc, operation="usability_check", credential_id=credential_id
            ).code
        else:
            refusal = (
                CredentialAccessError("credential_not_found", "", credential_id=credential_id)
                if record is None
                else credential_use_error(
                    record,
                    credential_id=credential_id,
                    agent_id=agent.agent_id,
                    allowed_credentials=(
                        agent.permissions.allowed_credentials if agent.permissions else []
                    ),
                )
            )
            reason = refusal.code if refusal is not None else None
    fields["credential_usable_by_agent"] = reason is None
    if reason is not None:
        fields["credential_unusable_reason"] = reason
    return fields


async def remove_credential_grants(
    session: AsyncSession, *, owner_email: str, credential_ids: set[str]
) -> int:
    """Drop ``credential_ids`` from every allowlist ``owner_email`` controls.

    That is their agents and their overrides of shipped system agents. Returns the number of
    rows changed. Agents, then overrides, are locked and re-read in sorted ``agent_id`` order,
    the lock order every multi-agent grant transaction follows; the caller owns the
    transaction. SQLite ignores the lock; its writers are serialized per transaction.
    """

    if not credential_ids:
        return 0

    def without(_: str, permissions: Any) -> dict[str, Any] | None:
        return _without(permissions, "allowed_credentials", credential_ids)

    return await _rewrite_permissions(session, owner_email, without)


async def remove_secret_grants(session: AsyncSession, *, owner_email: str, name: str) -> int:
    """Drop ``name`` from the allowlists of the agents that get no value for it any more.

    Call it after a secret was deleted or revoked, in the same transaction. An agent whose
    allowlist names a secret without a value cannot start, but another scope may still provide it.
    """

    stored = (
        await session.execute(
            select(Secret).where(
                Secret.name == name,
                or_(
                    Secret.user_email == owner_email,
                    (Secret.user_email == SYSTEM_USER_EMAIL) & (Secret.scope == "system"),
                ),
            )
        )
    ).scalars()
    usable = {(secret.scope, secret.agent_id): not secret.revoked for secret in stored}

    # Only agents of the instance may use system secrets (``resolve_for_execution``).
    system = (("system", None),) if is_shared_owner_email(owner_email) else ()

    def without(agent_id: str, permissions: Any) -> dict[str, Any] | None:
        # The order in which the secrets provider looks a name up; the first record decides.
        lookup = (("agent", agent_id), ("user", None), *system, ("global", None))
        if next((usable[key] for key in lookup if key in usable), False):
            return None
        return _without(permissions, "allowed_secrets", {name})

    return await _rewrite_permissions(session, owner_email, without)


async def current_credential_grants(
    session: AsyncSession, *, agent_id: str, acting_user_email: str, for_change: bool = False
) -> frozenset[str]:
    """The credentials an agent is granted now, which a running turn's copy may not know yet.

    ``for_change`` holds the grants until the end of the transaction, in which the caller has
    locked the credential. It also locks what a later removal of grants locks, to keep one order:
    credential, agents by ID, overrides by ID.
    """

    agents = select(Agent.agent_id, Agent.permissions)
    overrides = select(
        SystemAgentOverride.agent_id, SystemAgentOverride.permissions_override
    ).where(SystemAgentOverride.owner_email == acting_user_email)
    if for_change:
        agents = (
            agents.where(or_(Agent.agent_id == agent_id, Agent.owner_email == acting_user_email))
            .order_by(Agent.agent_id)
            .with_for_update()
        )
        overrides = overrides.order_by(SystemAgentOverride.agent_id).with_for_update()
    else:
        agents = agents.where(Agent.agent_id == agent_id)
        overrides = overrides.where(SystemAgentOverride.agent_id == agent_id)
    stored = dict((await session.execute(agents)).tuples().all())
    changed = dict((await session.execute(overrides)).tuples().all())
    permissions = changed.get(agent_id)
    if permissions is None:
        permissions = stored.get(agent_id)
    allowed = permissions.get("allowed_credentials") if isinstance(permissions, dict) else None
    return frozenset(str(item) for item in allowed) if isinstance(allowed, list) else frozenset()


async def _rewrite_permissions(
    session: AsyncSession,
    owner_email: str,
    rewrite: Callable[[str, Any], dict[str, Any] | None],
) -> int:
    """Apply ``rewrite(agent_id, permissions)`` to every agent and override of ``owner_email``.

    ``None`` keeps the permissions. Returns the number of rows changed.
    """

    rows = (
        (
            await session.execute(
                select(Agent)
                .where(Agent.owner_email == owner_email)
                .order_by(Agent.agent_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    changed = 0
    for row in rows:
        permissions_json = rewrite(row.agent_id, row.permissions)
        if permissions_json is None:
            continue
        await update_agent(session, row.agent_id, updates={"permissions": permissions_json})
        changed += 1
    overrides = (
        (
            await session.execute(
                select(SystemAgentOverride)
                .where(SystemAgentOverride.owner_email == owner_email)
                .order_by(SystemAgentOverride.agent_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    for override in overrides:
        permissions_json = rewrite(override.agent_id, override.permissions_override)
        if permissions_json is None:
            continue
        override.permissions_override = permissions_json
        changed += 1
    if overrides:
        await session.flush()
    return changed


def _without(permissions: Any, key: str, names: set[str]) -> dict[str, Any] | None:
    """Return ``permissions`` without ``names`` in the allowlist ``key``; None if unchanged."""

    if not isinstance(permissions, dict):
        return None
    raw_allowed = permissions.get(key)
    if not isinstance(raw_allowed, list):
        return None
    allowed = [str(item) for item in raw_allowed]
    remaining = [item for item in allowed if item not in names]
    if remaining == allowed:
        return None
    return {**permissions, key: remaining}
