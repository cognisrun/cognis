"""A2A 1.0 with agents that are no Cognis: their card, and the caller's requests and answers.

The counterpart of :mod:`cognis.providers.a2a.client`, which speaks to another Cognis and knows
its extensions. An external agent decides more: which of two bindings it has, whether it answers
with a task or at once, and where it puts the answer. This module turns all of that into the
:class:`RemoteTask` that :mod:`cognis.core.a2a.remote_tasks` works with.

Everything here is hostile. An address in a card counts only at the origin of the card, and an
address in an answer is never followed: a file that is not at that origin cannot be opened.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, Final, Literal

import msgspec
from a2a.types import a2a_pb2
from google.protobuf.json_format import MessageToDict  # type: ignore[import-untyped]

from cognis.core.a2a.messages import (
    MAX_FILES,
    DraftUpdate,
    MessageFile,
    Operation,
    Remark,
    RemoteFile,
    RemoteTask,
    TaskQuestion,
    TaskState,
)
from cognis.core.federation.identity import (
    InstanceOrigin,
    InvalidIdentityError,
    parse_address,
)
from cognis.core.federation.wire import MAX_CONTENT_VALUES, check_values
from cognis.providers.a2a.client import InvalidAnswerError, parse_answer

HEADERS: Final = {
    "A2A-Version": "1.0",
    # As the official clients send it, for both bindings.
    "Content-Type": "application/json",
}
WELL_KNOWN_CARD: Final = "/.well-known/agent-card.json"

_STATES: Final = {
    a2a_pb2.TASK_STATE_SUBMITTED: TaskState.SUBMITTED,
    a2a_pb2.TASK_STATE_WORKING: TaskState.WORKING,
    a2a_pb2.TASK_STATE_INPUT_REQUIRED: TaskState.INPUT_REQUIRED,
    # Without a question nobody here can go on. See ``needs_login``.
    a2a_pb2.TASK_STATE_AUTH_REQUIRED: TaskState.INPUT_REQUIRED,
    a2a_pb2.TASK_STATE_COMPLETED: TaskState.COMPLETED,
    a2a_pb2.TASK_STATE_FAILED: TaskState.FAILED,
    a2a_pb2.TASK_STATE_CANCELED: TaskState.CANCELED,
    a2a_pb2.TASK_STATE_REJECTED: TaskState.REJECTED,
}
NEEDS_LOGIN: Final = "auth_required"
# Anything printable: it is quoted wherever it goes. The first character keeps ``.`` and ``..``
# from being a path of their own.
_ID: Final = re.compile(r"[A-Za-z0-9_][\x21-\x7e]{0,199}")
_MAX_QUESTION_CHARS: Final = 8000
_MAX_DATA_CHARS: Final = 100_000
# What is kept of the text while an agent writes. More could not be shown anyway.
_MAX_DRAFT_CHARS: Final = 1024 * 1024
# More results than this are not shown while an agent writes, only in its answer.
_MAX_RESULTS: Final = 1000
_MAX_SKILLS: Final = 50
_MAX_OPTIONS: Final = 10

# The header for a key comes from the card. None that says how the request is read or where it
# goes may be one.
_HEADER_NAME: Final = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~\-]{1,64}")
_RESERVED_HEADERS: Final = frozenset(
    {
        "accept",
        "accept-encoding",
        "connection",
        "content-encoding",
        "content-length",
        "content-type",
        "cookie",
        "expect",
        "forwarded",
        "host",
        "keep-alive",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "user-agent",
        "via",
    }
)
_RESERVED_PREFIXES: Final = ("a2a-", "proxy-", "sec-", "x-forwarded-")
# RFC 6749, 3.3.
_SCOPE: Final = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]{1,200}")

# How an error of the JSON-RPC binding is answered over HTTP+JSON.
_STATUS_OF_ERROR: Final = {-32001: 404, -32002: 409, -32603: 500}


class CardProblem(StrEnum):
    """Why an Agent Card cannot be used."""

    NOT_A_CARD = "not_an_agent_card"
    OLD_VERSION = "unsupported_a2a_version"
    BINDING = "unsupported_binding"
    ENDPOINT_ELSEWHERE = "endpoint_elsewhere"
    AUTHENTICATION = "unsupported_authentication"
    EXTENSION = "extension_required"


class UnusableCardError(ValueError):
    """The card describes no agent that this instance can use."""

    def __init__(self, problem: CardProblem) -> None:
        """``problem`` is a code of this instance, never text of the card."""
        super().__init__(problem.value)
        self.problem = problem


type AuthKind = Literal["bearer", "api_key", "oauth2"]


@dataclass(frozen=True, slots=True)
class AuthOffer:
    """One way to authenticate that the card asks for and this instance knows."""

    kind: AuthKind
    # Where a key goes.
    header: str = ""
    # Who gives out tokens, and for what.
    token_url: str = ""
    scopes: tuple[str, ...] = ()

    def covers(self, asked: AuthOffer) -> bool:
        """Whether somebody who agreed to this also agreed to ``asked``."""
        return (self.kind, self.header.lower(), self.token_url) == (
            asked.kind,
            asked.header.lower(),
            asked.token_url,
        ) and set(asked.scopes) <= set(self.scopes)


class Binding(StrEnum):
    """The bindings of A2A that this instance speaks."""

    HTTP_JSON = "HTTP+JSON"
    JSONRPC = "JSONRPC"


@dataclass(frozen=True, slots=True)
class Endpoint:
    """Where an external agent takes requests, and how they look there."""

    origin: InstanceOrigin
    binding: Binding
    # The path of the address in the card, without a slash at the end for HTTP+JSON.
    path: str
    tenant: str = ""

    def request(
        self, operation: Operation, *, task_id: str = "", body: bytes = b""
    ) -> tuple[str, str, bytes]:
        """Return the method, the target and the body of a request."""
        if self.binding is Binding.HTTP_JSON:
            method, path = operation.http(task_id)
            tenant = f"/{self.tenant}" if self.tenant else ""
            query = "?historyLength=0" if operation is Operation.GET else ""
            return method, f"{self.path}{tenant}{path}{query}", body
        params: dict[str, Any] = json.loads(body) if body else {"id": task_id}
        if operation is Operation.GET:
            params["historyLength"] = 0
        if self.tenant:
            params["tenant"] = self.tenant
        call = {"jsonrpc": "2.0", "id": "1", "method": operation.value, "params": params}
        return "POST", self.path or "/", _dump(call)

    def answer(self, status: int, body: bytes) -> tuple[int, bytes]:
        """Return an answer as the HTTP+JSON binding gives it."""
        if self.binding is Binding.HTTP_JSON or status != 200:
            return status, body
        answer = _rpc_answer(body)
        if result := bytes(answer.result):
            return 200, result
        code = answer.error.get("code") if isinstance(answer.error, dict) else None
        return _STATUS_OF_ERROR.get(code, 400) if isinstance(code, int) else 502, b""

    def event(self, data: bytes) -> bytes:
        """Return one event of a stream as the HTTP+JSON binding gives it."""
        if self.binding is Binding.HTTP_JSON:
            return data
        result = bytes(_rpc_answer(data).result)
        if not result:
            raise InvalidAnswerError("The stream reported an error")
        return result

    # --- What the answers say ---

    def parse_sent(self, body: bytes) -> RemoteTask:
        """Read the answer to ``SendMessage``. Raises :class:`InvalidAnswerError`."""
        answer = parse_answer(body, a2a_pb2.SendMessageResponse())
        match answer.WhichOneof("payload"):
            case "task":
                return self._task(answer.task)
            case "message":
                said = answer.message
                text, files, elsewhere = self._content(said, ())
                # Nobody can ask for this answer again, so its files are taken out of it now.
                inside = {
                    f"f{number}": part.raw
                    for number, part in enumerate(_file_parts(said, ()), 1)
                    if part.WhichOneof("content") == "raw"
                }
                kept = [
                    replace(file, content=inside[file.file_id])
                    for file in files
                    if file.file_id in inside
                ]
                return RemoteTask(
                    task_id="",
                    context_id=_context(said.context_id),
                    state=TaskState.COMPLETED,
                    text=text,
                    files=kept,
                    unreachable_files=len(files) - len(kept) + elsewhere,
                )
        raise InvalidAnswerError("The answer has neither a task nor a message")

    def parse_task(self, body: bytes) -> RemoteTask:
        """Read the answer to ``GetTask`` or ``CancelTask``."""
        return self._task(parse_answer(body, a2a_pb2.Task()))

    def find_file(self, body: bytes, file_id: str) -> FoundFile | None:
        """Find a file in the answer to ``GetTask``, by the ID that :meth:`parse_task` gave."""
        task = parse_answer(body, a2a_pb2.Task())
        for number, part in enumerate(_file_parts(task.status.message, task.artifacts), 1):
            if f"f{number}" == file_id:
                if part.WhichOneof("content") == "raw":
                    return FoundFile(content=part.raw)
                return FoundFile(target=self._own_target(part.url))
        return None

    def reader(self, task_id: str) -> EventReader:
        """Return what reads one stream about a task."""
        return EventReader(self, task_id)

    def _task(self, task: a2a_pb2.Task) -> RemoteTask:
        state = _STATES.get(task.status.state)
        if state is None or not _ID.fullmatch(task.id):
            raise InvalidAnswerError("The answer names no known task state")
        text, files, elsewhere = self._content(task.status.message, task.artifacts)
        needs_login = task.status.state == a2a_pb2.TASK_STATE_AUTH_REQUIRED
        asks = state is TaskState.INPUT_REQUIRED and not needs_login
        return RemoteTask(
            task_id=task.id,
            context_id=_context(task.context_id),
            state=state,
            text=text,
            code=NEEDS_LOGIN if needs_login else None,
            files=files,
            question=_question(task.status) if asks else None,
            unreachable_files=elsewhere,
        )

    def _content(
        self, message: a2a_pb2.Message, results: Sequence[a2a_pb2.Artifact]
    ) -> tuple[str, list[RemoteFile], int]:
        """Return the text, the files that can be opened, and how many others there are."""
        # Many agents say the answer in their last message and give it as a result as well.
        texts = dict.fromkeys(
            text.strip()
            for text in (_text(message.parts), *(_result(result.parts) for result in results))
        )
        files: list[RemoteFile] = []
        elsewhere = 0
        for number, part in enumerate(_file_parts(message, results), 1):
            if len(files) >= MAX_FILES or (
                part.WhichOneof("content") == "url" and self._own_target(part.url) is None
            ):
                elsewhere += 1
                continue
            files.append(
                RemoteFile(file_id=f"f{number}", filename=part.filename, media_type=part.media_type)
            )
        return "\n\n".join(filter(None, texts)), files, elsewhere

    def _own_target(self, url: str) -> str | None:
        """Return the target of an address of this agent's origin, or None for any other."""
        try:
            origin, target = parse_address(url)
        except InvalidIdentityError:
            return None
        return (target or "/") if origin == self.origin else None


