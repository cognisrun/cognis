"""What the A2A adapter takes from a request, and what it lets out."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from a2a.types import a2a_pb2
from google.protobuf import json_format

from cognis.api.chat_v2 import participant_activity
from cognis.core.a2a.messages import QUESTIONS_EXTENSION, TaskQuestion, check_questions
from cognis.core.a2a.tasks import (
    IncomingMessage,
    Refusal,
    ResultFile,
    TaskPage,
    TaskState,
    TaskView,
)
from cognis.providers.a2a import server

URL = "https://a.example.org/a2a/v1/agents/gardener"
SECRET = "SYNTHETIC-SECRET"


def body(**message: Any) -> bytes:
    fields = {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "Hello"}], **message}
    return json.dumps({"message": fields}).encode()


def test_only_the_text_and_the_ids_of_a_message_go_further() -> None:
    raw = json.loads(
        body(
            parts=[{"text": "Hello"}, {"text": "again"}],
            contextId="c1",
            taskId="t1",
            metadata={"step_profile_id": "system:coding"},
            extensions=["https://example.org/extension"],
            referenceTaskIds=["t0"],
        )
    )
    raw["metadata"] = {"chat_mode": "build"}
    raw["unknown"] = {"user_email": "alice@example.com"}
    raw["configuration"] = {"acceptedOutputModes": ["text/plain"], "historyLength": 5}
    assert server.parse_send(json.dumps(raw).encode()) == IncomingMessage(
        message_id="m1", text="Hello\n\nagain", context_id="c1", task_id="t1"
    )


@pytest.mark.parametrize(
    ("request_body", "status", "reason"),
    [
        pytest.param(b"{" + SECRET.encode(), 400, "INVALID_PARAMS", id="not JSON"),
        pytest.param(b"\xff\xfe", 400, "INVALID_PARAMS", id="not text"),
        pytest.param(b"[1]", 400, "INVALID_PARAMS", id="a list"),
        pytest.param(b'{"metadata":' * 50_000, 400, "INVALID_PARAMS", id="deep"),
        pytest.param(b"{}", 400, "INVALID_PARAMS", id="empty"),
        pytest.param(body(parts=SECRET), 400, "INVALID_PARAMS", id="parts of another type"),
        pytest.param(body(parts=[]), 400, "INVALID_PARAMS", id="no parts"),
        pytest.param(body(parts=[{"text": " "}]), 400, "INVALID_PARAMS", id="blank"),
        pytest.param(body(parts=[{"text": "x" * 100_001}]), 400, "INVALID_PARAMS", id="long"),
        pytest.param(body(parts=[{"text": "a\0b"}]), 400, "INVALID_PARAMS", id="NUL"),
        pytest.param(body(role="ROLE_AGENT"), 400, "INVALID_PARAMS", id="as the agent"),
        pytest.param(body(role=SECRET), 400, "INVALID_PARAMS", id="unknown role"),
        pytest.param(body(messageId=""), 400, "INVALID_PARAMS", id="no message ID"),
        pytest.param(body(messageId="m" * 256), 400, "INVALID_PARAMS", id="long message ID"),
        pytest.param(body(contextId="a\nb"), 400, "INVALID_PARAMS", id="line break in an ID"),
        pytest.param(
            body(parts=[{"text": "See"}, {"url": "file:///etc/passwd"}]),
            400,
            "CONTENT_TYPE_NOT_SUPPORTED",
            id="a file by URL",
        ),
        pytest.param(
            body(parts=[{"raw": "aGk=", "filename": SECRET}] * 11),
            400,
            "INVALID_PARAMS",
            id="too many files",
        ),
        pytest.param(
            body(parts=[{"data": {"a": 1}}]), 400, "CONTENT_TYPE_NOT_SUPPORTED", id="data"
        ),
        *(
            pytest.param(body(parts=parts, taskId="t1"), 400, "INVALID_PARAMS", id=name)
            for name, parts in {
                "data without answers": [{"data": {SECRET: 1}}],
                "data that is a text": [{"data": SECRET}],
                "two sets of answers": [{"data": {"answers": []}}] * 2,
                "a question ID of another type": [{"data": {"answers": [], "question_id": 7}}],
                "long answers": [{"data": {"answers": [{"custom_answer": "x" * 100_001}]}}],
                "NUL in an answer": [{"data": {"answers": [{"custom_answer": ["a\0b"]}]}}],
            }.items()
        ),
    ],
)
def test_a_bad_request_is_refused_without_quoting_it(
    request_body: bytes, status: int, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(server.A2ARequestError) as problem:
        server.parse_send(request_body)
    assert problem.value.status == status
    answer = json.dumps(problem.value.payload)
    assert reason in answer
    assert SECRET not in answer and SECRET not in caplog.text and "passwd" not in answer


def test_the_answers_to_a_question_and_who_can_give_them() -> None:
    answers = [{"question_id": "day", "selected_option_ids": ["sat"], "custom_answer": None}]
    request = body(
        parts=[{"data": {"question_id": "input_1", "answers": answers, "mode": "x"}}], taskId="t1"
    )
    extensions = ["https://example.org/other", f"https://example.org/x, {QUESTIONS_EXTENSION}"]
    assert server.parse_send(request, extensions) == IncomingMessage(
        message_id="m1",
        text="",
        task_id="t1",
        question_id="input_1",
        answers=answers,
        takes_questions=True,
    )
    assert not server.parse_send(request, extensions[:1]).takes_questions


def test_a_question_is_asked_as_text_and_as_data() -> None:
    questions = [
        {
            "id": "day",
            "header": None,
            "question": "Which day?",
            "options": [
                {"id": "sat", "label": "Saturday", "description": "Quiet"},
                {"id": "sun", "label": "Sunday", "description": None},
            ],
            "multiple": False,
            "allow_custom": True,
            "required": True,
        }
    ]
    now = datetime(2027, 1, 1, tzinfo=UTC)
    view = TaskView(
        "t",
        "c",
        TaskState.INPUT_REQUIRED,
        now,
        question=TaskQuestion("input_1", questions, {"people": 2}, now),
    )
    task = json_format.Parse(server.render_task(view, URL), a2a_pb2.Task())
    assert task.status.state == a2a_pb2.TASK_STATE_INPUT_REQUIRED
    message = task.status.message
    assert list(message.extensions) == [QUESTIONS_EXTENSION]
    words, form = message.parts
    assert words.text == "Which day?\n- Saturday: Quiet\n- Sunday"
    assert json_format.MessageToDict(form.data) == {
        "question_id": "input_1",
        "questions": questions,
        "context": {"people": 2},
        "expires_at": "2027-01-01T00:00:00+00:00",
    }


def test_what_the_agent_does_is_said_for_people_and_for_programs() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    view = TaskView("t", "c", TaskState.WORKING, now, working_on=["web search", "a tool"])
    for shown, details, words in (
        (view, {"working_on": ["web search", "a tool"]}, "Working: web search, a tool"),
        (
            replace(view, working_on=[], waits_for_owner=True),
            {"waits_for_owner": True},
            "The agent waits for a decision of its owner.",
        ),
    ):
        task = json_format.Parse(server.render_task(shown, URL), a2a_pb2.Task())
        assert json_format.MessageToDict(task.status.message.metadata) == details
        assert task.status.message.parts[0].text == words
    silent = json_format.Parse(
        server.render_task(replace(view, working_on=[]), URL), a2a_pb2.Task()
    )
    assert not silent.status.HasField("message")


@pytest.mark.parametrize(
    "questions",
    [
        [{"id": str(n), "question": "?", "options": []} for n in range(21)],
        [{"id": "q", "question": "?", "options": [{"id": str(n)} for n in range(51)]}],
        [{"id": "q", "question": "ž" * 17_000, "options": []}],
        [{"id": "q", "question": "a\0b", "options": []}],
        [{"id": "q", "question": "\ud800", "options": []}],
        [{"id": "q", "question": "?", "options": [], "weight": float("nan")}],
    ],
    ids=["many", "many options", "long", "NUL", "half a character", "not a number"],
)
def test_a_question_that_no_other_instance_can_read_is_not_asked(questions: list[Any]) -> None:
    with pytest.raises(ValueError):
        check_questions(questions, None)
    check_questions([{"id": "q", "question": "?", "options": []}], {"trip": "Prague"})


def test_push_notifications_are_not_accepted_silently() -> None:
    raw = json.loads(body())
    raw["configuration"] = {"taskPushNotificationConfig": {"url": "https://b.example.org/hook"}}
    with pytest.raises(server.A2ARequestError) as problem:
        server.parse_send(json.dumps(raw).encode())
    assert "PUSH_NOTIFICATION_NOT_SUPPORTED" in json.dumps(problem.value.payload)


@pytest.mark.parametrize("version", [None, "", "0.3", "2.0", "1"])
def test_another_protocol_version_is_refused(version: str | None) -> None:
    with pytest.raises(server.A2ARequestError) as problem:
        server.check_version(version)
    assert "VERSION_NOT_SUPPORTED" in json.dumps(problem.value.payload)
    server.check_version("1.0")


def test_the_filters_of_a_list() -> None:
    query = (
        "contextId=c1&status=TASK_STATE_FAILED&pageSize=7&pageToken=p&includeArtifacts=true"
        "&statusTimestampAfter=2027-01-01T00%3A00%3A00Z"
    )
    assert server.parse_list(query) == server.ListRequest(
        context_id="c1",
        state=TaskState.FAILED,
        changed_after=datetime(2027, 1, 1, tzinfo=UTC),
        page_size=7,
        page_token="p",
        with_files=True,
    )
    assert server.parse_list("") == server.ListRequest()
    for wrong in ("pageSize=0", "pageSize=101", "pageSize=x", "status=TASK_STATE_AUTH_REQUIRED"):
        with pytest.raises(server.A2ARequestError):
            server.parse_list(wrong)


def test_a_result_is_a_valid_task_of_the_protocol() -> None:
    view = TaskView(
        task_id="a2at_1",
        context_id="a2ac_1",
        state=TaskState.COMPLETED,
        updated_at=datetime(2027, 1, 1, 12, tzinfo=UTC),
        answer="Ferns 🌿",
        files=[ResultFile("dlv_1", "Plan", "Plan.md", "text/markdown")],
    )
    task = json_format.Parse(server.render_task(view, URL), a2a_pb2.Task())
    assert task.status.state == a2a_pb2.TASK_STATE_COMPLETED
    assert task.status.timestamp.ToJsonString() == "2027-01-01T12:00:00Z"
    [part] = task.status.message.parts
    assert (part.text, task.status.message.role) == ("Ferns 🌿", a2a_pb2.ROLE_AGENT)
    [artifact] = task.artifacts
    assert artifact.parts[0].url == f"{URL}/tasks/a2at_1/files/dlv_1"
    sent = json_format.Parse(server.render_sent(view, URL), a2a_pb2.SendMessageResponse())
    assert sent.task == task
    page = json_format.Parse(
        server.render_page(TaskPage([view], "next", 3), URL), a2a_pb2.ListTasksResponse()
    )
    assert (page.tasks[0], page.next_page_token, page.total_size) == (task, "next", 3)
    empty = json.loads(server.render_page(TaskPage([], "", 0), URL))
    assert empty == {"tasks": [], "nextPageToken": "", "pageSize": 0, "totalSize": 0}


def test_a_failure_says_a_code_and_a_sentence() -> None:
    view = TaskView(
        "t", "c", TaskState.REJECTED, datetime(2027, 1, 1, tzinfo=UTC), error_code="agent_busy"
    )
    task = json_format.Parse(server.render_task(view, URL), a2a_pb2.Task())
    message = task.status.message
    assert dict(message.metadata) == {"code": "agent_busy"}
    assert "others" in message.parts[0].text


@pytest.mark.parametrize(
    "reason", [reason for reason in Refusal if reason is not Refusal.AGENT_NOT_FOUND]
)
def test_every_refusal_has_its_error(reason: Refusal) -> None:
    error = server.refused(reason)
    assert 400 <= error.status < 600 and error.payload["error"]["code"] == error.status
    assert error.payload["error"]["message"]
    expected = {Refusal.CONTEXT_BUSY: 409, Refusal.MESSAGE_CONFLICT: 409, Refusal.TRY_AGAIN: 503}
    assert error.status == expected.get(reason, error.status)


async def test_progress_names_no_tool_that_the_owner_connected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def used(name: str, status: str, display: str | None = None) -> Any:
        return participant_activity.ParticipantToolCall(
            id=name,
            sort_key=name,
            call_id=name,
            tool_name=name,
            display_name=display,
            status=status,
        )

    async def activity(*_: Any, **__: Any) -> list[Any]:
        return [
            used("web_search", "complete"),
            used("web_fetch", "running"),
            used("mcp_payroll__read", "running", "Payroll"),
            used("customer_lookup", "pending"),
            used("delete_everything", "denied"),
        ]

    monkeypatch.setattr(participant_activity, "participant_tool_activity", activity)
    said = await participant_activity.tools_at_work(None, owner_email="", conversation_id="")
    assert said == ["web page", "a tool"]
