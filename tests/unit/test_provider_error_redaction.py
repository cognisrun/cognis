"""Provider errors never repeat a key that was sent; references resolve where the request runs."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.executor import __main__ as executor_main
from cognis.executor.inference import InferenceHandler
from cognis.executor.inference import (
    _sanitize_http_error_detail as inference_http_error_detail,
)
from cognis.executor.runner import ExecutorRunner
from cognis.logging import JSONFormatter, TextFormatter
from cognis.models.config import TextToSpeechResult
from cognis.models.tool import ExecutorConfig
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.credential_policy import ProviderCredentialError
from cognis.providers.llm.errors import classify_llm_exception, classify_response_failure
from cognis.providers.llm.litellm_environment import (
    ENVIRONMENT_REFERENCES_KEY,
    host_request_kwargs,
)
from cognis.sent_credentials import redact_sent_credentials, remember_sent_credential
from cognis.store.models import LLMProvider
from cognis.store.queries import create_llm_provider, create_user

# No recognisable key format, so only redaction by value can hide it.
SENT_KEY = "synthetic-sent-credential"
# Compatible gateways can use short keys.
SHORT_KEY = "gw-key-10"
OWNER = "alice@example.com"
OWN_KEY = {"mode": "secret", "secret_name": "model-key"}


class EchoingEndpoint:
    """A loopback model server that rejects every key and repeats it in its error."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        # Answer Responses requests with a stream whose ``response.failed`` repeats the key.
        self.fail_in_stream = False
        endpoint = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("content-length", 0)))
                endpoint.paths.append(self.path)
                key = str(self.headers.get("authorization", "")).removeprefix("Bearer ")
                if self.headers.get("x-gateway-token"):
                    key = f"{key}, gateway token {self.headers['x-gateway-token']}"
                if endpoint.fail_in_stream and self.path.endswith("/responses"):
                    self._failed_stream(key)
                    return
                payload = json.dumps(
                    {"error": {"message": f"Invalid key {key} for this account", "param": key}}
                ).encode()
                self.send_response(401)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _failed_stream(self, key: str) -> None:
                response = {"id": "resp_1", "object": "response", "status": "in_progress"}
                failed = {
                    **response,
                    "status": "failed",
                    "error": {"code": "invalid_api_key", "message": f"Invalid key {key}"},
                }
                error = {
                    "type": "error",
                    "code": "invalid_api_key",
                    "message": f"Invalid key {key}",
                }
                events = [
                    ("response.created", {"type": "response.created", "response": response}),
                    ("error", error),
                    ("response.failed", {"type": "response.failed", "response": failed}),
                ]
                body = "".join(
                    f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events
                ).encode()
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def endpoint() -> Iterator[EchoingEndpoint]:
    server = EchoingEndpoint()
    yield server
    server.server.shutdown()
    server.server.server_close()


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> Iterator[TestClient]:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    caplog.set_level(logging.DEBUG, logger="cognis")
    with TestClient(create_app()) as test_client:
        app = test_client.app

        async def seed() -> None:
            async with app.state.session_factory() as session:
                await create_user(session, email=OWNER, name=OWNER, password_hash="x", role="user")
                await session.commit()
            await app.state.providers.secrets.set_secret("model-key", SENT_KEY, OWNER, scope="user")
            await app.state.providers.secrets.set_secret(
                "short-key", SHORT_KEY, OWNER, scope="user"
            )

        test_client.portal.call(seed)
        yield test_client
    # As the deployed log formatters write them, exceptions included.
    written = [
        formatter.format(record)
        for record in caplog.records
        if record.name.startswith("cognis")
        for formatter in (JSONFormatter(), TextFormatter())
    ]
    assert not [line for line in written if SENT_KEY in line or SHORT_KEY in line]


def store(
    client: TestClient, url: str, model: str, secret: str = "model-key", **config: Any
) -> None:
    async def write() -> None:
        async with client.app.state.session_factory() as session:
            await create_llm_provider(
                session,
                provider_id="stored",
                display_name="Stored",
                location="controller",
                backend="litellm",
                owner_email=OWNER,
                config={
                    "preset": "openai",
                    "base_url": url,
                    "auth_config": {"mode": "secret", "secret_name": secret},
                    "default_model": model,
                    "models": [{"model_id": model}],
                    **config,
                },
                status="active",
            )
            await session.commit()

    client.portal.call(write)


