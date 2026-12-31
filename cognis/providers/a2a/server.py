"""A2A 1.0 requests and answers (HTTP+JSON binding), translated for ``cognis.core.a2a``.

The official ``a2a-sdk`` owns the messages, their parsing and validation, and the error
format. Its server is not used: the request dispatcher reads the request itself, and logs
parser errors, which quote what a person wrote. Here it gets the body of a request whose
sender is verified, and nothing that it raises is passed on or logged.

Only the text and the files of a message go further, its answers when it is for a task that
asked something, and whether a project may see the conversation. Its other metadata, extensions
and references are dropped here, so nothing in them can have an effect.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from a2a.extensions.common import get_requested_extensions
from a2a.types import a2a_pb2
from a2a.utils import constants, proto_utils
from a2a.utils.error_handlers import build_rest_error_payload
from a2a.utils.errors import (
    A2AError,
    ContentTypeNotSupportedError,
    InvalidParamsError,
    PushNotificationNotSupportedError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
    VersionNotSupportedError,
)
from google.protobuf.json_format import (  # type: ignore[import-untyped]
    MessageToDict,
    ParseDict,
    ParseError,
)
from google.protobuf.message import Message  # type: ignore[import-untyped]
from starlette.datastructures import QueryParams

from cognis.core.a2a.messages import (
    DRAFT_ARTIFACT_ID,
    DRAFT_EXTENSION,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_MESSAGE_VALUES,
    MAX_TEXT_LENGTH,
    PROJECT_CHAT,
    QUESTIONS_EXTENSION,
    ChatChoice,
    MessageFile,
    TaskQuestion,
    TaskState,
)
from cognis.core.a2a.task_streams import AnswerText
from cognis.core.a2a.tasks import (
    MAX_PAGE_SIZE,
    IncomingMessage,
    Refusal,
    TaskPage,
    TaskView,
)
from cognis.core.federation.streams import STILL_HERE
from cognis.providers.a2a.reading import read_message

MEDIA_TYPE: Final[str] = constants.A2A_JSON_MEDIA_TYPE
_MAX_ID_LENGTH: Final = 255
_VERSION: Final = "1.0"

_STATES: Final = {
    TaskState.SUBMITTED: a2a_pb2.TASK_STATE_SUBMITTED,
    TaskState.WORKING: a2a_pb2.TASK_STATE_WORKING,
    TaskState.INPUT_REQUIRED: a2a_pb2.TASK_STATE_INPUT_REQUIRED,
    TaskState.COMPLETED: a2a_pb2.TASK_STATE_COMPLETED,
    TaskState.FAILED: a2a_pb2.TASK_STATE_FAILED,
    TaskState.CANCELED: a2a_pb2.TASK_STATE_CANCELED,
    TaskState.REJECTED: a2a_pb2.TASK_STATE_REJECTED,
}
# What a person reads when a task has no answer. The code goes with it as metadata.
_REASONS: Final = {
    "agent_busy": "The agent is working for others at the moment. Try again later.",
    "rate_limited": "You sent many messages within an hour. Try again later.",
    "access_ended": "The agent is not available to you any more.",
    "no_answer": "The agent ended its work without an answer.",
    "incomplete_answer": "The agent could not finish its answer.",
}
_FAILED: Final = "The agent could not do this."


class A2ARequestError(Exception):
    """A request that is answered with an error of the protocol."""

    def __init__(
        self, status: int, payload: dict[str, Any], headers: Mapping[str, str] | None = None
    ) -> None:
        """``payload`` is the whole answer."""
        super().__init__(f"A2A request refused with {status}")
        self.status = status
        self.payload = payload
        self.headers = dict(headers or {})


@dataclass(frozen=True, slots=True)
class ListRequest:
    """The filters of a ``ListTasks`` request."""

    context_id: str | None = None
    state: TaskState | None = None
    changed_after: datetime | None = None
    page_size: int = 50
    page_token: str = ""
    with_files: bool = False


@dataclass(frozen=True, slots=True)
class CardDetails:
    """What an agent card says about an agent."""

    name: str
    description: str
    url: str
    returns_documents: bool
    # Whether it is for a program that has an access key.
    with_access_key: bool = False
    pushes: bool = False


# ------------------------------------------------------------------------------ requests


def check_version(header: str | None) -> None:
    """Refuse another protocol version. A2A reads a missing header as version 0.3."""
    if (header or "").strip().split(".")[:2] != _VERSION.split("."):
        raise _refuse(VersionNotSupportedError(message="This agent speaks A2A 1.0."))


def parse_send(
    body: bytes, extensions: Sequence[str] = (), *, takes_push: bool = False
) -> IncomingMessage:
    """Read a ``SendMessage`` request. Raises :class:`A2ARequestError`.

    ``extensions`` are the values of its ``A2A-Extensions`` headers. With ``takes_push`` the
    caller reads the wish for push notifications (:mod:`cognis.providers.a2a.pushes`).
    """
    request = read_request(
        a2a_pb2.SendMessageRequest(),
        lambda m: read_message(body, m, max_values=MAX_MESSAGE_VALUES),
    )
    try:
        proto_utils.validate_proto_required_fields(request)
    except A2AError as exc:
        # It names fields only.
        raise _refuse(exc) from None
    if request.configuration.HasField("task_push_notification_config") and not takes_push:
        raise _refuse(PushNotificationNotSupportedError())
    message = request.message
    if message.role != a2a_pb2.ROLE_USER:
        raise _invalid("message.role", "Must be ROLE_USER.")
    kinds = [part.WhichOneof("content") for part in message.parts]
    # Data has a meaning only as the answers to a question.
    if not set(kinds) <= ({"text", "raw", "data"} if message.task_id else {"text", "raw"}):
        # A file by its address would be fetched from wherever the caller likes.
        raise _refuse(
            ContentTypeNotSupportedError(message="This agent takes text and files inside parts.")
        )
    question_id, answers = _answers(
        [part for part, kind in zip(message.parts, kinds, strict=True) if kind == "data"]
    )
    text = "\n\n".join(part.text for part in message.parts if part.text)
    files = tuple(
        MessageFile(part.filename, part.media_type, part.raw)
        for part, kind in zip(message.parts, kinds, strict=True)
        if kind == "raw"
    )
    said = text.strip() or files or answers is not None
    if len(text) > MAX_TEXT_LENGTH or "\0" in text or not said:
        raise _invalid("message.parts", f"Must hold 1 to {MAX_TEXT_LENGTH} characters of text.")
    if len(files) > MAX_FILES or sum(len(file.content) for file in files) > MAX_FILE_BYTES:
        raise _invalid(
            "message.parts", f"At most {MAX_FILES} files with {MAX_FILE_BYTES} bytes together."
        )
    return IncomingMessage(
        message_id=_identifier("message.message_id", message.message_id),
        text=text,
        files=files,
        context_id=_optional("message.context_id", message.context_id),
        task_id=_optional("message.task_id", message.task_id),
        project_chat=ChatChoice.parse(MessageToDict(message.metadata).get(PROJECT_CHAT)),
        question_id=question_id,
        answers=answers,
        takes_questions=QUESTIONS_EXTENSION in get_requested_extensions(list(extensions)),
    )


def _answers(parts: list[a2a_pb2.Part]) -> tuple[str | None, list[Any] | None]:
    """Read ``{"question_id", "answers"}``, which only the tasks service can check further.

    With ``question_id`` alone, the text of the message is the answer.
    """
    if not parts:
        return None, None
    data = MessageToDict(parts[0].data)
    answers = data.get("answers") if isinstance(data, dict) else None
    question_id = data.get("question_id") if isinstance(data, dict) else None
    if (
        len(parts) > 1
        or not isinstance(answers, list | None)
        or not isinstance(question_id, str | None)
        # Without answers, the text of the message answers the question that this names.
        or (answers is None and not question_id)
        or sum(map(len, _strings(answers))) > MAX_TEXT_LENGTH
        or any("\0" in text for text in _strings(answers))
    ):
        raise _invalid(
            "message.parts", f"Must hold answers of at most {MAX_TEXT_LENGTH} characters."
        )
    return question_id, answers


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list | dict):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)


def parse_list(query: str) -> ListRequest:
    """Read the query of a ``ListTasks`` request. Raises :class:`A2ARequestError`."""
    request = read_request(
        a2a_pb2.ListTasksRequest(), lambda m: proto_utils.parse_params(QueryParams(query), m)
    )
    page_size = request.page_size if request.HasField("page_size") else 50
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        raise _invalid("page_size", f"Must be 1 to {MAX_PAGE_SIZE}.")
    states = {wire: state for state, wire in _STATES.items()}
    if request.status and request.status not in states:
        raise _invalid("status", "No task here is ever in this state.")
    after = None
    if request.HasField("status_timestamp_after"):
        try:
            after = request.status_timestamp_after.ToDatetime(tzinfo=UTC)
        except (ValueError, OverflowError):
            raise _invalid("status_timestamp_after", "Must be a time.") from None
    return ListRequest(
        context_id=_optional("context_id", request.context_id),
        state=states.get(request.status),
        changed_after=after,
        page_size=page_size,
        page_token=request.page_token,
        with_files=request.include_artifacts,
    )


def refused(reason: Refusal) -> A2ARequestError:
    """Translate a refusal of the tasks service."""
    match reason:
        case Refusal.TASK_NOT_FOUND:
            return _refuse(TaskNotFoundError())
        case Refusal.NOT_CANCELABLE:
            return _refuse(TaskNotCancelableError())
        case Refusal.TASK_CLOSED:
            return _refuse(
                UnsupportedOperationError(message="The task has ended. Continue its context.")
            )
        case Refusal.INVALID_ANSWER:
            return _invalid("message.parts", "Does not answer the questions of the task.")
        case Refusal.TOO_MANY_STREAMS:
            return _other(
                429, "RESOURCE_EXHAUSTED", reason, "Too many streams are open. Use GetTask."
            )
        case Refusal.PUSH_NOT_SUPPORTED:
            return _refuse(PushNotificationNotSupportedError())
        case Refusal.PUSH_ELSEWHERE:
            return _invalid(
                "url", "Must be an address at the origin that was registered for this access key."
            )
        case Refusal.TOO_MANY_PUSHES:
            return _invalid("id", "The task has too many push notification configs.")
        case Refusal.INVALID_PAGE_TOKEN:
            return _invalid("page_token", "Unknown page.")
        case Refusal.CONTEXT_NOT_FOUND:
            return _other(404, "NOT_FOUND", reason, "There is no such context. Start a new one.")
        case Refusal.CONTEXT_BUSY:
            return _other(409, "ABORTED", reason, "The agent still works on the last message.")
        case Refusal.MESSAGE_CONFLICT:
            return _other(
                409, "ALREADY_EXISTS", reason, "Another message with this ID was sent before."
            )
        case _:
            return _other(
                503,
                "UNAVAILABLE",
                Refusal.TRY_AGAIN,
                "This did not work yet. Repeat the same request.",
                {"Retry-After": "5"},
            )


def read_request[M: Message](message: M, read: Callable[[M], Any]) -> M:
    """Let ``read`` fill a message from a request. Raises :class:`A2ARequestError`."""
    try:
        read(message)
    except (ParseError, A2AError, ValueError, TypeError, RecursionError):
        # Its text can quote the request.
        raise _refuse(InvalidParamsError(message="This is not a valid A2A request.")) from None
    return message


def _optional(name: str, value: str) -> str | None:
    return _identifier(name, value) if value else None


def _identifier(name: str, value: str) -> str:
    if len(value) > _MAX_ID_LENGTH or not value.isprintable():
        raise _invalid(name, f"Must be at most {_MAX_ID_LENGTH} printable characters.")
    return value


def _invalid(name: str, problem: str) -> A2ARequestError:
    errors = [{"field": name, "message": problem}]
    return _refuse(InvalidParamsError(message="Validation failed", data={"errors": errors}))


def _refuse(error: A2AError) -> A2ARequestError:
    payload = build_rest_error_payload(error)
    return A2ARequestError(payload["error"]["code"], payload)


def _other(
    status: int,
    grpc_status: str,
    reason: Refusal,
    message: str,
    headers: Mapping[str, str] | None = None,
) -> A2ARequestError:
    """Build an error that A2A has no name for, in the same format."""
    details = {
        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
        "reason": reason.value.upper(),
        "domain": "cognis",
    }
    error = {"code": status, "status": grpc_status, "message": message, "details": [details]}
    return A2ARequestError(status, {"error": error}, headers)


# ------------------------------------------------------------------------------- answers


def render_sent(task: TaskView, agent_url: str) -> bytes:
    """Answer ``SendMessage``."""
    return _dump(MessageToDict(a2a_pb2.SendMessageResponse(task=_task(task, agent_url))))


def render_task(task: TaskView, agent_url: str) -> bytes:
    """Answer ``GetTask`` and ``CancelTask``."""
    return _dump(MessageToDict(_task(task, agent_url)))


def render_page(page: TaskPage, agent_url: str) -> bytes:
    """Answer ``ListTasks``."""
    return _dump(
        {
            "tasks": [MessageToDict(_task(task, agent_url)) for task in page.tasks],
            "nextPageToken": page.next_page_token,
            "pageSize": len(page.tasks),
            "totalSize": page.total,
        }
    )


async def render_updates(
    task: TaskView, updates: AsyncIterator[TaskView | AnswerText | None], agent_url: str
) -> AsyncIterator[bytes]:
    """Render the answer of ``SendStreamingMessage`` and ``SubscribeToTask``.

    The first event is the task, and every other one an update of it.
    """

    def changed(artifact: a2a_pb2.Artifact, **how: bool) -> a2a_pb2.StreamResponse:
        return a2a_pb2.StreamResponse(
            artifact_update=a2a_pb2.TaskArtifactUpdateEvent(
                task_id=task.task_id, context_id=task.context_id, artifact=artifact, **how
            )
        )

    first = True
    async for update in updates:
        if update is None:
            yield STILL_HERE
            continue
        if isinstance(update, AnswerText):
            draft = a2a_pb2.Artifact(
                artifact_id=DRAFT_ARTIFACT_ID,
                name="Draft of the answer",
                parts=[a2a_pb2.Part(text=update.text)],
                extensions=[DRAFT_EXTENSION],
            )
            events = [changed(draft, append=update.appends)]
        elif first:
            events = [a2a_pb2.StreamResponse(task=_task(update, agent_url))]
        else:
            status = a2a_pb2.TaskStatusUpdateEvent(
                task_id=task.task_id, context_id=task.context_id, status=_status(update)
            )
            events = [changed(file, last_chunk=True) for file in _files(update, agent_url)]
            events.append(a2a_pb2.StreamResponse(status_update=status))
        first = False
        yield b"".join(b"data: %b\n\n" % _dump(MessageToDict(event)) for event in events)


def render_card(card: CardDetails) -> bytes:
    """Describe an agent to somebody who may use it."""
    # Its description is all that an owner says about what an agent can do.
    skill = a2a_pb2.AgentSkill(
        id="conversation",
        name="Conversation",
        description=card.description or f"Send {card.name} a message.",
        tags=["conversation"],
    )
    if card.with_access_key:
        scheme, bearer = (
            "access_key",
            a2a_pb2.HTTPAuthSecurityScheme(
                description="The access key that the owner of the agent issued.", scheme="Bearer"
            ),
        )
    else:
        scheme, bearer = (
            "federation",
            a2a_pb2.HTTPAuthSecurityScheme(
                description="Cognis federation request token: one signed token for each request.",
                scheme="Bearer",
                bearer_format="JWT",
            ),
        )
    documents = ["text/markdown", "application/octet-stream"] if card.returns_documents else []
    return _dump(
        MessageToDict(
            a2a_pb2.AgentCard(
                name=card.name,
                description=card.description or card.name,
                version=_VERSION,
                supported_interfaces=[
                    a2a_pb2.AgentInterface(
                        url=card.url, protocol_binding="HTTP+JSON", protocol_version=_VERSION
                    )
                ],
                capabilities=a2a_pb2.AgentCapabilities(
                    streaming=True,
                    push_notifications=card.pushes,
                    extensions=[
                        a2a_pb2.AgentExtension(
                            uri=DRAFT_EXTENSION,
                            description=f"While the agent works, the artifact "
                            f"'{DRAFT_ARTIFACT_ID}' of a stream holds the text of the answer so "
                            "far. An update without append replaces it, also with nothing. The "
                            "answer itself is in the message of the last status.",
                        ),
                        a2a_pb2.AgentExtension(
                            uri=QUESTIONS_EXTENSION,
                            description="The agent can ask several questions with options at "
                            "once, as data. It asks only callers that name this extension.",
                        ),
                    ],
                ),
                security_schemes={scheme: a2a_pb2.SecurityScheme(http_auth_security_scheme=bearer)},
                security_requirements=[
                    a2a_pb2.SecurityRequirement(schemes={scheme: a2a_pb2.StringList()})
                ],
                default_input_modes=["text/plain", "application/octet-stream"],
                default_output_modes=["text/plain", *documents],
                skills=[skill],
            )
        )
    )


def _task(task: TaskView, agent_url: str) -> a2a_pb2.Task:
    return a2a_pb2.Task(
        id=task.task_id,
        context_id=task.context_id,
        status=_status(task),
        artifacts=_files(task, agent_url),
    )


def _files(task: TaskView, agent_url: str) -> list[a2a_pb2.Artifact]:
    return [
        a2a_pb2.Artifact(
            artifact_id=file.file_id,
            name=file.name,
            parts=[
                a2a_pb2.Part(
                    url=f"{agent_url}/tasks/{task.task_id}/files/{file.file_id}",
                    filename=file.filename,
                    media_type=file.media_type,
                )
            ],
        )
        for file in task.files
    ]


def _status(task: TaskView) -> a2a_pb2.TaskStatus:
    status = a2a_pb2.TaskStatus(state=_STATES[task.state])
    status.timestamp.FromDatetime(task.updated_at)
    text = task.answer
    # The same for programs. A sentence is for people.
    details: dict[str, Any] = {}
    if task.waits_for_owner:
        text = "The agent waits for a decision of its owner."
        details["waits_for_owner"] = True
    elif task.working_on:
        text = f"Working: {', '.join(task.working_on)}"
        details["working_on"] = task.working_on
    elif task.error_code is not None:
        text = _REASONS.get(task.error_code, _FAILED)
        details["code"] = task.error_code
    parts = [a2a_pb2.Part(text=text)] if text else []
    if task.question is not None:
        parts = _question_parts(task.question)
    if parts:
        message = status.message
        message.message_id = f"{task.task_id}-status"
        message.task_id, message.context_id = task.task_id, task.context_id
        message.role = a2a_pb2.ROLE_AGENT
        message.parts.extend(parts)
        if task.question is not None:
            message.message_id = f"{task.task_id}-{task.question.question_id}"
            message.extensions.append(QUESTIONS_EXTENSION)
        if details:
            message.metadata.update(details)
    return status


def _question_parts(question: TaskQuestion) -> list[a2a_pb2.Part]:
    """Ask as text for whoever reads it, and as data for a form."""
    lines = []
    for asked in question.questions:
        lines.append(asked["question"])
        for option in asked["options"]:
            more = f": {option['description']}" if option["description"] else ""
            lines.append(f"- {option['label']}{more}")
    data = {
        "question_id": question.question_id,
        "questions": question.questions,
        "context": question.context,
        "expires_at": question.expires_at.isoformat() if question.expires_at else None,
    }
    form = a2a_pb2.Part(media_type="application/json")
    ParseDict(data, form.data)
    return [a2a_pb2.Part(text="\n".join(lines)), form]


def _dump(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
