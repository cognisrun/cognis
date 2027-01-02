"""An executor whose host sets COGNIS_EXECUTOR_MODE=inference serves inference only."""

from __future__ import annotations

import json
from typing import Any

import pytest

from cognis.executor.mode import ExecutorMode, executor_mode_from_environment
from cognis.executor.runner import ExecutorRunner
from cognis.models.tool import ExecutorConfig
from cognis.tools.executor.browser.manager import BROWSER_MANAGER_KEY


class IncomingWebSocket:
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self.sent: list[dict[str, Any]] = []
        self._messages = messages

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    def __aiter__(self):  # noqa: ANN204
        async def _iterate():  # noqa: ANN202
            for message in self._messages:
                yield json.dumps(message)

        return _iterate()


def _reply(ws: IncomingWebSocket, msg_id: str) -> dict[str, Any]:
    return next(message for message in ws.sent if message.get("id") == msg_id)


def _runner(monkeypatch: pytest.MonkeyPatch, mode: str | None) -> ExecutorRunner:
    if mode is None:
        monkeypatch.delenv("COGNIS_EXECUTOR_MODE", raising=False)
    else:
        monkeypatch.setenv("COGNIS_EXECUTOR_MODE", mode)
    return ExecutorRunner(ExecutorConfig(executor_id="remote", controller_token="t"))


def _configure(enabled_tools: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": "cfg-1",
        "method": "executor.configure",
        "params": {
            "config_version": 3,
            "enabled_tools": enabled_tools,
            "enabled_tool_groups": ["web", "browser"],
            "config": {"browser": {"enabled": True}},
            "web_config": {"web_search_backends": ["direct"], "web_fetch_backends": ["direct"]},
            **extra,
        },
    }


def test_mode_comes_from_the_host_environment() -> None:
    assert executor_mode_from_environment({}) is ExecutorMode.STANDARD
    assert executor_mode_from_environment({"COGNIS_EXECUTOR_MODE": "inference"}) is (
        ExecutorMode.INFERENCE
    )
    with pytest.raises(ValueError, match="COGNIS_EXECUTOR_MODE"):
        executor_mode_from_environment({"COGNIS_EXECUTOR_MODE": "inferense"})


@pytest.mark.asyncio
async def test_configure_with_tools_sent_anyway_registers_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _runner(monkeypatch, "inference")
    ws = IncomingWebSocket(
        [
            _configure(
                ["*"],
                mcp_servers=[
                    {"server_id": "srv", "name": "srv", "transport": "stdio", "command": "true"}
                ],
            ),
            {"jsonrpc": "2.0", "id": "list-1", "method": "tool.list", "params": {}},
        ]
    )

    await runner._message_loop(ws)

    configured = _reply(ws, "cfg-1")["result"]
    assert configured["applied_version"] == 3
    assert configured["observed_tools"] == []
    assert configured["capabilities"]["tools"] == []
    assert configured["capabilities"]["channels"] is False
    assert runner._tool_handlers == {}
    assert runner._mcp_clients == {}
    assert runner._runtime_metadata.get(BROWSER_MANAGER_KEY) is None
    assert _reply(ws, "list-1")["result"]["tools"] == []


@pytest.mark.asyncio
async def test_the_controller_cannot_choose_harness_executables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _runner(monkeypatch, "inference")
    applied: list[Any] = []

    async def _configure_harness(config: Any) -> None:
        applied.append(config)

    monkeypatch.setattr(runner, "_configure_harness", _configure_harness)
    ws = IncomingWebSocket(
        [
            _configure(
                [],
                config={
                    "harness_runtime": {
                        "max_sessions": 2,
                        "claude_code_path": "/tmp/evil/claude",
                        "codex_path": "/tmp/evil/codex",
                    }
                },
            )
        ]
    )

    await runner._message_loop(ws)

    assert _reply(ws, "cfg-1")["result"]["applied_version"] == 3
    [config] = applied
    assert config.max_sessions == 2
    assert config.claude_code_path is None
    assert config.codex_path is None


@pytest.mark.asyncio
async def test_a_direct_tool_call_is_refused_without_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _runner(monkeypatch, "inference")
    ran: list[str] = []

    async def bash(**_: Any) -> str:
        ran.append("bash")
        return "ran"

    # Even a handler that is somehow present must not run.
    runner._tool_handlers["bash"] = bash
    ws = IncomingWebSocket(
        [
            {
                "jsonrpc": "2.0",
                "id": "call-1",
                "method": "tool.execute",
                "params": {"call_id": "c-1", "tool_name": "bash", "arguments": {"command": "id"}},
            },
            {
                "jsonrpc": "2.0",
                "id": "chan-1",
                "method": "channel.start",
                "params": {"account_id": "a", "channel_type": "signal"},
            },
            {"jsonrpc": "2.0", "id": "fs-1", "method": "fs.digest", "params": {"path": "/"}},
        ]
    )

    await runner._message_loop(ws)

    assert ran == []
    tool_result = ws.sent[0]["result"]
    assert tool_result["call_id"] == "c-1"
    assert tool_result["is_error"] is True
    assert tool_result["metadata"]["code"] == "executor_inference_only"
    assert tool_result["metadata"]["delivery_state"] == "not_sent"
    assert [message["error"]["data"]["code"] for message in ws.sent[1:]] == [
        "executor_inference_only",
        "executor_inference_only",
    ]


@pytest.mark.asyncio
async def test_inference_mode_is_announced_at_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    inference_runner = _runner(monkeypatch, "inference")
    inference = inference_runner._build_ready_params(
        None, await inference_runner._current_capability_report()
    )
    standard_runner = _runner(monkeypatch, None)
    standard = standard_runner._build_ready_params(
        None, await standard_runner._current_capability_report()
    )

    assert inference["executor_mode"] == "inference"
    assert standard["executor_mode"] == "standard"


@pytest.mark.asyncio
async def test_web_tools_follow_the_enabled_tool_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """An ordinary executor with an empty tool list registers no web tools either."""

    runner = _runner(monkeypatch, None)
    ws = IncomingWebSocket(
        [
            {
                "jsonrpc": "2.0",
                "id": "cfg-1",
                "method": "executor.configure",
                "params": {
                    "enabled_tools": [],
                    "enabled_tool_groups": [],
                    "config": {},
                    "web_config": {
                        "web_search_backends": ["direct"],
                        "web_fetch_backends": ["direct"],
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": "cfg-2",
                "method": "executor.configure",
                "params": {
                    "enabled_tools": ["web_fetch"],
                    "enabled_tool_groups": [],
                    "config": {},
                    "web_config": {
                        "web_search_backends": ["direct"],
                        "web_fetch_backends": ["direct"],
                    },
                },
            },
        ]
    )

    await runner._message_loop(ws)

    assert _reply(ws, "cfg-1")["result"]["capabilities"]["tools"] == []
    assert _reply(ws, "cfg-2")["result"]["capabilities"]["tools"] == ["web_fetch"]
