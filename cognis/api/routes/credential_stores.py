"""Vault connection routes: thin adapters over ``CredentialStoreService``.

``POST /test`` (a draft) and ``POST /{connection_id}/test`` run a connection test with a
temporary client, limited per user.
"""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import APIRouter, HTTPException, Query, Request

from cognis.api.common import api_exception, forbid_mutation_for_viewer, require_current_user
from cognis.api.executor_runtime import check_mcp_values_soon
from cognis.api.models import (
    CredentialStoreCollectionResponse,
    CredentialStoreCreateRequest,
    CredentialStoreEnabledRequest,
    CredentialStoreItemResponse,
    CredentialStoreItemsResponse,
    CredentialStoreOperatorPayload,
    CredentialStoreOperatorRequest,
    CredentialStoreResponse,
    CredentialStoreServerResponse,
    CredentialStoreTestDraftRequest,
    CredentialStoreTestResponse,
    CredentialStoreUpdateRequest,
)
from cognis.api.serializers import (
    credential_store_server_to_response,
    credential_store_test_to_response,
    credential_store_to_response,
)
from cognis.api.validation_routes import SanitizedValidationRoute
from cognis.core.credential_link import MAX_LISTED_ITEMS
from cognis.core.credential_stores import (
    UNSET,
    CredentialStoreError,
    CredentialStoreOperator,
    CredentialStoreService,
)

router = APIRouter(
    prefix="/api/v1/credential-stores",
    tags=["credential-stores"],
    route_class=SanitizedValidationRoute,
)

_STATUS = {
    "not_found": 404,
    "validation_error": 400,
    "invalid_credential": 400,
    "name_conflict": 409,
    "credential_inactive": 409,
    "credential_store_has_links": 409,
    "credential_store_operator_not_allowed": 400,
    "credential_store_mode_not_supported": 400,
    "vault_runtime_unavailable": 503,
}


def _service(request: Request) -> CredentialStoreService:
    service: CredentialStoreService = request.app.state.credential_stores
    return service


def _http_error(exc: CredentialStoreError) -> HTTPException:
    return api_exception(_STATUS[exc.code], exc.code, exc.message, details=exc.details or None)


@router.get("", response_model=list[CredentialStoreResponse])
async def list_credential_stores_route(request: Request) -> list[CredentialStoreResponse]:
    user = require_current_user(request)
    rows = await _service(request).list(user.email)
    return [credential_store_to_response(row) for row in rows]


@router.get("/servers", response_model=list[CredentialStoreServerResponse])
async def list_credential_store_servers_route(
    request: Request,
) -> list[CredentialStoreServerResponse]:
    require_current_user(request)
    return [credential_store_server_to_response(server) for server in _service(request).servers()]


async def _admit_test(request: Request, email: str) -> None:
    if not await request.app.state.credential_store_test_rate_limiter.allow(
        user_key=email, path=request.url.path, method=request.method
    ):
        raise api_exception(429, "rate_limited", "Too many connection tests; wait a moment")


@router.post("/test", response_model=CredentialStoreTestResponse)
async def test_credential_store_draft_route(
    request: Request, payload: CredentialStoreTestDraftRequest
) -> CredentialStoreTestResponse:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    await _admit_test(request, user.email)
    try:
        result = await _service(request).test_draft(
            user.email,
            server=payload.server,
            base_url=payload.base_url,
            credential_id=payload.credential_id,
        )
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    return credential_store_test_to_response(result)


@router.post("/{connection_id}/test", response_model=CredentialStoreTestResponse)
async def test_credential_store_route(
    request: Request, connection_id: str
) -> CredentialStoreTestResponse:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    await _admit_test(request, user.email)
    try:
        result = await _service(request).test_saved(user.email, connection_id)
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    return credential_store_test_to_response(result)


@router.post("", response_model=CredentialStoreResponse)
async def create_credential_store_route(
    request: Request, payload: CredentialStoreCreateRequest
) -> CredentialStoreResponse:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    try:
        row = await _service(request).create(
            user.email,
            name=payload.name,
            credential_id=payload.credential_id,
            server=payload.server,
            base_url=payload.base_url,
            provider=payload.provider,
            enabled=payload.enabled,
            read_only=payload.read_only,
            new_items_collection_id=payload.new_items_collection_id,
            operators=[(item.agent_id, item.mode) for item in payload.operators],
        )
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    return credential_store_to_response(row)


@router.get("/{connection_id}", response_model=CredentialStoreResponse)
async def get_credential_store_route(
    request: Request, connection_id: str
) -> CredentialStoreResponse:
    user = require_current_user(request)
    try:
        row = await _service(request).get(user.email, connection_id)
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    return credential_store_to_response(row)


