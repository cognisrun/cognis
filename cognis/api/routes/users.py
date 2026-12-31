"""Admin user management routes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.api.common import api_exception, require_admin, require_session_user
from cognis.api.models import (
    CursorPage,
    SsoIdentityResponse,
    UserCreateRequest,
    UserDataDeleteResponse,
    UserResponse,
    UserUpdateRequest,
)
from cognis.api.serializers import user_avatar_url
from cognis.core.avatar_images import AvatarImageError, snapshot_avatar_image
from cognis.core.federation.home_links import home_identities, unlink_home
from cognis.core.sso_login import LinkedIdentity, SsoLogins
from cognis.core.user_deletion import UserDeletionError, delete_user_data
from cognis.mfa import revoke_user_auth_sessions
from cognis.store.models import User
from cognis.store.queries import (
    count_admins,
    create_user,
    disable_user,
    enable_user,
    get_user,
    list_users,
    update_user,
)
from cognis.store.usernames import UsernameError

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

VALID_ROLES = {"admin", "user", "viewer", "service"}
_SYSTEM_ROLE = "system"


async def _user_responses(
    request: Request, session: AsyncSession, users: Sequence[User]
) -> list[UserResponse]:
    emails = [user.email for user in users]
    identities = await home_identities(session, emails)
    sso: SsoLogins = request.app.state.sso_logins
    linked = await sso.identities(session, emails)
    return [
        _user_response(user, identities.get(user.email), linked.get(user.email, []))
        for user in users
    ]


def _user_response(
    user: object, home_identity: str | None, sso_identities: list[LinkedIdentity]
) -> UserResponse:
    return UserResponse(
        email=user.email,  # type: ignore[attr-defined]
        name=user.name,  # type: ignore[attr-defined]
        role=user.role,  # type: ignore[attr-defined]
        is_active=user.is_active,  # type: ignore[attr-defined]
        created_at=user.created_at,  # type: ignore[attr-defined]
        updated_at=getattr(user, "updated_at", None),
        last_login_at=getattr(user, "last_login_at", None),
        disabled_at=getattr(user, "disabled_at", None),
        disabled_by=getattr(user, "disabled_by", None),
        avatar_image_id=getattr(user, "avatar_image_id", None),
        avatar_url=user_avatar_url(user),
        username=user.username,  # type: ignore[attr-defined]
        username_locked_at=user.username_locked_at,  # type: ignore[attr-defined]
        home_identity=home_identity,
        has_password=user.password_hash is not None,  # type: ignore[attr-defined]
        sso_identities=[
            SsoIdentityResponse(
                provider=item.provider,
                provider_name=item.provider_name,
                available=item.available,
                provider_email=item.provider_email,
                linked_at=item.linked_at,
                last_login_at=item.last_login_at,
            )
            for item in sso_identities
        ],
    )


async def snapshot_user_avatar(request: Request, image_id: str, *, actor: str, owner: str) -> str:
    """Copy an image the actor may use into ``owner``'s avatar."""
    try:
        return await snapshot_avatar_image(
            request.app.state.session_factory,
            getattr(request.app.state, "artifact_store", None),
            image_id,
            actor=actor,
            owner=owner,
        )
    except AvatarImageError as exc:
        code = "not_found" if exc.status == 404 else "validation_error"
        raise api_exception(exc.status, code, str(exc)) from exc


@router.get("/users", response_model=CursorPage[UserResponse])
async def admin_list_users(
    request: Request,
    include_disabled: bool = False,
    limit: int = 100,
) -> CursorPage[UserResponse]:
    require_admin(request)
    async with request.app.state.session_factory() as session:
        users = await list_users(session, include_disabled=include_disabled, limit=limit)
        items = await _user_responses(request, session, users)
    return CursorPage(
        items=items,
        cursor=None,
        has_more=False,
    )


