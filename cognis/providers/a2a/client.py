"""A2A 1.0 requests and answers of the caller (HTTP+JSON binding), for ``cognis.core.a2a``.

The counterpart of :mod:`cognis.providers.a2a.server`. The ``a2a-sdk`` owns the messages; its
client is not used, because requests go through the signed transport of the federation. What
an answer says is hostile until :mod:`cognis.core.a2a.remote_tasks` cleaned it, and an
address in it is never used: a file has an ID, and the caller knows the paths.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final

from a2a.types import a2a_pb2
from google.protobuf.json_format import (  # type: ignore[import-untyped]
    MessageToDict,
    ParseDict,
)
from google.protobuf.message import Message  # type: ignore[import-untyped]

from cognis.core.a2a.messages import (
    DRAFT_ARTIFACT_ID,
    DRAFT_EXTENSION,
    MAX_FILES,
    PROJECT_CHAT,
    QUESTIONS_EXTENSION,
    ChatChoice,
    DraftUpdate,
    MessageFile,
    RemoteFile,
    RemoteTask,
    TaskQuestion,
    TaskState,
    check_questions,
)
from cognis.core.question_sets import normalize_questions
from cognis.providers.a2a.reading import read_message

HEADERS: Final = {
    "A2A-Version": "1.0",
    "A2A-Extensions": QUESTIONS_EXTENSION,
    "Content-Type": "application/a2a+json",
}

_STATES: Final = {
    a2a_pb2.TASK_STATE_SUBMITTED: TaskState.SUBMITTED,
    a2a_pb2.TASK_STATE_WORKING: TaskState.WORKING,
    a2a_pb2.TASK_STATE_INPUT_REQUIRED: TaskState.INPUT_REQUIRED,
    a2a_pb2.TASK_STATE_COMPLETED: TaskState.COMPLETED,
    a2a_pb2.TASK_STATE_FAILED: TaskState.FAILED,
    a2a_pb2.TASK_STATE_CANCELED: TaskState.CANCELED,
    a2a_pb2.TASK_STATE_REJECTED: TaskState.REJECTED,
}
_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,127}")
_CODE: Final = re.compile(r"[A-Z_]{1,64}")
_MAX_REFUSAL_BYTES: Final = 16 * 1024


class InvalidAnswerError(ValueError):
    """The other side answered something that is no A2A, or not the part that is used here."""


def render_message(
    message_id: str,
    text: str,
    files: Sequence[MessageFile],
    context_id: str | None,
    project_chat: ChatChoice | None = None,
) -> bytes:
    """Build a ``SendMessage`` request with exactly this and nothing else.

    ``project_chat`` says who in the project sees the conversation that it begins.
    """
    parts = [a2a_pb2.Part(text=text)] if text else []
    parts += [
        a2a_pb2.Part(raw=file.content, filename=file.filename, media_type=file.media_type)
        for file in files
    ]
    message = a2a_pb2.Message(message_id=message_id, role=a2a_pb2.ROLE_USER, parts=parts)
    if context_id is not None:
        message.context_id = context_id
    if project_chat is not None:
        message.metadata.update({PROJECT_CHAT: project_chat.render()})
    return _request(message)


def render_answer(
    message_id: str,
    task_id: str,
    question_id: str,
    *,
    answers: Sequence[Mapping[str, Any]] | None = None,
    text: str = "",
) -> bytes:
    """Build the ``SendMessage`` request that answers a question of a task.

    ``answers`` name the questions and options by their own IDs. Without any, ``text`` is the
    answer.
    """
    message = a2a_pb2.Message(message_id=message_id, role=a2a_pb2.ROLE_USER, task_id=task_id)
    # Always with its question: an answer can arrive when the next one is already asked.
    data: dict[str, Any] = {"question_id": question_id}
    if answers is None:
        message.parts.append(a2a_pb2.Part(text=text))
    else:
        data["answers"] = list(answers)
    ParseDict(data, message.parts.add(media_type="application/json").data)
    return _request(message)


def _request(message: a2a_pb2.Message) -> bytes:
    request = MessageToDict(a2a_pb2.SendMessageRequest(message=message))
    return json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode()


def parse_sent(body: bytes) -> RemoteTask:
    """Read the answer to ``SendMessage``. Raises :class:`InvalidAnswerError`."""
    answer = parse_answer(body, a2a_pb2.SendMessageResponse())
    if answer.WhichOneof("payload") != "task":
        raise InvalidAnswerError("The answer has no task")
    return _task(answer.task)


def parse_task(body: bytes) -> RemoteTask:
    """Read the answer to ``GetTask`` or ``CancelTask``. Raises :class:`InvalidAnswerError`."""
    return _task(parse_answer(body, a2a_pb2.Task()))


def offers_streams(body: bytes) -> bool:
    """Read an Agent Card. Raises :class:`InvalidAnswerError`."""
    return bool(parse_answer(body, a2a_pb2.AgentCard()).capabilities.streaming)


def parse_event(data: bytes, task_id: str) -> RemoteTask | DraftUpdate | None:
    """Read one event of the stream about a task, or None if nothing here needs it.

    Raises :class:`InvalidAnswerError`, also when it is about another task.
    """
    event = parse_answer(data, a2a_pb2.StreamResponse())
    about = {event.task.id, event.status_update.task_id, event.artifact_update.task_id} - {""}
    if about and about != {task_id}:
        raise InvalidAnswerError("The event is about another task")
    match event.WhichOneof("payload"):
        case "task":
            return _task(event.task)
        case "status_update":
            changed = event.status_update
            return _task(
                a2a_pb2.Task(
                    id=changed.task_id, context_id=changed.context_id, status=changed.status
                )
            )
        case "artifact_update":
            artifact = event.artifact_update.artifact
            if (
                artifact.artifact_id != DRAFT_ARTIFACT_ID
                or DRAFT_EXTENSION not in artifact.extensions
            ):
                return None
            text = "".join(part.text for part in artifact.parts)
            return DraftUpdate(text, appends=event.artifact_update.append)
    return None


def parse_refusal(body: bytes) -> str | None:
    """Return the reason in an error of the protocol, or None if it gives none."""
    if len(body) > _MAX_REFUSAL_BYTES:
        return None
    try:
        error = json.loads(body)["error"]
        reasons = [detail["reason"] for detail in error["details"] if "reason" in detail]
    except (ValueError, LookupError, TypeError, RecursionError):
        return None
    reason = reasons[0] if reasons else None
    return reason if isinstance(reason, str) and _CODE.fullmatch(reason) else None


def parse_answer[M: Message](body: bytes, message: M) -> M:
    """Fill a message from an answer. Raises :class:`InvalidAnswerError`."""
    try:
        return read_message(body, message)
    except ValueError as exc:
        raise InvalidAnswerError(str(exc)) from None


def _task(task: a2a_pb2.Task) -> RemoteTask:
    state = _STATES.get(task.status.state)
    if state is None or not _ID.fullmatch(task.id) or not _ID.fullmatch(task.context_id):
        raise InvalidAnswerError("The answer names no known task state")
    message = task.status.message
    details = MessageToDict(message.metadata) if message.HasField("metadata") else {}
    code, working_on = details.get("code"), details.get("working_on")
    return RemoteTask(
        task_id=task.id,
        context_id=task.context_id,
        state=state,
        text="\n\n".join(part.text for part in message.parts if part.text),
        code=code if isinstance(code, str) else None,
        files=[
            RemoteFile(
                file_id=artifact.artifact_id,
                filename=artifact.parts[0].filename or artifact.name,
                media_type=artifact.parts[0].media_type,
            )
            for artifact in task.artifacts[:MAX_FILES]
            if artifact.parts and _ID.fullmatch(artifact.artifact_id)
        ],
        working_on=[word for word in working_on if isinstance(word, str)]
        if isinstance(working_on, list)
        else [],
        waits_for_owner=details.get("waits_for_owner") is True,
        question=_question(message) if state is TaskState.INPUT_REQUIRED else None,
    )


def _question(message: a2a_pb2.Message) -> TaskQuestion | None:
    """Read what an agent asks, or None if nobody here could answer it."""
    forms = [part.data for part in message.parts if part.WhichOneof("content") == "data"]
    form = MessageToDict(forms[0]) if len(forms) == 1 else None
    if not isinstance(form, dict):
        return None
    question_id, context = form.get("question_id"), form.get("context")
    try:
        questions = normalize_questions(form.get("questions"))
        context = context if isinstance(context, dict) else None
        check_questions(questions, context)
        expires_at = datetime.fromisoformat(form["expires_at"]) if form.get("expires_at") else None
    except (ValueError, TypeError):
        return None
    if not isinstance(question_id, str) or not _ID.fullmatch(question_id):
        return None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return TaskQuestion(question_id, questions, context, expires_at)
