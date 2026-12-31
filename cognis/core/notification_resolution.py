"""Shared notification resolution helpers."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.credential_grants import grant_credential_to_agent
from cognis.core.credential_link import prepare_link
from cognis.core.credential_request import SECRET_FIELD, SECRET_KIND
from cognis.core.credential_vault_request import VAULT_ITEM_KIND, resolve_vault_request
from cognis.core.notifications import (
    Notification,
    NotificationService,
    PreparedResolution,
    writes_credentials_on_approval,
)
from cognis.models.credential import (
    USER_ONLY_CREDENTIAL_KINDS,
    CredentialAccessError,
)

CREDENTIAL_NOTIFICATION_TYPES = frozenset({"credential_request", "auth_challenge"})


def _parse_credential_response(kind: str, response: str) -> dict[str, str]:
    """Parse a free-text credential response into a structured payload."""

    text = response.strip()
    if not text:
        raise ValueError("Credential response is empty")
    normalized_kind = kind.strip().lower()
    if normalized_kind == "token":
        keyed = re.match(r"^token\s*:\s*(.+)$", text, re.IGNORECASE | re.DOTALL)
        return {"token": keyed.group(1).strip()} if keyed else {"token": text}
    if normalized_kind != "username_password":
        raise ValueError(f"Natural response parsing not implemented for credential kind: {kind}")

    keyed_values: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^(username|email|password)\s*:\s*(.+)$", line.strip(), re.IGNORECASE)
        if match:
            field = "username" if match.group(1).lower() in {"username", "email"} else "password"
            keyed_values[field] = match.group(2).strip()
    if {"username", "password"}.issubset(keyed_values):
        return {"username": keyed_values["username"], "password": keyed_values["password"]}

    non_empty_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(non_empty_lines) == 2:
        return {"username": non_empty_lines[0], "password": non_empty_lines[1]}

    if ":" in text:
        username, password = text.split(":", 1)
        if username.strip() and password.strip():
            return {"username": username.strip(), "password": password.strip()}

    raise ValueError(
        "Provide credentials as username:password, two lines, or username/password keyed lines"
    )


def _credential_request_write(
    *,
    notification: Notification,
    credential: Any | None,
    response: str | None,
    response_payload: dict[str, object] | None,
    idempotency_key: str,
) -> dict[str, Any]:
    """Validate an approved credential request and return its upsert arguments."""

    requested = notification.payload if isinstance(notification.payload, dict) else {}
    requested_kind = str(requested.get("kind") or getattr(credential, "kind", "") or "")
    if requested_kind in USER_ONLY_CREDENTIAL_KINDS:
        raise ValueError(f"Credential kind cannot be requested by an agent: {requested_kind}")
    credential_payload = getattr(credential, "payload", None) if credential is not None else None
    if credential_payload is None and response_payload is not None:
        credential_payload = response_payload
    if credential_payload is None:
        credential_payload = _parse_credential_response(
            str(requested.get("kind") or getattr(credential, "kind", "") or ""),
            str(response or ""),
        )
    if not isinstance(credential_payload, dict):
        raise ValueError("Credential payload must be an object")

    required_fields = requested.get("required_fields") if isinstance(requested, dict) else []
    if isinstance(required_fields, list):
        missing = [
            str(field)
            for field in required_fields
            if isinstance(field, str)
            and (
                field not in credential_payload
                or credential_payload[field] is None
                or (
                    isinstance(credential_payload[field], str)
                    and not credential_payload[field].strip()
                )
            )
        ]
        if missing:
            raise ValueError(
                f"Credential approval is missing required fields: {', '.join(missing)}"
            )

    raw_requested_metadata = requested.get("metadata")
    requested_metadata = raw_requested_metadata if isinstance(raw_requested_metadata, dict) else {}
    credential_metadata = getattr(credential, "metadata", None) if credential is not None else None
    metadata = {
        **requested_metadata,
        **(credential_metadata if isinstance(credential_metadata, dict) else {}),
        "idempotency_key": idempotency_key,
    }
    return {
        "credential_id": str(
            requested.get("credential_id")
            or (getattr(credential, "credential_id", "") if credential is not None else "")
        ),
        "kind": str(
            requested.get("kind") or (getattr(credential, "kind", "") if credential else "")
        ),
        "label": str(
            requested.get("label")
            or (getattr(credential, "label", "") if credential is not None else "")
        ),
        "payload": credential_payload,
        "metadata": metadata,
        "scope": str(requested.get("scope") or "user"),
        "agent_id": str(requested.get("agent_id"))
        if requested.get("agent_id") is not None
        else None,
        "description": getattr(credential, "description", None) if credential is not None else None,
        "expires_at": getattr(credential, "expires_at", None) if credential is not None else None,
    }


def _submitted_values(
    fields: list[str],
    *,
    credential: Any | None,
    response: str | None,
    response_payload: dict[str, object] | None,
) -> dict[str, Any]:
    """The values of the form, or of a plain text answer that can only mean one thing."""

    submitted = getattr(credential, "payload", None) or response_payload
    if submitted is not None:
        return dict(submitted)
    if len(fields) == 1:
        return {fields[0]: response}
    if set(fields) == {"username", "password"}:
        return dict(_parse_credential_response("username_password", str(response or "")))
    raise ValueError("This request cannot be answered here; open it in Cognis")


def _secret_resolution(
    requested: dict[str, Any],
    *,
    secrets_provider: Any | None,
    user_email: str,
    credential: Any | None,
    response: str | None,
    response_payload: dict[str, object] | None,
) -> PreparedResolution:
    """Store the submitted value as the requested secret, in the resolved transaction."""

    if secrets_provider is None:
        raise ValueError("This request cannot be answered here; open it in Cognis")
    submitted = getattr(credential, "payload", None) or response_payload or {}
    value = submitted.get(SECRET_FIELD, response)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("The secret is empty")
    name = str(requested["credential_id"])

    async def commit(session: AsyncSession) -> None:
        await secrets_provider.store_secret_in(
            session,
            name=name,
            value=value,
            user_id=user_email,
            scope=str(requested["scope"]),
            agent_id=requested.get("agent_id"),
            description=requested.get("description"),
        )

    return PreparedResolution(safe_data={"secret_name": name}, commit=commit)


def _auth_challenge_resolution(
    *,
    notification: Notification,
    decision: str,
    response: str | None,
    response_payload: dict[str, object] | None,
    idempotency_key: str | None,
    user_email: str,
) -> tuple[dict[str, object], dict[str, Any] | None]:
    """Return the safe resolution data and the challenge-response write arguments.

    The arguments, for ``prepare_auth_challenge_response_write``, are ``None``
    when the decision stores nothing.
    """

    required_fields = (
        notification.payload.get("required_fields")
        if isinstance(notification.payload, dict)
        else []
    )
    required_field_names = (
        [str(field) for field in required_fields if isinstance(field, str)]
        if isinstance(required_fields, list)
        else []
    )
    response_value: str | None = None
    if response is not None:
        response_value = response
    elif response_payload is not None:
        for candidate in [*required_field_names, "code", "response"]:
            if response_payload.get(candidate) is not None:
                response_value = str(response_payload[candidate])
                break

    if decision in {"deny", "cancel"}:
        return {"challenge_completed": False}, None
    if required_field_names and not response_value:
        raise ValueError(
            "Auth challenge requires response fields: " + ", ".join(required_field_names)
        )
    if response_value:
        credential_id = f"challenge_{notification.notification_id}"
        return (
            {
                "response_ref": f"$credential:{credential_id}.value",
                "challenge_completed": True,
            },
            {
                "notification_id": notification.notification_id,
                "user_email": user_email,
                "value": response_value,
                "idempotency_key": idempotency_key,
                "expires_at": datetime.now(UTC) + timedelta(minutes=10),
            },
        )
    if decision in {"approve", "continue", "completed"}:
        return {"challenge_completed": True}, None
    return {}, None


async def build_auth_challenge_resolution_data(
    *,
    notification: Notification,
    decision: str,
    user_email: str,
    credentials_provider: Any,
    response: str | None = None,
    response_payload: dict[str, object] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, object]:
    """Write an auth challenge response immediately and return its safe data.

    Only the unreachable WebSocket ``step_response`` handler still calls this; it
    is not a resolution path. Resolutions go through
    ``resolve_credential_notification``, which writes under the resolution fence.
    """

    safe_data, write = _auth_challenge_resolution(
        notification=notification,
        decision=decision,
        response=response,
        response_payload=response_payload,
        idempotency_key=idempotency_key,
        user_email=user_email,
    )
    if write is not None:
        try:
            await credentials_provider.store_prepared_credential(
                credentials_provider.prepare_auth_challenge_response_write(**write)
            )
        except CredentialAccessError as exc:
            raise ValueError(exc.message) from exc
    return safe_data


async def resolve_credential_notification(
    *,
    service: NotificationService,
    notification: Notification,
    decision: str,
    user_email: str,
    credentials_provider: Any,
    secrets_provider: Any | None = None,
    response: str | None = None,
    response_payload: dict[str, object] | None = None,
    credential: Any | None = None,
    base_data: dict[str, object] | None = None,
    expected_revision: int | None = None,
) -> bool:
    """Resolve a credential_request or auth_challenge notification.

    This is the only owner of credential-writing resolutions; transports call it
    and never write credentials or grants themselves. The order is fixed:

    1. A replay of a resolved decision, or a live claim, is answered from the
       stored state before any input is looked at.
    2. ``NotificationService.resolve`` claims the notification (pending ->
       resolving, compare-and-set) with no input in the claim.
    3. Under the claim, outside any transaction, the input is validated and
       encrypted, or written to the user's vault (``credential_vault_request``).
    4. One transaction moves the claim to resolved (compare-and-set on the claim
       token) and, only if that matched, writes the credential and the grants.
       A resolver that lost its claim therefore writes nothing.

    The submitted input (``response``, ``response_payload``, ``credential``) lives
    only in the prepare closure. ``base_data`` must hold safe data only (note,
    feedback, submission ID); it is stored on the claim and the resolution.
    Returns false when this request did not resolve the notification and the
    recorded outcome is not the same decision. A ``ValueError`` from invalid input
    propagates after the claim has been released back to pending.
    """

    notification_type = notification.notification_type
    if notification_type not in CREDENTIAL_NOTIFICATION_TYPES:
        raise ValueError(f"Not a credential notification: {notification_type}")
    safe_base = dict(base_data or {})
    writes = writes_credentials_on_approval(notification_type, notification.payload)

    if decision in {"deny", "cancel"}:
        # Nothing is written, so no fenced write is needed.
        if writes:
            state = await service.credential_resolution_state(
                notification.notification_id, decision, user_email=user_email
            )
            if state is not None:
                return state
        deny_data, _ = (
            _auth_challenge_resolution(
                notification=notification,
                decision=decision,
                response=None,
                response_payload=None,
                idempotency_key=None,
                user_email=user_email,
            )
            if notification_type == "auth_challenge"
            else ({}, None)
        )
        return await service.resolve(
            notification.notification_id,
            decision,
            {**safe_base, **deny_data},
            user_email=user_email,
            expected_revision=expected_revision,
        )

    if not writes:
        raise ValueError(
            "OAuth authorization challenges are completed by the provider authorization flow"
        )
    state = await service.credential_resolution_state(
        notification.notification_id, decision, user_email=user_email
    )
    if state is not None:
        return state
    requested = notification.payload if isinstance(notification.payload, dict) else {}
    is_link = notification_type == "credential_request" and "link" in requested
    is_secret = notification_type == "credential_request" and requested.get("kind") == SECRET_KIND
    is_vault = (
        notification_type == "credential_request" and requested.get("kind") == VAULT_ITEM_KIND
    )
    if (
        notification_type == "credential_request"
        and not is_link
        and credential is None
        and response is None
        and response_payload is None
    ):
        raise ValueError("Credential payload or response text required for approval")
    # The requesting agent is granted too; `agent_id` is the payload's optional scope
    # override. Both are owner-checked by the grant. Lock order inside the resolved
    # transaction is notification CAS, credential row, then agents sorted by ID.
    # A link or vault request is granted to its recorded requester only; its `agent_id` is
    # never read.
    grantee_candidates = (
        (requested.get("origin_agent_id"),)
        if is_link or is_vault
        else (requested.get("agent_id"), requested.get("origin_agent_id"))
    )
    grant_agent_ids = (
        sorted(
            {agent_id for agent_id in grantee_candidates if isinstance(agent_id, str) and agent_id}
        )
        if notification_type == "credential_request" and not is_secret
        else []
    )

    async def prepare() -> PreparedResolution:
        safe_data: dict[str, object]
        prepared: Any | None = None
        granted_credential_id: str | None = None
        link_write: Any | None = None
        if is_secret:
            return _secret_resolution(
                requested,
                secrets_provider=secrets_provider,
                user_email=user_email,
                credential=credential,
                response=response,
                response_payload=response_payload,
            )
        if is_vault:
            vault_commit = await resolve_vault_request(
                credentials_provider,
                requested=requested,
                request_id=notification.notification_id,
                user_email=user_email,
                submitted=_submitted_values(
                    list(requested["required_fields"]),
                    credential=credential,
                    response=response,
                    response_payload=response_payload,
                ),
                grant_agent_ids=grant_agent_ids,
            )
            return PreparedResolution(
                safe_data={"credential_id": requested["credential_id"]}, commit=vault_commit
            )
        if is_link:
            link_write = await prepare_link(
                credentials_provider, requested=requested, user_email=user_email
            )
            safe_data = {
                "credential_id": link_write.credential_id,
                "credential_label": link_write.label,
                "credential_kind": link_write.kind,
            }
            granted_credential_id = link_write.credential_id
        elif notification_type == "credential_request":
            write = _credential_request_write(
                notification=notification,
                credential=credential,
                response=response,
                response_payload=response_payload,
                idempotency_key=notification.notification_id,
            )
            safe_data = {
                "credential_id": write["credential_id"],
                "credential_label": write["label"],
                "credential_kind": write["kind"],
            }
            write["user_email"] = user_email
            # An ordinary write: a reserved challenge ID or metadata raises
            # ValueError here, before the claim's transaction.
            prepared = credentials_provider.prepare_credential_write(**write)
            granted_credential_id = str(write["credential_id"])
        else:
            safe_data, challenge_write = _auth_challenge_resolution(
                notification=notification,
                decision=decision,
                response=response,
                response_payload=response_payload,
                idempotency_key=notification.notification_id,
                user_email=user_email,
            )
            prepared = (
                credentials_provider.prepare_auth_challenge_response_write(**challenge_write)
                if challenge_write is not None
                else None
            )

        async def commit(session: AsyncSession) -> dict[str, Any] | None:
            stored: Any = None
            try:
                if link_write is not None:
                    stored = await credentials_provider.link_prepared_credential(
                        session, link_write
                    )
                elif prepared is not None:
                    stored = await credentials_provider.upsert_prepared_credential(
                        session, prepared
                    )
            except CredentialAccessError as exc:
                # Reported as a rejected resolution; the claim is released.
                raise ValueError(exc.message) from exc
            if granted_credential_id is not None:
                for agent_id in grant_agent_ids:
                    await grant_credential_to_agent(
                        session,
                        agent_id=agent_id,
                        credential_id=granted_credential_id,
                        owner_email=user_email,
                    )
            if stored is None or notification_type != "credential_request":
                return None
            # An idempotent write returns the row that already existed: report that one.
            return {
                "credential_id": stored.credential_id,
                "credential_label": stored.label,
                "credential_kind": stored.kind,
            }

        return PreparedResolution(safe_data=safe_data, commit=commit)

    return await service.resolve(
        notification.notification_id,
        decision,
        safe_base,
        user_email=user_email,
        expected_revision=expected_revision,
        prepare_resolution=prepare,
    )
