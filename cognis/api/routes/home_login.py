"""Signing in with the home instance (docs/specs/08-federation.md, section 16.2).

The first half is for the instance where somebody signs in or links their home identity, the
second one for the home instance, where they agree. The two talk to each other through
``federation.py``. None of these routes exists while federation is inactive.

What a browser keeps between two steps is in a cookie that only this instance can read, never
in an address: addresses end up in the history, in referrers and in logs.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from cognis.api.common import api_exception, error_response, require_session_user
from cognis.api.federation import not_found, open_runtime, rate_limited
from cognis.api.models import (
    BrowserSessionResponse,
    HomeLinkResponse,
    HomeLinkStartRequest,
    HomeLoginStartRequest,
    HomeLoginStartResponse,
    LoginConsentAnswer,
    LoginConsentResponse,
    MfaChallengeResponse,
)
from cognis.api.proxy import trusted_client_ip
from cognis.api.routes.auth import (
    finish_first_factor,
    verify_current_password,
    verify_second_factor,
)
from cognis.api.validation_routes import SanitizedValidationRoute
from cognis.core.federation.errors import HomeLoginError
from cognis.core.federation.gate import FederationInactiveError, FederationRateLimitedError
from cognis.core.federation.home_login import (
    ATTEMPT_SECONDS,
    HOME_LOGINS,
    HomeLoginFailedError,
    HomeLogins,
)
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.login_protocol import AUTHORIZE_PATH, CALLBACK_PATH
from cognis.core.federation.login_provider import REQUEST_SECONDS, LoginConsent, LoginProvider
from cognis.mfa import get_active_totp_factor
from cognis.store.queries import get_active_user

router = APIRouter(
    prefix="/api/auth/home-login", tags=["auth"], route_class=SanitizedValidationRoute
)

# The prefix makes browsers refuse such a cookie from anybody but this very host over HTTPS.
_ATTEMPT_COOKIE = "__Host-cognis-home-login"
_CONSENT_COOKIE = "__Host-cognis-login-consent"
_CONSENT_PAGE = "/home-login"
_PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_FAILED = (
    "That sign-in did not work. Signing in with your home Cognis needs an account here that is "
    "linked to yours there, and an administrator here who trusts that Cognis. Sign in with your "
    "password to link it in your profile."
)


async def _home_logins(request: Request) -> tuple[HomeLogins, InstanceOrigin]:
    """Return the relying side and our own address, or 404 while nobody can sign in this way."""
    await open_runtime(request)
    logins: HomeLogins = request.app.state.home_logins
    try:
        return logins, await logins.open()
    except FederationInactiveError:
        raise not_found() from None


async def _provider(request: Request) -> tuple[LoginProvider, InstanceOrigin]:
    """Return the home side and our own address, or 404 while federation is inactive."""
    runtime = await open_runtime(request)
    provider: LoginProvider = request.app.state.login_provider
    return provider, runtime.local.origin


def _require_own_page(request: Request, origin: InstanceOrigin) -> None:
    """Refuse other websites, and pages of this one at an address that cannot come back."""
    if request.headers.get("origin") != origin:
        raise api_exception(403, "wrong_address", f"Open Cognis at {origin} to do this.")


def _keep(response: Response, name: str, value: str | None, max_age: int) -> Response:
    """Let the browser keep a sealed step, or forget it."""
    attributes: dict[str, Any] = {
        "path": "/",
        "secure": True,
        "httponly": True,
        # The browser returns from another site, by following a link there.
        "samesite": "lax",
    }
    if value is None:
        response.delete_cookie(name, **attributes)
    else:
        response.set_cookie(name, value, max_age=max_age, **attributes)
    response.headers.update(_PRIVATE)
    return response


def _refused(exc: HomeLoginError) -> HTTPException:
    return api_exception(exc.status, exc.code, str(exc))


def _started(address: str, sealed: str) -> Response:
    body = HomeLoginStartResponse(authorization_url=address)
    return _keep(JSONResponse(body.model_dump()), _ATTEMPT_COOKIE, sealed, ATTEMPT_SECONDS)


def _ended(response: Response) -> Response:
    return _keep(response, _ATTEMPT_COOKIE, None, 0)


# --- Where the person signs in ---


@router.post("/start", response_model=HomeLoginStartResponse)
async def start_home_login(request: Request, payload: HomeLoginStartRequest) -> Response:
    """Return where the browser signs in. Says nothing about whether that will work."""
    logins, origin = await _home_logins(request)
    _require_own_page(request, origin)
    try:
        return _started(*logins.start(payload.home, payload.return_to))
    except HomeLoginError as exc:
        raise _refused(exc) from exc


@router.post("/link", response_model=HomeLoginStartResponse)
async def start_home_link(request: Request, payload: HomeLinkStartRequest) -> Response:
    """Start to link a home identity, after the password and the second factor."""
    logins, origin = await _home_logins(request)
    current = require_session_user(request)
    _require_own_page(request, origin)
    try:
        async with request.app.state.session_factory() as session:
            user = await get_active_user(session, current.email)
            if user is None or user.password_hash is None:
                raise HTTPException(status_code=401)
            verify_current_password(request, user, payload.current_password)
            if await get_active_totp_factor(session, user.email) is not None:
                await verify_second_factor(request, session, user, payload.code or "")
            await session.commit()
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        # The session is fine. After a 401 the web app would renew it and ask again.
        raise api_exception(
            403, "wrong_credentials", "The password or the authentication code is not right."
        ) from None
    try:
        return _started(*await logins.start_linking(user, payload.home))
    except HomeLoginError as exc:
        raise _refused(exc) from exc


@router.get(CALLBACK_PATH.removeprefix(router.prefix), include_in_schema=False)
async def return_from_home(request: Request) -> Response:
    """Take the code out of the address, and go on in the web app without it."""
    logins, _ = await _home_logins(request)
    landing = logins.receive(request.scope["query_string"], request.cookies.get(_ATTEMPT_COOKIE))
    response = RedirectResponse(landing.location, status_code=303, headers=_PRIVATE)
    if not landing.known:
        return response
    return _keep(response, _ATTEMPT_COOKIE, landing.sealed, ATTEMPT_SECONDS)


@router.post("/finish", response_model=BrowserSessionResponse | MfaChallengeResponse)
async def finish_home_login(request: Request) -> Response:
    """Sign in whom the home instance names. Answers like a sign-in with a password.

    Every failure is the same and takes the same time, whatever its reason.
    """
    logins, origin = await _home_logins(request)
    _require_own_page(request, origin)
    started = logins.monotonic()
    try:
        returned = logins.returned(request.cookies.get(_ATTEMPT_COOKIE), linking=False)
    except HomeLoginError as exc:
        return _ended(error_response(exc.status, exc.code, str(exc)))
    attempt = returned.attempt
    try:
        person = await logins.prove(returned, client_ip=trusted_client_ip(request))
        async with request.app.state.session_factory() as session:
            user = await logins.account(session, attempt, person)
            result = await finish_first_factor(
                request, session, user=user, mode="browser", home_origin=attempt.home
            )
    except FederationRateLimitedError:
        raise rate_limited() from None
    except HomeLoginFailedError as exc:
        await logins.fail(started, attempt.home, exc.reason)
        return _ended(error_response(401, "home_login_failed", _FAILED))
    HOME_LOGINS.labels(outcome="ok").inc()
    if not isinstance(result, Response):
        result = JSONResponse(result.model_dump(mode="json"))
    return _ended(result)


@router.post("/link/finish", response_model=HomeLinkResponse)
async def finish_home_link(request: Request) -> Response:
    """Link the home identity that came back to the account that asked for it."""
    logins, origin = await _home_logins(request)
    current = require_session_user(request)
    _require_own_page(request, origin)
    try:
        returned = logins.returned(request.cookies.get(_ATTEMPT_COOKIE), linking=True)
        if returned.attempt.account != current.email:
            raise HomeLoginError(
                409, "home_login_expired", "Another account here started this. Start again."
            )
        person = await logins.prove(returned, client_ip=trusted_client_ip(request))
        async with request.app.state.session_factory() as session:
            await logins.link(session, returned.attempt, person)
            await session.commit()
    except FederationRateLimitedError:
        raise rate_limited() from None
    except HomeLoginFailedError as exc:
        logins.log_failure(returned.attempt.home, exc.reason)
        return _ended(
            error_response(
                502,
                "home_login_failed",
                "Your home Cognis did not confirm who you are. Start again.",
            )
        )
    except HomeLoginError as exc:
        return _ended(error_response(exc.status, exc.code, str(exc)))
    return _ended(JSONResponse(HomeLinkResponse(home_identity=str(person)).model_dump()))


# --- On the home instance ---


@router.get(AUTHORIZE_PATH.removeprefix(router.prefix), include_in_schema=False)
async def receive_login_request(request: Request) -> Response:
    """Take the question of another instance out of the address, and show it.

    The page needs a signed-in person, and only they learn whether it can be answered.
    """
    provider, _ = await _provider(request)
    sealed = provider.receive(request.scope["query_string"])
    response = RedirectResponse(_CONSENT_PAGE, status_code=303)
    return _keep(response, _CONSENT_COOKIE, sealed, REQUEST_SECONDS)


@router.get("/request", response_model=LoginConsent)
async def login_request(request: Request) -> Response:
    """Return which instance asks who the signed-in person is."""
    provider, _ = await _provider(request)
    current = require_session_user(request)
    try:
        consent = await provider.describe(
            current.email,
            request.cookies.get(_CONSENT_COOKIE),
            client_ip=trusted_client_ip(request),
        )
    except HomeLoginError as exc:
        raise _refused(exc) from exc
    return JSONResponse(consent.model_dump(), headers=_PRIVATE)


@router.post("/request", response_model=LoginConsentResponse)
async def answer_login_request(request: Request, payload: LoginConsentAnswer) -> Response:
    """Agree or refuse, and return the address that takes the answer back."""
    provider, origin = await _provider(request)
    current = require_session_user(request)
    _require_own_page(request, origin)
    try:
        address = await provider.answer(
            current.email,
            request.cookies.get(_CONSENT_COOKIE),
            request_id=payload.request_id,
            account=payload.account,
            handle=payload.handle,
            approved=payload.approved,
            client_ip=trusted_client_ip(request),
        )
    except HomeLoginError as exc:
        raise _refused(exc) from exc
    body = LoginConsentResponse(redirect_to=address)
    return _keep(JSONResponse(body.model_dump()), _CONSENT_COOKIE, None, 0)
