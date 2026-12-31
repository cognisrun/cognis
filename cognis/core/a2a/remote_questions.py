"""Asking here what an agent of another instance wants to know (spec section 11.4).

Its question becomes one of this instance, with the same way to whoever answers as the
question of a local agent: the person of the chat, or the agent that called the remote one,
which can answer it or pass it on (:mod:`cognis.core.notifications`).

The text of the question is foreign and passes :class:`ForeignText`. Its IDs are replaced,
because they are of no use to anybody here. The stored question keeps what each of them stands
for, and which question of the other instance it is.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from sqlalchemy.exc import IntegrityError

from cognis.core.a2a.messages import TaskQuestion
from cognis.core.a2a_remote import REMOTE_AGENT_ID, REMOTE_ANSWER_KEY
from cognis.core.federation.foreign_content import ForeignContentError, ForeignText
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import InstanceOrigin, origin_authority
from cognis.core.federation.instances import utc_now
from cognis.core.notifications import NotificationService
from cognis.core.question_sets import validate_reply_for_questions
from cognis.core.questions import QuestionOrigin

# With the clock of the other instance ahead or behind, at least this long.
_SHORTEST: Final = timedelta(minutes=1)
_LONGEST: Final = timedelta(days=1)


def local_question_id(task_id: str, question_id: str) -> str:
    """Name the question here, always the same for one question of one message."""
    return f"input_{hashlib.sha256(f'{task_id}:{question_id}'.encode()).hexdigest()[:32]}"


@dataclass(frozen=True, slots=True)
class LocalAnswer:
    """How a question here stands. Nothing is known about one that still waits."""

    # In the IDs of the other instance. None without an answer.
    answers: list[dict[str, Any]] | None = None
    # The text of an answer without a form.
    text: str = ""
    # The person does not want the work any more.
    stops: bool = False
    # It is over here without an answer. The other instance decides how it goes on.
    closed: bool = False


class RemoteQuestions:
    """Questions of remote agents to people and agents here."""

    def __init__(self, notifications: NotificationService) -> None:
        """``notifications`` stores the questions and brings them to whoever answers."""
        self._notifications = notifications

    async def ask(
        self,
        local_id: str,
        question: TaskQuestion,
        *,
        email: str,
        origin: InstanceOrigin,
        here: InstanceOrigin,
        conversation_id: str,
        session_id: str,
    ) -> None:
        """Ask it, unless somebody did. Raises :class:`ForeignContentError`."""
        questions, ids, context = await foreign_work(
            email, origin, _translated, ForeignText(origin, here=here), question
        )
        now = utc_now()
        expires_at = question.expires_at or now + _LONGEST
        expires_at = max(now + _SHORTEST, min(expires_at, now + _LONGEST))
        # Another controller can be faster.
        with contextlib.suppress(IntegrityError):
            await self._notifications.create_question(
                origin=QuestionOrigin(
                    conversation_id=conversation_id,
                    session_id=session_id,
                    agent_id=REMOTE_AGENT_ID,
                    tool_call_id=local_id,
                    tool_name="request_user_input",
                ),
                user_email=email,
                notification_id=local_id,
                payload={
                    "questions": questions,
                    "context": context,
                    "expires_at": expires_at.isoformat(),
                    REMOTE_ANSWER_KEY: {
                        "instance": origin_authority(origin),
                        "ids": ids,
                    },
                },
            )

    async def answer(self, local_id: str) -> LocalAnswer | None:
        """Return what became of a question, or None if it was never asked."""
        asked = await self._notifications.get(local_id)
        if asked is None:
            return None
        if asked.status != "resolved":
            return LocalAnswer()
        resolution = asked.resolution or {}
        if resolution.get("decision") != "continue":
            # Only this instance gives a reason, when nobody can answer any more.
            return LocalAnswer(closed=True, stops="reason" not in resolution)
        reply = validate_reply_for_questions(resolution, asked.payload["questions"])
        if reply["mode"] == "plain_text":
            return LocalAnswer(text=reply["answers"][0]["custom_answer"] or "")
        ids = asked.payload[REMOTE_ANSWER_KEY]["ids"]
        return LocalAnswer(answers=[_translated_back(ids, answer) for answer in reply["answers"]])

    async def close(self, local_id: str, *, reason: str) -> None:
        """Take a question back that nobody has to answer any more."""
        await self._notifications.mark_orphaned(local_id, reason=reason)
        self.forget(local_id)

    def forget(self, local_id: str) -> None:
        """Forget that somebody waits for the answer: no execution here ever does."""
        self._notifications.forget_pause(local_id)


def _translated(
    text: ForeignText, asked: TaskQuestion
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any] | None]:
    """Clean the questions and give them own IDs.

    Returns them, what the IDs stand for, and the context, cleaned as well.
    """
    translated, ids = [], {}
    for number, question in enumerate(asked.questions, 1):
        options = {f"o{n}": option for n, option in enumerate(question["options"], 1)}
        ids[f"q{number}"] = {
            "id": question["id"],
            "options": {name: option["id"] for name, option in options.items()},
        }
        translated.append(
            {
                **question,
                "id": f"q{number}",
                "header": _line(text, question["header"]),
                "question": _line(text, question["question"]),
                "options": [
                    {
                        "id": name,
                        "label": _line(text, option["label"]),
                        "description": _line(text, option["description"]),
                    }
                    for name, option in options.items()
                ],
            }
        )
    return translated, ids, text.clean(asked.context) if asked.context else None


def _line(text: ForeignText, value: str | None) -> str | None:
    if value is None:
        return None
    if not (cleaned := text.text(value)).strip():
        raise ForeignContentError("A question of another instance is empty")
    return cleaned


def _translated_back(ids: Mapping[str, Any], answer: Mapping[str, Any]) -> dict[str, Any]:
    question = ids[answer["question_id"]]
    return {
        "question_id": question["id"],
        "selected_option_ids": [
            question["options"][name] for name in answer["selected_option_ids"]
        ],
        "custom_answer": answer["custom_answer"],
    }