@dataclass(frozen=True, slots=True)
class FoundFile:
    """A file of an answer: its content, or where the agent has it."""

    content: bytes | None = None
    # At the origin of the agent. None for an address of somebody else.
    target: str | None = None


class EventReader:
    """Reads one stream about a task: how it is, and what its results get.

    Whoever shows the text puts it together. An event says only what is new, because an agent
    can write thousands of them.
    """

    def __init__(self, endpoint: Endpoint, task_id: str) -> None:
        """Use :meth:`Endpoint.reader`."""
        self._endpoint = endpoint
        self._task_id = task_id
        # How long the text of every result is, and of all together.
        self._results: dict[str, int] = {}
        self._chars = 0
        self._remark = ""

    def read(self, data: bytes) -> list[RemoteTask | DraftUpdate | Remark]:
        """Read one event. Raises :class:`InvalidAnswerError`, also for another task."""
        event = parse_answer(self._endpoint.event(data), a2a_pb2.StreamResponse())
        about = {event.task.id, event.status_update.task_id, event.artifact_update.task_id} - {""}
        if about and about != {self._task_id}:
            raise InvalidAnswerError("The event is about another task")
        match event.WhichOneof("payload"):
            case "task":
                self._results, self._chars = {}, 0
                task, *_ = self._changed(event.task.status)
                # All that there is, also when it is nothing.
                updates: list[RemoteTask | DraftUpdate | Remark] = [
                    task,
                    DraftUpdate("", appends=False),
                    Remark(self._remark),
                ]
                for artifact in event.task.artifacts:
                    text = _result(artifact.parts)[: _MAX_DRAFT_CHARS - self._chars]
                    updates += self._written(artifact.artifact_id, text, appends=False)
                return updates
            case "status_update":
                return self._changed(event.status_update.status)
            case "artifact_update":
                update = event.artifact_update
                text = _result(update.artifact.parts)
                return self._written(update.artifact.artifact_id, text, appends=update.append)
        return []

    def _changed(self, status: a2a_pb2.TaskStatus) -> list[RemoteTask | DraftUpdate | Remark]:
        task = self._endpoint._task(a2a_pb2.Task(id=self._task_id, status=status))
        if task.state not in {TaskState.SUBMITTED, TaskState.WORKING}:
            # What it asks or answers is shown as a question and as the answer.
            return [task]
        remark = _text(status.message.parts)[:_MAX_DRAFT_CHARS] or self._remark
        if remark == self._remark:
            return [task]
        self._remark = remark
        return [task, Remark(remark)]

    def _written(
        self, result: str, text: str, *, appends: bool
    ) -> list[RemoteTask | DraftUpdate | Remark]:
        is_new = result not in self._results
        if self._chars + len(text) > _MAX_DRAFT_CHARS or (
            is_new and len(self._results) == _MAX_RESULTS
        ):
            return []
        if is_new or not appends:
            self._chars -= self._results.get(result, 0)
            self._results[result] = 0
        self._chars += len(text)
        self._results[result] += len(text)
        return [DraftUpdate(text, appends=appends and not is_new, result=result)]


