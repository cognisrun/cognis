from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.core.agent_loop import PauseWaiter, PendingPause
from cognis.core.notifications import NotificationService
from cognis.store.models import NotificationRow
from cognis.store.queries import create_agent, create_conversation, create_user, get_agent


def _create_test_client(monkeypatch: object, tmp_path: Path) -> TestClient:
    # HTTP tests isolate provider I/O; durable publication is exercised separately.
    monkeypatch.setattr(NotificationService, "_record_question_answer", AsyncMock())  # type: ignore[attr-defined]
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))  # type: ignore[attr-defined]
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")  # type: ignore[attr-defined]
    return TestClient(create_app())


def _auth_headers(app: object, *, email: str, role: str = "user") -> dict[str, str]:
    token = app.state.auth_provider.sign_access_token(email, email.split("@")[0].title(), role)  # type: ignore[attr-defined]
    return {"Authorization": f"Bearer {token}"}


def test_auth_challenge_requires_code_when_declared(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="auth_challenge",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={"kind": "otp_code", "required_fields": ["code"]},
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={"decision": "approve"},
        )

        assert response.status_code == 400


def test_durable_escalation_lookup_enforces_user_and_conversation_ownership(
    monkeypatch: object,
    tmp_path: Path,
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _exercise() -> None:
            async with client.app.state.session_factory() as session:
                for email in ("owner@example.com", "other@example.com"):
                    await create_user(
                        session,
                        email=email,
                        name=email,
                        password_hash=client.app.state.password_hasher.hash("password123"),
                        role="user",
                    )
                await session.commit()
            created = await client.app.state.notification_service.create(
                notification_type="escalation",
                user_email="owner@example.com",
                conversation_id="conv-owned",
                session_id="sess-owned",
                notification_id="audit-owned",
                payload={"tool_call_id": "tool-owned", "tool_name": "bash"},
            )
            assert created.notification_id == "audit-owned"
            assert (
                await client.app.state.notification_service.find_oldest_pending_escalation(
                    user_email="other@example.com",
                    conversation_id="conv-owned",
                )
                is None
            )
            assert (
                await client.app.state.notification_service.find_oldest_pending_escalation(
                    user_email="owner@example.com",
                    conversation_id="conv-other",
                )
                is None
            )
            owned = await client.app.state.notification_service.find_oldest_pending_escalation(
                user_email="owner@example.com",
                conversation_id="conv-owned",
            )
            assert owned is not None
            assert owned.notification_id == "audit-owned"

        client.portal.call(_exercise)


def test_notification_list_includes_managed_origin_escalations_for_the_owner(
    monkeypatch: object,
    tmp_path: Path,
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.app.state.providers.guardrails.get_escalation = AsyncMock(return_value=None)

        async def _seed() -> None:
            async with client.app.state.session_factory() as session:
                for email in ("owner@example.com", "other@example.com"):
                    await create_user(
                        session,
                        email=email,
                        name=email,
                        password_hash=client.app.state.password_hasher.hash("password123"),
                        role="user",
                    )
                await session.commit()
            await client.app.state.notification_service.create(
                notification_type="escalation",
                user_email="owner@example.com",
                conversation_id="conversation-child",
                notification_id="managed-escalation",
                payload={
                    "tool_name": "deploy_service",
                    "managed_origin_conversation_id": "conversation-parent",
                },
            )
            await client.app.state.notification_service.create(
                notification_type="escalation",
                user_email="owner@example.com",
                conversation_id="conversation-unrelated-child",
                notification_id="unrelated-escalation",
                payload={
                    "tool_name": "delete_service",
                    "managed_origin_conversation_id": "conversation-unrelated-parent",
                },
            )

        client.portal.call(_seed)

        owner_response = client.get(
            "/api/v1/notifications?conversation_id=conversation-parent",
            headers=_auth_headers(client.app, email="owner@example.com"),
        )
        other_response = client.get(
            "/api/v1/notifications?conversation_id=conversation-parent",
            headers=_auth_headers(client.app, email="other@example.com"),
        )

        assert owner_response.status_code == 200
        assert [item["notification_id"] for item in owner_response.json()] == ["managed-escalation"]
        assert other_response.status_code == 200
        assert other_response.json() == []


def test_notification_list_serializes_timestamps_as_utc(
    monkeypatch: object,
    tmp_path: Path,
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.app.state.providers.guardrails.get_escalation = AsyncMock(return_value=None)

        async def _seed() -> None:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="owner@example.com",
                    name="Owner",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            await client.app.state.notification_service.create(
                notification_type="escalation",
                user_email="owner@example.com",
                conversation_id="conversation-utc",
                notification_id="utc-escalation",
                payload={"tool_name": "bash"},
            )

        before = datetime.now(UTC)
        client.portal.call(_seed)
        after = datetime.now(UTC)

        response = client.get(
            "/api/v1/notifications?conversation_id=conversation-utc",
            headers=_auth_headers(client.app, email="owner@example.com"),
        )

        assert response.status_code == 200
        created_at = datetime.fromisoformat(response.json()[0]["created_at"])
        # Clients parse offset-less ISO strings as local time, so the offset is required.
        assert created_at.utcoffset() == timedelta(0)
        assert before - timedelta(seconds=1) <= created_at <= after + timedelta(seconds=1)


def test_auth_challenge_cancel_does_not_require_declared_response_fields(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="auth_challenge",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={"kind": "browser_login", "required_fields": ["confirmed"]},
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={"decision": "cancel"},
        )

        assert response.status_code == 200
        assert response.json()["decision"] == "cancel"


def test_oauth_auth_challenge_cancel_is_allowed(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="auth_challenge",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={"kind": "oauth_authorization", "label": "OAuth"},
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={"decision": "cancel"},
        )

        assert response.status_code == 200
        assert response.json()["decision"] == "cancel"


def test_expired_oauth_authorization_is_removed_from_pending_notifications(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="auth_challenge",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "kind": "oauth_authorization",
                    "metadata": {
                        "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
                    },
                },
            )
            async with client.app.state.session_factory() as session:
                row = await session.get(NotificationRow, notification.notification_id)
                assert row is not None
                row.status = "resolving"
                row.resolved_at = datetime.now(UTC) - timedelta(minutes=1)
                await session.commit()
            return notification.notification_id

        notification_id = client.portal.call(_seed)
        client.app.state.pause_waiter.register(
            PendingPause(
                pause_id=notification_id,
                pause_type="auth_challenge",
                conversation_id="conv-1",
            )
        )

        response = client.get(
            "/api/v1/notifications?conversation_id=conv-1",
            headers=_auth_headers(client.app, email="user@example.com"),
        )

        assert response.status_code == 200
        assert response.json() == []
        notification = client.portal.call(
            client.app.state.notification_service.get, notification_id
        )
        assert notification is not None
        assert notification.status == "resolved"
        assert notification.resolution == {"decision": "cancel", "reason": "expired"}
        assert client.app.state.pause_waiter.get(notification_id) is None


def test_callback_only_oauth_does_not_register_or_reconcile_as_pause(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _exercise() -> None:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            callback_only = await client.app.state.notification_service.create(
                notification_type="auth_challenge",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "kind": "oauth_authorization",
                    "metadata": {"callback_only": True},
                },
            )
            interactive = await client.app.state.notification_service.create(
                notification_type="auth_challenge",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={"kind": "otp_code", "required_fields": ["code"]},
            )

            assert client.app.state.pause_waiter.get(callback_only.notification_id) is None
            assert client.app.state.pause_waiter.get(interactive.notification_id) is not None

            replica_waiter = PauseWaiter()
            replica_waiter.register(
                PendingPause(
                    pause_id=callback_only.notification_id,
                    pause_type="auth_challenge",
                    conversation_id="conv-1",
                )
            )
            replica_service = NotificationService(
                client.app.state.session_factory,
                replica_waiter,
                client.app.state.event_bus,
                client.app.state.providers,
            )

            reconciled = await replica_service.reconcile_pending()

            assert reconciled == 1
            assert replica_waiter.get(callback_only.notification_id) is None
            assert replica_waiter.get(interactive.notification_id) is not None
            current = await replica_service.get(callback_only.notification_id)
            assert current is not None
            assert current.status == "pending"

        client.portal.call(_exercise)


def test_orphaned_cleanup_does_not_overwrite_a_fresh_resolution_claim(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _exercise() -> None:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="auth_challenge",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={"kind": "oauth_authorization"},
            )
            now = datetime.now(UTC)
            async with client.app.state.session_factory() as session:
                row = await session.get(NotificationRow, notification.notification_id)
                assert row is not None
                row.status = "resolving"
                row.resolved_at = now
                await session.commit()

            orphaned = await client.app.state.notification_service.mark_orphaned(
                notification.notification_id,
                reason="expired",
                resolving_before=now - timedelta(seconds=1),
            )

            assert orphaned is False
            current = await client.app.state.notification_service.get(notification.notification_id)
            assert current is not None
            assert current.status == "resolving"
            pause = client.app.state.pause_waiter.get(notification.notification_id)
            assert pause is not None
            assert pause.resolved is False

        client.portal.call(_exercise)


def test_direct_step_question_cancel_can_clear_stale_pending_notification(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="step_question",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "questions": [
                        {
                            "id": "q1",
                            "question": "Continue?",
                            "required": True,
                            "allow_custom": True,
                        }
                    ]
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={"decision": "cancel"},
        )

        assert response.status_code == 200
        assert response.json()["decision"] == "cancel"


def test_direct_step_question_response_uses_persisted_questions_without_local_pause(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="step_question",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "questions": [
                        {
                            "id": "q1",
                            "question": "Continue?",
                            "options": [{"id": "continue", "label": "Continue"}],
                            "required": True,
                            "allow_custom": False,
                        }
                    ]
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)
        client.app.state.pause_waiter.clear(notification_id)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "continue",
                "response_payload": {
                    "mode": "structured",
                    "answers": [
                        {
                            "question_id": "q1",
                            "selected_option_ids": ["continue"],
                            "custom_answer": None,
                        }
                    ],
                },
            },
        )

        assert response.status_code == 200
        assert response.json()["decision"] == "continue"
        published = client.app.state.notification_service._record_question_answer
        published.assert_awaited_once()
        assert published.await_args.kwargs["resolution_data"]["human_answer"] is True


