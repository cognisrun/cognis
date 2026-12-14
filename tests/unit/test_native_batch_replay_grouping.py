"""Cold replay must regroup one native provider response like the live tool loop."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from cognis.core.context import events_to_messages
from cognis.core.context_projection import projection_decisions_from_diff
from cognis.providers.llm.responses_bridge import messages_to_responses_input

CALLS = [
    ("call_search", "search_tools", {"query": "calendar"}),
    ("call_bash", "bash", {"command": "ls", "timeout": 5}),
    ("call_read", "read", {"file_path": "/x"}),
]
NATIVE_ITEMS = [
    {"type": "reasoning", "id": "rs_1", "encrypted_content": "signed", "summary": []},
    *(
        {
            "type": "function_call",
            "id": f"fc_{call_id}",
            "call_id": call_id,
            "name": name,
            "arguments": json.dumps(arguments, separators=(",", ":")),
        }
        for call_id, name, arguments in CALLS
    ),
]


def _recorded_events(*, with_content: bool, batch_replay: bool = True) -> list[dict]:
    """Events in sequential-execution order: each call is followed by its result."""

    events: list[dict] = [{"type": "user_message", "data": {"content": "go"}}]
    if with_content:
        events.append(
            {
                "type": "assistant_message",
                "data": {
                    "content": "Checking.",
                    "responses_output_items": NATIVE_ITEMS,
                    **({"native_batch_replay_version": 1} if batch_replay else {}),
                },
            }
        )
    for index, (call_id, name, arguments) in enumerate(CALLS):
        data = {"call_id": call_id, "name": name, "arguments": arguments, "turn_id": "turn_1"}
        if index == 0 and batch_replay and not with_content:
            data["native_batch_replay_version"] = 1
        if index == 0 and not with_content:
            data["responses_output_items"] = NATIVE_ITEMS
        elif index > 0:
            # A spaced chat-shaped copy must not replace native provider bytes.
            data["provider_arguments_json"] = json.dumps(arguments)
        events.append({"type": "tool_call", "data": data})
        events.append({"type": "evaluation", "data": {"call_id": "audit", "decision": "approve"}})
        events.append(
            {"type": "tool_result", "data": {"call_id": call_id, "name": name, "result": name}}
        )
    return [dict(event, seq=seq) for seq, event in enumerate(events, start=1)]


def _live_messages(*, with_content: bool) -> list[dict]:
    """The live loop's shape: one assistant message per response, then results."""

    return [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "Checking." if with_content else None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }
                for call_id, name, arguments in CALLS
            ],
            "_responses_output_items": deepcopy(NATIVE_ITEMS),
        },
        *(
            {"role": "tool", "tool_call_id": call_id, "content": name}
            for call_id, name, _arguments in CALLS
        ),
    ]


@pytest.mark.parametrize("with_content", [False, True])
def test_interleaved_native_batch_replays_like_the_live_request(with_content: bool) -> None:
    events = _recorded_events(with_content=with_content)
    original = deepcopy(events)

    messages = events_to_messages(events)

    assistants = [message for message in messages if message.get("role") == "assistant"]
    assert len(assistants) == 1
    assert [call["id"] for call in assistants[0]["tool_calls"]] == [c[0] for c in CALLS]
    assert messages_to_responses_input(messages) == messages_to_responses_input(
        _live_messages(with_content=with_content)
    )
    assert events == original


def _split_replay() -> list[dict]:
    """The pre-regrouping replay shape: one assistant message per recorded call."""

    return [
        {"role": "user", "content": "go"},
        *(
            message
            for call_id, name, arguments in CALLS
            for message in (
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": call_id, "content": name},
            )
        ),
    ]


@pytest.mark.parametrize("omitted", ["call_search", "call_bash", "call_read"])
def test_existing_group_omission_keeps_its_original_replay_scope(omitted: str) -> None:
    split = _split_replay()
    projected = [
        message
        for message in split
        if message.get("tool_call_id") != omitted
        and omitted not in {call["id"] for call in message.get("tool_calls", [])}
    ]
    decisions = projection_decisions_from_diff(split, projected)
    assert [d["operation"] for d in decisions[omitted]] == ["omit_tool_group"]

    replayed = events_to_messages(
        _recorded_events(with_content=False, batch_replay=False), projection_decisions=decisions
    )

    retained = {call_id for call_id, _name, _arguments in CALLS} - {omitted}
    assert {
        call["id"] for message in replayed for call in message.get("tool_calls", [])
    } == retained
    assert {m["tool_call_id"] for m in replayed if m.get("role") == "tool"} == retained


