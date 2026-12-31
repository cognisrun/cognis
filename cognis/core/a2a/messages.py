"""What messages between instances may carry, and what tasks look like. Both sides use it."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Final
from urllib.parse import quote

MAX_TEXT_LENGTH: Final = 100_000
MAX_FILES: Final = 10
# Of all files of a message together. They travel inside of it.
MAX_FILE_BYTES: Final = 10 * 1024 * 1024
# The text and everything around it, and the files in base64.
MAX_REQUEST_BYTES: Final = 512 * 1024 + MAX_FILE_BYTES * 4 // 3 + 4 * MAX_FILES

# An answer with its text, which one event of a session holds, and the list of its files.
MAX_ANSWER_BYTES: Final = 4 * 1024 * 1024
# What is kept of its text, below what one event of a session can hold. The same for a draft.
MAX_ANSWER_CHARS: Final = 700 * 1024
# What a message has besides its files: the text, the answers to a question, and metadata.
MAX_MESSAGE_VALUES: Final = 20_000

AGENTS_PATH: Final = "/a2a/v1/agents"

# The extension of A2A by which an agent asks with a list of questions and options. A caller
# that names it in ``A2A-Extensions`` can show and answer them; nobody else is asked.
QUESTIONS_EXTENSION: Final = "https://cognis.run/a2a/questions/v1"
# The artifact that holds the text of an answer while it is written. An update without
# ``append`` replaces all of it, also with nothing. The answer itself is in the last status.
DRAFT_ARTIFACT_ID: Final = "draft"
DRAFT_EXTENSION: Final = "https://cognis.run/a2a/draft/v1"
# What an agent asks at once: the questions, their options, and the context as JSON.
MAX_QUESTIONS: Final = 20
MAX_OPTIONS: Final = 50
MAX_QUESTION_BYTES: Final = 32 * 1024

# What a caller reads about a tool at work. A tool's own name can say what the owner has
# connected, so every other one is only ``ANY_TOOL``.
TOOL_WORDS: Final = {
    "get_current_datetime": "date and time",
    "convert_timezone": "date and time",
    "date_arithmetic": "date and time",
    "format_datetime": "date and time",
    "web_search": "web search",
    "web_fetch": "web page",
    "write_deliverable": "document",
    "attach_artifact": "attachment",
}
ANY_TOOL: Final = "a tool"

# What a number in JSON holds exactly. A choice with it is the last one: the person deletes the
# chat.
MAX_CHOICE_NUMBER: Final = 2**53 - 1

# On a message to an agent of a project: a :class:`ChatChoice` for the conversation that
# begins with it.
PROJECT_CHAT: Final = "https://cognis.run/ns/project-chat"


def agent_path(agent_id: str) -> str:
    """Return where an instance serves an agent."""
    return f"{AGENTS_PATH}/{quote(agent_id, safe='')}"


class Operation(StrEnum):
    """What this side asks of an agent elsewhere, named like A2A names it."""

    SEND = "SendMessage"
    GET = "GetTask"
    CANCEL = "CancelTask"
    SUBSCRIBE = "SubscribeToTask"

    def http(self, task_id: str = "") -> tuple[str, str]:
        """Return the method and the path below the agent's address (HTTP+JSON binding)."""
        task = f"/tasks/{quote(task_id, safe='')}"
        match self:
            case Operation.SEND:
                return "POST", "/message:send"
            case Operation.GET:
                return "GET", task
            case Operation.CANCEL:
                return "POST", f"{task}:cancel"
            case Operation.SUBSCRIBE:
                return "GET", f"{task}:subscribe"


