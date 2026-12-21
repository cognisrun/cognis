from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import ExecutorRow, User
from cognis.store.queries import create_executor, create_user
from cognis.tools.builtin.dashboard_notices import build_dashboard_notices_tool_handlers
from cognis.tools.registry import ToolExecutionContext

OWNER = "owner@example.com"
OTHER = "other@example.com"
ISSUES = "/api/v1/dashboard/issues"
DISMISS = "/api/v1/user-preferences/dismissed-notices"
SUMMARY = "/api/v1/dashboard/navigation-summary"
# A shared executor's issue: both people see the same notice.
KEY = "executor_degraded:issue_"


def _client(monkeypatch: object, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))  # type: ignore[attr-defined]
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")  # type: ignore[attr-defined]
    return TestClient(create_app())


def _headers(client: TestClient, email: str) -> dict[str, str]:
    token = client.app.state.auth_provider.sign_access_token(email, "User", "user")  # type: ignore[attr-defined]
    return {"Authorization": f"Bearer {token}"}


def _seed(client: TestClient, runtime_state: str = "degraded") -> None:
    async def run() -> None:
        async with client.app.state.session_factory() as session:
            for email in (OWNER, OTHER):
                await create_user(session, email=email, name=email, password_hash="unused")
            shared = await create_executor(
                session,
                executor_id="exec-shared",
                name="Shared",
                executor_type="websocket",
                owner_email=SYSTEM_USER_EMAIL,
            )
            shared.status = "active"
            shared.runtime_state = runtime_state
            shared.desired_config_version = 1
            shared.applied_config_version = 1
            shared.observed_tools = []
            shared.last_observed_at = datetime.now(UTC)
            await session.commit()

    client.portal.call(run)


def _set_runtime_state(client: TestClient, runtime_state: str) -> None:
    async def run() -> None:
        async with client.app.state.session_factory() as session:
            row = await session.get(ExecutorRow, "exec-shared")
            assert row is not None
            row.runtime_state = runtime_state
            await session.commit()

    client.portal.call(run)


def _notice_keys(client: TestClient, email: str) -> dict[str, str]:
    response = client.get(ISSUES, headers=_headers(client, email))
    assert response.status_code == 200, response.text
    return {
        f"{issue['kind']}:{issue['id']}": issue["severity"]
        for issue in response.json()["issues"]
        if issue["resource"]["id"] == "exec-shared"
    }


def _degraded_key(client: TestClient, email: str) -> str:
    (key,) = [key for key in _notice_keys(client, email) if key.startswith(KEY)]
    return key