# --------------------------------------------------------------------------------- the card


@dataclass(frozen=True, slots=True)
class ExternalCard:
    """What the Agent Card of an external agent says. The texts are as the agent wrote them."""

    name: str
    description: str
    provider: str
    version: str
    endpoint: Endpoint
    streaming: bool
    # Media types that the agent takes, as patterns such as ``image/*``.
    input_modes: tuple[str, ...]
    # Name and description of what it can do.
    skills: tuple[tuple[str, str], ...]
    # Whether it takes requests without any authentication, and how it takes others.
    is_open: bool
    auth: tuple[AuthOffer, ...] = ()


def takes_type(input_modes: Sequence[str], media_type: str) -> bool:
    """Whether an agent with these input modes takes files of a type."""
    kind = media_type.partition(";")[0].strip().lower()
    patterns = {mode.partition(";")[0].strip().lower() for mode in input_modes}
    # The generic type of bytes says that it takes files, and not which.
    return not patterns.isdisjoint(
        {kind, f"{kind.partition('/')[0]}/*", "*/*", "application/octet-stream"}
    )


def parse_card(body: bytes, origin: InstanceOrigin) -> ExternalCard:
    """Read an Agent Card that ``origin`` served. Raises :class:`UnusableCardError`."""
    try:
        card = parse_answer(body, a2a_pb2.AgentCard())
    except InvalidAnswerError:
        raise UnusableCardError(CardProblem.NOT_A_CARD) from None
    if not card.name.strip():
        raise UnusableCardError(CardProblem.NOT_A_CARD)
    if not card.supported_interfaces:
        raise UnusableCardError(CardProblem.OLD_VERSION)
    if any(extension.required for extension in card.capabilities.extensions):
        raise UnusableCardError(CardProblem.EXTENSION)
    is_open, offers = _auth(card)
    if not is_open and not offers:
        raise UnusableCardError(CardProblem.AUTHENTICATION)
    modes = {*card.default_input_modes, *(m for skill in card.skills for m in skill.input_modes)}
    return ExternalCard(
        name=card.name,
        description=card.description,
        provider=card.provider.organization,
        version=card.version,
        endpoint=_endpoint(card, origin),
        streaming=card.capabilities.streaming,
        input_modes=tuple(sorted(mode for mode in modes if len(mode) <= 200))[:100],
        skills=tuple((skill.name, skill.description) for skill in card.skills[:_MAX_SKILLS]),
        is_open=is_open,
        auth=offers,
    )


