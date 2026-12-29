"""Credential CRUD routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from cognis.api.common import (
    api_exception,
    check_agent_access,
    forbid_mutation_for_viewer,
    require_current_user,
)
from cognis.api.executor_runtime import check_mcp_values_soon
from cognis.api.models import (
    CredentialLinkCreateRequest,
    CredentialResponse,
    CredentialUpsertRequest,
)
from cognis.api.serializers import credential_to_response
from cognis.api.validation_routes import SanitizedValidationRoute
from cognis.core.credential_grants import grant_credential_to_agent
from cognis.core.credential_link import CredentialLinkError, link_for_owner
from cognis.models.credential import CredentialAccessError, reserved_credential_write_error
from cognis.store import credential_store_locks
from cognis.store.queries import get_agent

router = APIRouter(
    prefix="/api/v1/credentials", tags=["credentials"], route_class=SanitizedValidationRoute
)

_VALIDATION_CODES = frozenset({"credential_invalid_scope", "credential_invalid_payload"})


_LINK_STATUS = {
    "credential_source_not_allowed": 404,
    "credential_source_item_missing": 404,
    "credential_link_unsupported_item": 400,
    "credential_source_stale": 503,
    "credential_source_unavailable": 503,
}


def _credential_error(exc: CredentialAccessError) -> HTTPException:
    """409 for state conflicts, 400 for a request the credential kind cannot accept."""

    return api_exception(400 if exc.code in _VALIDATION_CODES else 409, exc.code, exc.message)


@router.get("", response_model=list[CredentialResponse])
async def list_credentials_route(request: Request) -> list[CredentialResponse]:
    user = require_current_user(request)
    rows = await request.app.state.providers.credentials.list_credentials(user.email)
    return [credential_to_response(row) for row in rows]


@router.get("/{credential_id}", response_model=CredentialResponse)
async def get_credential_route(request: Request, credential_id: str) -> CredentialResponse:
    user = require_current_user(request)
    row = await request.app.state.providers.credentials.get_credential(credential_id, user.email)
    if row is None:
        raise api_exception(404, "not_found", "Credential not found")
    return credential_to_response(row)


@router.post("", response_model=CredentialResponse)
async def upsert_credential_route(
    request: Request, payload: CredentialUpsertRequest
) -> CredentialResponse:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    reserved = reserved_credential_write_error(payload.credential_id, payload.metadata)
    if reserved is not None:
        raise api_exception(422, "validation_error", reserved)
    if payload.agent_id is not None:
        async with request.app.state.session_factory() as session:
            agent = await get_agent(session, payload.agent_id)
        if agent is None:
            raise api_exception(404, "not_found", "Agent not found")
        await check_agent_access(request, agent, required="edit")
    credentials = request.app.state.providers.credentials
    try:
        # Encrypted outside the transaction; stored and granted in one, so a deletion
        # (and a recreation under the same ID) cannot fall between the two.
        prepared = credentials.prepare_credential_write(
            credential_id=payload.credential_id,
            user_email=user.email,
            kind=payload.kind,
            label=payload.label,
            payload=payload.payload,
            scope=payload.scope,
            agent_id=payload.agent_id,
            description=payload.description,
            metadata=payload.metadata,
            expires_at=payload.expires_at,
            # This route is the owner's own: the only writer of a user-only kind.
            user_managed=True,
        )
        async with request.app.state.session_factory() as session, session.begin():
            # Write first (see ``credential_store_locks``): on SQLite this begins the
            # database transaction, which the upsert's insert savepoint would otherwise
            # commit on its own before the grant.
            await credential_store_locks.lock_credential(
                session, user_email=user.email, credential_id=payload.credential_id
            )
            row = await credentials.upsert_prepared_credential(session, prepared)
            if payload.agent_id is not None:
                await grant_credential_to_agent(
                    session,
                    agent_id=payload.agent_id,
                    credential_id=row.credential_id,
                    owner_email=user.email,
                )
    except CredentialAccessError as exc:
        raise _credential_error(exc) from exc
    check_mcp_values_soon(request.app, owner_email=user.email)
    return credential_to_response(row)


@router.post("/link", response_model=CredentialResponse)
async def link_credential_route(
    request: Request, payload: CredentialLinkCreateRequest
) -> CredentialResponse:
    """The credential that stands for a vault item; made on the first request for that item."""

    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    try:
        row = await link_for_owner(
            request.app.state.session_factory,
            request.app.state.providers.credentials,
            user_email=user.email,
            connection_id=payload.connection_id,
            item_id=payload.item_id,
        )
    except CredentialLinkError as exc:
        raise api_exception(_LINK_STATUS.get(exc.code, 409), exc.code, exc.message) from exc
    return credential_to_response(row)


@router.post("/{credential_id}/revoke", response_model=dict)
async def revoke_credential_route(request: Request, credential_id: str) -> dict[str, bool]:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    try:
        ok = await request.app.state.providers.credentials.revoke_credential(
            credential_id, user.email
        )
    except CredentialAccessError as exc:
        raise _credential_error(exc) from exc
    if not ok:
        raise api_exception(404, "not_found", "Credential not found")
    check_mcp_values_soon(request.app, owner_email=user.email)
    return {"ok": True}


@router.delete("/{credential_id}", response_model=dict)
async def delete_credential_route(request: Request, credential_id: str) -> dict[str, bool]:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    try:
        ok = await request.app.state.providers.credentials.delete_credential(
            credential_id, user.email
        )
    except CredentialAccessError as exc:
        raise _credential_error(exc) from exc
    if not ok:
        raise api_exception(404, "not_found", "Credential not found")
    check_mcp_values_soon(request.app, owner_email=user.email)
    return {"ok": True}