class TaskState(StrEnum):
    """The state of a task, named like A2A names it."""

    SUBMITTED = "submitted"
    WORKING = "working"
    # It works on an open question to the caller. In ``a2a_tasks`` this is ``working`` with a
    # ``question_id``.
    INPUT_REQUIRED = "input_required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class ChatChoice:
    """Who in a project sees a person's chat with one of its agents, as the person chose it.

    Both instances keep the last choice with the conversation. A later one has a higher number,
    so a request or message that arrives late does not undo it.
    """

    shared: bool = False
    number: int = 0

    def render(self) -> dict[str, Any]:
        """Return what a message says about it."""
        return {"visibility": "project" if self.shared else "private", "number": self.number}

    @classmethod
    def parse(cls, value: Any) -> ChatChoice:
        """Read what a message says. Whatever is not clear is private."""
        if not isinstance(value, Mapping):
            return cls()
        number = value.get("number")
        if not isinstance(number, int | float) or not 0 <= number <= MAX_CHOICE_NUMBER:
            return cls()
        return cls(value.get("visibility") == "project", int(number))

    @classmethod
    def of(cls, conversation: Any) -> ChatChoice:
        """Return the last choice for a conversation. Until there is one, how it began."""
        if conversation.project_choice is None:
            return cls(conversation.visibility == "project")
        return cls(bool(conversation.project_choice_shared), conversation.project_choice)

    def keep(self, conversation: Any) -> None:
        """Store it with a conversation whose row is locked."""
        conversation.project_choice = self.number
        conversation.project_choice_shared = self.shared


@dataclass(frozen=True, slots=True)
class TaskQuestion:
    """What the agent wants to know before it goes on."""

    question_id: str
    # As :func:`cognis.core.question_sets.normalize_questions` returns them.
    questions: list[dict[str, Any]]
    context: dict[str, Any] | None = None
    expires_at: datetime | None = None


def check_questions(questions: list[dict[str, Any]], context: dict[str, Any] | None) -> None:
    """Raise ``ValueError`` for a question that cannot be sent to another instance."""
    if len(questions) > MAX_QUESTIONS or any(
        len(question["options"]) > MAX_OPTIONS for question in questions
    ):
        raise ValueError(
            f"at most {MAX_QUESTIONS} questions with {MAX_OPTIONS} options each are possible"
        )
    # Also refuses numbers and text that JSON cannot carry.
    text = json.dumps([questions, context], ensure_ascii=False, allow_nan=False)
    if len(text.encode()) > MAX_QUESTION_BYTES or "\\u0000" in text:
        raise ValueError(
            f"questions and context must be text of at most {MAX_QUESTION_BYTES} bytes"
        )


@dataclass(frozen=True, slots=True)
class MessageFile:
    """A file that a person sends with a message. All of it is what they claim."""

    filename: str
    media_type: str
    content: bytes


@dataclass(frozen=True, slots=True)
class RemoteFile:
    """A file of a result, as the instance that made it describes it."""

    file_id: str
    filename: str
    media_type: str
    # Only when it came with an answer that nobody can ask for again.
    content: bytes | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class RemoteTask:
    """What another instance says about a task that it works on for somebody here."""

    # Empty when an external agent answered at once, without a task.
    task_id: str
    context_id: str | None
    state: TaskState
    # The answer of a completed task.
    text: str = ""
    # Why a task has no answer. Only codes that this side knows mean anything.
    code: str | None = None
    files: list[RemoteFile] = field(default_factory=list)
    # While it works: its own words for its tools, whether it waits for its owner, and what it
    # asks.
    working_on: list[str] = field(default_factory=list)
    waits_for_owner: bool = False
    question: TaskQuestion | None = None
    # Files of an external agent that nobody here can open: they are at the address of somebody
    # else, or at one that an answer without a task named.
    unreachable_files: int = 0

    @property
    def is_over(self) -> bool:
        """Whether nothing about it changes any more."""
        return self.state not in {
            TaskState.SUBMITTED,
            TaskState.WORKING,
            TaskState.INPUT_REQUIRED,
        }


@dataclass(frozen=True, slots=True)
class DraftUpdate:
    """What an agent writes. ``appends``, or replaces everything that was sent before."""

    text: str
    appends: bool
    # An external agent can write several results at the same time. This is about one of them
    # and leaves the others. They are shown in the order in which they began.
    result: str | None = None


@dataclass(frozen=True, slots=True)
class Remark:
    """What an external agent says about its work. It is shown until there is a result."""

    text: str
