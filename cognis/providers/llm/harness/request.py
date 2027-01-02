"""Map one Cognis inference request to what a harness session takes (spec 17).

Pure functions: no I/O and no session state.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from cognis import json_codec as json
from cognis.providers.llm.errors import LLMStreamProviderError, MidStreamErrorCategory
from cognis.providers.llm.harness.dialect import ToolDialect
from cognis.providers.llm.harness_contracts import (
    HarnessBlock,
    HarnessConfig,
    HarnessImageBlock,
    HarnessMessage,
    HarnessTextBlock,
    HarnessToolCall,
)
from cognis.providers.llm.recovery import IncompatibleCandidate

# Key of a message that carries the response ID of its harness session.
RESPONSE_ID_KEY = "harness_response_id"
AFTER_COMPACTION_CHARS = 200_000

_CONTROLLER_ROLES = frozenset({"system", "developer"})
_DATA_URL = re.compile(r"data:([^;,]+);base64,(.*)", re.DOTALL)
_SKILL_ID = re.compile(r"\A<loaded_skill>\n<skill_id>(.*?)</skill_id>")
_JSON_OBJECT_RULE = "Answer with one JSON object and nothing else."
_RESPONSE_FORMATS = frozenset({"text", "json_object", "json_schema"})


class HarnessOptionUnsupported(LLMStreamProviderError, IncompatibleCandidate):  # noqa: N818
    """The request has an option a harness cannot honour, so a route skips the target."""

    def __init__(self, option: str) -> None:
        self.option = option
        super().__init__(
            message := f"The model does not support {option}",
            payload={
                "category": MidStreamErrorCategory.INVALID_REQUEST.value,
                "code": "unsupported_option",
                "message": message,
                "param": option,
            },
        )


def check_harness_options(
    messages: Sequence[Mapping[str, Any]], options: Mapping[str, Any]
) -> None:
    """Reject what a harness cannot honour, before anything is dispatched."""

    if options.get("tool_choice") not in (None, "auto", "none"):
        raise HarnessOptionUnsupported("tool_choice")
    if options.get("stop"):
        raise HarnessOptionUnsupported("stop")
    if options.get("parallel_tool_calls") is False:
        raise HarnessOptionUnsupported("parallel_tool_calls: false")
    if any(tool.get("type") != "function" for tool in options.get("tools") or ()):
        raise HarnessOptionUnsupported("tools that are not functions")
    answer_format = (options.get("response_format") or {}).get("type", "text")
    if answer_format not in _RESPONSE_FORMATS:
        raise HarnessOptionUnsupported(f"response_format {answer_format!r}")
    for message in messages:
        content = message.get("content")
        for part in content if isinstance(content, list) else ():
            if part.get("type") in {"input_audio", "audio"}:
                raise HarnessOptionUnsupported("audio input")
            if part.get("type") in {"file", "input_file", "document"}:
                raise HarnessOptionUnsupported("file input")


def harness_config(
    messages: Sequence[Mapping[str, Any]],
    options: Mapping[str, Any],
    *,
    model: str,
    effort: str | None,
    context_window: int | None,
    dialect: ToolDialect,
    prompt_cache_ttl: Literal["5m", "1h"] | None = None,
) -> HarnessConfig:
    """Return what is fixed for the harness process."""

    system_prompt = _text(messages[0].get("content")) if has_system_prompt(messages) else ""
    output_schema = None
    response_format = options.get("response_format") or {}
    if response_format.get("type") == "json_object":
        system_prompt = f"{system_prompt}\n\n{_JSON_OBJECT_RULE}".lstrip()
    elif response_format.get("type") == "json_schema":
        output_schema = response_format["json_schema"].get("schema") or {"type": "object"}
    tools = [] if options.get("tool_choice") == "none" else options.get("tools") or []
    return HarnessConfig(
        model=model,
        effort=effort,
        system_prompt=system_prompt,
        tools=dialect.definitions(tools),
        context_window=context_window,
        base_url=options.get("api_base"),
        max_output_tokens=options.get("max_completion_tokens") or options.get("max_tokens"),
        output_schema=output_schema,
        prompt_cache_ttl=prompt_cache_ttl,
    )


def config_fingerprint(config: HarnessConfig) -> str:
    """Digest of what a transcript's thinking is bound to: model, system prompt and tools.

    An output schema is a tool of the harness. Effort and limits are not part of it.
    """

    bound = {
        "model": config.model,
        "system_prompt": config.system_prompt,
        "tools": [tool.model_dump(mode="json") for tool in config.tools],
        "output_schema": config.output_schema,
    }
    return hashlib.sha256(json.dumps(bound, sort_keys=True).encode()).hexdigest()


def has_system_prompt(messages: Sequence[Mapping[str, Any]]) -> bool:
    """Return whether the first message is the system prompt."""

    return bool(messages) and messages[0].get("role") in _CONTROLLER_ROLES


def delta_start(messages: Sequence[Mapping[str, Any]], anchor: str | None) -> int | None:
    """Return the index after the last message of ``anchor``; ``None`` if it has none.

    Without an anchor the delta is everything after the system prompt.
    """

    if anchor is None:
        return int(has_system_prompt(messages))
    return next(
        (
            index + 1
            for index in range(len(messages) - 1, -1, -1)
            if messages[index].get(RESPONSE_ID_KEY) == anchor
        ),
        None,
    )


def harness_messages(
    messages: Sequence[Mapping[str, Any]], dialect: ToolDialect
) -> list[HarnessMessage]:
    """Return transcript messages in the harness's terms. Thinking never goes along."""

    mapped = []
    for message in messages:
        role = message["role"]
        content = _blocks(message.get("content"))
        if role == "tool":
            mapped.append(
                HarnessMessage(
                    role="tool",
                    content=content,
                    tool_call_id=message["tool_call_id"],
                    is_error=bool(message.get("_tool_is_error")),
                )
            )
            continue
        calls = [_call(call, dialect) for call in message.get("tool_calls") or ()]
        if content or calls:
            mapped.append(
                HarnessMessage(
                    role="notice" if role in _CONTROLLER_ROLES else role,
                    content=content,
                    tool_calls=calls,
                )
            )
    return mapped


