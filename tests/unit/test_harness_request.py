"""What a harness gets of a Cognis request, and how its tool calls come back."""

from __future__ import annotations

import json
from typing import Any

import pytest

from cognis.providers.llm.harness.dialect import ToolCallStream, ToolDialect, ToolNameCollision
from cognis.providers.llm.harness.request import after_compaction_notices, harness_messages
from cognis.providers.llm.harness_contracts import HarnessKind

CLAUDE = ToolDialect.of(HarnessKind.CLAUDE_CODE)


def function(name: str, *arguments: str, required: tuple[str, ...] = ()) -> dict[str, Any]:
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {argument: {"type": "string"} for argument in arguments},
    }
    if required:
        parameters["required"] = list(required)
    return {"type": "function", "function": {"name": name, "parameters": parameters}}


def test_claude_code_gets_its_own_tool_names_and_arguments() -> None:
    tools = [
        function("bash", "command", "workdir"),
        function("grep", "pattern", "include", required=("pattern", "include")),
        function("memory_search", "query"),
    ]
    bash, grep, memory = CLAUDE.definitions(tools)
    assert (bash.name, list(bash.input_schema["properties"])) == ("Bash", ["command", "workdir"])
    assert (grep.name, list(grep.input_schema["properties"])) == ("Grep", ["pattern", "glob"])
    assert grep.input_schema["required"] == ["pattern", "glob"]
    assert memory.name == "memory_search"
    codex = ToolDialect.of(HarnessKind.CODEX).definitions(tools)
    assert [tool.name for tool in codex] == ["bash", "grep", "memory_search"]
    # The caller's schemas stay as they were.
    assert tools[1] == function("grep", "pattern", "include", required=("pattern", "include"))


def test_two_tools_with_one_name_are_refused() -> None:
    with pytest.raises(ToolNameCollision, match="Bash"):
        CLAUDE.definitions([function("bash"), function("Bash")])


def part(index: int, arguments: str, name: str | None = None) -> dict[str, Any]:
    call: dict[str, Any] = {"index": index, "function": {"arguments": arguments}}
    if name:
        call |= {"id": f"call-{index}"}
        call["function"]["name"] = name
    return call


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"-i": True, "case_insensitive": False}, {"case_insensitive": True}),
        ({"case_insensitive": False, "-i": True}, {"case_insensitive": True}),
        ({"case_insensitive": False}, {"case_insensitive": False}),
    ],
)
def test_the_offered_name_of_an_argument_wins(
    arguments: dict[str, Any], expected: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    stream = ToolCallStream(CLAUDE, {"grep"})
    stream.feed([part(0, json.dumps({"pattern": "x", **arguments}), "Grep")])
    (whole,) = stream.finish()
    assert json.loads(whole["function"]["arguments"]) == {"pattern": "x", **expected}
    assert ("two values" in caplog.text) == (len(arguments) == 2)


def test_calls_stream_unless_their_arguments_have_other_names() -> None:
    stream = ToolCallStream(CLAUDE, {"bash", "grep"})

    assert stream.feed([part(0, "", "Bash")]) == [
        {"index": 0, "id": "call-0", "function": {"name": "bash", "arguments": ""}}
    ]
    assert stream.feed([part(0, '{"comm')]) == [part(0, '{"comm')]
    # The name comes at once, the arguments only when they can be translated.
    assert stream.feed([part(1, "", "Grep")]) == [
        {"index": 1, "id": "call-1", "function": {"name": "grep"}}
    ]
    assert stream.feed([part(1, '{"glob": "*.py", ')]) == []
    assert stream.feed([part(1, '"-i": true}')]) == []
    assert stream.feed([part(2, '{"glob', "Grep")]) == [
        {"index": 2, "id": "call-2", "function": {"name": "grep"}}
    ]
    whole, broken = stream.finish()
    assert whole["index"] == 1
    assert whole["function"]["arguments"].replace(" ", "") == (
        '{"include":"*.py","case_insensitive":true}'
    )
    assert broken == {"index": 2, "function": {"arguments": '{"glob'}}
    assert stream.finish() == []


def test_history_of_another_provider_is_translated_without_its_thinking() -> None:
    messages = harness_messages(
        [
            {"role": "system", "content": "summary"},
            {"role": "user", "content": [{"type": "text", "text": "find it"}]},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "secret", "signature": "s"},
                    {"type": "text", "text": "looking"},
                ],
                "reasoning_content": "secret",
                "provider_specific_fields": {"thinking_blocks": ["secret"]},
                "tool_calls": [
                    {
                        "id": "c1",
                        "function": {"name": "grep", "arguments": '{"include": "*.py"}'},
                    },
                    {"id": "c2", "function": {"name": "bash", "arguments": '{"comm'}},
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": ""},
            {"role": "tool", "tool_call_id": "c2", "content": "invalid", "_tool_is_error": True},
            {"role": "assistant", "content": ""},
        ],
        CLAUDE,
    )
    assert [message.model_dump(exclude_defaults=True) for message in messages] == [
        {"role": "notice", "content": [{"text": "summary"}]},
        {"role": "user", "content": [{"text": "find it"}]},
        {
            "role": "assistant",
            "content": [{"text": "looking"}],
            "tool_calls": [
                {"id": "c1", "name": "Grep", "arguments": {"glob": "*.py"}},
                {"id": "c2", "name": "Bash", "arguments": {"arguments": '{"comm'}},
            ],
        },
        {"role": "tool", "tool_call_id": "c1"},
        {
            "role": "tool",
            "content": [{"text": "invalid"}],
            "tool_call_id": "c2",
            "is_error": True,
        },
    ]


def test_state_for_a_compaction_keeps_policy_and_the_newest_skills() -> None:
    def skill(name: str, size: int) -> dict[str, str]:
        body = f"<loaded_skill>\n<skill_id>{name}</skill_id>\n{'x' * size}</loaded_skill>"
        return {"role": "system", "content": body}

    texts = [
        message.content[0].text  # type: ignore[union-attr]
        for message in after_compaction_notices(
            [
                {"role": "system", "content": "policy" + "p" * 50_000},
                skill("old", 1_000),
                skill("middle", 90_000),
                skill("new", 80_000),
                {"role": "system", "content": "todos"},
            ]
        )
    ]
    assert sum(map(len, texts)) <= 200_000
    assert texts[0].startswith("policy") and texts[4] == "todos"
    assert texts[3].startswith("<loaded_skill>")
    # An older skill does not come back in place of a newer one.
    for name, text in zip(("old", "middle"), texts[1:3], strict=True):
        assert "loaded_skill" not in text and name in text and "skill_load" in text