def failure_text(client: TestClient, operation: str, model: str) -> str:
    """Run one operation of the stored provider and return everything its failure shows."""

    llm = client.app.state.providers.llm
    route = {"provider_id": "stored", "acting_user_email": OWNER}

    async def run() -> list[Any]:
        if operation == "chat":
            await llm.generate([{"role": "user", "content": "hello"}], model=model, **route)
        elif operation == "stream":
            return [
                chunk
                async for chunk in llm.stream_generate(
                    [{"role": "user", "content": "hello"}], model=model, **route
                )
            ]
        elif operation == "embedding":
            await llm.embed_response(["hello"], model=model, **route)
        elif operation == "image":
            await llm.image_generate("a lighthouse", model=model, **route)
        elif operation == "speech":
            await llm.synthesize("hello", voice="alloy", model=model, **route)
        return []

    try:
        shown: Any = client.portal.call(run)
    except Exception as exc:
        shown = [str(exc), getattr(exc, "payload", None)]
    return json.dumps(shown, default=str)


@pytest.mark.parametrize(
    ("operation", "model", "paths"),
    [
        # OpenAI chat models use the Responses API.
        ("chat", "gpt-4o", ("/responses", "/chat/completions")),
        ("stream", "gpt-4o", ("/responses", "/chat/completions")),
        ("embedding", "text-embedding-3-small", ("/embeddings",)),
        ("image", "gpt-image-1", ("/images/generations",)),
        ("speech", "tts-1", ("/audio/speech",)),
    ],
)
def test_failed_request_never_repeats_the_sent_key(
    client: TestClient,
    endpoint: EchoingEndpoint,
    operation: str,
    model: str,
    paths: tuple[str, ...],
) -> None:
    store(client, endpoint.url, model)

    shown = failure_text(client, operation, model)

    assert any(sent.endswith(paths) for sent in endpoint.paths), endpoint.paths
    assert "Invalid key" in shown
    assert SENT_KEY not in shown


def test_short_key_is_redacted_too(client: TestClient, endpoint: EchoingEndpoint) -> None:
    store(client, endpoint.url, "text-embedding-3-small", secret="short-key")

    shown = failure_text(client, "embedding", "text-embedding-3-small")

    assert "Invalid key" in shown
    assert SHORT_KEY not in shown


@pytest.mark.parametrize("operation", ["chat", "stream"])
def test_custom_header_values_are_never_repeated(
    client: TestClient, endpoint: EchoingEndpoint, operation: str
) -> None:
    header_value = "synthetic-gateway-header-value"
    model = "gpt-4o"
    store(client, endpoint.url, model, extra_headers={"X-Gateway-Token": header_value})

    shown = failure_text(client, operation, model)

    assert "gateway token" in shown
    assert header_value not in shown


async def test_executor_errors_never_repeat_url_credentials_or_header_values() -> None:
    password = "synthetic-url-password"
    header_value = "synthetic-executor-header"
    url = (
        f"https://gateway:{password}@gateway.example.org/v1/audio/transcriptions"
        "?api-version=2024-02-01&key=query-secret-1"
    )
    sent = host_request_kwargs(
        {"api_base": url, "extra_headers": {"X-Gateway-Token": f"Token {header_value}"}}
    )
    request = httpx.Request("POST", sent["api_base"])
    response = httpx.Response(
        503,
        request=request,
        json={"error": {"message": f"upstream refused {header_value} from {url}"}},
    )

    detail = inference_http_error_detail(
        httpx.HTTPStatusError(
            f"Server error '503' for url '{url}'", request=request, response=response
        )
    )

    assert "503" in detail
    assert "upstream refused" in detail
    assert "api-version=2024-02-01" in detail
    for hidden in (password, header_value, "query-secret-1"):
        assert hidden not in detail


@pytest.mark.parametrize("operation", ["chat", "stream"])
def test_failure_inside_a_stream_never_repeats_the_sent_key(
    client: TestClient, endpoint: EchoingEndpoint, operation: str
) -> None:
    endpoint.fail_in_stream = True
    store(client, endpoint.url, "gpt-4o")

    shown = failure_text(client, operation, "gpt-4o")

    assert endpoint.paths and endpoint.paths[-1].endswith("/responses")
    assert "Invalid key" in shown
    assert SENT_KEY not in shown


