"""Single sign-on through the configured identity providers (spec 07, Single sign-on).

The browser or the native app opens ``start``; the provider sends it back to ``callback``,
which only takes the code out of the address. The web app then posts ``finish``, which
answers like a password sign-in. Linking an identity to a signed-in account works the same
way, after its owner confirmed the password and second factor.

The attempt travels sealed in a cookie only these routes receive, never in a database.
"""

from __future__ import annotations

from typing import Any, Final, Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import IntegrityError

from cognis.api.common import (
    api_exception,
    error_response,
    require_current_user,
    require_session_user,
)
from cognis.api.models import (
    AuthMethodsResponse,
    BrowserSessionResponse,
    NativeTokenResponse,
    SsoFinishRequest,
    SsoIdentityResponse,
    SsoLinkStartRequest,
    SsoLinkStartResponse,
    SsoProviderResponse,
)
from cognis.api.proxy import trusted_client_ip
from cognis.api.routes.auth import (
    disconnect_user_websockets,
    issue_authenticated_session,
    revoke_presented_access_token,
    verify_current_password,
    verify_second_factor,
)
from cognis.api.validation_routes import SanitizedValidationRoute
from cognis.core.sso_login import (
    ATTEMPT_SECONDS,
    NATIVE_CALLBACK,
    RETURN_SECONDS,
    LinkedIdentity,
    SsoLoginError,
    SsoLogins,
)
from cognis.logging import get_logger
from cognis.mfa import MFA_POLICY_KEY, get_active_totp_factor
from cognis.providers.auth.sso import SsoIdentity
from cognis.store.queries import get_active_user, get_setting_value

router = APIRouter(prefix="/api/auth", tags=["auth"], route_class=SanitizedValidationRoute)
logger = get_logger(__name__)

# The prefix makes browsers refuse such a cookie from anybody but this very host over HTTPS,
# so a sibling domain cannot plant its own attempt in somebody's browser. Plain HTTP is only
# allowed for a loopback address (cognis/config.py), where no other host can set cookies.
SECURE_COOKIE_NAME: Final = "__Host-cognis-sso"
LOOPBACK_COOKIE_NAME: Final = "cognis-sso"
_PRIVATE: Final = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _logins(request: Request) -> SsoLogins:
    logins: SsoLogins = request.app.state.sso_logins
    return logins


def _public_origin(request: Request) -> str:
    """The public address as browsers write it in ``Origin``: no default port, lower case."""
    base = urlsplit(request.app.state.config.public_base_url)
    host = base.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    default = 443 if base.scheme == "https" else 80
    port = "" if base.port in (None, default) else f":{base.port}"
    return f"{base.scheme}://{host}{port}"


def cookie_name(request: Request) -> str:
    """The name of the attempt cookie at this server's public address."""
    secure = _public_origin(request).startswith("https://")
    return SECURE_COOKIE_NAME if secure else LOOPBACK_COOKIE_NAME


def _sealed(request: Request) -> str | None:
    return request.cookies.get(cookie_name(request))


def _keep(response: Response, request: Request, value: str | None, max_age: int) -> Response:
    """Let the browser keep a sealed step, or forget it."""
    name = cookie_name(request)
    attributes: dict[str, Any] = {
        "path": "/",
        "httponly": True,
        "secure": name == SECURE_COOKIE_NAME,
        # The provider sends the browser back with a cross-site navigation, which a Strict
        # cookie would not accompany.
        "samesite": "lax",
    }
    if value is None:
        response.delete_cookie(name, **attributes)
    else:
        response.set_cookie(name, value, max_age=max_age, **attributes)
    response.headers.update(_PRIVATE)
    return response


def _require_own_page(request: Request) -> None:
    """Refuse other websites: only the web app at the public address finishes a sign-in."""
    if request.headers.get("origin") != _public_origin(request):
        raise api_exception(403, "wrong_address", "Open Cognis at its public address to do this.")


def _failed(exc: SsoLoginError, *, provider: str | None) -> JSONResponse:
    logger.warning(
        "sso: sign-in failed",
        extra={"extra_data": {"provider": provider, "code": exc.code, "reason": exc.reason}},
    )
    return error_response(exc.status, exc.code, exc.message)