@router.post("/users", response_model=UserResponse, status_code=201)
async def admin_create_user(request: Request, payload: UserCreateRequest) -> UserResponse:
    admin = require_admin(request)
    if payload.role not in VALID_ROLES:
        raise api_exception(400, "validation_error", f"Invalid role: {payload.role}")
    app_state = request.app.state
    if payload.password is None and not app_state.sso_logins.providers:
        # Without single sign-on nobody could ever sign in to the account.
        raise api_exception(
            400, "validation_error", "A password is required unless single sign-on is configured"
        )

    async with app_state.session_factory() as session:
        existing = await get_user(session, payload.email)
    if existing is not None:
        raise api_exception(409, "conflict", f"User {payload.email} already exists")
    avatar_image_id = (
        await snapshot_user_avatar(
            request, payload.avatar_image_id, actor=admin.email, owner=payload.email
        )
        if payload.avatar_image_id
        else None
    )
    async with app_state.session_factory() as session:
        if await get_user(session, payload.email) is not None:
            raise api_exception(409, "conflict", f"User {payload.email} already exists")
        password_hash = (
            app_state.password_hasher.hash(payload.password)
            if payload.password is not None
            else None
        )
        user = await create_user(
            session,
            email=payload.email,
            name=payload.name,
            password_hash=password_hash,
            role=payload.role,
            avatar_image_id=avatar_image_id,
        )
        await session.commit()
        await session.refresh(user)
    return _user_response(user, None, [])


@router.get("/users/{email}", response_model=UserResponse)
async def admin_get_user(request: Request, email: str) -> UserResponse:
    require_admin(request)
    async with request.app.state.session_factory() as session:
        user = await get_user(session, email)
        if user is None or user.role == _SYSTEM_ROLE:
            raise api_exception(404, "not_found", f"User {email} not found")
        [response] = await _user_responses(request, session, [user])
    return response


@router.delete("/users/{email}/sso/{provider}", response_model=UserResponse)
async def admin_unlink_sso(request: Request, email: str, provider: str) -> UserResponse:
    """Remove a user's identity at a provider and sign the user out everywhere.

    An account without a password links again at its next sign-in by verified email.
    """
    require_admin(request)
    # As in somebody's own settings, this is not for API keys.
    require_session_user(request)
    sso: SsoLogins = request.app.state.sso_logins
    async with request.app.state.session_factory() as session:
        target = await get_user(session, email)
        if target is None or target.role == _SYSTEM_ROLE:
            raise api_exception(404, "not_found", f"User {email} not found")
        removed = await sso.unlink(session, email, provider, by_owner=False)
        if not removed:
            raise api_exception(404, "not_found", f"User {email} is not linked to {provider}")
        await session.commit()
        user = await get_user(session, email)
        assert user is not None
        [response] = await _user_responses(request, session, [user])
    ws_manager = getattr(request.app.state, "ws_manager", None)
    if ws_manager is not None:
        await ws_manager.disconnect_user(email)
    return response


@router.patch("/users/{email}", response_model=UserResponse)
async def admin_update_user(
    request: Request, email: str, payload: UserUpdateRequest
) -> UserResponse:
    admin = require_admin(request)
    unlink = "home_identity" in payload.model_fields_set
    if unlink:
        # As in somebody's own profile, this is not for API keys.
        require_session_user(request)
    if payload.role is not None and payload.role not in VALID_ROLES:
        raise api_exception(400, "validation_error", f"Invalid role: {payload.role}")

    password_hash = None
    if payload.password is not None:
        password_hash = request.app.state.password_hasher.hash(payload.password)

    avatar_change: dict[str, Any] = {}
    if "avatar_image_id" in payload.model_fields_set:
        async with request.app.state.session_factory() as session:
            target = await get_user(session, email)
        if target is None or target.role == _SYSTEM_ROLE:
            raise api_exception(404, "not_found", f"User {email} not found")
        avatar_change["avatar_image_id"] = (
            await snapshot_user_avatar(
                request, payload.avatar_image_id, actor=admin.email, owner=email
            )
            if payload.avatar_image_id
            else None
        )

    async with request.app.state.session_factory() as session:
        # Guard: cannot demote the last admin
        if payload.role is not None and payload.role != "admin":
            target = await get_user(session, email)
            if target is not None and target.role == "admin":
                admin_count = await count_admins(session)
                if admin_count <= 1:
                    raise api_exception(
                        400, "validation_error", "Cannot demote the last admin user"
                    )

        try:
            user = await update_user(
                session,
                email,
                name=payload.name,
                role=payload.role,
                password_hash=password_hash,
                username=payload.username,
                **avatar_change,
            )
        except UsernameError as exc:
            raise api_exception(exc.status, exc.code, str(exc)) from exc
        if user is None:
            raise api_exception(404, "not_found", f"User {email} not found")
        if user.role == _SYSTEM_ROLE:
            raise api_exception(403, "forbidden", "Cannot modify system user")
        unlinked = unlink and await unlink_home(session, email)
        if password_hash is not None:
            await revoke_user_auth_sessions(session, user_email=email)
        await session.commit()
        await session.refresh(user)
        [response] = await _user_responses(request, session, [user])
    if password_hash is not None or unlinked:
        ws_manager = getattr(request.app.state, "ws_manager", None)
        if ws_manager is not None:
            await ws_manager.disconnect_user(email)
    return response


