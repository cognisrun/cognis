"""What people here do with people on other instances (docs/specs/08-federation.md, 8 and 13).

Not to be confused with ``federation.py``, whose routes other instances call. These are
for signed-in people, and every operation is about the caller's own items, blocks and name.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from cognis.api.common import api_exception, require_current_user
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.incoming import (
    MAX_LISTED,
    OPEN_STATUSES,
    BlockTarget,
    FederationBlock,
    IncomingItem,
    IncomingItemPage,
    ItemChoices,
    ItemKind,
    ItemStatus,
)
from cognis.core.federation.people import PeopleResult
from cognis.core.federation.shared_documents import ANSWER_FILE_PREFIX, split_item
from cognis.core.federation.sharing import FederationSharing
from cognis.core.federation.short_handles import ShortHandleCheck

router = APIRouter(prefix="/api/v1/federation", tags=["federation"])


class DeclineItemRequest(BaseModel):
    """Whether to block somebody together with declining."""

    # The person who sent it, or everybody on their instance.
    block: BlockTarget | None = None


class BlockRequest(BaseModel):
    """Whom to block."""

    target: str = Field(
        max_length=400, description="`@user@host` for a person, or `https://host` for an instance."
    )


def _sharing(request: Request) -> FederationSharing:
    sharing: FederationSharing = request.app.state.federation_sharing
    return sharing


async def _call[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except FederationSharingError as exc:
        raise api_exception(exc.status, exc.code, str(exc)) from exc


@router.get("/items", response_model=IncomingItemPage)
async def list_items(
    request: Request,
    status: Annotated[list[ItemStatus] | None, Query()] = None,
    kind: ItemKind | None = None,
    query: Annotated[str, Query(max_length=200)] = "",
    starred: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LISTED)] = 50,
    cursor: str | None = None,
) -> IncomingItemPage:
    """List what others shared with the caller; by default what is pending or accepted.

    `query` searches titles only, because this instance has nothing else of an item. The last
    page of starred documents also has those that the caller starred in shared projects.
    """
    email = require_current_user(request).email
    return await _call(
        _sharing(request).list_items(
            email,
            statuses=status or OPEN_STATUSES,
            kind=kind,
            query=query,
            starred=starred,
            limit=limit,
            cursor=cursor,
        )
    )


@router.get("/items/{item_id}", response_model=IncomingItem)
async def open_item(request: Request, item_id: str) -> IncomingItem:
    """Open one item: asks its owner for the current state, who then knows the caller exists.

    Call it when the person opens the item, not to prefetch it. The reference of a file that a
    remote agent sent opens like an item too; its owner is asked when the file is read. So does
    a document of a shared project, ``<item>-<document>``.
    """
    if split_item(item_id)[1] is not None:
        return await _sharing(request).documents.project_item(
            require_current_user(request).email, item_id
        )
    if item_id.startswith(ANSWER_FILE_PREFIX):
        return await _sharing(request).documents.answer_item(
            require_current_user(request).email, item_id
        )
    return await _call(
        _sharing(request).incoming.open(require_current_user(request).email, item_id)
    )


@router.patch("/items/{item_id}", response_model=IncomingItem)
async def choose(request: Request, item_id: str, body: ItemChoices) -> IncomingItem:
    """Star an accepted item, or let its custom views run. Its owner does not learn about it."""
    return await _call(_sharing(request).choose(require_current_user(request).email, item_id, body))


@router.post("/items/{item_id}/accept", response_model=IncomingItem)
async def accept_item(request: Request, item_id: str) -> IncomingItem:
    """Accept a pending item. Personal state, so read-only users may do it too."""
    return await _call(
        _sharing(request).incoming.accept(require_current_user(request).email, item_id)
    )


@router.post("/items/{item_id}/decline", response_model=IncomingItem)
async def decline_item(
    request: Request, item_id: str, body: DeclineItemRequest | None = None
) -> IncomingItem:
    """Decline an item, also one accepted before, and block its sender if wanted."""
    return await _call(
        _sharing(request).incoming.decline(
            require_current_user(request).email, item_id, block=body.block if body else None
        )
    )


@router.get("/blocks", response_model=list[FederationBlock])
async def list_blocks(request: Request) -> list[FederationBlock]:
    """List whom on other instances the caller blocked for themselves."""
    return await _sharing(request).incoming.list_blocks(require_current_user(request).email)


@router.post("/blocks", response_model=FederationBlock)
async def add_block(request: Request, body: BlockRequest) -> FederationBlock:
    """Block a person or an instance and decline what the caller has from there."""
    return await _call(
        _sharing(request).incoming.block(require_current_user(request).email, body.target)
    )


@router.delete("/blocks/{block_id}", response_model=dict[str, bool])
async def remove_block(request: Request, block_id: str) -> dict[str, bool]:
    """Remove a block. What it declined does not come back."""
    await _call(_sharing(request).incoming.unblock(require_current_user(request).email, block_id))
    return {"ok": True}


@router.get("/people", response_model=PeopleResult)
async def search_people(
    request: Request, query: Annotated[str, Query(min_length=1, max_length=400)]
) -> PeopleResult:
    """Find people on other instances for a share dialog, by name or exact ``@user@host``.

    An exact handle, also a short one, asks other servers, so call it for a finished query,
    not for every key. Empty while federation is not active.
    """
    require_current_user(request)
    return await _sharing(request).people.search(query)


@router.get("/short-handle", response_model=ShortHandleCheck | None)
async def check_short_handle(request: Request) -> ShortHandleCheck | None:
    """Ask the domain of the caller's short handle whether it leads to them, and say what it
    has to serve. Null when the caller claims none."""
    return await _call(_sharing(request).short_handles.check(require_current_user(request).email))
