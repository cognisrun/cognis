"""Single sign-on routes: the browser's round trip to the identity provider.

Both routes answer a browser navigation, so every outcome is a redirect: to the
provider, or back to the login page with ``sso=complete`` or ``sso_error=<code>``.

The sign-in is carried by the browser, not by the server: the login route seals
``state``, ``nonce`` and the PKCE verifier into a short-lived cookie and the
callback opens it. Any controller replica can therefore finish a sign-in.
"""

from __future__ import annotations

from typing import Any, Final
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from sqlalchemy.exc import IntegrityError
from starlette.responses import RedirectResponse, Response

from cognis.api.common import api_exception
from cognis.api.models import AuthMethodsResponse, SsoMethodResponse
from cognis.api.proxy import trusted_client_ip, trusted_request_scheme
from cognis.api.routes.auth import set_browser_session_cookie, start_browser_session
from cognis.core.sso_login import (
    LOGIN_STATE_TTL_SECONDS,
    SsoAccount,
    SsoErrorCode,
    SsoLoginError,
    SsoLoginState,
    SsoLoginStateCodec,
    resolve_sso_account,
    safe_return_path,
    states_match,
)
from cognis.logging import get_logger
from cognis.providers.auth.oidc import OidcClient, OidcError, OidcIdentity
from cognis.store.queries import update_user_last_login

router = APIRouter(tags=["auth"])
logger = get_logger(__name__)

LOGIN_PATH: Final = "/api/auth/oidc/login"
CALLBACK_PATH: Final = "/api/auth/oidc/callback"
STATE_COOKIE_NAME: Final = "cognis_sso_state"
# The cookie travels only between the two routes below.
_STATE_COOKIE_PATH: Final = "/api/auth/oidc"
_NO_STORE: Final = {"Cache-Control": "no-store", "Pragma": "no-cache"}
# An authorization error the user caused by declining; every other one is a
# provider or configuration fault.
_PROVIDER_DENIALS: Final = frozenset({"access_denied"})


def _sso(request: Request) -> tuple[OidcClient, SsoLoginStateCodec]:
    client = getattr(request.app.state, "oidc_client", None)
    codec = getattr(request.app.state, "sso_state_codec", None)
    if client is None or codec is None:
        raise api_exception(404, "not_found", "Single sign-on is not configured")
    return client, codec


def _login_page(**query: str) -> RedirectResponse:
    """Redirect to the login page of this site; never anywhere else."""
    return RedirectResponse(f"/login?{urlencode(query)}", status_code=302, headers=dict(_NO_STORE))


def _clear_state_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=STATE_COOKIE_NAME,
        path=_STATE_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=trusted_request_scheme(request) == "https",
    )


def _failed(request: Request, code: SsoErrorCode, reason: str, **details: Any) -> RedirectResponse:
    """End a sign-in attempt on the login page with a reason the person can act on."""
    logger.warning(
        "sso: sign-in failed",
        extra={"extra_data": {"code": code, "reason": reason, **details}},
    )
    response = _login_page(sso_error=code)
    _clear_state_cookie(response, request)
    return response


@router.get("/api/auth/methods", response_model=AuthMethodsResponse)
async def auth_methods(request: Request) -> AuthMethodsResponse:
    """Tell the login page how people sign in to this server."""
    if getattr(request.app.state, "oidc_client", None) is None:
        return AuthMethodsResponse()
    return AuthMethodsResponse(
        sso=SsoMethodResponse(
            display_name=request.app.state.config.oidc_display_name,
            login_url=LOGIN_PATH,
        )
    )


@router.get(LOGIN_PATH, include_in_schema=False)
async def oidc_login(request: Request) -> Response:
    """Send the browser to the identity provider."""
    client, codec = _sso(request)
    try:
        authorization = await client.authorization_request()
    except OidcError as exc:
        return _failed(request, exc.code, exc.reason)
    sealed = codec.seal(
        SsoLoginState(
            state=authorization.state,
            nonce=authorization.nonce,
            code_verifier=authorization.code_verifier,
            return_to=safe_return_path(request.query_params.get("returnTo")),
        )
    )
    response = RedirectResponse(authorization.url, status_code=302, headers=dict(_NO_STORE))
    # Lax, whatever the session cookie uses: the provider returns the browser with
    # a cross-site navigation, which a Strict cookie would not accompany.
    response.set_cookie(
        key=STATE_COOKIE_NAME,
        value=sealed,
        max_age=LOGIN_STATE_TTL_SECONDS,
        path=_STATE_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=trusted_request_scheme(request) == "https",
    )
    return response


@router.get(CALLBACK_PATH, include_in_schema=False)
async def oidc_callback(request: Request) -> Response:
    """Finish a sign-in the provider returned the browser from."""
    client, codec = _sso(request)
    limiter = getattr(request.app.state, "sso_callback_rate_limiter", None)
    # Each callback with a live state costs the provider a token request.
    if limiter is not None and not await limiter.allow(
        user_key=f"sso-callback:{trusted_client_ip(request)}",
        path=CALLBACK_PATH,
        method="GET",
    ):
        return _failed(request, "rate_limited", "callback_rate_limited")

    params = request.query_params
    login_state = codec.open(request.cookies.get(STATE_COOKIE_NAME))
    # Before anything else: a response this browser did not ask for is dropped,
    # so nobody can be signed in to an account someone else chose.
    if login_state is None or not states_match(login_state.state, params.get("state")):
        return _failed(request, "expired", "login_state_missing_or_mismatched")
    provider_error = params.get("error")
    if provider_error is not None:
        code: SsoErrorCode = (
            "provider_denied" if provider_error in _PROVIDER_DENIALS else "unavailable"
        )
        return _failed(request, code, "provider_returned_error")
    authorization_code = params.get("code")
    if not authorization_code:
        return _failed(request, "unavailable", "authorization_code_missing")

    try:
        identity = await client.authenticate(
            code=authorization_code,
            code_verifier=login_state.code_verifier,
            nonce=login_state.nonce,
        )
    except OidcError as exc:
        return _failed(request, exc.code, exc.reason)
    try:
        account, raw_token = await _sign_in(request, identity)
    except SsoLoginError as exc:
        return _failed(request, exc.code, exc.reason)

    logger.info(
        "sso: signed in",
        extra={"extra_data": {"user_email": account.user.email, "outcome": account.outcome}},
    )
    # The login page finishes the sign-in: it confirms the session with the
    # server before it shows the account, like after a password login.
    response = _login_page(sso="complete", returnTo=login_state.return_to)
    set_browser_session_cookie(response, request, raw_token)
    _clear_state_cookie(response, request)
    return response


async def _sign_in(request: Request, identity: OidcIdentity) -> tuple[SsoAccount, str]:
    """Resolve the account and commit its browser session in one transaction."""
    app_state = request.app.state
    trust_unverified_email = bool(app_state.config.oidc_trust_unverified_email)
    for attempt in (1, 2):
        async with app_state.session_factory() as session:
            try:
                account = await resolve_sso_account(
                    session, identity, trust_unverified_email=trust_unverified_email
                )
                await update_user_last_login(session, account.user.email)
                _, raw_token = await start_browser_session(request, session, user=account.user)
            except IntegrityError:
                # A concurrent first sign-in of this identity committed first; the
                # second pass finds its rows instead of creating them.
                await session.rollback()
                if attempt == 1:
                    continue
                raise SsoLoginError("unavailable", "account_resolution_conflict") from None
            return account, raw_token
    raise AssertionError("unreachable")