def test_direct_step_question_cancel_ignores_incomplete_response_payload(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="step_question",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "questions": [
                        {
                            "id": "q1",
                            "question": "Continue?",
                            "required": True,
                            "allow_custom": False,
                        }
                    ]
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "cancel",
                "response_payload": {"mode": "structured", "answers": []},
            },
        )

        assert response.status_code == 200
        assert response.json()["decision"] == "cancel"


def test_direct_step_question_continue_requires_response(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="step_question",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "questions": [
                        {
                            "id": "q1",
                            "question": "Continue?",
                            "required": True,
                            "allow_custom": False,
                        }
                    ]
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={"decision": "continue"},
        )

        assert response.status_code == 400


def test_direct_step_question_continue_rejects_empty_plain_text_response(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="step_question",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "questions": [
                        {
                            "id": "q1",
                            "question": "Continue?",
                            "required": True,
                            "allow_custom": True,
                        }
                    ]
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "continue",
                "response_payload": {"mode": "plain_text", "answers": []},
            },
        )

        assert response.status_code == 400


def test_direct_step_question_continue_accepts_plain_text_response(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="step_question",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "questions": [
                        {
                            "id": "q1",
                            "question": "Continue?",
                            "required": True,
                            "allow_custom": True,
                        }
                    ]
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={"decision": "continue", "response": "Continue now"},
        )

        assert response.status_code == 200
        resolved = client.portal.call(client.app.state.notification_service.get, notification_id)
        assert resolved is not None
        assert resolved.resolution["answers"][0]["custom_answer"] == "Continue now"


