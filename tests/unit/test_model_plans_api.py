from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.models import LLMProvider
from cognis.store.queries import create_user

ADMIN = "admin@example.com"
BOB = "bob@example.com"


def _headers(app: object, email: str, role: str) -> dict[str, str]:
    token = app.state.auth_provider.sign_access_token(email, "User", role)  # type: ignore[attr-defined]
    return {"Authorization": f"Bearer {token}"}


def test_plans_grades_and_modes_through_the_api(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:

        async def seed() -> None:
            async with client.app.state.session_factory() as session:
                for email, role in ((ADMIN, "admin"), (BOB, "user")):
                    await create_user(
                        session, email=email, name=email, password_hash="unused", role=role
                    )
                session.add(
                    LLMProvider(
                        provider_id="claude",
                        display_name="Claude",
                        location="cloud",
                        backend="litellm",
                        owner_email=SYSTEM_USER_EMAIL,
                        config={
                            "preset": "claude_code",
                            "models": [
                                {"model_id": m}
                                for m in (
                                    "claude-haiku-5-5",
                                    "claude-sonnet-5-6",
                                    "claude-opus-5-6",
                                )
                            ],
                        },
                    )
                )
                await session.commit()

        # Only this test's requests change the grades: no periodic pass in between.
        client.portal.call(client.app.state.model_setup.stop)
        client.portal.call(seed)
        admin = _headers(client.app, ADMIN, "admin")
        bob = _headers(client.app, BOB, "user")

        plans = client.get("/api/v1/model-plans", headers=admin)
        assert plans.status_code == 200, plans.text
        body = plans.json()
        assert body["recommended"] == "claude_subscription"
        claude = next(p for p in body["plans"] if p["plan_id"] == "claude_subscription")
        assert claude["available"] is True
        assert {g["grade"]: g["targets"] for g in claude["grades"]}["smart"] == [
            {"provider_id": "claude", "model": "claude-opus-5-6"}
        ]

        preview = client.post(
            "/api/v1/model-plans/apply",
            json={"plan_id": "claude_subscription", "dry_run": True},
            headers=admin,
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["dry_run"] is True
        assert client.get("/api/v1/model-grades", headers=admin).json()["grades"][0]["mode"] is None

        # Only administrators set the shared grades.
        denied = client.post(
            "/api/v1/model-plans/apply", json={"plan_id": "claude_subscription"}, headers=bob
        )
        assert denied.status_code == 403
        # A personal plan takes the caller's own providers only; Bob has none.
        personal = client.post(
            "/api/v1/model-plans/apply",
            json={"plan_id": "claude_subscription", "scope": "user"},
            headers=bob,
        )
        assert personal.status_code == 400
        listed = client.get("/api/v1/model-plans", headers=bob).json()
        assert listed["system_grades"] == []
        assert not any(p["available"] for p in listed["personal_plans"])
        assert listed["personal_current"] == []
        unknown = client.post("/api/v1/model-plans/apply", json={"plan_id": "nope"}, headers=admin)
        assert unknown.status_code == 400

        applied = client.post(
            "/api/v1/model-plans/apply", json={"plan_id": "claude_subscription"}, headers=admin
        )
        assert applied.status_code == 200, applied.text
        grades = {
            g["grade"]: g for g in client.get("/api/v1/model-grades", headers=bob).json()["grades"]
        }
        assert grades["fast"]["identity"] == "anthropic/claude-haiku@5.5"
        assert grades["smart"]["mode"] == "auto"
        assert grades["smart"]["owner_scope"] == "global"
        # Without a Fable model the frontier grade uses the best one there is.
        assert grades["frontier"]["identity"] == "anthropic/claude-opus@5.6"
        # Bob can now choose the instance's grades instead of a subscription of his own.
        listed = client.get("/api/v1/model-plans", headers=bob).json()
        assert listed["system_grades"] == ["fast", "standard", "smart", "frontier"]

        capabilities = client.get("/api/v1/model-capabilities", headers=bob).json()
        assert capabilities["capabilities"]["chat"] is True
        assert capabilities["capabilities"]["image_generation"] is False

        pinned = client.post(
            "/api/v1/model-routing/default/mode", json={"mode": "pinned"}, headers=admin
        )
        assert pinned.status_code == 200, pinned.text
        routing = client.get("/api/v1/model-routing", headers=admin).json()
        assert routing["default"] == {
            "model": "cognis/smart",
            "reasoning_effort": "low",
            "mode": "pinned",
        }
        client.post("/api/v1/model-routing/default/mode", json={"mode": "auto"}, headers=admin)
        assert (
            client.get("/api/v1/model-routing", headers=admin).json()["default"]["mode"] == "auto"
        )
        inherited = client.post(
            "/api/v1/model-routing/recording_transcription/mode",
            json={"mode": "auto"},
            headers=admin,
        )
        assert inherited.status_code == 400

        assert client.get("/api/v1/model-offers", headers=admin).json() == {"offers": []}