def test_a_dismissed_notice_stays_hidden_for_that_person_only(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        key = _degraded_key(client, OWNER)

        dismissed = client.post(
            DISMISS,
            headers=_headers(client, OWNER),
            json={"action": "dismiss", "key": key, "level": "warning"},
        )

        assert dismissed.status_code == 200, dismissed.text
        assert _notice_keys(client, OWNER) == {}
        assert _notice_keys(client, OWNER) == {}
        assert list(_notice_keys(client, OTHER)) == [key]


def test_the_navigation_badge_counts_what_the_person_did_not_dismiss(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        key = _degraded_key(client, OWNER)

        def counted(email: str) -> int:
            response = client.get(SUMMARY, headers=_headers(client, email))
            assert response.status_code == 200, response.text
            return int(response.json()["dashboard"]["total"])

        assert counted(OWNER) == counted(OTHER) == 1
        client.post(
            DISMISS,
            headers=_headers(client, OWNER),
            json={"action": "dismiss", "key": key, "level": "warning"},
        )
        assert counted(OWNER) == 0
        assert counted(OTHER) == 1


def test_a_dismissed_notice_returns_only_when_it_gets_worse_or_comes_back(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        key = _degraded_key(client, OWNER)
        client.post(
            DISMISS,
            headers=_headers(client, OWNER),
            json={"action": "dismiss", "key": key, "level": "warning"},
        )

        # The same notice with the same severity stays hidden; a different notice is not hidden.
        _set_runtime_state(client, "blocked")
        assert list(_notice_keys(client, OWNER).values()) == ["critical"]

        # The incident ends: the dismissal is forgotten, so a new incident shows at once.
        _set_runtime_state(client, "active")
        assert _notice_keys(client, OWNER) == {}
        _set_runtime_state(client, "degraded")
        assert list(_notice_keys(client, OWNER).values()) == ["warning"]


def test_a_snooze_ends_at_its_time(monkeypatch: object, tmp_path: Path) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        key = _degraded_key(client, OWNER)
        headers = _headers(client, OWNER)
        later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        client.post(
            DISMISS,
            headers=headers,
            json={"action": "dismiss", "key": key, "level": "warning", "until": later},
        )
        assert _notice_keys(client, OWNER) == {}

        # A snooze that is not in the future, or is more than a year away, is refused.
        for until in (
            datetime.now(UTC) - timedelta(minutes=1),
            datetime.now(UTC) + timedelta(days=400),
        ):
            refused = client.post(
                DISMISS,
                headers=headers,
                json={
                    "action": "dismiss",
                    "key": key,
                    "level": "warning",
                    "until": until.isoformat(),
                },
            )
            assert refused.status_code == 422
        assert _notice_keys(client, OWNER) == {}

        # A short snooze ends by itself.
        soon = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
        client.post(
            DISMISS,
            headers=headers,
            json={"action": "dismiss", "key": key, "level": "warning", "until": soon},
        )
        assert _notice_keys(client, OWNER) == {}
        time.sleep(1.2)
        assert list(_notice_keys(client, OWNER)) == [key]
        assert (
            client.get("/api/v1/user-preferences", headers=headers).json()["display"][
                "dismissed_notices"
            ]
            == {}
        )


def test_restore_and_whole_preferences_saves_keep_the_choice(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        headers = _headers(client, OWNER)
        key = _degraded_key(client, OWNER)
        client.post(
            DISMISS,
            headers=headers,
            json={"action": "dismiss", "key": key, "level": "warning"},
        )

        # A page that never heard of dismissals saves its whole preferences.
        saved = client.get("/api/v1/user-preferences", headers=headers).json()
        saved["display"].pop("dismissed_notices")
        assert (
            client.put("/api/v1/user-preferences", headers=headers, json=saved).status_code == 200
        )
        assert _notice_keys(client, OWNER) == {}

        restored = client.post(DISMISS, headers=headers, json={"action": "restore", "key": key})
        assert restored.json()["display"]["dismissed_notices"] == {}
        assert list(_notice_keys(client, OWNER)) == [key]


def test_a_malformed_or_unknown_notice_key_is_refused(monkeypatch: object, tmp_path: Path) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        for key in ("not a key", "bogus_kind:abc"):
            response = client.post(
                DISMISS,
                headers=_headers(client, OWNER),
                json={"action": "dismiss", "key": key, "level": "info"},
            )
            assert response.status_code == 422, key


def test_a_failure_or_notification_row_can_be_dismissed_but_a_waiting_request_only_put_off(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        for key in ("work:task:t1", "notification:inbox_1"):
            dismissed = client.post(
                DISMISS,
                headers=_headers(client, OWNER),
                json={"action": "dismiss", "key": key, "level": "info"},
            )
            assert dismissed.status_code == 200, dismissed.text
            assert dismissed.json()["display"]["dismissed_notices"][key]["until"] is None
        stored = client.get("/api/v1/user-preferences", headers=_headers(client, OWNER)).json()
        assert {"work:task:t1", "notification:inbox_1"} <= set(
            stored["display"]["dismissed_notices"]
        )
        restored = client.post(
            DISMISS,
            headers=_headers(client, OWNER),
            json={"action": "restore", "key": "work:task:t1"},
        )
        assert "work:task:t1" not in restored.json()["display"]["dismissed_notices"]
        # A question or approval that waits for the person blocks work: it is put off, never hidden.
        waiting = client.post(
            DISMISS,
            headers=_headers(client, OWNER),
            json={"action": "dismiss", "key": "attention:c1:act1", "level": "info"},
        )
        assert waiting.status_code == 422
        until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        snoozed = client.post(
            DISMISS,
            headers=_headers(client, OWNER),
            json={"action": "dismiss", "key": "attention:c1:act1", "level": "info", "until": until},
        )
        assert snoozed.status_code == 200, snoozed.text


def test_a_re_dismissal_is_not_removed_by_the_cleanup_of_the_one_it_replaced(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        service = client.app.state.user_preferences
        key = _degraded_key(client, OWNER)

        async def scenario() -> list[str]:
            await service.dismiss_notice(OWNER, key, "warning")
            old = (await service.dismissed_notices(OWNER))[key]
            # The issue list read `old` as stale; before it cleans up, the person dismisses again.
            await service.dismiss_notice(OWNER, key, "warning")
            await service.forget_notices(OWNER, {key: old})
            return list(await service.dismissed_notices(OWNER))

        assert client.portal.call(scenario) == [key]


def test_a_new_incident_of_a_schedule_is_a_new_notice() -> None:
    from cognis.api.dashboard_issues import notice_key, schedule_incident_token
    from cognis.api.models import DashboardIssue, DashboardIssueResource

    def failed(run: str) -> DashboardIssue:
        return DashboardIssue(
            id="issue_abc",
            severity="warning",
            kind="schedule_failed",
            title="Nightly failed",
            detail="",
            resource=DashboardIssueResource(type="schedule", id="s1", label="Nightly"),
            action_url="/schedules/s1",
            dismiss_token=schedule_incident_token("s1", run, None),
        )

    assert notice_key(failed("task-1")) != notice_key(failed("task-2"))
    odd = failed("task-1")
    odd.id = "provider-monitor:" + "x y/" * 100
    # An id the key cannot hold still gets a key the write API accepts.
    assert len(notice_key(odd)) < 200 and " " not in notice_key(odd)


def test_an_agent_dismisses_notices_for_its_person_only(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)
        service = client.app.state.user_preferences
        handler = build_dashboard_notices_tool_handlers(
            service,
            client.app.state.session_factory,
            RuntimeAccessContext(user_email=OWNER, agent_id="alpha"),
        )["dashboard_notices"]
        context = ToolExecutionContext(executor_handle=None, runtime_metadata={})  # type: ignore[arg-type]

        def run(arguments: dict[str, object]) -> dict[str, object]:
            async def call() -> dict[str, object]:
                return await handler(arguments, context)

            return client.portal.call(call)

        listed = run({"action": "list"})
        (notice,) = listed["notices"]  # type: ignore[misc]
        assert notice["dismissed"] is False and notice["severity"] == "warning"  # type: ignore[index]
        key = notice["key"]  # type: ignore[index]

        run({"action": "dismiss", "key": key})
        assert _notice_keys(client, OWNER) == {}
        assert list(_notice_keys(client, OTHER)) == [key]
        assert run({"action": "list"})["notices"][0]["dismissed"] is True  # type: ignore[index]

        with pytest.raises(ValueError, match="not a current notice"):
            run({"action": "dismiss", "key": "executor_degraded:issue_unknown"})

        run({"action": "restore", "key": key})
        assert list(_notice_keys(client, OWNER)) == [key]

        # A notice only the page computes is listed by key and can be dismissed; so can a row, or be snoozed.
        assert "getting_started:getting-started" in run({"action": "list"})["page_notices"]  # type: ignore[operator]
        run({"action": "dismiss", "key": "getting_started:getting-started"})
        assert (
            "getting_started:getting-started"
            in client.get("/api/v1/user-preferences", headers=_headers(client, OWNER)).json()[
                "display"
            ]["dismissed_notices"]
        )
        assert run({"action": "dismiss", "key": "work:task:t0"})["dismissed"] == "work:task:t0"
        tomorrow = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        assert run({"action": "dismiss", "key": "work:task:t1", "until": tomorrow})[
            "dismissed"
        ] == ("work:task:t1")


def test_a_viewer_cannot_dismiss(monkeypatch: object, tmp_path: Path) -> None:
    with _client(monkeypatch, tmp_path) as client:
        _seed(client)

        async def make_viewer() -> None:
            async with client.app.state.session_factory() as session:
                user = await session.get(User, OWNER)
                assert user is not None
                user.role = "viewer"
                await session.commit()

        client.portal.call(make_viewer)
        key = _degraded_key(client, OWNER)
        token = client.app.state.auth_provider.sign_access_token(OWNER, "User", "viewer")
        response = client.post(
            DISMISS,
            headers={"Authorization": f"Bearer {token}"},
            json={"action": "dismiss", "key": key, "level": "warning"},
        )
        assert response.status_code == 403
        assert list(_notice_keys(client, OWNER)) == [key]