def _identity(linked: LinkedIdentity) -> SsoIdentityResponse:
    return SsoIdentityResponse(
        provider=linked.provider,
        provider_name=linked.provider_name,
        available=linked.available,
        provider_email=linked.provider_email,
        linked_at=linked.linked_at,
        last_login_at=linked.last_login_at,
    )


@router.get("/methods", response_model=AuthMethodsResponse)
async def auth_methods(request: Request) -> AuthMethodsResponse:
    """Tell the sign-in page which identity providers people can use."""
    return AuthMethodsResponse(
        sso=[
            SsoProviderResponse(
                id=provider.config.id, name=provider.config.name, type=provider.config.type
            )
            for provider in _logins(request).providers.values()
        ]
    )


@router.get("/sso/{provider}/start", include_in_schema=False)
async def start_sso(
    request: Request,
    provider: str,
    return_to: str | None = None,
    client: str | None = None,
    handoff: str | None = None,
) -> Response:
    """Send the browser to the provider.

    A native app passes ``client=native`` and the S256 ``handoff`` challenge of its secret.
    """
    native = client == "native"
    try:
        if native and handoff is None:
            raise SsoLoginError("expired", "handoff_missing")
        url, sealed = await _logins(request).start(
            provider, return_to=return_to, handoff=handoff if native else None
        )
    except SsoLoginError as exc:
        _failed(exc, provider=provider)
        if native:
            location = f"{NATIVE_CALLBACK}?{urlencode({'error': 'failed'})}"
        else:
            location = "/login?" + urlencode(
                {"sso": "failed", "provider": provider, "reason": exc.code}
            )
        return _keep(RedirectResponse(location, status_code=303), request, None, 0)
    return _keep(RedirectResponse(url, status_code=303), request, sealed, ATTEMPT_SECONDS)


@router.get("/sso/{provider}/callback", include_in_schema=False)
async def sso_callback(request: Request, provider: str) -> Response:
    """Take the code out of the address, and go on in the web app or native app without it."""
    landing = _logins(request).receive(provider, request.query_params, _sealed(request))
    response = RedirectResponse(landing.location, status_code=303)
    return _keep(response, request, landing.sealed, RETURN_SECONDS)


@router.post("/sso/finish")
async def finish_sso(request: Request, payload: SsoFinishRequest) -> Response:
    """Sign in whom the provider names. Answers like a sign-in with a password.

    A session cookie is only ever set for the web app at the public address, so another
    website cannot sign a browser in to an account it chose. A native app's tokens come in
    the answer and need the result bound to its secret.
    """
    logins = _logins(request)
    native = payload.result is not None
    provider: str | None = None
    try:
        if payload.mode == "browser":
            _require_own_page(request)
        if native:
            returned = logins.returned(
                cookie=None, result=payload.result, handoff_secret=payload.secret, linking=False
            )
        else:
            if payload.mode != "browser":
                raise SsoLoginError("expired", "native_mode_without_result")
            returned = logins.returned(cookie=_sealed(request), linking=False)
        provider = returned.attempt.provider
        identity = await logins.prove(returned, client_ip=trusted_client_ip(request))
        result = await _sign_in(request, logins, provider, identity, mode=payload.mode)
    except SsoLoginError as exc:
        response: Response = _failed(exc, provider=provider)
        return response if native else _keep(response, request, None, 0)
    if not isinstance(result, Response):
        result = JSONResponse(result.model_dump(mode="json"))
    return result if native else _keep(result, request, None, 0)


async def _sign_in(
    request: Request,
    logins: SsoLogins,
    provider: str,
    identity: SsoIdentity,
    *,
    mode: Literal["browser", "native"],
) -> BrowserSessionResponse | NativeTokenResponse | Response:
    """Resolve the account and issue its session in one transaction.

    The provider owns the second factor: Cognis does not ask for its own after single
    sign-on, also not under ``security.mfa_policy=required``.
    """
    for attempt in (1, 2):
        async with request.app.state.session_factory() as session:
            try:
                account = await logins.account(session, provider, identity)
                result = await issue_authenticated_session(
                    request, session, user=account.user, mode=mode
                )
            except IntegrityError:
                # A concurrent first sign-in of this identity committed first; the second
                # pass finds its rows instead of creating them.
                await session.rollback()
                if attempt == 1:
                    continue
                raise SsoLoginError(
                    "identity_conflict",
                    "account_resolution_conflict",
                    provider=logins.name(provider),
                ) from None
            logger.info(
                "sso: signed in",
                extra={"extra_data": {"provider": provider, "outcome": account.outcome}},
            )
            return result
    raise AssertionError("unreachable")