def _endpoint(card: a2a_pb2.AgentCard, origin: InstanceOrigin) -> Endpoint:
    """Choose the first address that this instance can use, in the order of the card."""
    problem = CardProblem.OLD_VERSION
    for interface in card.supported_interfaces:
        if interface.protocol_version.partition(".")[0] != "1":
            continue
        if interface.protocol_binding not in {binding.value for binding in Binding}:
            if problem is CardProblem.OLD_VERSION:
                problem = CardProblem.BINDING
            continue
        try:
            address, target = parse_address(interface.url)
        except InvalidIdentityError:
            address, target = None, ""
        if address != origin or "?" in target or not _is_tenant(interface.tenant):
            problem = CardProblem.ENDPOINT_ELSEWHERE
            continue
        binding = Binding(interface.protocol_binding)
        path = target.rstrip("/") if binding is Binding.HTTP_JSON else target
        return Endpoint(origin, binding, path, interface.tenant)
    raise UnusableCardError(problem)


def _is_tenant(value: str) -> bool:
    return re.fullmatch(r"(?:[A-Za-z0-9_\-][A-Za-z0-9._\-]{0,127})?", value) is not None


def _auth(card: a2a_pb2.AgentCard) -> tuple[bool, tuple[AuthOffer, ...]]:
    """Return whether the agent is open to everybody, and the ways in that are known here.

    A requirement can name several schemes, which are then needed together. Of those, none is
    known here.
    """
    schemes = card.security_schemes
    asked = [
        {name: list(scopes.list) for name, scopes in requirement.schemes.items()}
        for requirement in card.security_requirements
    ]
    is_open = not asked or {} in asked
    if not asked:
        # It says how one can authenticate, and not that one has to.
        asked = [{name: []} for name in schemes]
    offers: list[AuthOffer] = []
    for requirement in asked:
        if len(requirement) == 1:
            [(name, scopes)] = requirement.items()
            offer = _offer(schemes[name], scopes) if name in schemes else None
            if offer is not None and offer not in offers:
                offers.append(offer)
        if len(offers) == _MAX_OPTIONS:
            break
    return is_open, tuple(offers)