@router.post("/users/{email}/disable", response_model=UserResponse)
async def admin_disable_user(request: Request, email: str) -> UserResponse:
    admin = require_admin(request)
    if admin.email == email:
        raise api_exception(400, "validation_error", "Cannot disable yourself")

    async with request.app.state.session_factory() as session:
        target = await get_user(session, email)
        if target is None or target.role == _SYSTEM_ROLE:
            raise api_exception(404, "not_found", f"User {email} not found")
        if not target.is_active:
            raise api_exception(400, "validation_error", "User is already disabled")
        # Guard: cannot disable the last admin
        if target.role == "admin":
            admin_count = await count_admins(session)
            if admin_count <= 1:
                raise api_exception(400, "validation_error", "Cannot disable the last admin user")
        user = await disable_user(session, email, disabled_by=admin.email)
        if user is None:
            # Its data was deleted since the check above.
            raise api_exception(404, "not_found", f"User {email} not found")
        await session.commit()
        await session.refresh(user)
        [response] = await _user_responses(request, session, [user])
    ws_manager = getattr(request.app.state, "ws_manager", None)
    if ws_manager is not None:
        await ws_manager.disconnect_user(
            email,
            code=4403,
            reason="Account disabled",
        )
    return response


@router.post("/users/{email}/enable", response_model=UserResponse)
async def admin_enable_user(request: Request, email: str) -> UserResponse:
    require_admin(request)
    async with request.app.state.session_factory() as session:
        target = await get_user(session, email)
        if target is None or target.role == _SYSTEM_ROLE:
            raise api_exception(404, "not_found", f"User {email} not found")
        if target.is_active:
            raise api_exception(400, "validation_error", "User is already active")
        user = await enable_user(session, email)
        if user is None:
            # Its data was deleted while this request waited for the row lock.
            raise api_exception(404, "not_found", f"User {email} not found")
        await session.commit()
        await session.refresh(user)
        [response] = await _user_responses(request, session, [user])
    return response


@router.delete("/users/{email}", response_model=UserDataDeleteResponse)
async def admin_delete_user_data(
    request: Request, email: str, confirm: bool = False
) -> UserDataDeleteResponse:
    """Permanently delete a disabled user's data; refuse while others depend on it."""
    admin = require_admin(request)
    if admin.email == email:
        raise api_exception(400, "validation_error", "Cannot delete yourself")
    if not confirm:
        raise api_exception(
            400,
            "confirmation_required",
            "Pass ?confirm=true to permanently delete this user's data",
        )
    async with request.app.state.session_factory() as session:
        try:
            deleted = await delete_user_data(
                session,
                email,
                actor_email=admin.email,
                artifact_store=getattr(request.app.state, "artifact_store", None),
            )
        except UserDeletionError as exc:
            raise api_exception(exc.status, exc.code, exc.message, details=exc.details) from exc
        await session.commit()
    return UserDataDeleteResponse(email=email, deleted=deleted)