def test_direct_step_question_owner_observes_remote_resolution(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _run() -> None:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await create_agent(
                    session,
                    agent_id="agent-1",
                    owner_email="user@example.com",
                    name="Agent 1",
                    status="active",
                )
                conversation = await create_conversation(
                    session,
                    user_email="user@example.com",
                    agent_id="agent-1",
                    context_type="web",
                    title="Conversation",
                )
                await session.commit()
            owner_waiter = PauseWaiter()
            owner = NotificationService(
                client.app.state.session_factory,
                owner_waiter,
                client.app.state.event_bus,
                client.app.state.providers,
            )
            remote = client.app.state.notification_service
            remote._record_user_interaction = AsyncMock()
            notification = await owner.create(
                notification_type="step_question",
                user_email="user@example.com",
                conversation_id=conversation.conversation_id,
                payload={
                    "questions": [
                        {
                            "id": "q1",
                            "question": "Continue?",
                            "options": [{"id": "continue", "label": "Continue"}],
                            "required": True,
                            "allow_custom": False,
                        }
                    ]
                },
            )
            owner_wait = asyncio.create_task(
                owner.wait_for_resolution(
                    notification.notification_id,
                    timeout=2,
                    poll_seconds=0.01,
                )
            )
            await remote.resolve(
                notification.notification_id,
                "continue",
                {
                    "mode": "structured",
                    "answers": [
                        {
                            "question_id": "q1",
                            "selected_option_ids": ["continue"],
                            "custom_answer": None,
                        }
                    ],
                },
                user_email="user@example.com",
            )
            resolution = await owner_wait

            assert resolution.decision == "continue"
            assert resolution.data["answers"][0]["selected_option_ids"] == ["continue"]

        client.portal.call(_run)


def test_credential_request_deny_does_not_store_credential(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={"credential_id": "github_work", "kind": "token", "label": "GitHub"},
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "deny",
                "credential": {
                    "credential_id": "github_work",
                    "kind": "token",
                    "label": "GitHub",
                    "payload": {"token": "abc123"},
                    "metadata": {},
                },
            },
        )

        assert response.status_code == 200
        listed = client.get(
            "/api/v1/credentials",
            headers=_auth_headers(client.app, email="user@example.com"),
        )
        assert listed.status_code == 200
        assert listed.json() == []