def _offer(scheme: a2a_pb2.SecurityScheme, scopes: Sequence[str]) -> AuthOffer | None:
    match scheme.WhichOneof("scheme"):
        case "http_auth_security_scheme":
            is_bearer = scheme.http_auth_security_scheme.scheme.lower() == "bearer"
            return AuthOffer("bearer") if is_bearer else None
        case "api_key_security_scheme":
            key = scheme.api_key_security_scheme
            header = key.name.lower()
            usable = (
                key.location.lower() == "header"
                and _HEADER_NAME.fullmatch(key.name) is not None
                and header not in _RESERVED_HEADERS
                and not header.startswith(_RESERVED_PREFIXES)
            )
            return AuthOffer("api_key", header=key.name) if usable else None
        case "oauth2_security_scheme":
            flows = scheme.oauth2_security_scheme.flows
            if flows.WhichOneof("flow") != "client_credentials":
                return None
            try:
                token_origin, target = parse_address(flows.client_credentials.token_url)
            except InvalidIdentityError:
                return None
            if len(scopes) > 50 or not all(_SCOPE.fullmatch(scope) for scope in scopes):
                return None
            return AuthOffer(
                "oauth2",
                token_url=f"{token_origin}{target or '/'}",
                scopes=tuple(sorted(set(scopes))),
            )
    return None


# -------------------------------------------------------------------------------- requests


