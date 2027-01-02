"""Meta's two WhatsApp webhook proofs, checked against the values Meta actually uses.

Meta signs each event POST with ``X-Hub-Signature-256``: HMAC-SHA256 of the raw body with
the Meta app's **App Secret**. When the webhook is subscribed, Meta sends a GET with
``hub.verify_token`` set to the verify token the person typed into the Meta dashboard.
Neither is the webhook secret Cognis generates for the account.
"""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.channels.manager import ChannelManager
from cognis.core.events import EventBus
from cognis.models.channel import ChannelAccountConfig
from cognis.store.models import ChannelAccountRow
from cognis.store.queries import create_agent, create_channel_account, create_user
from tests.unit.test_system_secret_scope import ALICE, Store, store  # noqa: F401 - fixture

APP_SECRET = "synthetic-meta-app-secret"
VERIFY_TOKEN = "synthetic-verify-token"
GENERATED_WEBHOOK_SECRET = "cognis-generated-webhook-secret"
OWNER = "owner@example.com"
BODY = b'{"object":"whatsapp_business_account","entry":[]}'


def _signed(secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), BODY, hashlib.sha256).hexdigest()


def _client(monkeypatch, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    return TestClient(create_app())


def _seed_account(client: TestClient) -> str:
    app = client.app

    async def seed() -> str:
        secrets = app.state.providers.secrets
        await secrets.set_secret("wa_access_token", "synthetic-access-token", OWNER)
        await secrets.set_secret("wa_app_secret", APP_SECRET, OWNER)
        await secrets.set_secret("wa_verify_token", VERIFY_TOKEN, OWNER)
        async with app.state.session_factory() as session:
            await create_user(session, email=OWNER, name="Owner", password_hash="x", role="user")
            await create_agent(session, agent_id="agent-1", owner_email=OWNER, name="Agent")
            row = await create_channel_account(
                session,
                channel_type="whatsapp",
                display_name="WhatsApp",
                agent_id="agent-1",
                user_email=OWNER,
                config={"phone_number_id": "1000000001"},
                credential_refs={
                    "access_token": "wa_access_token",
                    "app_secret": "wa_app_secret",
                    "verify_token": "wa_verify_token",
                },
                webhook_secret=GENERATED_WEBHOOK_SECRET,
            )
            await session.commit()
            return str(row.account_id)

    return client.portal.call(seed)


def test_subscription_challenge_accepts_the_verify_token(monkeypatch, tmp_path: Path) -> None:
    with _client(monkeypatch, tmp_path) as client:
        account_id = _seed_account(client)
        path = f"/api/v1/channels/webhook/whatsapp/{account_id}"

        accepted = client.get(
            path,
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": VERIFY_TOKEN,
                "hub.challenge": "42",
            },
        )
        refused = client.get(
            path,
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": GENERATED_WEBHOOK_SECRET,
                "hub.challenge": "42",
            },
        )

    assert (accepted.status_code, accepted.text) == (200, "42")
    assert refused.status_code == 403


async def test_event_signature_is_checked_with_the_app_secret() -> None:
    from cognis.channels.adapters.whatsapp import WhatsAppAdapter

    adapter = WhatsAppAdapter()
    adapter._credentials = {"app_secret": APP_SECRET}  # noqa: SLF001 - what start() stores

    # The manager passes the account's generated webhook secret; Meta never knows it.
    assert await adapter.verify_webhook(
        {"x-hub-signature-256": _signed(APP_SECRET)}, BODY, GENERATED_WEBHOOK_SECRET
    )
    assert not await adapter.verify_webhook(
        {"x-hub-signature-256": _signed(GENERATED_WEBHOOK_SECRET)}, BODY, GENERATED_WEBHOOK_SECRET
    )