def test_new_whole_batch_omission_replays_without_resurrecting_siblings() -> None:
    live = _live_messages(with_content=False)
    decisions = projection_decisions_from_diff(live, live[:1])
    replayed = events_to_messages(
        _recorded_events(with_content=False), projection_decisions=decisions
    )
    assert messages_to_responses_input(replayed) == messages_to_responses_input(live[:1])


def test_unmarked_native_history_keeps_its_original_split_shape() -> None:
    messages = events_to_messages(_recorded_events(with_content=False, batch_replay=False))
    assert len([m for m in messages if m.get("tool_calls")]) == 3


@pytest.mark.parametrize(
    "separator",
    [
        {"type": "user_message", "data": {"content": "interjection"}},
        {"type": "assistant_message", "data": {"content": "separate response"}},
    ],
)
def test_unrelated_history_between_calls_keeps_separate_messages(separator: dict) -> None:
    events = _recorded_events(with_content=False)
    second_call = next(
        index
        for index, event in enumerate(events)
        if event["type"] == "tool_call" and event["data"]["call_id"] == "call_bash"
    )
    events.insert(second_call, dict(separator, seq=999))

    messages = events_to_messages(events)

    owners = [
        [call["id"] for call in message["tool_calls"]]
        for message in messages
        if message.get("role") == "assistant" and message.get("tool_calls")
    ]
    assert owners[0] == ["call_search"]
    assert ["call_bash", "call_read"] in owners or ["call_bash"] in owners


def test_calls_outside_the_native_response_are_not_regrouped() -> None:
    events = _recorded_events(with_content=False)
    events.append(
        {
            "seq": 100,
            "type": "tool_call",
            "data": {"call_id": "call_next", "name": "bash", "arguments": {"command": "pwd"}},
        }
    )
    events.append(
        {"seq": 101, "type": "tool_result", "data": {"call_id": "call_next", "result": "/"}}
    )

    messages = events_to_messages(events)

    assistants = [message for message in messages if message.get("role") == "assistant"]
    assert [[call["id"] for call in message["tool_calls"]] for message in assistants] == [
        [c[0] for c in CALLS],
        ["call_next"],
    ]


def test_interleaved_anthropic_native_batch_keeps_one_assistant_turn() -> None:
    from cognis.providers.llm.anthropic.integration import _convert_messages

    envelope = {
        "contract_version": 1,
        "native_blocks": [
            {"type": "thinking", "thinking": "reason", "signature": "signed"},
            {"type": "tool_use", "id": "tool_1", "name": "read", "input": {"path": "x"}},
            {"type": "tool_use", "id": "tool_2", "name": "glob", "input": {"pattern": "*"}},
        ],
        "stop_reason": "tool_use",
        "stop_details": {"stop_sequence": None},
        "usage": {"input_tokens": 1, "output_tokens": 2},
        "pending_client_message_id": None,
        "pending_server_message_id": "msg_1",
        "bundle_fingerprint": "bundle",
        "provider_fingerprint": "provider",
        "model_fingerprint": "model",
        "thinking_fingerprint": "thinking",
        "continuation_status": "continuable",
    }
    events = [
        {"type": "user_message", "data": {"content": "go"}},
        {
            "type": "tool_call",
            "data": {
                "call_id": "tool_1",
                "name": "read",
                "arguments": {"path": "x"},
                "anthropic_native_envelope": envelope,
                "native_batch_replay_version": 1,
            },
        },
        {"type": "tool_result", "data": {"call_id": "tool_1", "result": "one"}},
        {"type": "tool_call", "data": {"call_id": "tool_2", "name": "glob", "arguments": {}}},
        {"type": "tool_result", "data": {"call_id": "tool_2", "result": "two"}},
    ]

    consecutive = [events[0], events[1], events[3], events[2], events[4]]

    messages = events_to_messages(events)

    assert [message["role"] for message in messages] == ["user", "assistant", "tool", "tool"]
    assert messages[1]["_anthropic_native_envelope"] == envelope
    assert messages == events_to_messages(consecutive)
    assert _convert_messages(messages) == _convert_messages(events_to_messages(consecutive))