@router.post("/sso/{provider}/link", response_model=SsoLinkStartResponse)
async def start_sso_link(request: Request, provider: str, payload: SsoLinkStartRequest) -> Response:
    """Start to link an identity, after the password and the account's second factor.

    The new way in needs what the password does: the second factor when the account has
    one, and under ``security.mfa_policy=required`` an account must have one first.
    """
    current = require_session_user(request)
    _require_own_page(request)
    logins = _logins(request)
    try:
        async with request.app.state.session_factory() as session:
            user = await get_active_user(session, current.email)
            if user is None:
                raise HTTPException(status_code=401)
            if user.password_hash is None:
                raise api_exception(
                    409,
                    "password_not_set",
                    "Your account has no password. Sign in with the provider directly: an "
                    "account without a password is linked by its verified email.",
                )
            verify_current_password(request, user, payload.current_password)
            if await get_active_totp_factor(session, user.email) is not None:
                await verify_second_factor(request, session, user, payload.code or "")
            elif await get_setting_value(session, MFA_POLICY_KEY, "optional") == "required":
                raise api_exception(
                    409,
                    "mfa_enrollment_required",
                    "Set up an authenticator app first. Single sign-on is linked only to an "
                    "account that has one here.",
                )
            await session.commit()
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        # The session is fine. After a 401 the web app would renew it and ask again.
        raise api_exception(
            403, "wrong_credentials", "The password or the authentication code is not right."
        ) from None
    try:
        url, sealed = await logins.start_linking(provider, user)
    except SsoLoginError as exc:
        raise api_exception(exc.status, exc.code, exc.message) from exc
    response = JSONResponse(SsoLinkStartResponse(authorization_url=url).model_dump())
    return _keep(response, request, sealed, ATTEMPT_SECONDS)


@router.post("/sso/link/finish", response_model=list[SsoIdentityResponse])
async def finish_sso_link(request: Request) -> Response:
    """Link the identity that came back to the account that asked for it."""
    current = require_session_user(request)
    _require_own_page(request)
    logins = _logins(request)
    provider: str | None = None
    try:
        returned = logins.returned(cookie=_sealed(request), linking=True)
        provider = returned.attempt.provider
        identity = await logins.prove(returned, client_ip=trusted_client_ip(request))
        async with request.app.state.session_factory() as session:
            try:
                await logins.link(session, returned, identity, current=current.email)
                await session.commit()
            except IntegrityError:
                raise SsoLoginError(
                    "identity_taken", "link_conflict", provider=logins.name(provider)
                ) from None
            linked = (await logins.identities(session, [current.email])).get(current.email, [])
    except SsoLoginError as exc:
        return _keep(_failed(exc, provider=provider), request, None, 0)
    body = [_identity(item).model_dump(mode="json") for item in linked]
    return _keep(JSONResponse(body), request, None, 0)


@router.get("/sso/links", response_model=list[SsoIdentityResponse])
async def list_sso_links(request: Request) -> list[SsoIdentityResponse]:
    """The identities the current account signs in with."""
    current = require_current_user(request)
    async with request.app.state.session_factory() as session:
        linked = await _logins(request).identities(session, [current.email])
    return [_identity(item) for item in linked.get(current.email, [])]


@router.delete("/sso/{provider}/link", response_model=dict[str, bool])
async def unlink_sso(request: Request, provider: str) -> dict[str, bool]:
    """Unlink the current account's identity at a provider. Signs it out everywhere."""
    # Like every other change to how somebody signs in, this one is not for API keys.
    current = require_session_user(request)
    logins = _logins(request)
    async with request.app.state.session_factory() as session:
        try:
            removed = await logins.unlink(session, current.email, provider, by_owner=True)
        except SsoLoginError as exc:
            raise api_exception(exc.status, exc.code, exc.message) from exc
        await session.commit()
    if not removed:
        raise api_exception(404, "not_found", "Your account is not linked to this provider.")
    await disconnect_user_websockets(request, current.email)
    revoke_presented_access_token(request)
    return {"ok": True}