def after_compaction_notices(messages: Sequence[Mapping[str, Any]]) -> list[HarnessMessage]:
    """Return the controller state for after a compaction, within the size limit.

    Everything but skills always fits. Then the newest skills go in; the model is told
    to load the others again.
    """

    texts = [_text(message.get("content")) for message in messages]
    skills = {
        index: match[1] for index, text in enumerate(texts) if (match := _SKILL_ID.match(text))
    }
    hints = {
        index: (
            f"The skill {skill_id} was loaded earlier, but its instructions are no longer in "
            "your context. Load it again with skill_load before you rely on it."
        )
        for index, skill_id in skills.items()
    }
    room = AFTER_COMPACTION_CHARS - sum(
        len(hints.get(index, text)) for index, text in enumerate(texts)
    )
    for index in sorted(skills, reverse=True):
        room -= len(texts[index]) - len(hints[index])
        if room < 0:
            for dropped in (position for position in skills if position <= index):
                texts[dropped] = hints[dropped]
            break
    return [
        HarnessMessage(role="notice", content=[HarnessTextBlock(text=text)])
        for text in texts
        if text
    ]


def leading_system_prompt(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Join the leading system and developer messages of a ``/v1`` client into one.

    They are the client's system prompt; later ones stay where they are and become
    notices.
    """

    count = 0
    while count < len(messages) and messages[count].get("role") in _CONTROLLER_ROLES:
        count += 1
    rest = [dict(message) for message in messages[count:]]
    if count == 0:
        return rest
    texts = [_text(message.get("content")) for message in messages[:count]]
    return [{"role": "system", "content": "\n\n".join(text for text in texts if text)}, *rest]


def last_answer(messages: Sequence[Mapping[str, Any]]) -> int | None:
    """Return the index of the last assistant message, the answer a request continues."""

    return next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if messages[index].get("role") == "assistant"
        ),
        None,
    )


def history_fingerprint(messages: Sequence[Mapping[str, Any]]) -> str:
    """Digest of messages as a ``/v1`` client sends them back.

    Roles, text, images, tool calls with their IDs and arguments, and tool results.
    Whitespace around text, the encoding of arguments and reasoning do not count:
    clients differ in what they keep of them.
    """

    normal = [_normal_message(message) for message in messages]
    return hashlib.sha256(json.dumps(normal, sort_keys=True).encode()).hexdigest()


def _normal_message(message: Mapping[str, Any]) -> dict[str, Any]:
    normal: dict[str, Any] = {
        "role": message.get("role"),
        "content": _normal_content(message.get("content")),
    }
    if message.get("role") == "tool":
        normal["tool_call_id"] = message.get("tool_call_id")
    if calls := message.get("tool_calls"):
        normal["tool_calls"] = [
            {
                "id": call.get("id"),
                "name": call["function"]["name"],
                "arguments": _normal_arguments(call["function"].get("arguments")),
            }
            for call in calls
        ]
    return normal


def _normal_content(content: Any) -> list[Any]:
    parts = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
    normal: list[Any] = []
    for part in parts:
        kind = part.get("type")
        if kind == "text":
            normal.append(part.get("text") or "")
        elif kind == "image_url":
            image = part["image_url"]
            normal.append({"image": image["url"] if isinstance(image, Mapping) else image})
        elif kind not in {"thinking", "redacted_thinking"}:
            normal.append(dict(part))
    # Adjacent text parts count as one text.
    joined: list[Any] = []
    for item in normal:
        if isinstance(item, str) and joined and isinstance(joined[-1], str):
            joined[-1] += item
        else:
            joined.append(item)
    stripped = [item.strip() if isinstance(item, str) else item for item in joined]
    return [item for item in stripped if item != ""]


def _normal_arguments(raw: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw or "{}")
    except ValueError:
        return raw


def _call(call: Mapping[str, Any], dialect: ToolDialect) -> HarnessToolCall:
    function = call["function"]
    raw = function.get("arguments") or "{}"
    try:
        arguments = json.loads(raw)
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        # A recorded call the model wrote with broken arguments; its result says so.
        arguments = {"arguments": raw}
    name, arguments = dialect.call(function["name"], arguments)
    return HarnessToolCall(id=call["id"], name=name, arguments=arguments)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n\n".join(part["text"] for part in content or () if part.get("type") == "text")


def _blocks(content: Any) -> list[HarnessBlock]:
    if isinstance(content, str):
        return [HarnessTextBlock(text=content)] if content else []
    blocks: list[HarnessBlock] = []
    for part in content or ():
        kind = part.get("type")
        if kind == "text":
            if part["text"]:
                blocks.append(HarnessTextBlock(text=part["text"]))
        elif kind == "image_url":
            image = part["image_url"]
            match = _DATA_URL.match(image["url"] if isinstance(image, Mapping) else image)
            if match is None:
                raise HarnessOptionUnsupported("image URLs")
            blocks.append(HarnessImageBlock(media_type=match[1], data_base64=match[2]))
        elif kind not in {"thinking", "redacted_thinking"}:
            raise HarnessOptionUnsupported(f"{kind} content")
    return blocks