@pytest.mark.parametrize("formatter", [JSONFormatter(), TextFormatter()])
def test_logs_never_repeat_a_sent_key(formatter: logging.Formatter) -> None:
    remember_sent_credential(SENT_KEY)
    try:
        raise RuntimeError(f"Invalid key {SENT_KEY} for this account")
    except RuntimeError:
        record = logging.getLogger("cognis.providers.llm").makeRecord(
            "cognis.providers.llm",
            logging.WARNING,
            __file__,
            1,
            "Provider stream failed for %s",
            (SENT_KEY,),
            sys.exc_info(),
            extra={"extra_data": {"detail": f"key={SENT_KEY}"}},
        )

    written = formatter.format(record)

    assert "Invalid key" in written
    assert SENT_KEY not in written


def test_executor_log_lines_never_repeat_a_sent_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    remember_sent_credential(SENT_KEY)

    executor_main._setup_logging("info")
    try:
        raise RuntimeError(f"Invalid key {SENT_KEY}")
    except RuntimeError:
        logging.getLogger("cognis.executor.inference").exception("Discovery failed")

    written = capsys.readouterr().err
    assert "Invalid key" in written
    assert SENT_KEY not in written


def test_a_key_that_matches_a_category_keeps_the_failure_retryable() -> None:
    remember_sent_credential("connection")

    payload = classify_llm_exception(ConnectionError("connection reset by peer"))

    assert payload["category"] == "connection"


def test_a_key_used_as_a_mapping_key_or_a_nested_category_is_redacted() -> None:
    remember_sent_credential(SENT_KEY)
    upstream = {
        "message": "rejected",
        "details": {SENT_KEY: "unknown key", "category": SENT_KEY},
    }

    failure = classify_response_failure(upstream)
    record = logging.getLogger("cognis.providers.llm").makeRecord(
        "cognis.providers.llm",
        logging.WARNING,
        __file__,
        1,
        "Provider rejected the request",
        (),
        None,
        extra={"extra_data": {"upstream": upstream}},
    )

    assert SENT_KEY not in json.dumps(failure)
    assert SENT_KEY not in JSONFormatter().format(record)
    assert SENT_KEY not in TextFormatter().format(record)
    assert "unknown key" in JSONFormatter().format(record)


async def test_a_request_keeps_its_own_key_redacted_while_many_others_are_sent() -> None:
    own = "synthetic-own-request-key"
    others_sent = asyncio.Event()

    async def request() -> str:
        remember_sent_credential(own)
        await others_sent.wait()
        return redact_sent_credentials(f"rejected {own}")

    def other_requests(worker: int) -> None:
        for index in range(500):
            remember_sent_credential(f"synthetic-other-key-{worker}-{index:04d}")

    pending = asyncio.create_task(request())
    await asyncio.sleep(0)
    await asyncio.gather(*(asyncio.to_thread(other_requests, worker) for worker in range(4)))
    others_sent.set()

    assert await pending == "rejected [redacted]"

    # Text written outside any request (an empty context) knows exactly the most recent keys,
    # whichever thread sent them, also after 2,000 registrations from four threads at once.
    await asyncio.to_thread(remember_sent_credential, "synthetic-latest-key")
    others = [f"synthetic-other-key-{w}-{i:04d}" for w in range(4) for i in range(500)]
    elsewhere = contextvars.Context()
    assert elsewhere.run(redact_sent_credentials, "synthetic-latest-key") == "[redacted]"
    recognised = [key for key in others if elsewhere.run(redact_sent_credentials, key) != key]
    assert len(recognised) == 127
    assert elsewhere.run(redact_sent_credentials, own) == own

    # Seven characters are never a key.
    remember_sent_credential("1234567")
    assert redact_sent_credentials("code 1234567") == "code 1234567"


def test_a_key_cut_off_by_shortening_is_still_redacted() -> None:
    long_key = "k" * 40 + "-synthetic"
    remember_sent_credential(long_key)
    remember_sent_credential("1234567890123")
    # The key straddles the 500 characters an error message keeps.
    text = "x" * 480 + long_key + " was rejected"

    payload = classify_llm_exception(RuntimeError(text))
    failure = classify_response_failure({"message": text})
    numeric = classify_response_failure({"message": "bad param", "param": 1234567890123})

    assert "k" * 10 not in str(payload)
    assert "k" * 10 not in str(failure)
    assert "1234567890123" not in str(numeric)


