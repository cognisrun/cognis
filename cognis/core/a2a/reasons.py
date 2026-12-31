"""Why a message to an agent elsewhere got no answer, in words of this instance (spec 11.4).

Nothing in these texts comes from the other side. Agents of other Cognis instances and external
agents have the same reasons, and a text each, because a person can do different things about it.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

from cognis.core.a2a.messages import MAX_FILE_BYTES, MAX_FILES, MAX_TEXT_LENGTH
from cognis.core.a2a_remote import RemoteTurnError


class Reason(StrEnum):
    """Why there is no answer."""

    UNAVAILABLE = "remote_agent_unavailable"
    INACTIVE = "remote_agent_instance_inactive"
    ACCESS_ENDED = "remote_agent_access_ended"
    NOT_OFFERED = "remote_agent_not_offered"
    REFUSED = "remote_agent_refused"
    BUSY = "remote_agent_busy"
    LIMITED = "remote_agent_limit"
    NOT_ACCEPTED = "remote_agent_message_not_accepted"
    TOO_LARGE = "remote_agent_message_too_large"
    CANCELED = "remote_agent_canceled"
    NO_ANSWER = "remote_agent_no_answer"
    INCOMPLETE = "remote_agent_incomplete_answer"
    REJECTED = "remote_agent_rejected"
    FAILED = "remote_agent_failed"
    UNUSABLE = "remote_agent_unusable_answer"
    TIMEOUT = "remote_agent_timeout"
    LOST = "remote_agent_result_lost"
    FILE_GONE = "remote_agent_file_gone"


_TOO_LARGE: Final = (
    f"holds up to {MAX_TEXT_LENGTH} characters and {MAX_FILES} files with "
    f"{MAX_FILE_BYTES // 1024 // 1024} MB together, and no recordings."
)

# What a person or an agent here reads about an agent of another Cognis instance.
REASONS: Final[Mapping[Reason, str]] = {
    Reason.UNAVAILABLE: "The other Cognis does not answer. It is not known whether the message "
    "arrived. Try again later: the agent gets it only once.",
    Reason.INACTIVE: "This Cognis does not work with the other one at the moment.",
    Reason.ACCESS_ENDED: "This agent is no longer shared with you.",
    Reason.NOT_OFFERED: "The agent is not available at the moment. Its owner may have turned it "
    "off, or the other Cognis does not take requests.",
    Reason.REFUSED: "The other Cognis refused the message. It may not work with this one.",
    Reason.BUSY: "The agent still works on something else. Try again later.",
    Reason.LIMITED: "You reached the limit of messages to this agent or to the other Cognis. "
    "Try again later.",
    Reason.NOT_ACCEPTED: "The other Cognis cannot take this message. One of the two may need an "
    "update.",
    Reason.TOO_LARGE: f"A message to an agent of another Cognis {_TOO_LARGE}",
    Reason.CANCELED: "The work was stopped on the other side.",
    Reason.NO_ANSWER: "The agent ended its work without an answer.",
    Reason.INCOMPLETE: "The agent could not finish its answer.",
    Reason.REJECTED: "The agent did not take this message.",
    Reason.FAILED: "The agent could not do this.",
    Reason.UNUSABLE: "The other Cognis sent something that this one does not understand. One of "
    "the two may need an update.",
    Reason.TIMEOUT: "The agent did not finish within a day, so this Cognis stopped waiting.",
    Reason.LOST: "The agent answered, but the answer could not be stored here.",
    Reason.FILE_GONE: "A file of this message no longer exists.",
}


class RemoteTaskError(RemoteTurnError):
    """A message got no answer. The text is one of :data:`REASONS`."""

    def __init__(self, reason: Reason) -> None:
        """``reason`` is also the error code of the turn."""
        super().__init__(reason, REASONS[reason], recoverable=reason is not Reason.ACCESS_ENDED)
        self.reason = reason


class ExternalReason(StrEnum):
    """What can go wrong with an external agent only."""

    OUTCOME_UNKNOWN = "remote_agent_outcome_unknown"
    REVIEW = "remote_agent_needs_review"
    CREDENTIAL = "remote_agent_credential"
    NEEDS_LOGIN = "remote_agent_needs_login"
    NO_SUCH_FILES = "remote_agent_takes_no_such_files"


# An agent outside Cognis does not have to recognize a repeated message. The SDK of the
# protocol does not (section 11.5).
_TWICE: Final = "Trying again can do the work a second time."

# The same about an external agent, which belongs to the person who added it.
EXTERNAL_REASONS: Final[Mapping[Reason | ExternalReason, str]] = {
    Reason.UNAVAILABLE: "The external agent cannot be reached, so it did not get the message. Try "
    "again later.",
    Reason.INACTIVE: "Your administrator does not allow this external agent at the moment.",
    Reason.ACCESS_ENDED: "This external agent was removed. Add it again to go on.",
    Reason.NOT_OFFERED: "The external agent does not know this conversation or is not available "
    "at the moment. Start a new conversation, or try again later.",
    Reason.REFUSED: "The external agent refused the message. Check its credential.",
    Reason.BUSY: "The external agent still works on something else. Try again later.",
    Reason.LIMITED: "The external agent takes no more messages at the moment. Try again later.",
    Reason.NOT_ACCEPTED: "The external agent cannot take this message.",
    Reason.TOO_LARGE: f"A message to an external agent {_TOO_LARGE}",
    Reason.CANCELED: "The external agent stopped this work.",
    Reason.NO_ANSWER: "The external agent ended its work without an answer.",
    Reason.INCOMPLETE: "The external agent could not finish its answer.",
    Reason.REJECTED: "The external agent did not take this message.",
    Reason.FAILED: "The external agent could not do this.",
    Reason.UNUSABLE: "The external agent sent something that this Cognis does not understand. "
    f"It may have done the work. {_TWICE}",
    Reason.TIMEOUT: "The external agent did not finish within a day, so this Cognis stopped "
    f"waiting. {_TWICE}",
    Reason.LOST: f"The external agent answered, but the answer could not be stored here. {_TWICE}",
    Reason.FILE_GONE: "A file of this message no longer exists.",
    ExternalReason.OUTCOME_UNKNOWN: "The external agent did not say how this ended. It is not "
    f"known whether it did the work. Check that before you try again. {_TWICE}",
    ExternalReason.REVIEW: "The external agent changed what it asks for. Review it under Agents "
    "before you go on.",
    ExternalReason.CREDENTIAL: "The credential for this external agent cannot be used. Choose "
    "another one under Agents.",
    ExternalReason.NEEDS_LOGIN: "The external agent wants somebody to sign in, which this Cognis "
    "cannot do for it.",
    ExternalReason.NO_SUCH_FILES: "The external agent does not take files of this kind.",
}


class ExternalTaskError(RemoteTurnError):
    """The same for an external agent. The text is one of :data:`EXTERNAL_REASONS`."""

    def __init__(self, reason: Reason | ExternalReason) -> None:
        """``reason`` is also the error code of the turn."""
        super().__init__(
            reason, EXTERNAL_REASONS[reason], recoverable=reason is not Reason.ACCESS_ENDED
        )
        self.reason = reason


# Ends after which nobody here can say whether the agent did the work.
OUTCOME_UNKNOWN: Final[frozenset[str]] = frozenset(
    {
        ExternalReason.OUTCOME_UNKNOWN.value,
        Reason.UNUSABLE.value,
        Reason.TIMEOUT.value,
        Reason.LOST.value,
    }
)


def turn_error(code: str | None, *, external: bool) -> RemoteTurnError:
    """Return the error of a message that ended with this code."""
    if not external:
        return RemoteTaskError(Reason(code or Reason.FAILED))
    known: Mapping[str, Reason | ExternalReason] = {r.value: r for r in EXTERNAL_REASONS}
    return ExternalTaskError(known[code or Reason.FAILED])
