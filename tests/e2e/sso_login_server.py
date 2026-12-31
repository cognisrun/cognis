"""Cognis and a scripted identity provider for browser tests of single sign-on.

    uv run python -m tests.e2e.sso_login_server

Cognis is a complete application with its web app (build it first, ``npm run build`` in
``ui/``); the provider is a small OpenID Connect server whose sign-in page lets the test choose
who signs in. Everything is synthetic, temporary and bound to the loopback address; guardrails,
memory and models are off. The control port (COGNIS_SSO_E2E_PORT, default 8293) answers
``GET /state`` with the addresses and the password of the accounts.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import socket
import tempfile
import time
from html import escape
from typing import Any
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jose import jwt

from tests.unit.sso_fake_provider import RSA_KEY_1, challenge_of

PASSWORD = "a synthetic password"
CLIENT_ID = "cognis-e2e"
CLIENT_SECRET = "e2e-secret"
# Who can sign in at the provider: subject, address, name.
PEOPLE = {
    "ada": ("subject-ada", "ada@example.com", "Ada Lovelace"),
    "grace": ("subject-grace", "grace@example.com", "Grace Hopper"),
    "hedy": ("subject-hedy", "hedy@example.com", "Hedy Lamarr"),
    "nobody": ("subject-nobody", "nobody@example.org", "No Account"),
}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def identity_provider(issuer: str) -> FastAPI:
    """An OpenID provider that signs in whomever the page's button names."""
    private_pem, public_jwk = RSA_KEY_1
    pending: dict[str, dict[str, str]] = {}
    app = FastAPI()

    @app.get("/.well-known/openid-configuration")
    async def discovery() -> dict[str, Any]:
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "jwks_uri": f"{issuer}/keys",
            "id_token_signing_alg_values_supported": ["RS256"],
            "token_endpoint_auth_methods_supported": ["client_secret_basic"],
        }

    @app.get("/keys")
    async def keys() -> dict[str, Any]:
        return {"keys": [public_jwk]}

    @app.get("/authorize", response_class=HTMLResponse)
    async def authorize(request: Request) -> str:
        query = request.query_params
        if query.get("client_id") != CLIENT_ID or query.get("code_challenge_method") != "S256":
            raise HTTPException(400)
        hidden = "".join(
            f'<input type="hidden" name="{name}" value="{escape(query.get(name, ""))}">'
            for name in ("redirect_uri", "state", "nonce", "code_challenge")
        )
        buttons = "".join(
            f'<button name="person" value="{key}">Sign in as {escape(name)}</button>'
            for key, (_, _, name) in PEOPLE.items()
        )
        return (
            "<!doctype html><title>Example ID</title><h1>Example ID</h1>"
            f'<form method="post" action="/authorize">{hidden}{buttons}'
            '<button name="person" value="">Cancel</button></form>'
        )

    @app.post("/authorize")
    async def decide(
        redirect_uri: str = Form(),
        state: str = Form(),
        nonce: str = Form(),
        code_challenge: str = Form(),
        person: str = Form(""),
    ) -> RedirectResponse:
        if person not in PEOPLE:
            answer = {"error": "access_denied", "state": state, "iss": issuer}
        else:
            code = secrets.token_urlsafe(24)
            pending[code] = {"person": person, "nonce": nonce, "challenge": code_challenge}
            answer = {"code": code, "state": state, "iss": issuer}
        return RedirectResponse(f"{redirect_uri}?{urlencode(answer)}", status_code=303)

    @app.post("/token")
    async def token(
        request: Request, code: str = Form(), code_verifier: str = Form()
    ) -> JSONResponse:
        grant = pending.pop(code, None)
        if grant is None or challenge_of(code_verifier) != grant["challenge"]:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        subject, email, name = PEOPLE[grant["person"]]
        now = int(time.time())
        claims = {
            "iss": issuer,
            "aud": CLIENT_ID,
            "sub": subject,
            "iat": now,
            "exp": now + 300,
            "nonce": grant["nonce"],
            "email": email,
            "email_verified": True,
            "name": name,
        }
        id_token = jwt.encode(
            claims, private_pem, algorithm="RS256", headers={"kid": public_jwk["kid"]}
        )
        return JSONResponse({"token_type": "Bearer", "id_token": id_token})

    return app


async def main() -> None:
    """Run until the process is stopped."""
    cognis_port, provider_port = _free_port(), _free_port()
    cognis = f"http://127.0.0.1:{cognis_port}"
    issuer = f"http://127.0.0.1:{provider_port}"
    with tempfile.TemporaryDirectory(prefix="cognis-sso-e2e-") as directory:
        os.environ.update(
            {
                "COGNIS_DATA_DIR": directory,
                "COGNIS_HOST": "127.0.0.1",
                "COGNIS_INTARIS_URL": "http://127.0.0.1:9",
                "COGNIS_MNEMORY_URL": "http://127.0.0.1:9",
                "COGNIS_DEFAULT_GUARDRAILS_BACKEND": "none",
                "COGNIS_DEFAULT_MEMORY_BACKEND": "none",
                "COGNIS_PUBLIC_BASE_URL": cognis,
                "COGNIS_SSO_PROVIDERS": "company",
                "COGNIS_SSO_COMPANY_NAME": "Example ID",
                "COGNIS_SSO_COMPANY_ISSUER": issuer,
                "COGNIS_SSO_COMPANY_CLIENT_ID": CLIENT_ID,
                "COGNIS_SSO_COMPANY_CLIENT_SECRET": CLIENT_SECRET,
            }
        )
        from cognis.api.app import create_app
        from cognis.store.queries import create_user

        app = create_app()
        servers = [
            uvicorn.Server(
                uvicorn.Config(app, host="127.0.0.1", port=cognis_port, log_level="warning")
            ),
            uvicorn.Server(
                uvicorn.Config(
                    identity_provider(issuer),
                    host="127.0.0.1",
                    port=provider_port,
                    log_level="warning",
                )
            ),
        ]
        tasks = [asyncio.create_task(server.serve()) for server in servers]
        while not all(server.started for server in servers):
            await asyncio.sleep(0.1)

        hasher = app.state.password_hasher
        async with app.state.session_factory() as session:
            # Accounts with a password, and one an administrator made for single sign-on.
            await create_user(
                session,
                email="admin@example.com",
                name="Admin",
                password_hash=hasher.hash(PASSWORD),
                role="admin",
            )
            for email in ("grace@example.com", "hedy@example.com"):
                await create_user(
                    session, email=email, name=None, password_hash=hasher.hash(PASSWORD)
                )
            await create_user(session, email="ada@example.com", name="Ada", password_hash=None)
            await session.commit()

        control = FastAPI()

        @control.get("/state")
        async def read_state() -> dict[str, Any]:
            return {"cognis": cognis, "provider": issuer, "password": PASSWORD}

        port = int(os.environ.get("COGNIS_SSO_E2E_PORT", "8293"))
        await uvicorn.Server(
            uvicorn.Config(control, host="127.0.0.1", port=port, log_level="warning")
        ).serve()
        for server in servers:
            server.should_exit = True
        await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
