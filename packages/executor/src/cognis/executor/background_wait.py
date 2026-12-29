"""Background mode for MCP tools that only wait for an event.

Such a tool returns at its own server-side timeout, usually with an empty result.
In the background the executor repeats the call until something arrives or the
overall limit ends, so the conversation is resumed once, with the event.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from cognis import json_codec as json
from cognis.models.tool import (
    ToolDefinition,
    ToolResult,
    tool_input_schema,
    tool_with_input_schema,
)

BACKGROUND_ARGUMENT = "run_in_background"
BACKGROUND_TIMEOUT_ARGUMENT = "background_timeout_seconds"
DEFAULT_BACKGROUND_WAIT_SECONDS = 3600
MAX_BACKGROUND_WAIT_SECONDS = 86_400

_DEFAULT_MAX_CALL_SECONDS = 300
# The server must answer before the MCP client gives the call up.
_CLIENT_TIMEOUT_MARGIN_SECONDS = 5
# An empty result that returns sooner did not wait, so repeating it would spin.
_MIN_WAITED_SECONDS = 5.0
# Together about a minute, enough for a restart of the server or a reconfigure.
_MAX_CONSECUTIVE_FAILURES = 7
_RETRY_DELAY_SECONDS = 10.0
# How long after the overall limit the last answer may still arrive.
_LAST_ANSWER_GRACE_SECONDS = 5.0

_WORD_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")
_TIMEOUT_PARAMETER_RE = re.compile(r"(?:timeout|wait)(?:in)?(?:(ms|milliseconds)|secs?|seconds)$")

_BACKGROUND_PROPERTIES: dict[str, dict[str, Any]] = {
    BACKGROUND_ARGUMENT: {
        "type": "boolean",
        "description": (
            "Wait in the background and return at once. The conversation is resumed with the "
            "result when something arrives, so end the turn instead of calling this tool "
            "repeatedly."
        ),
    },
    BACKGROUND_TIMEOUT_ARGUMENT: {
        "type": "integer",
        "minimum": 1,
        "maximum": MAX_BACKGROUND_WAIT_SECONDS,
        "description": (
            "With run_in_background, how long to wait in total before resuming without a "
            f"result (default {DEFAULT_BACKGROUND_WAIT_SECONDS})."
        ),
    },
}


@dataclass(frozen=True, slots=True)
class WaitParameter:
    """The tool's own timeout parameter and the longest single wait it allows."""

    name: str
    units_per_second: int
    max_seconds: int


def _wait_parameter(tool: ToolDefinition) -> WaitParameter | None:
    raw_name = tool.source.raw_tool_name or tool.name
    if tool.annotations.get("readOnlyHint") is not True or "wait" not in {
        word.lower() for word in _WORD_RE.findall(raw_name)
    }:
        return None
    properties = tool_input_schema(tool).get("properties")
    if not isinstance(properties, dict):
        return None
    for name, schema in properties.items():
        match = _TIMEOUT_PARAMETER_RE.search(re.sub(r"[^a-z]", "", name.lower()))
        if match is None or name in _BACKGROUND_PROPERTIES or not isinstance(schema, dict):
            continue
        units = 1000 if match.group(1) else 1
        maximum = schema.get("maximum")
        limit = (
            maximum / units
            if isinstance(maximum, int | float) and maximum > 0
            else _DEFAULT_MAX_CALL_SECONDS
        )
        limit = min(limit, tool.timeout_seconds - _CLIENT_TIMEOUT_MARGIN_SECONDS)
        return WaitParameter(name, units, max(1, math.floor(limit)))
    return None


def with_background_wait(tool: ToolDefinition) -> ToolDefinition:
    """Offer background mode on a read-only waiting tool; return other tools unchanged."""

    schema = tool_input_schema(tool)
    if _wait_parameter(tool) is None or _BACKGROUND_PROPERTIES.keys() & schema["properties"].keys():
        return tool
    return tool_with_input_schema(
        tool, {**schema, "properties": {**schema["properties"], **_BACKGROUND_PROPERTIES}}
    )


def background_wait_parameter(tool: ToolDefinition) -> WaitParameter | None:
    """Return the wait parameter of a tool that :func:`with_background_wait` extended."""

    properties = tool_input_schema(tool).get("properties")
    if (
        not isinstance(properties, dict)
        or properties.get(BACKGROUND_ARGUMENT) != _BACKGROUND_PROPERTIES[BACKGROUND_ARGUMENT]
    ):
        return None
    return _wait_parameter(tool)


def without_background_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """Drop the arguments that belong to Cognis, not to the MCP server."""

    return {key: value for key, value in arguments.items() if key not in _BACKGROUND_PROPERTIES}


def background_timeout_seconds(arguments: dict[str, Any]) -> int:
    """Return the requested overall limit; raise ``ValueError`` when it is not usable."""

    value = arguments.get(BACKGROUND_TIMEOUT_ARGUMENT)
    if value is None:
        return DEFAULT_BACKGROUND_WAIT_SECONDS
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 1 <= value <= MAX_BACKGROUND_WAIT_SECONDS
    ):
        raise ValueError(
            f"{BACKGROUND_TIMEOUT_ARGUMENT} must be an integer from 1 to "
            f"{MAX_BACKGROUND_WAIT_SECONDS}"
        )
    return value


def _is_empty(value: Any) -> bool:
    if isinstance(value, dict):
        # Flags and counters such as "timed_out" say nothing arrived; they are not an event.
        contents = [item for item in value.values() if not isinstance(item, bool | int | float)]
        return all(_is_empty(item) for item in contents) and bool(contents or not value)
    return value is None or value in ("", [])


def is_empty_wait_result(result: ToolResult) -> bool:
    """Whether a waiting tool returned at its timeout without an event."""

    if result.is_error or result.attachments:
        return False
    if result.structured_content is not None:
        return _is_empty(result.structured_content)
    text = result.output.strip()
    try:
        return not text or _is_empty(json.loads(text))
    except ValueError:
        return False


async def run_background_wait(
    parameter: WaitParameter,
    arguments: dict[str, Any],
    call: Callable[[dict[str, Any]], Awaitable[ToolResult]],
    *,
    timeout_seconds: float,
) -> ToolResult:
    """Repeat ``call`` until it returns an event, fails, or the overall limit ends.

    ``call`` marks a failure that another attempt can fix with ``retryable`` metadata, for
    example a connection that was replaced during the wait. An event that arrives between
    two calls is not reported by the server.
    """

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    failures = 0
    last_failure: ToolResult | None = None
    try:
        # A server can ignore the timeout it is given.
        async with asyncio.timeout_at(deadline + _LAST_ANSWER_GRACE_SECONDS) as limit:
            while (remaining := deadline - loop.time()) > 0:
                seconds = max(1, min(parameter.max_seconds, math.ceil(remaining)))
                started = loop.time()
                result = await call(
                    {**arguments, parameter.name: seconds * parameter.units_per_second}
                )
                waited = loop.time() - started >= min(_MIN_WAITED_SECONDS, seconds / 2)
                if waited:
                    failures = 0
                if result.is_error and (result.metadata or {}).get("retryable") is True:
                    last_failure = result
                    failures += 1
                    if failures >= _MAX_CONSECUTIVE_FAILURES:
                        return result
                    await asyncio.sleep(max(0.0, min(_RETRY_DELAY_SECONDS, deadline - loop.time())))
                    continue
                if not waited or not is_empty_wait_result(result):
                    return result
                last_failure = None
    except TimeoutError:
        if not limit.expired():
            raise
    return last_failure or ToolResult(output=f"Nothing arrived within {timeout_seconds:g} seconds.")
