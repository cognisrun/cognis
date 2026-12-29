"""Transport behavior for credential-writing notification approvals.

The legacy resolve route, the attention action route, the WebSocket step response
and the channel reply all end in the same resolution owner. Values are synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cognis.api.app import create_app
from cognis.channels.inbound import InboundPipeline
from cognis.core.notifications import NotificationService
from cognis.store.models import CredentialRow, NotificationRow
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_session,
    create_user,
    get_agent,
)

OWNER = "owner@example.com"
SECRET = "synthetic-secret-value-42"
CREDENTIAL_PAYLOAD = {
    "credential_id": "portal-login",
    "kind": "username_password",
    "label": "Portal login",
    "agent_id": "agent-1",
    "required_fields": ["username", "password"],
}
AUTH_PAYLOAD = {"kind": "otp_code", "required_fields": ["code"], "message": "Enter the code"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.setattr(NotificationService, "_record_question_answer", AsyncMock())
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as test_client:
        yield test_client


def _headers(client: TestClient) -> dict[str, str]:
    token = client.app.state.auth_provider.sign_access_token(OWNER, "Owner", "user")
    return {"Authorization": f"Bearer {token}"}


def _seed(client: TestClient, notification_type: str, payload: dict[str, Any]) -> Any:
    app = client.app

    async def seed() -> Any:
        async with app.state.session_factory() as session:
            await create_user(
                session,
                email=OWNER,
                name="Owner",
                password_hash=app.state.password_hasher.hash("password123"),
                role="user",
            )
            await create_agent(session, agent_id="agent-1", owner_email=OWNER, name="Agent 1")
            conversation = await create_conversation(
                session, user_email=OWNER, agent_id="agent-1", context_type="web", title="C"
            )
            session_row = await create_session(
                session,
                conversation_id=conversation.conversation_id,
                user_email=OWNER,
                agent_id="agent-1",
            )
            await session.commit()
        return await app.state.notification_service.create(
            notification_type=notification_type,
            user_email=OWNER,
            conversation_id=conversation.conversation_id,
            session_id=session_row.session_id,
            notification_id="notif-under-test",
            payload=payload,
        )

    return client.portal.call(seed)


def _stored(client: TestClient) -> tuple[NotificationRow, list[CredentialRow], list[str]]:
    async def read() -> tuple[NotificationRow, list[CredentialRow], list[str]]:
        async with client.app.state.session_factory() as db:
            row = await db.get(NotificationRow, "notif-under-test")
            credentials = list((await db.execute(select(CredentialRow))).scalars())
            agent = await get_agent(db, "agent-1")
            allowed = list(
                ((agent.permissions if agent else None) or {}).get("allowed_credentials", [])
            )
            assert row is not None
            return row, credentials, allowed

    return client.portal.call(read)


def test_legacy_approval_exposes_no_value_and_replays_without_a_second_write(
    client: TestClient,
) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)
    url = "/api/v1/notifications/notif-under-test"
    body = {"decision": "approve", "response": f"alice@example.com:{SECRET}"}

    first = client.post(f"{url}/resolve", headers=_headers(client), json=body)
    replay = client.post(f"{url}/resolve", headers=_headers(client), json=body)
    denied = client.post(f"{url}/resolve", headers=_headers(client), json={"decision": "deny"})
    fetched = client.get(url, headers=_headers(client))

    assert first.status_code == 200 and replay.status_code == 200
    assert denied.status_code == 409
    assert SECRET not in first.text + replay.text + fetched.text
    row, credentials, allowed = _stored(client)
    assert SECRET not in json.dumps([row.resolution, row.payload])
    assert row.resolution == {
        "decision": "approve",
        "state": "resolved",
        "credential_id": "portal-login",
        "credential_label": "Portal login",
        "credential_kind": "username_password",
    }
    assert [(c.credential_id, c.version) for c in credentials] == [("portal-login", 1)]
    assert allowed == ["portal-login"]


def test_legacy_approval_after_a_denial_is_a_conflict_and_writes_nothing(
    client: TestClient,
) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)
    url = "/api/v1/notifications/notif-under-test/resolve"

    assert client.post(url, headers=_headers(client), json={"decision": "deny"}).status_code == 200
    late = client.post(
        url,
        headers=_headers(client),
        json={"decision": "approve", "response_payload": {"username": "a", "password": SECRET}},
    )

    assert late.status_code == 409
    row, credentials, allowed = _stored(client)
    assert credentials == [] and allowed == []
    assert row.resolution is not None and row.resolution["decision"] == "deny"


def test_legacy_invalid_input_is_a_bad_request_and_stays_pending(client: TestClient) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)

    response = client.post(
        "/api/v1/notifications/notif-under-test/resolve",
        headers=_headers(client),
        json={"decision": "approve", "response_payload": {"username": "alice"}},
    )

    assert response.status_code == 400
    row, credentials, _ = _stored(client)
    assert (row.status, row.resolution, credentials) == ("pending", None, [])


def test_attention_approval_exposes_no_value_and_conflicts_on_a_different_decision(
    client: TestClient,
) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)
    headers = _headers(client)
    detail = client.get("/api/v1/attention-actions/notif-under-test", headers=headers).json()
    request = {
        "expected_revision": detail["revision"],
        "submission_id": "submission-0001",
        "action": "approve",
        "response_fields": {"username": "alice@example.com", "password": SECRET},
    }

    first = client.post(
        "/api/v1/attention-actions/notif-under-test/resolve", headers=headers, json=request
    )
    replay = client.post(
        "/api/v1/attention-actions/notif-under-test/resolve", headers=headers, json=request
    )
    other_decision = client.post(
        "/api/v1/attention-actions/notif-under-test/resolve",
        headers=headers,
        json={**request, "action": "deny", "submission_id": "submission-0002"},
    )
    shown = client.get("/api/v1/attention-actions/notif-under-test", headers=headers)
    listed = client.get("/api/v1/notifications/notif-under-test", headers=headers)

    assert first.status_code == 200 and replay.status_code == 200
    assert replay.json() == first.json()
    assert other_decision.status_code == 409
    assert SECRET not in first.text + replay.text + shown.text + listed.text
    row, credentials, allowed = _stored(client)
    assert SECRET not in json.dumps([row.resolution, row.payload])
    assert [(c.credential_id, c.version) for c in credentials] == [("portal-login", 1)]
    assert allowed == ["portal-login"]


def test_legacy_auth_challenge_response_stays_out_of_notification_data(
    client: TestClient,
) -> None:
    _seed(client, "auth_challenge", AUTH_PAYLOAD)
    url = "/api/v1/notifications/notif-under-test"

    first = client.post(
        f"{url}/resolve",
        headers=_headers(client),
        json={"decision": "approve", "response": SECRET},
    )
    cancel = client.post(f"{url}/resolve", headers=_headers(client), json={"decision": "cancel"})
    fetched = client.get(url, headers=_headers(client))

    assert first.status_code == 200
    assert cancel.status_code == 409
    assert SECRET not in first.text + fetched.text
    row, credentials, _ = _stored(client)
    assert SECRET not in json.dumps([row.resolution, row.payload])
    assert row.resolution == {
        "decision": "approve",
        "state": "resolved",
        "response_ref": "$credential:challenge_notif-under-test.value",
        "challenge_completed": True,
    }
    assert [(c.credential_id, c.version) for c in credentials] == [
        ("challenge_notif-under-test", 1)
    ]


def test_channel_reply_resolves_auth_challenge_through_the_owner(client: TestClient) -> None:
    notification = _seed(client, "auth_challenge", AUTH_PAYLOAD)
    pipeline = object.__new__(InboundPipeline)
    pipeline._notification_service = client.app.state.notification_service
    pipeline._credentials_provider = client.app.state.providers.credentials

    async def reply() -> bool | None:
        return await pipeline._try_resolve_pending_question(
            conversation_id=notification.conversation_id, user_email=OWNER, content=SECRET
        )

    assert client.portal.call(reply) is True
    row, credentials, _ = _stored(client)
    assert row.resolution == {
        "decision": "continue",
        "state": "resolved",
        "response_ref": "$credential:challenge_notif-under-test.value",
        "challenge_completed": True,
    }
    assert SECRET not in json.dumps([row.resolution, row.payload])
    assert [(c.credential_id, c.version) for c in credentials] == [
        ("challenge_notif-under-test", 1)
    ]
    # Nothing is pending any more, so a second reply can neither claim nor write.
    assert client.portal.call(reply) is None
    assert _stored(client)[1][0].version == 1


def test_channel_reply_after_a_cancelled_challenge_writes_nothing(client: TestClient) -> None:
    notification = _seed(client, "auth_challenge", AUTH_PAYLOAD)
    assert client.portal.call(
        lambda: client.app.state.notification_service.resolve(
            "notif-under-test", "cancel", {"challenge_completed": False}, user_email=OWNER
        )
    )
    pipeline = object.__new__(InboundPipeline)
    pipeline._notification_service = client.app.state.notification_service
    pipeline._credentials_provider = client.app.state.providers.credentials

    result = client.portal.call(
        lambda: pipeline._try_resolve_pending_question(
            conversation_id=notification.conversation_id, user_email=OWNER, content=SECRET
        )
    )

    assert result is None
    assert _stored(client)[1] == []


def test_replay_needs_no_input_and_compares_only_the_decision(client: TestClient) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)
    url = "/api/v1/notifications/notif-under-test/resolve"
    first = client.post(
        url,
        headers=_headers(client),
        json={"decision": "approve", "response": f"alice@example.com:{SECRET}", "note": "a"},
    )

    bare_replay = client.post(
        url, headers=_headers(client), json={"decision": "approve", "note": "other note"}
    )
    other_decision = client.post(url, headers=_headers(client), json={"decision": "deny"})

    assert first.status_code == 200
    assert bare_replay.status_code == 200 and bare_replay.json() == first.json()
    assert other_decision.status_code == 409
    row, credentials, _ = _stored(client)
    assert [(c.credential_id, c.version) for c in credentials] == [("portal-login", 1)]
    assert row.resolution is not None and row.resolution["note"] == "a"


def test_deny_replay_with_a_different_note_is_the_recorded_outcome(client: TestClient) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)
    url = "/api/v1/notifications/notif-under-test/resolve"

    first = client.post(url, headers=_headers(client), json={"decision": "deny", "note": "a"})
    replay = client.post(url, headers=_headers(client), json={"decision": "deny", "note": "b"})
    approve = client.post(
        url, headers=_headers(client), json={"decision": "approve", "response": SECRET}
    )

    assert (first.status_code, replay.status_code, approve.status_code) == (200, 200, 409)
    _, credentials, allowed = _stored(client)
    assert credentials == [] and allowed == []


def test_attention_replay_with_a_new_submission_needs_no_input(client: TestClient) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)
    headers = _headers(client)
    detail = client.get("/api/v1/attention-actions/notif-under-test", headers=headers).json()
    base = {"expected_revision": detail["revision"], "action": "approve"}
    first = client.post(
        "/api/v1/attention-actions/notif-under-test/resolve",
        headers=headers,
        json={
            **base,
            "submission_id": "submission-0001",
            "response_fields": {"username": "alice@example.com", "password": SECRET},
        },
    )

    replay = client.post(
        "/api/v1/attention-actions/notif-under-test/resolve",
        headers=headers,
        json={**base, "submission_id": "submission-0002"},
    )

    assert first.status_code == 200 and replay.status_code == 200
    assert replay.json() == first.json()
    _, credentials, _ = _stored(client)
    assert [(c.credential_id, c.version) for c in credentials] == [("portal-login", 1)]


def test_oauth_authorization_keeps_the_submission_id_replay_contract(client: TestClient) -> None:
    _seed(
        client,
        "auth_challenge",
        {
            "kind": "oauth_authorization",
            "metadata": {"authorization_url": "https://example.com/authorize"},
        },
    )
    headers = _headers(client)
    url = "/api/v1/attention-actions/notif-under-test/resolve"
    detail = client.get("/api/v1/attention-actions/notif-under-test", headers=headers).json()
    request = {
        "expected_revision": detail["revision"],
        "submission_id": "submission-0001",
        "action": "cancel",
    }

    first = client.post(url, headers=headers, json=request)
    same_submission = client.post(url, headers=headers, json=request)
    new_submission = client.post(
        url, headers=headers, json={**request, "submission_id": "submission-0002"}
    )

    assert first.status_code == 200 and same_submission.status_code == 200
    assert new_submission.status_code == 409


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/api/v1/notifications/notif-under-test/resolve",
            {"decision": 7, "response": SECRET, "note": {"echo": SECRET}},
        ),
        (
            "/api/v1/attention-actions/notif-under-test/resolve",
            {
                "expected_revision": SECRET,
                "submission_id": "submission-0001",
                "action": "approve",
                "response_fields": {"password": {"nested": SECRET}},
            },
        ),
    ],
)
def test_validation_errors_never_echo_the_submitted_input(
    client: TestClient, path: str, body: dict[str, Any]
) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)

    malformed = client.post(path, headers=_headers(client), json=body)
    not_json = client.post(
        path,
        headers={**_headers(client), "Content-Type": "application/json"},
        content=f'{{"response": "{SECRET}", broken',
    )

    for response in (malformed, not_json):
        assert response.status_code == 422
        assert SECRET not in response.text
        for error in response.json()["error"]["details"]["errors"]:
            assert set(error) <= {"loc", "type", "msg"}


def test_validation_errors_do_not_name_submitted_mapping_keys(client: TestClient) -> None:
    _seed(client, "credential_request", CREDENTIAL_PAYLOAD)
    key = f"key-{SECRET}"

    response = client.post(
        "/api/v1/attention-actions/notif-under-test/resolve",
        headers=_headers(client),
        json={
            "expected_revision": 1,
            "submission_id": "submission-0001",
            "action": "approve",
            "response_fields": {key: {"nested": 1}},
            "credential": {"credential_id": "c", "kind": "k", "label": "l", "scope": [key]},
        },
    )

    assert response.status_code == 422
    assert SECRET not in response.text
    errors = response.json()["error"]["details"]["errors"]
    assert ["body", "response_fields", "*"] in [error["loc"] for error in errors]
    assert ["body", "credential", "scope"] in [error["loc"] for error in errors]