def test_a_rerecorded_earlier_call_keeps_the_open_response_and_its_result() -> None:
    """A canonical duplicate of a finished call is not a new provider response:
    the open call keeps its result and the notice still follows that result."""

    def call(call_id: str) -> dict:
        return {
            "type": "tool_call",
            "data": {
                "call_id": call_id,
                "name": "bash",
                "arguments": {"command": call_id},
                "turn_id": "turn_1",
                "responses_output_items": [
                    {
                        "type": "function_call",
                        "id": f"fc_{call_id}",
                        "call_id": call_id,
                        "name": "bash",
                        "arguments": json.dumps({"command": call_id}, separators=(",", ":")),
                    }
                ],
                "native_batch_replay_version": 1,
            },
        }

    events = [
        {"type": "user_message", "data": {"content": "go", "turn_id": "turn_1"}},
        call("call_a"),
        {"type": "tool_result", "data": {"call_id": "call_a", "result": "first"}},
        call("call_b"),
        {
            "type": "developer_message",
            "data": {
                "content": "Executors changed.",
                "source": "executor_pool_reminder",
                "role": "developer",
                "context_injection": True,
                "replayable": True,
                "visibility": "agent_context",
            },
        },
        call("call_a"),
        {"type": "tool_result", "data": {"call_id": "call_b", "result": "second"}},
    ]
    events = [dict(event, seq=seq) for seq, event in enumerate(events, start=1)]

    messages = events_to_messages(events)

    results = [
        (message.get("tool_call_id"), message.get("content"))
        for message in messages
        if message["role"] == "tool"
    ]
    assert results == [("call_a", "first"), ("call_b", "second")]
    assert messages[-1]["content"] == "Executors changed."
    assert not any("interrupted tool batch" in str(message.get("content")) for message in messages)


def test_a_duplicate_legacy_call_does_not_hide_the_resume_boundary_from_notices() -> None:
    """Resume after an interrupted native call, with a canonical duplicate of an
    earlier legacy call (no response metadata) recorded before the resumed call:
    the resume notice still replays where the resumed attempt sent it."""

    def native_call(call_id: str) -> dict:
        envelope = {
            "contract_version": 1,
            "native_blocks": [
                {"type": "tool_use", "id": call_id, "name": "bash", "input": {"command": call_id}}
            ],
            "stop_reason": "tool_use",
            "stop_details": {"stop_sequence": None},
            "usage": {"input_tokens": 1, "output_tokens": 2},
            "pending_client_message_id": None,
            "pending_server_message_id": f"msg_{call_id}",
            "bundle_fingerprint": "bundle",
            "provider_fingerprint": "provider",
            "model_fingerprint": "model",
            "thinking_fingerprint": "thinking",
            "continuation_status": "continuable",
        }
        return {
            "type": "tool_call",
            "data": {
                "call_id": call_id,
                "name": "bash",
                "arguments": {"command": call_id},
                "turn_id": "turn_1",
                "anthropic_native_envelope": envelope,
                "native_batch_replay_version": 1,
            },
        }

    legacy_call = {
        "type": "tool_call",
        "data": {"call_id": "call_a", "name": "read", "arguments": {}, "turn_id": "turn_1"},
    }
    events = [
        {"type": "user_message", "data": {"content": "go", "turn_id": "turn_1"}},
        legacy_call,
        {"type": "tool_result", "data": {"call_id": "call_a", "result": "first"}},
        native_call("call_b"),
        {
            "type": "developer_message",
            "data": {
                "content": "Executors changed.",
                "source": "executor_pool_reminder",
                "role": "developer",
                "context_injection": True,
                "replayable": True,
                "visibility": "agent_context",
            },
        },
        legacy_call,
        native_call("call_c"),
        {"type": "tool_result", "data": {"call_id": "call_c", "result": "third"}},
    ]
    events = [dict(event, seq=seq) for seq, event in enumerate(events, start=1)]

    messages = events_to_messages(events)

    evidence = next(
        index
        for index, message in enumerate(messages)
        if "interrupted tool batch" in str(message.get("content"))
    )
    notice = next(
        index
        for index, message in enumerate(messages)
        if message.get("content") == "Executors changed."
    )
    resumed = next(
        index
        for index, message in enumerate(messages)
        if any(call["id"] == "call_c" for call in message.get("tool_calls") or [])
    )
    assert evidence < notice < resumed
    assert [message.get("tool_call_id") for message in messages[resumed + 1 :]] == ["call_c"]


