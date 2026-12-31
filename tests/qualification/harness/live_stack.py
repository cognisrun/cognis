"""A throwaway Cognis cluster on loopback for harness providers.

Two controllers, two executors that host harness sessions, one executor with tools,
PostgreSQL, Redis, MinIO and Intaris. The models are scripted and run in this process, so a
scenario reads every request they got. Nothing here calls a paid model.

Needs Docker, a synced virtual environment, ``COGNIS_TEST_CLAUDE_CODE_PATH`` and, for Codex,
``COGNIS_TEST_CODEX_PATH``. Everything it starts ends with :meth:`LiveStack.close`.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

import asyncpg
import boto3
import httpx
import psutil
from aiohttp import web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tests.support.scripted_anthropic import ScriptedAnthropic
from tests.support.scripted_responses import ScriptedResponses

ROOT = Path(__file__).resolve().parents[3]
ALICE = "alice@example.com"
PASSWORD = "synthetic-pass-1"
AGENT = "builder"
CLAUDE_MODEL = "claude-opus-5-5"
CODEX_MODEL = "gpt-5.5"
PLAIN_MODEL = "claude-sonnet-5"
PORTS = {
    "c1": 19081,
    "c2": 19082,
    "intaris": 19060,
    "postgres": 19432,
    "redis": 19379,
    "minio": 19900,
    "claude": 19090,
    "codex": 19091,
    "plain": 19092,
    "jwks": 19093,
    "host-1": 19071,
    "host-2": 19072,
    "tools-1": 19073,
    "tools-2": 19075,
}
_PREFIX = "harness-live"
_EXECUTORS = {"host-1": "c1", "host-2": "c2", "tools-1": "c1", "tools-2": "c2"}
_CONTROLLERS = ("c1", "c2")
_TERMINAL = {"completed", "failed", "cancelled", "absorbed", "ambiguous"}


class LiveStack:
    """The cluster; use it as an async context manager."""

    def __init__(self, directory: Path, *, old: Path | None = None, slots: int = 8) -> None:
        self.directory = directory
        self.slots = slots
        self.trees = {"c1": old or ROOT, "c2": ROOT}
        self.claude = ScriptedAnthropic(PORTS["claude"])
        self.codex = ScriptedResponses(PORTS["codex"])
        # A model whose requests Cognis builds itself; it also serves titles and evaluators.
        self.plain = ScriptedAnthropic(PORTS["plain"])
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.http = httpx.AsyncClient(timeout=180)
        self.db: asyncpg.Pool
        self.homes: dict[str, str] = dict(_EXECUTORS)
        self._tokens: dict[str, str] = {}
        self._values = {name: secrets.token_hex(16) for name in ("pg", "s3", "sign")}
        self._jwks: web.AppRunner | None = None
        self._gates: list[asyncio.Server] = []

    # Life cycle

    async def __aenter__(self) -> Self:
        try:
            await self._up()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _up(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)
        (self.directory / "keys").mkdir(parents=True, mode=0o700)
        self._write_keys()
        for model in (self.claude, self.codex, self.plain):
            await model.__aenter__()
        await self._serve_jwks()
        await self._open_gates()
        await asyncio.to_thread(self._start_services)
        # An old controller starts only before the migration, as in a rolling update.
        await self._controller_command(self.trees["c1"], "db", "upgrade")
        await self._seed()
        await self.start("c1")
        await self._controller_command(ROOT, "db", "upgrade")
        await self.start("c2")
        await self.sign_in()
        for name in _EXECUTORS:
            await self._register(name)
        for name in _EXECUTORS:
            if name != "tools-2":
                await self.start(name)
        await self.configure_providers()

    async def close(self) -> None:
        """Stop and remove everything but the logs."""
        for name in reversed(list(self.processes)):
            await self.stop(name)
        await self.http.aclose()
        if hasattr(self, "db"):
            self.db.terminate()
        for model in (self.claude, self.codex, self.plain):
            await model.__aexit__()
        for gate in self._gates:
            gate.close()
        if self._jwks is not None:
            await self._jwks.cleanup()
        names = [f"{_PREFIX}-{name}" for name in ("postgres", "redis", "minio", "intaris")]
        await asyncio.to_thread(
            subprocess.run, ["docker", "rm", "-f", "-v", *names], capture_output=True, check=False
        )
        for name in ("keys", "home", "data"):
            shutil.rmtree(self.directory / name, ignore_errors=True)

    def _write_keys(self) -> None:
        key = ec.generate_private_key(ec.SECP256R1())
        encoding = serialization.Encoding.PEM
        keys = self.directory / "keys"
        (keys / "private.pem").write_bytes(
            key.private_bytes(
                encoding, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        (keys / "public.pem").write_bytes(
            key.public_key().public_bytes(encoding, serialization.PublicFormat.SubjectPublicKeyInfo)
        )
        (keys / "secrets.key").write_bytes(base64.urlsafe_b64encode(secrets.token_bytes(32)))

    async def _serve_jwks(self) -> None:
        """Give Intaris the keys of the cluster while either controller is down."""

        async def answer(_: web.Request) -> web.Response:
            for name in _CONTROLLERS:
                with contextlib.suppress(httpx.HTTPError):
                    response = await self.http.get(f"{self.url(name)}/.well-known/jwks.json")
                    return web.json_response(response.json())
            return web.Response(status=503)

        app = web.Application()
        app.router.add_get("/jwks.json", answer)
        self._jwks = web.AppRunner(app)
        await self._jwks.setup()
        await web.TCPSite(self._jwks, "127.0.0.1", PORTS["jwks"]).start()

    async def _open_gates(self) -> None:
        """Connect each executor as a load balancer does: to its controller, or to the other."""

        async def pump(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            with contextlib.suppress(ConnectionError):
                while data := await source.read(1 << 16):
                    sink.write(data)
                    await sink.drain()
            sink.close()

        def gate(name: str) -> Callable[..., Any]:
            async def connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                home = self.homes[name]
                for controller in sorted(_CONTROLLERS, key=lambda one: one != home):
                    with contextlib.suppress(OSError):
                        to = await asyncio.open_connection("127.0.0.1", PORTS[controller])
                        await asyncio.gather(pump(reader, to[1]), pump(to[0], writer))
                        return
                writer.close()

            return connect

        for name in _EXECUTORS:
            self._gates.append(await asyncio.start_server(gate(name), "127.0.0.1", PORTS[name]))

    def _start_services(self) -> None:
        def run(name: str, image: str, *options: str) -> None:
            subprocess.run(
                ["docker", "run", "-d", "--rm", "--name", f"{_PREFIX}-{name}", *options, image],
                check=True,
                capture_output=True,
            )

        def env(**values: Any) -> list[str]:
            return [part for key, value in values.items() for part in ("-e", f"{key}={value}")]

        run(
            "postgres",
            "postgres:16-alpine",
            "-p",
            f"127.0.0.1:{PORTS['postgres']}:5432",
            *env(POSTGRES_PASSWORD=self._values["pg"], POSTGRES_DB="cognis"),
        )
        run("redis", "redis:7.2-alpine", "-p", f"127.0.0.1:{PORTS['redis']}:6379")
        run(
            "minio",
            "bitnamilegacy/minio:2025.4.22",
            "-p",
            f"127.0.0.1:{PORTS['minio']}:9000",
            *env(MINIO_ROOT_USER="synthetic", MINIO_ROOT_PASSWORD=self._values["s3"]),
        )
        model = f"http://127.0.0.1:{PORTS['plain']}/v1"
        run(
            "intaris",
            "ghcr.io/cognisrun/intaris:latest",
            "--network",
            "host",
            *env(
                DATA_DIR="/data",
                DB_BACKEND="sqlite",
                DB_PATH="/data/intaris.db",
                INTARIS_HOST="127.0.0.1",
                INTARIS_PORT=PORTS["intaris"],
                METRICS_HOST="127.0.0.1",
                METRICS_PORT=PORTS["intaris"] + 1,
                EVENT_STORE_ENABLED="true",
                EVENT_STORE_BACKEND="filesystem",
                EVENT_STORE_PATH="/data/events",
                INTARIS_JWKS_URL=f"http://127.0.0.1:{PORTS['jwks']}/jwks.json",
                INTARIS_SEARCH_ENABLED="false",
                ANALYSIS_ENABLED="false",
                LLM_API_KEY="synthetic",
                LLM_BASE_URL=model,
                ANALYSIS_LLM_API_KEY="synthetic",
                ANALYSIS_LLM_BASE_URL=model,
            ),
        )
        client = boto3.client(
            "s3",
            endpoint_url=f"http://127.0.0.1:{PORTS['minio']}",
            aws_access_key_id="synthetic",
            aws_secret_access_key=self._values["s3"],
            region_name="us-east-1",
        )
        for attempt in range(60):
            try:
                for bucket in ("artifacts", "tool-outputs"):
                    with contextlib.suppress(client.exceptions.BucketAlreadyOwnedByYou):
                        client.create_bucket(Bucket=bucket)
                break
            except Exception:
                if attempt == 59:
                    raise
                time.sleep(1)
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", f"{_PREFIX}-postgres", "pg_isready", "-h", "127.0.0.1"],
                capture_output=True,
                check=False,
            )
            if ready.returncode == 0:
                return
            time.sleep(1)
        raise TimeoutError("PostgreSQL did not start")

    def _controller_environment(self, name: str) -> dict[str, str]:
        keys, s3 = self.directory / "keys", f"http://127.0.0.1:{PORTS['minio']}"
        port = PORTS[name]
        store = {"ENDPOINT": s3, "ACCESS_KEY": "synthetic", "SECRET_KEY": self._values["s3"]}
        return {
            **_environment(),
            "COGNIS_DATA_DIR": str(self.directory / "data" / name),
            "COGNIS_HOST": "127.0.0.1",
            "COGNIS_PORT": str(port),
            "COGNIS_CONTROLLER_ID": name,
            "COGNIS_CONTROLLER_INTERNAL_URL": f"http://127.0.0.1:{port}",
            "COGNIS_PUBLIC_BASE_URL": self.url("c1"),
            "COGNIS_CORS_ORIGINS": f"{self.url('c1')},{self.url('c2')}",
            "COGNIS_RUNTIME_MODE": "ha",
            "COGNIS_SCHEMA_MODE": "validate",
            "COGNIS_REQUIRE_EXTERNAL_CRYPTO": "true",
            "DATABASE_URL": self._dsn("postgresql+asyncpg"),
            "COGNIS_REDIS_URL": f"redis://127.0.0.1:{PORTS['redis']}/0",
            "COGNIS_JWT_PRIVATE_KEY_PATH": str(keys / "private.pem"),
            "COGNIS_JWT_PUBLIC_KEY_PATH": str(keys / "public.pem"),
            "COGNIS_SECRETS_KEY_PATH": str(keys / "secrets.key"),
            "COGNIS_ARTIFACT_BACKEND": "s3",
            "COGNIS_ARTIFACT_S3_BUCKET": "artifacts",
            "COGNIS_ARTIFACT_SIGNING_SECRET": self._values["sign"],
            "COGNIS_TOOL_OUTPUT_BACKEND": "s3",
            "COGNIS_TOOL_OUTPUT_S3_BUCKET": "tool-outputs",
            **{f"COGNIS_ARTIFACT_S3_{key}": value for key, value in store.items()},
            **{f"COGNIS_TOOL_OUTPUT_S3_{key}": value for key, value in store.items()},
            "COGNIS_INTARIS_URL": f"http://127.0.0.1:{PORTS['intaris']}",
            "COGNIS_MNEMORY_URL": "http://127.0.0.1:1",
            "COGNIS_DEFAULT_MEMORY_BACKEND": "none",
            "COGNIS_DEFAULT_GUARDRAILS_BACKEND": "none",
            "COGNIS_SERVE_UI": "false",
            "COGNIS_LOG_FORMAT": "json",
        }

    def _dsn(self, scheme: str = "postgresql") -> str:
        address = f"127.0.0.1:{PORTS['postgres']}/cognis"
        return f"{scheme}://postgres:{self._values['pg']}@{address}"

    async def _controller_command(self, tree: Path, *arguments: str) -> None:
        process = await asyncio.create_subprocess_exec(
            str(tree / ".venv/bin/cognis-controller"),
            *arguments,
            cwd=tree,
            env=self._controller_environment("c1"),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await process.communicate()
        if process.returncode:
            raise RuntimeError(output.decode()[-2_000:])

    # Processes

    def url(self, controller: str) -> str:
        """Return the base URL of a controller."""
        return f"http://127.0.0.1:{PORTS[controller]}"

    async def start(
        self, name: str, *, controller: str | None = None, program: list[str] | None = None
    ) -> None:
        """Start a controller or an executor and wait until it is ready.

        ``program`` replaces the command of an executor.
        """
        if controller is not None:
            self.homes[name] = controller
        log = (self.directory / f"{name}.log").open("ab")
        if name in _CONTROLLERS:
            tree = self.trees[name]
            command = [str(tree / ".venv/bin/cognis-controller"), "serve"]
            environment, directory = self._controller_environment(name), tree
        else:
            directory = self.directory / "home" / name
            (directory / "work").mkdir(parents=True, exist_ok=True)
            command = program or [str(ROOT / ".venv/bin/cognis-executor")]
            environment = {
                **_environment(),
                # Its own home, so that it never touches a real executor on this machine.
                "HOME": str(directory),
                "XDG_DATA_HOME": str(directory / "data"),
                "XDG_CACHE_HOME": str(directory / "cache"),
                "TMPDIR": str(directory / "tmp"),
                "COGNIS_EXECUTOR_TOKEN": self._tokens[name],
                "COGNIS_CONTROLLER_URL": f"ws://127.0.0.1:{PORTS[name]}/api/executor/ws",
                "COGNIS_EXECUTOR_ALLOW_INSECURE_WS": "1",
                "COGNIS_EXECUTOR_WORKDIR": str(directory / "work"),
            }
            (directory / "tmp").mkdir(exist_ok=True)
        self.processes[name] = subprocess.Popen(
            command,
            cwd=directory,
            env=environment,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        log.close()
        await self.wait_ready(name)

    async def wait_ready(self, name: str, seconds: float = 180) -> None:
        """Wait until a process serves requests or has applied its configuration."""

        async def ready() -> bool:
            if self.processes[name].poll() is not None:
                raise RuntimeError(f"{name} ended: {self.log(name)[-2_000:]}")
            if name in _CONTROLLERS:
                with contextlib.suppress(httpx.HTTPError):
                    return (await self.http.get(f"{self.url(name)}/api/readyz")).is_success
                return False
            row = await self.db.fetchrow(
                "SELECT runtime_state, desired_config_version, applied_config_version"
                " FROM executors WHERE executor_id = $1",
                name,
            )
            return (
                row["runtime_state"] == "active"
                and row["desired_config_version"] == row["applied_config_version"]
            )

        await wait_for(ready, seconds, f"{name} to become ready")

    async def stop(self, name: str, *, kill: bool = False) -> None:
        """Stop a process as a service manager does, or kill it at once."""
        process = self.processes.pop(name, None)
        if process is None:
            return
        process.send_signal(signal.SIGKILL if kill else signal.SIGTERM)
        try:
            await asyncio.to_thread(process.wait, 60)
        except subprocess.TimeoutExpired:
            process.kill()
            await asyncio.to_thread(process.wait)

    async def return_home(self, controller: str) -> None:
        """Connect the executors of a restarted controller to it again."""
        for name, home in self.homes.items():
            if home == controller and name in self.processes:
                await self.stop(name)
                await self.start(name)

    def log(self, name: str) -> str:
        """Return the log of a process."""
        path = self.directory / f"{name}.log"
        return path.read_text(errors="replace") if path.exists() else ""

    def harness_processes(self) -> list[psutil.Process]:
        """Return the running harness binaries of the executors, orphans included."""
        home = str(self.directory / "home")
        found = []
        for process in psutil.process_iter():
            with contextlib.suppress(psutil.Error):
                command = " ".join(process.cmdline())
                own = home in command or home in str(process.environ().get("HOME", ""))
                if own and ("_bundled/claude" in command or "codex-app-server" in command):
                    found.append(process)
        return found

    # Data

    async def _seed(self) -> None:
        from cognis.ownership import SYSTEM_USER_EMAIL
        from cognis.providers.llm.routing import COMPANION_DEFAULTS
        from cognis.security import create_password_hasher
        from cognis.store import queries
        from cognis.store.database import create_engine, create_session_factory

        engine = create_engine(self._dsn("postgresql+asyncpg"))
        async with create_session_factory(engine)() as db:
            await queries.create_user(
                db,
                email=ALICE,
                name="Alice",
                password_hash=create_password_hasher().hash(PASSWORD),
                role="admin",
            )
            await db.flush()
            await queries.create_llm_provider(
                db,
                provider_id="plain",
                display_name="Scripted model",
                location="controller",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={
                    "scope": "system",
                    "preset": "anthropic",
                    "api_base": self.plain.url,
                    "default_model": PLAIN_MODEL,
                    "models": [{"model_id": PLAIN_MODEL}],
                    "auth_config": {"mode": "env", "env_var": "SYNTHETIC_KEY"},
                },
            )
            for route in {"default", "classifier", "compaction", "evaluator", *COMPANION_DEFAULTS}:
                await queries.upsert_model_routing(
                    db,
                    task_type=route,
                    provider_id="plain",
                    model=PLAIN_MODEL,
                    owner_email=SYSTEM_USER_EMAIL,
                    config=None,
                )
            await db.commit()
        await engine.dispose()
        self.db = await asyncpg.create_pool(self._dsn(), min_size=1, max_size=4)

    async def sign_in(self) -> None:
        """Sign in once; both controllers accept the same token."""
        response = await self.http.post(
            f"{self.url('c1')}/api/auth/login", json={"email": ALICE, "password": PASSWORD}
        )
        response.raise_for_status()

    async def api(
        self, method: str, path: str, body: Any = None, *, via: str = "c2", ok: bool = True
    ) -> Any:
        """Call the API of one controller."""
        response = await self.http.request(method, f"{self.url(via)}/api/v1{path}", json=body)
        if not ok:
            return response
        if not response.is_success:
            raise RuntimeError(f"{method} {path}: {response.status_code} {response.text[:800]}")
        return response.json() if response.content else None

    async def _register(self, name: str) -> None:
        hosts = name.startswith("host")
        runtime = {
            "max_sessions": self.slots,
            "claude_code_path": os.environ.get("COGNIS_TEST_CLAUDE_CODE_PATH"),
            "codex_path": os.environ.get("COGNIS_TEST_CODEX_PATH"),
        }
        config = {"local_inference_enabled": True, "harness_runtime": runtime} if hosts else {}
        await self.api(
            "POST",
            "/executors",
            {
                "executor_id": name,
                "name": name,
                "executor_type": "websocket",
                "enabled_tools": [] if hosts else ["*"],
                "shared": True,
                "labels": {"role": "harness"} if hosts else {},
                "config": config,
            },
        )
        issued = await self.api("POST", f"/executors/{name}/token")
        self._tokens[name] = issued["token"]

    async def configure_providers(self) -> None:
        """Store the harness providers and the test agents."""
        await self.provider("claude", "claude_code", CLAUDE_MODEL, self.claude.url)
        await self.provider("codex", "codex_cli", CODEX_MODEL, self.codex.url)
        await self.agent(AGENT)
        await self.agent(
            f"{AGENT}-codex", llm_config={"provider_id": "codex", "model": CODEX_MODEL}
        )

    async def provider(
        self, provider_id: str, preset: str, model: str, url: str, **model_info: Any
    ) -> None:
        """Store a harness provider."""
        from cognis.ownership import SYSTEM_USER_EMAIL
        from cognis.store import queries
        from cognis.store.database import create_engine, create_session_factory

        # Claude Code reports when a limit ends only for a subscription.
        credential_kind = "subscription_token" if preset == "claude_code" else "api_key"
        engine = create_engine(self._dsn("postgresql+asyncpg"))
        async with create_session_factory(engine)() as db:
            await queries.create_llm_provider(
                db,
                provider_id=provider_id,
                display_name=provider_id,
                location="executor",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={
                    "scope": "system",
                    "preset": preset,
                    "credential_kind": credential_kind,
                    "api_base": url,
                    "default_model": model,
                    "models": [{"model_id": model, **model_info}],
                    "auth_config": {"mode": "env", "env_var": "SYNTHETIC_KEY"},
                    "executor_labels": {"role": "harness"},
                },
            )
            await db.commit()
        await engine.dispose()

    async def agent(self, agent_id: str, **changes: Any) -> None:
        """Create an agent on Claude Code with the tools of ``tools-1``."""
        body = {
            "agent_id": agent_id,
            "name": agent_id.title(),
            "agent_type": "primary",
            "system_prompt": "You are a synthetic test agent.",
            "capabilities": {"memory_backend": "none", "guardrails_backend": "none"},
            "llm_config": {"provider_id": "claude", "model": CLAUDE_MODEL},
            "execution": {"executor_id": "tools-1"},
            # Groups the model gets directly instead of through a search.
            "tools": {"tool_groups": ["filesystem", "shell", "development", "web"]},
        }
        await self.api("POST", "/agents", body | changes)
        await self.db.execute("UPDATE agents SET status = 'active' WHERE agent_id = $1", agent_id)

    # Chats

    async def chat(self, agent_id: str = AGENT, **options: Any) -> str:
        """Open a conversation and return its ID."""
        body = {"agent_id": agent_id, "title": "Synthetic", "context": {"type": "web"}} | options
        return str((await self.api("POST", "/conversations", body))["conversation_id"])

    async def post(self, conversation_id: str, content: str, *, via: str = "c2") -> str:
        """Send a message or a slash command without waiting for its turn."""
        transaction = uuid.uuid4().hex
        path = f"/chat/v2/conversations/{conversation_id}"
        if content.startswith("/"):
            body: dict[str, Any] = {"content": content}
            await self.api("PUT", f"{path}/commands/{transaction}", body, via=via)
        else:
            body = {"client_message_id": transaction, "content": content, "attachments": []}
            await self.api("PUT", f"{path}/messages/{transaction}", body, via=via)
        return transaction

    async def say(
        self, conversation_id: str, content: str, *, via: str = "c2", seconds: float = 120
    ) -> str:
        """Send a message, wait for the end of its turn and return the newest answer."""
        count = await self._turns(conversation_id)
        await self.post(conversation_id, content, via=via)
        await self.settled(conversation_id, more_than=count, seconds=seconds)
        return await self.answer(conversation_id, via=via)

    async def _turns(self, conversation_id: str) -> int:
        return int(
            await self.db.fetchval(
                "SELECT count(*) FROM direct_turn_requests WHERE conversation_id = $1",
                conversation_id,
            )
        )

    async def settled(
        self, conversation_id: str, *, more_than: int = 0, seconds: float = 120
    ) -> None:
        """Wait until every turn of a conversation has ended."""

        async def done() -> bool:
            rows = await self.db.fetch(
                "SELECT status FROM direct_turn_requests WHERE conversation_id = $1",
                conversation_id,
            )
            return len(rows) > more_than and all(row["status"] in _TERMINAL for row in rows)

        await wait_for(done, seconds, f"the turns of {conversation_id}")

    async def timeline(self, conversation_id: str, *, via: str = "c2") -> list[dict[str, Any]]:
        """Return what a person sees in a conversation."""
        path = f"/chat/v2/conversations/{conversation_id}/snapshot"
        return list((await self.api("GET", path, via=via))["timeline"]["items"])

    async def answer(self, conversation_id: str, *, via: str = "c2") -> str:
        """Return the newest answer in a conversation."""
        items = await self.timeline(conversation_id, via=via)
        texts = [i["content"] for i in items if i["kind"] == "message" and i["role"] == "assistant"]
        return str(texts[-1]) if texts else ""

    async def row(self, conversation_id: str) -> dict[str, Any] | None:
        """Return the newest harness session of a conversation."""
        row = await self.db.fetchrow(
            "SELECT * FROM harness_sessions WHERE conversation_id = $1"
            " ORDER BY updated_at DESC LIMIT 1",
            conversation_id,
        )
        return dict(row) if row else None


async def wait_for(done: Callable[[], Any], seconds: float, what: str) -> None:
    """Poll an async condition."""
    deadline = time.monotonic() + seconds
    while not await done():
        if time.monotonic() > deadline:
            raise TimeoutError(f"Waited {seconds:.0f} s for {what}")
        await asyncio.sleep(0.1)


def _environment() -> dict[str, str]:
    kept = {
        name: os.environ[name] for name in ("PATH", "HOME", "LANG", "USER") if name in os.environ
    }
    return {**kept, "SYNTHETIC_KEY": "synthetic-key-000001", "PYTHONUNBUFFERED": "1"}


def dump(path: Path, value: Any) -> None:
    """Write evidence as JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False, default=str), "utf-8")
