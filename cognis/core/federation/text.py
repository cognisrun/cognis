"""Text of other instances, made safe to show in one line next to its origin."""

from __future__ import annotations

import unicodedata

MAX_NAME_LENGTH = 120
MAX_BIO_LENGTH = 280
MAX_TITLE_LENGTH = 300

# Joiners are format characters too, but emoji and several scripts need them.
_JOINERS = "\u200c\u200d"
# Letters and symbols that look like nothing, so a name of them would look empty.
_BLANK = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0")
_READ_PER_CHARACTER = 10


def clean_line(value: str, limit: int) -> str:
    """Return one line of plain text, at most ``limit`` characters, possibly empty.

    Removes what could hide, reorder or break up text: control and format characters,
    among them the bidirectional ones, unassigned and private characters. Whatever comes after
    many times the limit is not read.
    """
    kept = []
    for char in unicodedata.normalize("NFC", value[: _READ_PER_CHARACTER * limit]):
        category = unicodedata.category(char)
        if category in {"Cc", "Zl", "Zp"}:
            kept.append(" ")
        elif char in _JOINERS or (category[0] != "C" and char not in _BLANK):
            kept.append(char)
    line = " ".join("".join(kept).split())
    return line[:limit].strip(f" {_JOINERS}")