def test_parallel_responses_calls_keep_their_results_when_an_item_lacks_a_call_id() -> None:
    """The Responses bridge may take a call's ID from the item ``id``, so the raw
    items recorded on the first call do not list every call of the response."""

    items = [
        {
            "type": "function_call",
            "id": "fc_1",
            "call_id": "call_1",
            "name": "read",
            "arguments": '{"path":"a"}',
        },
        {"type": "function_call", "id": "call_2", "name": "read", "arguments": '{"path":"b"}'},
    ]
    events = [
        {"type": "user_message", "data": {"content": "go", "turn_id": "turn_1"}},
        {
            "type": "tool_call",
            "data": {
                "call_id": "call_1",
                "name": "read",
                "arguments": {"path": "a"},
                "turn_id": "turn_1",
                "responses_output_items": items,
                "native_batch_replay_version": 1,
            },
        },
        {
            "type": "tool_call",
            "data": {
                "call_id": "call_2",
                "name": "read",
                "arguments": {"path": "b"},
                "turn_id": "turn_1",
            },
        },
        {"type": "tool_result", "data": {"call_id": "call_1", "result": "one"}},
        {"type": "tool_result", "data": {"call_id": "call_2", "result": "two"}},
    ]
    events = [dict(event, seq=seq) for seq, event in enumerate(events, start=1)]

    messages = events_to_messages(events)

    assert [
        (message.get("tool_call_id"), message.get("content"))
        for message in messages
        if message["role"] == "tool"
    ] == [("call_1", "one"), ("call_2", "two")]


def test_a_settlement_recovery_pair_inside_a_native_batch_keeps_the_sibling_result() -> None:
    """Settlement can append a synthetic call/result pair with a fresh ID while
    a native batch is still running; that pair is not a later provider response."""

    envelope = {
        "contract_version": 1,
        "native_blocks": [
            {"type": "tool_use", "id": "call_todo", "name": "step_todo_list", "input": {}},
            {"type": "tool_use", "id": "call_read", "name": "read", "input": {"path": "x"}},
        ],
        "stop_reason": "tool_use",
        "stop_details": {"stop_sequence": None},
        "usage": {"input_tokens": 1, "output_tokens": 2},
        "pending_client_message_id": None,
        "pending_server_message_id": "msg_1",
        "bundle_fingerprint": "bundle",
        "provider_fingerprint": "provider",
        "model_fingerprint": "model",
        "thinking_fingerprint": "thinking",
        "continuation_status": "continuable",
    }
    marker = {"canonical_recovery_boundary": True, "recovered_call_id": "call_todo"}
    events = [
        {"type": "user_message", "data": {"content": "go", "turn_id": "turn_1"}},
        {
            "type": "tool_call",
            "data": {
                "call_id": "call_todo",
                "name": "step_todo_list",
                "arguments": {},
                "turn_id": "turn_1",
                "anthropic_native_envelope": envelope,
                "native_batch_replay_version": 1,
            },
        },
        {
            "type": "tool_call",
            "data": {
                "call_id": "call_read",
                "name": "read",
                "arguments": {"path": "x"},
                "turn_id": "turn_1",
                "native_batch_replay_version": 1,
            },
        },
        {"type": "tool_result", "data": {"call_id": "call_todo", "result": "todos"}},
        {
            "type": "tool_call",
            "data": {
                "call_id": "call_recovery_1",
                "name": "step_todo_list",
                "arguments": {},
                "turn_id": "turn_1",
                **marker,
            },
        },
        {
            "type": "tool_result",
            "data": {"call_id": "call_recovery_1", "result": "todos", **marker},
        },
        {"type": "tool_result", "data": {"call_id": "call_read", "result": "file"}},
    ]
    events = [dict(event, seq=seq) for seq, event in enumerate(events, start=1)]

    messages = events_to_messages(events)

    results = {
        message.get("tool_call_id"): message.get("content")
        for message in messages
        if message["role"] == "tool"
    }
    assert results["call_read"] == "file"