def render_message(
    message_id: str, text: str, files: Sequence[MessageFile], context_id: str | None
) -> bytes:
    """Build a ``SendMessage`` request. An agent that has tasks answers it at once."""
    parts = [a2a_pb2.Part(text=text)] if text else []
    parts += [
        a2a_pb2.Part(raw=file.content, filename=file.filename, media_type=file.media_type)
        for file in files
    ]
    message = a2a_pb2.Message(message_id=message_id, role=a2a_pb2.ROLE_USER, parts=parts)
    if context_id is not None:
        message.context_id = context_id
    return _request(message)


def render_answer(
    message_id: str,
    task_id: str,
    context_id: str | None,
    *,
    answers: Sequence[Mapping[str, Any]] | None = None,
    text: str = "",
) -> bytes:
    """Build the request that answers what an agent asked, which is a message for its task."""
    said = [str(answer.get("custom_answer") or "") for answer in answers or ()]
    message = a2a_pb2.Message(
        message_id=message_id,
        role=a2a_pb2.ROLE_USER,
        task_id=task_id,
        parts=[a2a_pb2.Part(text="\n\n".join(filter(None, said)) or text)],
    )
    if context_id is not None:
        message.context_id = context_id
    return _request(message)


def _request(message: a2a_pb2.Message) -> bytes:
    how = a2a_pb2.SendMessageConfiguration(return_immediately=True)
    return _dump(MessageToDict(a2a_pb2.SendMessageRequest(message=message, configuration=how)))


# --------------------------------------------------------------------------------- helpers


class _RpcAnswer(msgspec.Struct):
    """An answer of JSON-RPC. Its result stays as it was sent, for the parser of A2A."""

    result: msgspec.Raw = msgspec.Raw()
    error: Any = None


def _rpc_answer(body: bytes) -> _RpcAnswer:
    try:
        check_values(body, MAX_CONTENT_VALUES)
        return msgspec.json.decode(body, type=_RpcAnswer)
    except (ValueError, RecursionError):
        raise InvalidAnswerError("The answer is no JSON-RPC") from None


def _context(value: str) -> str | None:
    """Return a context ID, which an agent may leave out."""
    if not value:
        return None
    if _ID.fullmatch(value) is None:
        raise InvalidAnswerError("The answer names a context that cannot be used")
    return value


def _file_parts(
    message: a2a_pb2.Message, results: Sequence[a2a_pb2.Artifact]
) -> list[a2a_pb2.Part]:
    parts = [*message.parts, *(part for result in results for part in result.parts)]
    return [part for part in parts if part.WhichOneof("content") in {"raw", "url"}]


def _text(parts: Sequence[a2a_pb2.Part]) -> str:
    """Return what the parts of a message say."""
    return "\n\n".join(said for part in parts if (said := _said(part)))


def _result(parts: Sequence[a2a_pb2.Part]) -> str:
    """Return the text of a result. What was appended to it while it was written are parts of
    their own, so they go together as they are."""
    text = ""
    for part in parts:
        said = _said(part)
        is_data = part.WhichOneof("content") == "data"
        text += f"\n\n{said}\n\n" if is_data else said
    return text


def _said(part: a2a_pb2.Part) -> str:
    match part.WhichOneof("content"):
        case "text":
            return str(part.text)
        case "data":
            # Shown as it is, because nobody here knows what it means.
            data = json.dumps(MessageToDict(part.data), ensure_ascii=False, indent=2)
            return f"```json\n{data[:_MAX_DATA_CHARS]}\n```"
    return ""


def _question(status: a2a_pb2.TaskStatus) -> TaskQuestion | None:
    """Make a question of the words with which an agent waits, or None if it says nothing.

    The protocol has no ID for a question, so its message names it.
    """
    text = _text(status.message.parts).replace("\0", "").strip()[:_MAX_QUESTION_CHARS]
    if not text:
        return None
    asked = json.dumps([status.message.message_id, status.timestamp.ToJsonString(), text])
    question: dict[str, Any] = {
        "id": "question",
        "header": None,
        "question": text,
        "options": [],
        "multiple": False,
        "allow_custom": True,
        "required": True,
    }
    return TaskQuestion(hashlib.sha256(asked.encode()).hexdigest()[:32], [question])


def _dump(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