def test_credential_request_approve_requires_declared_fields(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "credential_id": "github_login",
                    "kind": "username_password",
                    "label": "GitHub Login",
                    "scope": "agent",
                    "agent_id": "agent-1",
                    "required_fields": ["username", "password"],
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "approve",
                "credential": {
                    "credential_id": "wrong_id",
                    "kind": "token",
                    "label": "Wrong",
                    "payload": {"username": "alice"},
                    "metadata": {},
                    "scope": "user",
                },
            },
        )

        assert response.status_code == 400


def test_credential_request_approval_grants_created_credential_to_agent(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await create_agent(
                    session,
                    agent_id="agent-1",
                    owner_email="user@example.com",
                    name="Agent",
                    permissions={},
                    status="active",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "credential_id": "github_login",
                    "kind": "username_password",
                    "label": "GitHub Login",
                    "agent_id": "agent-1",
                    "required_fields": ["username", "password"],
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "approve",
                "response_payload": {"username": "alice", "password": "secret"},
            },
        )

        assert response.status_code == 200

        async def _agent_permissions() -> dict:
            async with client.app.state.session_factory() as session:
                agent = await get_agent(session, "agent-1")
                assert agent is not None
                return agent.permissions or {}

        permissions = client.portal.call(_agent_permissions)
        assert permissions["allowed_credentials"] == ["github_login"]


def test_credential_request_approve_rejects_empty_declared_fields(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "credential_id": "github_login",
                    "kind": "username_password",
                    "label": "GitHub Login",
                    "required_fields": ["username", "password"],
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "approve",
                "response_payload": {"username": "alice", "password": "   "},
            },
        )

        assert response.status_code == 400
        assert "password" in response.text


def test_credential_request_deny_drops_supplied_secret_payload(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={"credential_id": "github_work", "kind": "token", "label": "GitHub"},
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "deny",
                "response": "secret-token",
                "response_payload": {"token": "secret-token"},
            },
        )

        assert response.status_code == 200
        detail = client.get(
            f"/api/v1/notifications/{notification_id}",
            headers=_auth_headers(client.app, email="user@example.com"),
        )
        assert detail.status_code == 200
        resolution = detail.json()["resolution"]
        assert resolution == {"decision": "deny", "state": "resolved"}


def test_credential_request_parses_username_password_formats(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed_user() -> None:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()

        async def _create_request() -> str:
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "credential_id": "reddit_login",
                    "kind": "username_password",
                    "label": "Reddit login",
                    "required_fields": ["username", "password"],
                },
            )
            return notification.notification_id

        client.portal.call(_seed_user)

        for response_text in [
            "user@example.com:secret-pass",
            "user@example.com\nsecret-pass",
            "username: user@example.com\npassword: secret-pass",
        ]:
            notification_id = client.portal.call(_create_request)
            response = client.post(
                f"/api/v1/notifications/{notification_id}/resolve",
                headers=_auth_headers(client.app, email="user@example.com"),
                json={"decision": "approve", "response": response_text},
            )
            assert response.status_code == 200


def test_credential_request_parses_token_reply(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "credential_id": "reddit_token",
                    "kind": "token",
                    "label": "Reddit token",
                    "required_fields": ["token"],
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)
        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={"decision": "approve", "response": "token: abc123"},
        )
        assert response.status_code == 200