@router.patch("/{connection_id}", response_model=CredentialStoreResponse)
async def update_credential_store_route(
    request: Request, connection_id: str, payload: CredentialStoreUpdateRequest
) -> CredentialStoreResponse:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    sent = payload.model_fields_set
    try:
        row = await _service(request).update(
            user.email,
            connection_id,
            name=payload.name if "name" in sent and payload.name is not None else UNSET,
            credential_id=(
                payload.credential_id
                if "credential_id" in sent and payload.credential_id is not None
                else UNSET
            ),
            server=payload.server if "server" in sent and payload.server is not None else UNSET,
            base_url=payload.base_url if "base_url" in sent else UNSET,
            read_only=payload.read_only if payload.read_only is not None else UNSET,
            new_items_collection_id=(
                payload.new_items_collection_id if "new_items_collection_id" in sent else UNSET
            ),
        )
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    check_mcp_values_soon(request.app, owner_email=user.email)
    return credential_store_to_response(row)


@router.post("/{connection_id}/enabled", response_model=CredentialStoreResponse)
async def set_credential_store_enabled_route(
    request: Request, connection_id: str, payload: CredentialStoreEnabledRequest
) -> CredentialStoreResponse:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    try:
        row = await _service(request).set_enabled(user.email, connection_id, payload.enabled)
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    check_mcp_values_soon(request.app, owner_email=user.email)
    return credential_store_to_response(row)


@router.delete("/{connection_id}", response_model=dict)
async def delete_credential_store_route(
    request: Request, connection_id: str, remove_links: bool = Query(False)
) -> dict[str, bool]:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    try:
        await _service(request).delete(user.email, connection_id, remove_links=remove_links)
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    check_mcp_values_soon(request.app, owner_email=user.email)
    return {"ok": True}


@router.get("/{connection_id}/items", response_model=CredentialStoreItemsResponse)
async def list_credential_store_items_route(
    request: Request,
    connection_id: str,
    query: str | None = Query(None, max_length=200),
    collection_id: str | None = Query(None, max_length=200),
) -> CredentialStoreItemsResponse:
    """The items of the user's own connection that a configuration can use, by name."""

    user = require_current_user(request)
    listing = await request.app.state.providers.credentials.list_external_items(
        user.email, query=query, connection_id=connection_id
    )
    if listing.state == "no_vault_connection":
        # Another user's, a deleted and a disabled connection must look the same.
        raise api_exception(404, "not_found", "Vault connection not found")
    matching = [
        (item, link)
        for item, link in listing.items
        if collection_id is None or collection_id in item.collection_ids
    ]
    return CredentialStoreItemsResponse(
        state=listing.state,
        items=[
            CredentialStoreItemResponse(
                item_id=item.item_id,
                name=item.name,
                item_type=item.item_type,
                field_names=list(item.field_names),
                collection_ids=list(item.collection_ids),
                linked_credential_id=(
                    link.credential_id if link is not None and link.reusable else None
                ),
            )
            for item, link in matching[:MAX_LISTED_ITEMS]
        ],
        collections=[
            CredentialStoreCollectionResponse(
                collection_id=collection.collection_id,
                name=collection.name,
                writable=collection.writable,
            )
            for collection in listing.collections
        ],
        truncated=len(matching) > MAX_LISTED_ITEMS,
    )


def _operators_response(
    operators: Sequence[CredentialStoreOperator],
) -> list[CredentialStoreOperatorPayload]:
    return [CredentialStoreOperatorPayload(agent_id=o.agent_id, mode=o.mode) for o in operators]


@router.get("/{connection_id}/operators", response_model=list[CredentialStoreOperatorPayload])
async def list_credential_store_operators_route(
    request: Request, connection_id: str
) -> list[CredentialStoreOperatorPayload]:
    user = require_current_user(request)
    try:
        operators = await _service(request).list_operators(user.email, connection_id)
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    return _operators_response(operators)


@router.put(
    "/{connection_id}/operators/{agent_id}", response_model=list[CredentialStoreOperatorPayload]
)
async def set_credential_store_operator_route(
    request: Request, connection_id: str, agent_id: str, payload: CredentialStoreOperatorRequest
) -> list[CredentialStoreOperatorPayload]:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    try:
        operators = await _service(request).set_operator(
            user.email, connection_id, agent_id, payload.mode
        )
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    return _operators_response(operators)


@router.delete(
    "/{connection_id}/operators/{agent_id}", response_model=list[CredentialStoreOperatorPayload]
)
async def remove_credential_store_operator_route(
    request: Request, connection_id: str, agent_id: str
) -> list[CredentialStoreOperatorPayload]:
    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    try:
        operators = await _service(request).remove_operator(user.email, connection_id, agent_id)
    except CredentialStoreError as exc:
        raise _http_error(exc) from exc
    return _operators_response(operators)