class _Verifier:
    """A running account's adapter that accepts every webhook it is asked about."""

    def __init__(self, channel_type: str) -> None:
        self.channel_type = channel_type
        self.credentials: dict[str, str] | None = None
        self.verified: list[bytes] = []

    async def start(self, config: Any, credentials: dict[str, str], on_message: Any) -> None:
        self.credentials = credentials

    async def stop(self) -> None:
        pass

    async def sync_profile(self, profile: Any) -> None:
        pass

    async def verify_webhook(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        self.verified.append(body)
        return True

    async def handle_webhook_payload(self, body: bytes) -> dict[str, Any]:
        return {"ok": True}


async def _started(
    runtime: Store,
    monkeypatch: pytest.MonkeyPatch,
    channel_type: str,
    credential_refs: dict[str, str],
    settings: dict[str, Any],
) -> tuple[ChannelManager, _Verifier, str]:
    adapter = _Verifier(channel_type)
    monkeypatch.setattr("cognis.channels.manager._create_adapter", lambda _: adapter)
    config = ChannelAccountConfig(
        account_id=f"{channel_type}-1",
        channel_type=channel_type,
        display_name=channel_type,
        credential_refs=credential_refs,
        agent_id="agent-user",
        user_email=ALICE,
        settings=settings,
    )
    async with runtime.session_factory() as session:
        session.add(
            ChannelAccountRow(
                account_id=config.account_id,
                channel_type=channel_type,
                display_name=channel_type,
                credential_refs=credential_refs,
                config=settings,
                agent_id="agent-user",
                user_email=ALICE,
                enabled=True,
            )
        )
        await session.commit()
    manager = ChannelManager(
        session_factory=runtime.session_factory,
        inbound_pipeline=None,  # type: ignore[arg-type]
        secrets_provider=runtime.secrets,
        artifact_store=None,
        event_bus=EventBus(),
    )
    await manager.start_account(config)
    return manager, adapter, config.account_id


async def test_the_public_whatsapp_path_reaches_only_whatsapp_accounts(
    store: Store,  # noqa: F811 - the imported fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await store.secrets.set_secret("bot", "synthetic-bot-token", ALICE)
    manager, adapter, account_id = await _started(
        store, monkeypatch, "telegram", {"bot_token": "bot"}, {}
    )
    try:
        # The WhatsApp path is open to the internet; a Telegram account's ID on it is refused
        # before the Telegram verifier sees the request.
        refused = await manager.handle_webhook(
            channel_type="whatsapp", account_id=account_id, headers={}, body=BODY
        )
        accepted = await manager.handle_webhook(
            channel_type="telegram", account_id=account_id, headers={}, body=BODY
        )
    finally:
        await manager.stop_all()
    assert refused is None
    assert accepted == {"ok": True}
    assert adapter.verified == [BODY]


async def test_an_app_secret_that_does_not_resolve_is_not_taken_from_settings(
    store: Store,  # noqa: F811 - the imported fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await store.secrets.set_secret("wa_access_token", "synthetic-access-token", ALICE)
    manager, adapter, _ = await _started(
        store,
        monkeypatch,
        "whatsapp",
        {"access_token": "wa_access_token", "app_secret": "wa_missing_secret"},
        # Settings are plain, readable configuration: never a stand-in for a secret.
        {"phone_number_id": "1000000001", "app_secret": "typed-into-settings"},
    )
    try:
        assert adapter.credentials is not None
        assert adapter.credentials["access_token"] == "synthetic-access-token"
        assert "app_secret" not in adapter.credentials
        assert adapter.credentials["phone_number_id"] == "1000000001"
    finally:
        await manager.stop_all()

    from cognis.channels.adapters.whatsapp import WhatsAppAdapter

    whatsapp = WhatsAppAdapter()
    whatsapp._credentials = dict(adapter.credentials)  # noqa: SLF001 - what start() stores
    assert not await whatsapp.verify_webhook(
        {"x-hub-signature-256": _signed("typed-into-settings")}, BODY, GENERATED_WEBHOOK_SECRET
    )