async def test_executor_errors_never_repeat_the_sent_key(endpoint: EchoingEndpoint) -> None:
    runner = ExecutorRunner(ExecutorConfig(executor_id="synthetic-executor"))
    runner._inference_handler = InferenceHandler()
    frames: list[str] = []

    async def send(ws: Any, payload: str, **kwargs: Any) -> None:
        frames.append(payload)

    runner._send_ws = send  # type: ignore[method-assign]
    connection = {"api_key": SENT_KEY, "api_base": f"{endpoint.url}/v1"}

    await runner._handle_llm_image_generate(
        None,
        "image-1",
        {"prompt": "a lighthouse", "model": "openai/gpt-image-1", "request_kwargs": connection},
    )
    await runner._handle_llm_discover_models(
        None,
        "models-1",
        {"preset": "openai_compatible", "base_url": f"{endpoint.url}/v1", "api_key": SENT_KEY},
    )

    assert len(frames) == 2
    assert all('"error"' in frame for frame in frames)
    assert not [frame for frame in frames if SENT_KEY in frame]


def test_shared_executor_provider_leaves_references_to_the_executor(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SYNTHETIC_ENDPOINT", "https://controller.example.org/v1")

    async def resolve(owner: str) -> dict[str, Any]:
        provider = LLMProvider(
            provider_id="remote",
            display_name="Remote",
            location="executor",
            backend="litellm",
            owner_email=owner,
            config={
                "preset": "openai_compatible",
                "base_url": "os.environ/SYNTHETIC_ENDPOINT",
                "executor_id": "remote-host",
                "auth_config": {"mode": "env", "env_var": "SYNTHETIC_KEY"},
            },
            status="active",
        )
        return await client.app.state.providers.llm._resolve_provider_kwargs(provider)

    sent = client.portal.call(resolve, SYSTEM_USER_EMAIL)

    assert sent["api_base"] == "os.environ/SYNTHETIC_ENDPOINT"
    assert "controller.example.org" not in json.dumps(sent)
    assert sorted(sent[ENVIRONMENT_REFERENCES_KEY]) == ["api_base", "base_url"]
    with pytest.raises(ProviderCredentialError):
        client.portal.call(resolve, OWNER)


def test_shared_harness_provider_gets_its_references_resolved(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A harness session takes its endpoint and key as given; its executor resolves nothing.
    monkeypatch.setenv("SYNTHETIC_ENDPOINT", "https://proxy.example.org")
    monkeypatch.setenv("SYNTHETIC_KEY", "synthetic-harness-key")
    provider = LLMProvider(
        provider_id="harness",
        display_name="Harness",
        location="executor",
        backend="litellm",
        owner_email=SYSTEM_USER_EMAIL,
        config={
            "preset": "claude_code",
            "credential_kind": "api_key",
            "base_url": "os.environ/SYNTHETIC_ENDPOINT",
            "executor_id": "remote-host",
            "auth_config": {"mode": "env", "env_var": "SYNTHETIC_KEY"},
        },
        status="active",
    )

    sent = client.portal.call(client.app.state.providers.llm._resolve_provider_kwargs, provider)

    assert sent["api_base"] == "https://proxy.example.org"
    assert sent["api_key"] == "synthetic-harness-key"
    assert ENVIRONMENT_REFERENCES_KEY not in sent


async def test_executor_resolves_marked_references_from_its_own_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SYNTHETIC_ENDPOINT", "https://executor.example.org/v1")
    monkeypatch.setenv("SYNTHETIC_TITLE", "executor-only")
    seen: list[dict[str, Any]] = []

    async def speak(**kwargs: Any) -> TextToSpeechResult:
        seen.append(kwargs["request_kwargs"])
        return TextToSpeechResult(
            audio_bytes=b"", content_type="audio/mpeg", model="tts-1", voice="alloy"
        )

    monkeypatch.setattr("cognis.executor.inference.run_synthesize_local", speak)
    handler = InferenceHandler()
    request = {
        "api_key": "own-key-value",
        "api_base": "os.environ/SYNTHETIC_ENDPOINT",
        # Not marked: the controller did not hand this one to the executor.
        "user": "os.environ/SYNTHETIC_TITLE",
    }

    await handler.synthesize(
        text="hello",
        voice="alloy",
        model="tts-1",
        request_kwargs={**request, ENVIRONMENT_REFERENCES_KEY: ["api_base"]},
    )
    await handler.synthesize(text="hello", voice="alloy", model="tts-1", request_kwargs=request)

    assert seen[0]["api_base"] == "https://executor.example.org/v1"
    assert seen[0]["user"] == "os.environ/SYNTHETIC_TITLE"
    assert ENVIRONMENT_REFERENCES_KEY not in seen[0]
    assert seen[1]["api_base"] == "os.environ/SYNTHETIC_ENDPOINT"
