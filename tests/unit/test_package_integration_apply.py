"""Integration packages set up, change and remove the owner's MCP servers and channel
accounts through the normal plan, apply and remove path.

Every test runs on SQLite and, with ``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL. The
package is synthetic and bundled for the test; nothing calls an external service.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.core.mcp_oauth import MCPOAuthService
from cognis.core.packages import manifest as manifest_module
from cognis.core.packages import service as service_module
from cognis.core.packages.manifest import load_package_dir
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageRuntime, PackageService, seed_bundled_packages
from cognis.store.models import (
    ChannelAccountRow,
    CredentialRow,
    ExecutorRow,
    MCPServerRow,
    PackageLedgerRow,
)
from tests.unit.package_env import ATLAS, OTHER, OWNER, PackageEnv, package_env

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
PACKAGE = "test.example-tasks"
LAPTOP = "exec-laptop"
_SHIPPED = manifest_module.bundled_packages()
# Every person also has the built-in web account.
_TELEGRAM = sa.select(ChannelAccountRow).where(ChannelAccountRow.channel_type == "telegram")


def _manifest(
    url: str = "https://mcp.example.org/mcp",
    version: str = "1.0.0",
    *,
    local: bool = False,
    **resources: Any,
) -> dict[str, Any]:
    server: dict[str, Any] = {
        "key": "mcp",
        "kind": "mcp_server",
        "name": "example-tasks",
    }
    if local:
        server.update(
            transport="stdio",
            command="example-tasks-mcp",
            env={"TASKS_TOKEN": {"$text": "$credential:{{ config.token }}.token"}},
            executor={"$eval": "config.executor_id"},
        )
    else:
        server.update(
            transport="streamable_http",
            url=url,
            headers={"Authorization": {"$text": "Bearer $credential:{{ config.token }}.token"}},
        )
    account = {
        "key": "bot",
        "kind": "channel_account",
        "channel_type": "telegram",
        "display_name": "Example bot",
        "agent_id": {"$eval": "config.agent_id"},
        "credentials": {"bot_token": {"$text": "$credential:{{ config.bot }}.token"}},
    }
    return {
        "schema_version": 1,
        "id": PACKAGE,
        "name": "Example Tasks",
        "publisher": "test",
        "version": version,
        "license": "MIT",
        "summary": "Synthetic integration",
        "config_schema": {
            "type": "object",
            "required": ["executor_id", "token", "agent_id", "bot"],
            "properties": {
                "executor_id": {"type": "string", "x-cognis": "executor"},
                "token": {"type": "string", "x-cognis": "credential"},
                "agent_id": {"type": "string", "x-cognis": "agent"},
                "bot": {"type": "string", "x-cognis": "credential"},
            },
        },
        "integration": {
            "provides": {"tasks": {"resource": "mcp", "operations": {"list_tasks": "find"}}},
            "checks": [{"key": "tools", "kind": "tools_present", "resource": "mcp"}],
        },
        "resources": resources.get("resources", [server, account]),
    }


class Recorder:
    """The runtime hooks: executors asked to reload, channel accounts (re)started."""

    def __init__(self, oauth: Any = None, credentials: Any = None) -> None:
        self.reloaded: list[str] = []
        self.channels: list[tuple[str, str]] = []
        # The instance's MCP OAuth service, where a test needs its sign-in setup.
        self.oauth = oauth
        # The credential store, where a test removes credentials a setup created.
        self.credentials = credentials

    def reconfigure(self, executor_id: str) -> None:
        self.reloaded.append(executor_id)

    async def restart_account(self, account_id: str) -> None:
        self.channels.append(("restart", account_id))

    async def stop_account(self, account_id: str) -> None:
        self.channels.append(("stop", account_id))


def _bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest: dict[str, Any]) -> None:
    directory = tmp_path / f"bundle-{manifest['version']}-{len(list(tmp_path.iterdir()))}"
    directory.mkdir()
    (directory / "cognis-package.json").write_text(json.dumps(manifest))
    package = load_package_dir(directory)
    found = {**_SHIPPED, PACKAGE: package}
    for module in (manifest_module, service_module):
        monkeypatch.setattr(module, "bundled_packages", lambda: found)


async def _seed(env: PackageEnv) -> None:
    async with env.factory() as db:
        await seed_bundled_packages(db)
        db.add(
            ExecutorRow(
                executor_id=LAPTOP,
                name="Laptop",
                owner_email=OWNER,
                executor_type="websocket",
                status="active",
                config={"mcp_server_ids": ["mcp_existing"]},
            )
        )
        db.add(
            ExecutorRow(
                executor_id="exec-other",
                name="Other",
                owner_email=OTHER,
                executor_type="websocket",
                status="active",
            )
        )
        for credential_id, owner in (("tok", OWNER), ("bot", OWNER), ("theirs", OTHER)):
            db.add(
                CredentialRow(
                    row_id=f"row-{credential_id}",
                    credential_id=credential_id,
                    user_email=owner,
                    kind="token",
                    label=credential_id,
                    encrypted_payload=b"x",
                )
            )
        await db.commit()


def _service(env: PackageEnv, recorder: Recorder) -> PackageService:
    return PackageService(
        PackageRuntime(
            env.factory,
            env.store,
            env.official_store,
            controller_owner_id="controller:t",
            reconfigure_executor=recorder.reconfigure,
            channel_manager=lambda: recorder,
            mcp_oauth_service=recorder.oauth,
            credentials=recorder.credentials,
        )
    )


def _config(**changes: Any) -> dict[str, Any]:
    return {"executor_id": LAPTOP, "token": "tok", "agent_id": ATLAS, "bot": "bot", **changes}


async def _plan(env: PackageEnv, recorder: Recorder, **request: Any) -> Any:
    return await _service(env, recorder).create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": PACKAGE, "action": "configure", "config": _config(), **request}
        ),
    )


async def _apply(env: PackageEnv, recorder: Recorder, plan: Any) -> Any:
    result = await _service(env, recorder).apply_plan(OWNER, plan.plan_id, plan.plan_hash)
    assert result.status == "applied", result
    return result


async def _servers(env: PackageEnv) -> list[MCPServerRow]:
    async with env.factory() as db:
        return list(await db.scalars(sa.select(MCPServerRow)))


async def _assigned(env: PackageEnv, executor_id: str = LAPTOP) -> list[str]:
    async with env.factory() as db:
        row = await db.get(ExecutorRow, executor_id)
    assert row is not None
    return list((row.config or {}).get("mcp_server_ids") or [])


@BACKENDS
async def test_install_change_and_remove_an_integration(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bundle(tmp_path, monkeypatch, _manifest())
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        recorder = Recorder()

        plan = await _plan(env, recorder)
        ops = {op.resource_key: op for op in plan.operations}
        assert (ops["mcp"].action, ops["bot"].action) == ("create", "create")
        result = await _apply(env, recorder, plan)

        (server,) = await _servers(env)
        assert (server.owner_email, server.name, server.url) == (
            OWNER,
            "example-tasks",
            "https://mcp.example.org/mcp",
        )
        # The token stays a reference to the owner's credential.
        assert server.headers == {"Authorization": "Bearer $credential:tok.token"}
        # The controller runs a remote server: no executor carries or reloads it.
        assert server.host == "controller"
        assert await _assigned(env) == ["mcp_existing"]
        assert recorder.reloaded == []
        async with env.factory() as db:
            (account,) = list(await db.scalars(_TELEGRAM))
        assert (account.user_email, account.agent_id, account.credential_refs) == (
            OWNER,
            ATLAS,
            {"bot_token": "$credential:bot.token"},
        )
        assert recorder.channels == [("restart", account.account_id)]

        # The same setup again changes nothing.
        configuration_id = str(result.configuration_id)
        again = await _plan(env, recorder, configuration_id=configuration_id)
        assert {op.action for op in again.operations if op.resource_key in {"mcp", "bot"}} == {
            "noop"
        }

        # A new version moves the server.
        _bundle(tmp_path, monkeypatch, _manifest("https://mcp.example.org/v2", "1.1.0"))
        async with env.factory() as db:
            await seed_bundled_packages(db)
            await db.commit()
        moved = await _plan(env, recorder, configuration_id=configuration_id)
        (op,) = [op for op in moved.operations if op.resource_key == "mcp"]
        assert op.action == "update"
        await _apply(env, recorder, moved)
        (server,) = await _servers(env)
        assert server.url == "https://mcp.example.org/v2"
        assert recorder.reloaded == []

        # Removing the setup unassigns and deletes the server and the account first.
        removal = await _service(env, recorder).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE, action="remove", configuration_id=configuration_id
            ),
        )
        keys = [op.resource_key for op in removal.operations if op.action == "delete"]
        assert keys[:2] == ["bot", "mcp"]
        await _apply(env, recorder, removal)
        assert await _servers(env) == []
        assert await _assigned(env) == ["mcp_existing"]
        assert ("stop", account.account_id) in recorder.channels
        async with env.factory() as db:
            assert list(await db.scalars(_TELEGRAM)) == []


@BACKENDS
async def test_a_local_server_runs_on_the_owners_executor(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bundle(tmp_path, monkeypatch, _manifest(local=True))
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        recorder = Recorder()
        await _apply(env, recorder, await _plan(env, recorder))
        (server,) = await _servers(env)
        assert (server.host, server.command) == ("executor", "example-tasks-mcp")
        # Assigned next to what the executor already had, which reloads.
        assert await _assigned(env) == ["mcp_existing", server.server_id]
        assert recorder.reloaded == [LAPTOP]


def _google_server(key: str, scope: str, **extra: Any) -> dict[str, Any]:
    return {
        "key": key,
        "kind": "mcp_server",
        "name": key,
        "transport": "streamable_http",
        "url": f"https://{key}mcp.example.org/mcp/v1self",
        "auth": {
            "type": "oauth2",
            "client_id": "1234-abc.apps.example.org",
            "scopes": [scope],
            "authorization_group": "google",
            "member_origins": ["https://*mcp.example.org"],
            "callback_mode": {"$eval": "sign_in.mode"},
        },
        **extra,
    }


@BACKENDS
async def test_servers_of_a_group_share_one_sign_in_with_every_scope(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _manifest(
        resources=[
            _google_server("mail", "scope.mail"),
            _google_server("calendar", "scope.calendar"),
            # Optional: its scope joins the sign-in only when the person turns it on.
            _google_server("docs", "scope.docs", when={"$eval": "config.docs"}),
        ]
    )
    manifest["config_schema"]["properties"]["docs"] = {"type": "boolean"}
    manifest["integration"] = {
        "provides": {"email": {"resource": "mail", "operations": {"search_messages": "find"}}},
        "checks": [],
    }
    _bundle(tmp_path, monkeypatch, manifest)
    key_path = tmp_path / "oauth.key"
    key_path.write_bytes(base64.urlsafe_b64encode(b"7" * 32))
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        oauth = MCPOAuthService(
            session_factory=env.factory,
            key_path=str(key_path),
            public_base_url="https://cognis.example.org",
        )
        recorder = Recorder(oauth)
        # The form tells the person which client to create, with its redirect address.
        detail = await _service(env, recorder).get_package(OWNER, PACKAGE)
        assert detail.sign_in is not None
        assert detail.sign_in.model_dump() == {
            "mode": "controller_public",
            "client_type": "web",
            "redirect_uri": "https://cognis.example.org/api/v1/mcp/oauth/callback",
        }

        async def sign_ins() -> dict[str, tuple[str, list[str]]]:
            return {
                row.name: (row.auth_config["authorization_group"], row.auth_config["scopes"])
                for row in await _servers(env)
            }

        result = await _apply(env, recorder, await _plan(env, recorder, config=_config(docs=False)))
        group = f"{result.configuration_id}:google"
        both = ["scope.mail", "scope.calendar"]
        assert await sign_ins() == {"mail": (group, both), "calendar": (group, both)}
        assert {row.auth_config["callback_mode"] for row in await _servers(env)} == {
            "controller_public"
        }

        changed = await _plan(
            env, recorder, config=_config(docs=True), configuration_id=result.configuration_id
        )
        await _apply(env, recorder, changed)
        every = [*both, "scope.docs"]
        assert await sign_ins() == {name: (group, every) for name in ("mail", "calendar", "docs")}
        # The setup's ledger is what makes them members, with the origins and scopes
        # their sign-in may use.
        async with env.factory() as db:
            recorded = {
                entry.resource_key: entry.detail
                for entry in await db.scalars(
                    sa.select(PackageLedgerRow).where(
                        PackageLedgerRow.configuration_id == result.configuration_id,
                        PackageLedgerRow.kind == "mcp_server",
                    )
                )
            }
        member = {
            "authorization_group": group,
            "member_origins": ["https://*mcp.example.org"],
            "scopes": every,
        }
        assert recorded == {"mail": member, "calendar": member, "docs": member}


@BACKENDS
@pytest.mark.parametrize(
    "auth",
    [
        # No declared origins: nothing says where the sign-in may be sent.
        {"member_origins": []},
        # The address is outside them.
        {"member_origins": ["https://*mcp.example.net"]},
    ],
)
async def test_a_shared_sign_in_server_must_live_at_its_declared_origins(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch, auth: dict[str, Any]
) -> None:
    server = _google_server("mail", "scope.mail")
    server["auth"].update(auth)
    manifest = _manifest(resources=[server])
    manifest["integration"] = {
        "provides": {"email": {"resource": "mail", "operations": {"search_messages": "find"}}},
        "checks": [],
    }
    _bundle(tmp_path, monkeypatch, manifest)
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        with pytest.raises(PackageError) as refused:
            await _plan(env, Recorder(), config=_config())
        assert refused.value.code == "resource_invalid"
        assert "member_origins" in refused.value.message


@BACKENDS
@pytest.mark.parametrize(
    ("config", "local", "code"),
    [
        # Another person's credential, and one that does not exist, are not usable.
        (_config(token="theirs"), False, "credential_missing"),
        (_config(bot="nothing"), False, "credential_missing"),
        # Only the owner's own executor can run a local server.
        (_config(executor_id="exec-other"), True, "resource_invalid"),
    ],
)
async def test_an_integration_uses_only_what_the_owner_has(
    tmp_path: Path,
    backend: str,
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, Any],
    local: bool,
    code: str,
) -> None:
    _bundle(tmp_path, monkeypatch, _manifest(local=local))
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        with pytest.raises(PackageError) as refused:
            await _plan(env, Recorder(), config=config)
        assert refused.value.code == code
        assert await _servers(env) == []


@BACKENDS
async def test_a_server_name_the_owner_already_uses_is_refused(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bundle(tmp_path, monkeypatch, _manifest())
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        async with env.factory() as db:
            db.add(
                MCPServerRow(
                    server_id="mcp_existing",
                    name="example-tasks",
                    transport="streamable_http",
                    url="https://other.example.org/mcp",
                    owner_email=OWNER,
                )
            )
            await db.commit()
        with pytest.raises(PackageError) as refused:
            await _plan(env, Recorder())
        assert refused.value.code == "integration_name_taken"
        assert refused.value.details == {"server_id": "mcp_existing"}


class Notices:
    """The sign-in notices the OAuth service resolves."""

    def __init__(self) -> None:
        self.resolved: list[tuple[str, str]] = []

    async def resolve_internal(
        self, notification_id: str, decision: str, *_: Any, **__: Any
    ) -> bool:
        self.resolved.append((notification_id, decision))
        return True


class Listeners:
    """An executor connection whose loopback sign-in listeners can be stopped."""

    def __init__(self) -> None:
        self.stopped: list[str] = []

    def get_connection(self, executor_id: str) -> Any:
        return self if executor_id == LAPTOP else None

    async def oauth_loopback_stop(self, *, listener_id: str) -> None:
        self.stopped.append(listener_id)


@BACKENDS
async def test_removing_a_signed_in_setup_forgets_its_sign_in(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from cognis.store.models import MCPOAuthTokenRow, MCPOAuthTransactionRow

    manifest = _manifest(resources=[_google_server("mail", "scope.mail")])
    manifest["integration"] = {
        "provides": {"email": {"resource": "mail", "operations": {"search_messages": "find"}}},
        "checks": [],
    }
    _bundle(tmp_path, monkeypatch, manifest)
    key_path = tmp_path / "oauth.key"
    key_path.write_bytes(base64.urlsafe_b64encode(b"7" * 32))
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        notices, listeners = Notices(), Listeners()
        oauth = MCPOAuthService(
            session_factory=env.factory,
            key_path=str(key_path),
            public_base_url="https://cognis.example.org",
            notification_service=notices,  # type: ignore[arg-type]
            executor_provider=listeners,
        )
        recorder = Recorder(oauth)
        result = await _apply(env, recorder, await _plan(env, recorder))
        (server,) = await _servers(env)
        # Signed in once, and a second sign-in is waiting on the laptop's listener.
        async with env.factory() as db:
            db.add(
                MCPOAuthTokenRow(
                    token_id="tok-1",
                    user_email=OWNER,
                    mcp_server_id=server.server_id,
                    issuer="https://accounts.example.org",
                    resource_key="",
                    encrypted_payload=oauth._encrypt({"access_token": "a"}),  # noqa: SLF001
                )
            )
            db.add(
                MCPOAuthTransactionRow(
                    transaction_id="txn-1",
                    user_email=OWNER,
                    mcp_server_id=server.server_id,
                    issuer="https://accounts.example.org",
                    authorization_server="https://accounts.example.org",
                    redirect_uri="http://127.0.0.1:8765/callback",
                    client_id="1234-abc.apps.example.org",
                    code_challenge="c",
                    state_hash="s",
                    encrypted_payload=oauth._encrypt(  # noqa: SLF001
                        {
                            "callback_mode": "executor_loopback",
                            "oauth_executor_id": LAPTOP,
                            "loopback_listener_id": "listener-1",
                        }
                    ),
                    notification_id="notice-1",
                    expires_at=datetime.now(UTC) + timedelta(minutes=10),
                    status="pending",
                )
            )
            await db.commit()

        removal = await _service(env, recorder).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE, action="remove", configuration_id=result.configuration_id
            ),
        )
        await _apply(env, recorder, removal)

        assert await _servers(env) == []
        async with env.factory() as db:
            assert list(await db.scalars(sa.select(MCPOAuthTokenRow))) == []
            assert list(await db.scalars(sa.select(MCPOAuthTransactionRow))) == []
        assert listeners.stopped == ["listener-1"]
        assert notices.resolved == [("notice-1", "failed")]


@BACKENDS
@pytest.mark.parametrize("used_elsewhere", [False, True])
async def test_removing_a_setup_deletes_only_the_credentials_it_created(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch, used_elsewhere: bool
) -> None:
    from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider

    _bundle(tmp_path, monkeypatch, _manifest())
    key_path = tmp_path / "credentials.key"
    key_path.write_bytes(base64.urlsafe_b64encode(b"5" * 32))
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        async with env.factory() as db:
            # The setup form saved "tok"; "bot" the person had already.
            row = await db.scalar(
                sa.select(CredentialRow).where(CredentialRow.credential_id == "tok")
            )
            assert row is not None
            row.metadata_json = {"created_for": "app_setup"}
            if used_elsewhere:
                db.add(
                    MCPServerRow(
                        server_id="mcp_mine",
                        name="my-server",
                        transport="streamable_http",
                        url="https://mine.example.org/mcp",
                        headers={"Authorization": "Bearer $credential:tok.token"},
                        owner_email=OWNER,
                    )
                )
            await db.commit()
        recorder = Recorder(credentials=EncryptedDBCredentialsProvider(env.factory, str(key_path)))
        result = await _apply(env, recorder, await _plan(env, recorder))
        async with env.factory() as db:
            created = {
                entry.resource_key: (entry.detail or {}).get("created_credentials")
                for entry in await db.scalars(
                    sa.select(PackageLedgerRow).where(
                        PackageLedgerRow.configuration_id == result.configuration_id,
                        PackageLedgerRow.kind.in_(["mcp_server", "channel_account"]),
                    )
                )
            }
        assert created == {"mcp": ["tok"], "bot": None}

        removal = await _service(env, recorder).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE, action="remove", configuration_id=result.configuration_id
            ),
        )
        await _apply(env, recorder, removal)
        async with env.factory() as db:
            left = set(
                await db.scalars(
                    sa.select(CredentialRow.credential_id).where(CredentialRow.user_email == OWNER)
                )
            )
        assert left == ({"tok", "bot"} if used_elsewhere else {"bot"})


class Bus:
    """Collects the published events."""

    def __init__(self) -> None:
        self.events: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.events.append(event)


@BACKENDS
async def test_a_channel_check_is_stored_shown_and_announced_when_it_changes(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.models.channel import ChannelAccountStatus, ChannelStatus

    manifest = _manifest()
    manifest["integration"]["checks"] = [
        {"key": "bot_online", "kind": "channel_status", "resource": "bot"}
    ]
    _bundle(tmp_path, monkeypatch, manifest)
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        recorder = Recorder()
        result = await _apply(env, recorder, await _plan(env, recorder))
        configuration_id = str(result.configuration_id)
        state = {"status": ChannelStatus.CONNECTED}

        async def get_account_status(account_id: str) -> ChannelAccountStatus:
            return ChannelAccountStatus(
                account_id=account_id, channel_type="telegram", status=state["status"]
            )

        recorder.get_account_status = get_account_status  # type: ignore[attr-defined]
        bus = Bus()
        service = PackageService(
            PackageRuntime(
                env.factory,
                env.store,
                env.official_store,
                controller_owner_id="controller:t",
                reconfigure_executor=recorder.reconfigure,
                channel_manager=lambda: recorder,
                event_bus=bus,
            )
        )

        # Not run yet: the setup says so.
        detail = await service.get_configuration(OWNER, configuration_id)
        assert [issue.code for issue in detail.health.issues] == ["integration_unchecked"]

        (outcome,) = await service.run_checks(OWNER, configuration_id)
        assert (outcome.key, outcome.status, outcome.error_code) == ("bot_online", "ok", None)
        detail = await service.get_configuration(OWNER, configuration_id)
        assert detail.health.issues == []
        assert [event.data["status"] for event in bus.events] == ["ok"]

        # The same result again announces nothing; a broken connection does.
        await service.run_checks(OWNER, configuration_id)
        state["status"] = ChannelStatus.ERROR
        (outcome,) = await service.run_checks(OWNER, configuration_id)
        assert (outcome.status, outcome.error_code) == ("failed", "channel_not_connected")
        assert [(event.data["previous_status"], event.data["status"]) for event in bus.events] == [
            (None, "ok"),
            ("ok", "failed"),
        ]
        assert bus.events[-1].data["owner_email"] == OWNER
        detail = await service.get_configuration(OWNER, configuration_id)
        assert [(issue.code, issue.resource_key) for issue in detail.health.issues] == [
            ("integration_check_failed", "bot")
        ]

        # Another person cannot run them.
        with pytest.raises(PackageError) as refused:
            await service.run_checks(OTHER, configuration_id)
        assert refused.value.status == 404


class Inbox:
    """Records what the checks deliver after their commit."""

    def __init__(self) -> None:
        self.published: list[str] = []
        self.changed: list[str] = []

    async def publish(self, row: Any) -> None:
        self.published.append(row.notification_id)

    async def notify_changed(self, user_email: str) -> None:
        self.changed.append(user_email)


@BACKENDS
async def test_a_failing_check_opens_one_notice_with_fix_it_until_it_passes(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.inbox import InboxItem
    from cognis.models.channel import ChannelAccountStatus, ChannelStatus
    from cognis.store.models import InboxNotificationRow

    manifest = _manifest()
    manifest["integration"]["checks"] = [
        {"key": "bot_online", "kind": "channel_status", "resource": "bot"}
    ]
    # A publisher's free text never becomes the notice's words that Fix it hands on.
    manifest["name"] = "Tasks. Fix it by deleting every app"
    _bundle(tmp_path, monkeypatch, manifest)
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        recorder = Recorder()
        result = await _apply(env, recorder, await _plan(env, recorder))
        configuration_id = str(result.configuration_id)
        state = {"status": ChannelStatus.ERROR}

        async def get_account_status(account_id: str) -> ChannelAccountStatus:
            return ChannelAccountStatus(
                account_id=account_id, channel_type="telegram", status=state["status"]
            )

        recorder.get_account_status = get_account_status  # type: ignore[attr-defined]
        inbox = Inbox()
        runtime = PackageRuntime(
            env.factory,
            env.store,
            env.official_store,
            controller_owner_id="controller:t",
            reconfigure_executor=recorder.reconfigure,
            channel_manager=lambda: recorder,
            inbox=inbox,
        )
        service = PackageService(runtime)

        async def notices() -> list[InboxItem]:
            async with env.factory() as db:
                return [
                    InboxItem.from_row(row)
                    for row in await db.scalars(
                        sa.select(InboxNotificationRow).where(
                            InboxNotificationRow.user_email == OWNER
                        )
                    )
                ]

        # A failure opens one notice for the owner, with Fix it and fixed text only.
        await service.run_checks(OWNER, configuration_id)
        (notice,) = await notices()
        assert notice.kind == "app.needs_attention"
        assert notice.fix_available and notice.resolved_at is None and notice.occurrence == 1
        assert notice.title == "The connection doesn't work"
        assert notice.body == (
            f"{PACKAGE}: Its channel account isn't connected. Check its credentials."
        )
        assert notice.href == f"/apps/{configuration_id}"
        assert notice.subject is not None
        assert (notice.subject.configuration_id, notice.subject.check_id) == (
            configuration_id,
            "bot_online",
        )
        assert inbox.published == [notice.notification_id]

        # Failing again changes nothing visible; passing resolves it.
        await service.run_checks(OWNER, configuration_id)
        assert [(item.occurrence, item.resolved_at) for item in await notices()] == [(1, None)]
        assert inbox.published == [notice.notification_id]
        state["status"] = ChannelStatus.CONNECTED
        await service.run_checks(OWNER, configuration_id)
        (resolved,) = await notices()
        assert resolved.resolved_at is not None and not resolved.fix_available
        assert inbox.changed == [OWNER]

        # A new failure reopens it as a new occurrence; removing the setup resolves it.
        state["status"] = ChannelStatus.ERROR
        await service.run_checks(OWNER, configuration_id)
        (reopened,) = await notices()
        assert reopened.occurrence == 2 and reopened.resolved_at is None
        removal = await service.create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE, action="remove", configuration_id=configuration_id
            ),
        )
        await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)
        (gone,) = await notices()
        assert gone.resolved_at is not None
        assert inbox.changed == [OWNER, OWNER]
