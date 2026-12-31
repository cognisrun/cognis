"""What every adapter does the same way with Cognis messages."""

from __future__ import annotations

from collections.abc import Sequence

from cognis.providers.llm.harness_contracts import HarnessMessage, HarnessTextBlock

# The result of a call that was given up before it returned.
INTERRUPTED = "The call was interrupted before it returned a result."
# Follows the system prompt.
HOST_NOTE = (
    "The environment section and any file paths that the harness adds describe the machine "
    "that hosts this session, not the place where your tools run."
)


def plain_text(message: HarnessMessage) -> str:
    """Return the text of a message."""

    return "\n".join(b.text for b in message.content if isinstance(b, HarnessTextBlock))


def split_delta(
    delta: Sequence[HarnessMessage],
) -> tuple[list[HarnessMessage], list[HarnessMessage]]:
    """Split into history and the user text and notices after the last answer or result."""

    end = max((n for n, m in enumerate(delta, 1) if m.role in {"assistant", "tool"}), default=0)
    return list(delta[:end]), list(delta[end:])