def test_credential_request_accepts_response_payload(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def _seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "credential_id": "site_login",
                    "kind": "username_password",
                    "label": "Site login",
                    "required_fields": ["username", "password"],
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(_seed)
        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={
                "decision": "approve",
                "response_payload": {"username": "alice", "password": "secret"},
            },
        )
        assert response.status_code == 200


def test_linked_credential_request_approval_links_without_a_value_and_grants_the_agent(
    monkeypatch: object, tmp_path: Path
) -> None:

    with _create_test_client(monkeypatch, tmp_path) as client:
        notification_id, item_id = client.portal.call(_seed_link_request, client)

        response = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=_auth_headers(client.app, email="user@example.com"),
            json={"decision": "approve"},
        )

        assert response.status_code == 200, response.text
        listed = client.get(
            "/api/v1/credentials", headers=_auth_headers(client.app, email="user@example.com")
        )
        assert [
            (c["credential_id"], c["source"])
            for c in listed.json()
            if c["kind"] != "bitwarden_account"
        ] == [("mail", "vaultwarden")]
        assert "pw" not in listed.text and item_id not in listed.text

        async def _agent_permissions(agent_id: str) -> dict:
            async with client.app.state.session_factory() as session:
                agent = await get_agent(session, agent_id)
                assert agent is not None
                return agent.permissions or {}

        assert client.portal.call(_agent_permissions, "agent-1")["allowed_credentials"] == ["mail"]
        assert "allowed_credentials" not in client.portal.call(_agent_permissions, "agent-2")
        rows = client.get(
            "/api/v1/credentials", headers=_auth_headers(client.app, email="user@example.com")
        ).json()
        assert [(r["scope"], r["agent_id"]) for r in rows if r["kind"] != "bitwarden_account"] == [
            ("user", None)
        ]


async def _seed_link_request(client: TestClient) -> tuple[str, str]:

    from cognis.providers.credentials.external import VaultwardenCredentialSource
    from cognis.providers.credentials.vaultwarden_connection import VaultwardenConnections
    from tests.unit.store_connections import add_store_connection
    from tests.unit.vaultwarden_fake import FakeServer

    server = FakeServer()
    item_id = server.add(
        server.item_key_cipher(name="Mail", login={"username": "alice", "password": "pw"})
    )
    credentials = client.app.state.providers.credentials
    connections = VaultwardenConnections(
        session_factory=client.app.state.session_factory,
        read_account=credentials.read_owner_credential,
        replica_id="unit-replica",
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(server.handler)
        ),
    )
    credentials.register_external_source("vaultwarden", VaultwardenCredentialSource(connections))
    # The application's lifespan closes whatever is registered here.
    client.app.state.vault_connections = connections
    async with client.app.state.session_factory() as session:
        await create_user(
            session,
            email="user@example.com",
            name="User",
            password_hash=client.app.state.password_hasher.hash("password123"),
            role="user",
        )
        for seeded_agent in ("agent-1", "agent-2"):
            await create_agent(
                session,
                agent_id=seeded_agent,
                owner_email="user@example.com",
                name="Agent",
                permissions={},
                status="active",
            )
        await session.commit()
    await add_store_connection(
        client.app.state.providers.credentials,
        client.app.state.session_factory,
        "user@example.com",
        "home",
    )
    notification = await client.app.state.notification_service.create(
        notification_type="credential_request",
        user_email="user@example.com",
        conversation_id="conv-1",
        payload={
            "credential_id": "mail",
            "kind": "username_password",
            "label": "Mail",
            "scope": "user",
            # The controller records the requester; a forged agent_id is never read.
            "origin_agent_id": "agent-1",
            "agent_id": "agent-2",
            "required_fields": [],
            "link": {
                "connection_id": "home",
                "item_id": item_id,
                "item_name": "Mail",
                "item_type": "login",
                "field_names": ["password", "username"],
            },
        },
    )
    return notification.notification_id, item_id


