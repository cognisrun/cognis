"""One-time answers to sign-in challenges: nobody lists them, and expired ones disappear."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from cognis.core.credential_management import (
    CredentialManagement,
    CredentialManagementError,
    ManagedStore,
)
from cognis.core.invariants.auth_challenge_answers import ExpiredAuthChallengeAnswers
from cognis.models.credential import CredentialAccessError
from cognis.store.models import Agent, CredentialRow
from tests.unit.test_linked_credentials import (  # noqa: F401
    OWNER,
    _agent,
    _Env,
    backend,
    env,
)

pytestmark = pytest.mark.asyncio

BOTH = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
CODE = "123456"


async def _answer(vault: _Env, notification_id: str, *, expires_in: timedelta) -> str:
    await vault.provider.store_prepared_credential(
        vault.provider.prepare_auth_challenge_response_write(
            notification_id=notification_id,
            user_email=OWNER,
            value=CODE,
            idempotency_key=notification_id,
            expires_at=datetime.now(UTC) + expires_in,
        )
    )
    return f"challenge_{notification_id}"


async def _legacy(vault: _Env, credential_id: str) -> None:
    """A person's credential from the time when the prefix was not reserved, expired since."""

    await vault.provider.upsert_credential(
        credential_id="legacy",
        user_email=OWNER,
        kind="token",
        label="Legacy",
        payload={"token": "t"},
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    async with vault.session_factory() as session:
        await session.execute(
            update(CredentialRow)
            .where(CredentialRow.credential_id == "legacy")
            .values(credential_id=credential_id)
        )
        await session.commit()


async def _grants(vault: _Env) -> Any:
    async with vault.session_factory() as session:
        permissions = await session.scalar(
            select(Agent.permissions).where(Agent.agent_id == "agent-1")
        )
    return (permissions or {}).get("allowed_credentials")


async def _set_grants(vault: _Env, *credential_ids: str) -> None:
    async with vault.session_factory() as session:
        await session.execute(
            update(Agent)
            .where(Agent.agent_id == "agent-1")
            .values(permissions={"allowed_credentials": list(credential_ids)})
        )
        await session.commit()


@BOTH
async def test_no_list_shows_an_answer_even_to_an_agent_that_was_granted_it(
    env: _Env,  # noqa: F811
) -> None:
    fresh = await _answer(env, "auth_1", expires_in=timedelta(minutes=10))
    expired = await _answer(env, "auth_2", expires_in=-timedelta(minutes=1))
    await _legacy(env, "challenge_cup")
    granted = (fresh, expired, "challenge_cup")

    whole = {record.credential_id for record in await env.provider.list_credentials(OWNER)}
    own = {
        record.credential_id
        for record in await env.provider.list_credentials_for_agent(OWNER, _agent(*granted))
    }

    assert whole == {"challenge_cup", "account-home"}
    assert own == {"challenge_cup"}
    # What a list shows can be managed, and nothing else.
    await _set_grants(env, *granted)
    service = CredentialManagement(env.tracked, env.provider, values_changed=lambda _: None)
    store = ManagedStore(OWNER, "agent-1", granted=frozenset(granted))
    assert (await service.get_credential(store, "challenge_cup"))["credential_id"]
    for credential_id in (fresh, expired):
        with pytest.raises(CredentialManagementError):
            await service.get_credential(store, credential_id)


@BOTH
async def test_expired_answers_disappear_with_their_grants_and_nothing_else_does(
    env: _Env,  # noqa: F811
) -> None:
    fresh = await _answer(env, "auth_1", expires_in=timedelta(minutes=10))
    expired = await _answer(env, "auth_2", expires_in=-timedelta(seconds=1))
    await _legacy(env, "challenge_cup")
    await _set_grants(env, "mail", expired, "challenge_cup")
    sweep = ExpiredAuthChallengeAnswers(env.session_factory, env.provider)

    assert await sweep.reconcile() == 1
    assert await sweep.reconcile() == 0

    assert not await env.provider.credential_exists(expired, OWNER)
    assert await env.provider.credential_exists("challenge_cup", OWNER)
    assert await _grants(env) == ["mail", "challenge_cup"]
    answer = await env.provider.resolve_auth_challenge_response("auth_1", user_email=OWNER)
    assert answer.value == CODE
    assert await env.provider.credential_exists(fresh, OWNER)
    with pytest.raises(CredentialAccessError):
        await env.provider.resolve_auth_challenge_response("auth_2", user_email=OWNER)
