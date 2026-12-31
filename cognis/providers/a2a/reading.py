"""Reading JSON of another side as messages of A2A. That side decides how large it is.

What the ``a2a-sdk`` does with one value takes some microseconds, and what the parser of JSON
does with all of them lets nothing else in this process run. So what nobody honest sends is
refused before. The rest can still take a second and belongs in a thread, see
:func:`cognis.core.federation.foreign_work.foreign_work`.
"""

from __future__ import annotations

from typing import Any, Final

import msgspec
from google.protobuf.json_format import ParseDict  # type: ignore[import-untyped]
from google.protobuf.message import Message  # type: ignore[import-untyped]

from cognis.core.a2a.messages import MAX_ANSWER_BYTES, MAX_ANSWER_CHARS
from cognis.core.federation.wire import MAX_CONTENT_VALUES, check_values

# The members of A2A, in both spellings, that lead to the parts of a message or result.
_TO_PARTS: Final = frozenset(
    [
        "task",
        "message",
        "status",
        "statusUpdate",
        "status_update",
        "artifacts",
        "artifact",
        "artifactUpdate",
        "artifact_update",
        "history",
        "parts",
    ]
)


def read_message[M: Message](body: bytes, message: M, *, max_values: int = MAX_CONTENT_VALUES) -> M:
    """Fill ``message`` and return it. Members that nobody here knows are ignored.

    Everything but the content of files has room in ``MAX_ANSWER_BYTES``, and a text that is
    longer than ``MAX_ANSWER_CHARS`` loses its end. Raises ``ValueError``, which never quotes
    the content.
    """
    check_values(body, max_values)
    try:
        content = msgspec.json.decode(body)
        fits = isinstance(content, dict) and len(body) - _shorten(content) <= MAX_ANSWER_BYTES
        if fits:
            ParseDict(content, message, ignore_unknown_fields=True)
    except Exception:
        # Like ``Parse`` of the same module: a value of an unexpected kind can raise anything.
        raise ValueError("The JSON is not valid A2A") from None
    if not fits:
        raise ValueError("The JSON is no message, or too long for one")
    return message


def _shorten(content: dict[str, Any]) -> int:
    """Cut every text that is too long, and count the letters that are content of files."""
    in_files = 0
    # Each with whether its members can be parts, or lead to them.
    waiting: list[tuple[Any, bool]] = [(content, True)]
    while waiting:
        value, has_parts = waiting.pop()
        for name, item in value.items() if isinstance(value, dict) else enumerate(value):
            if isinstance(item, dict | list):
                waiting.append((item, has_parts and (isinstance(name, int) or name in _TO_PARTS)))
            elif name == "raw" and has_parts and isinstance(item, str):
                in_files += len(item)
            elif isinstance(item, str) and len(item) > MAX_ANSWER_CHARS:
                # One more, by which whoever shows it knows that there was more.
                value[name] = item[: MAX_ANSWER_CHARS + 1]
    return in_files