def test_a_failed_grant_rolls_back_the_link_and_a_retried_approval_links_and_grants(
    monkeypatch: object, tmp_path: Path
) -> None:
    import pytest

    from cognis.core import notification_resolution

    real_grant = notification_resolution.grant_credential_to_agent
    calls: list[str] = []

    async def failing_once(*args: object, **kwargs: object) -> bool:
        calls.append("grant")
        if len(calls) == 1:
            raise RuntimeError("grant failed inside the resolved transaction")
        return await real_grant(*args, **kwargs)  # type: ignore[arg-type]

    with _create_test_client(monkeypatch, tmp_path) as client:
        notification_id, _ = client.portal.call(_seed_link_request, client)
        headers = _auth_headers(client.app, email="user@example.com")
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(notification_resolution, "grant_credential_to_agent", failing_once)
            with pytest.raises(RuntimeError):
                client.post(
                    f"/api/v1/notifications/{notification_id}/resolve",
                    headers=headers,
                    json={"decision": "approve"},
                )
            # The link row and the grant share the resolved transaction: nothing was linked.
            assert [
                row
                for row in client.get("/api/v1/credentials", headers=headers).json()
                if row["kind"] != "bitwarden_account"
            ] == []

            retry = client.post(
                f"/api/v1/notifications/{notification_id}/resolve",
                headers=headers,
                json={"decision": "approve"},
            )

        assert retry.status_code == 200, retry.text
        assert len(calls) == 2

        async def _permissions() -> dict:
            async with client.app.state.session_factory() as session:
                agent = await get_agent(session, "agent-1")
                assert agent is not None
                return agent.permissions or {}

        assert client.portal.call(_permissions)["allowed_credentials"] == ["mail"]
        listed = client.get("/api/v1/credentials", headers=headers).json()
        assert [row["credential_id"] for row in listed if row["kind"] != "bitwarden_account"] == [
            "mail"
        ]


def test_replaying_an_approved_link_does_not_grant_the_credential_again(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        notification_id, _ = client.portal.call(_seed_link_request, client)
        headers = _auth_headers(client.app, email="user@example.com")
        url = f"/api/v1/notifications/{notification_id}/resolve"
        first = client.post(url, headers=headers, json={"decision": "approve"})
        assert first.status_code == 200, first.text

        async def permissions() -> dict:
            async with client.app.state.session_factory() as session:
                agent = await get_agent(session, "agent-1")
                assert agent is not None
                return agent.permissions or {}

        async def remove_grant() -> None:
            from cognis.store.queries import update_agent

            async with client.app.state.session_factory() as session:
                await update_agent(
                    session, "agent-1", updates={"permissions": {"allowed_credentials": []}}
                )
                await session.commit()

        assert client.portal.call(permissions)["allowed_credentials"] == ["mail"]
        client.portal.call(remove_grant)

        replay = client.post(url, headers=headers, json={"decision": "approve"})

        assert replay.status_code == 200, replay.text
        assert replay.json() == first.json()
        # The recorded outcome is returned and nothing is granted again.
        assert client.portal.call(permissions)["allowed_credentials"] == []
        conflicting = client.post(url, headers=headers, json={"decision": "deny"})
        assert conflicting.status_code == 409
        assert client.portal.call(permissions)["allowed_credentials"] == []


def test_a_builtin_credential_value_is_never_kept_in_the_notification(
    monkeypatch: object, tmp_path: Path
) -> None:
    secret = "typed-secret-value-6f2a"
    with _create_test_client(monkeypatch, tmp_path) as client:

        async def seed() -> str:
            async with client.app.state.session_factory() as session:
                await create_user(
                    session,
                    email="user@example.com",
                    name="User",
                    password_hash=client.app.state.password_hasher.hash("password123"),
                    role="user",
                )
                await session.commit()
            notification = await client.app.state.notification_service.create(
                notification_type="credential_request",
                user_email="user@example.com",
                conversation_id="conv-1",
                payload={
                    "credential_id": "service_token",
                    "kind": "token",
                    "label": "Service token",
                    "required_fields": ["token"],
                },
            )
            return notification.notification_id

        notification_id = client.portal.call(seed)
        headers = _auth_headers(client.app, email="user@example.com")

        approved = client.post(
            f"/api/v1/notifications/{notification_id}/resolve",
            headers=headers,
            json={"decision": "approve", "response_payload": {"token": secret}},
        )

        assert approved.status_code == 200, approved.text
        assert secret not in approved.text
        fetched = client.get(f"/api/v1/notifications/{notification_id}", headers=headers)
        assert fetched.status_code == 200, fetched.text
        assert secret not in fetched.text

        async def stored_resolution() -> str:
            row = await client.app.state.notification_service.get(notification_id)
            assert row is not None
            return json.dumps(row.resolution)

        assert secret not in client.portal.call(stored_resolution)
        record = client.portal.call(
            client.app.state.providers.credentials.get_credential,
            "service_token",
            "user@example.com",
        )
        assert record is not None and record.field_names == ["token"]
