"""Strict decoding of JSON and base64url received from other instances."""

from __future__ import annotations

import base64
import math
import re
from typing import Any, Final

from cognis import json_codec as json

# More than any message of the protocol has, and few enough to read on the event loop.
MAX_VALUES: Final = 10_000
# Of an answer with the content of a document, a chat or an agent, which is read in a thread.
# As text, so many are longer than anything that people are shown.
MAX_CONTENT_VALUES: Final = 200_000
# An answer of 4 MB in another script has fewer, also when every letter of it is escaped.
_MAX_ESCAPES: Final = 1_000_000
# Between two of these, other threads have a turn.
_SLICE: Final = 256 * 1024

_BASE64URL = re.compile(r"[A-Za-z0-9_-]*")
# Everything that neither begins or ends a text in JSON nor adds a value.
_NEITHER: Final = bytes(set(range(256)) - set(b'"[{,'))


def encode_base64url(data: bytes) -> str:
    """Encode without padding, as JOSE does."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def decode_base64url(value: str) -> bytes:
    """Decode the one canonical unpadded spelling, or raise ``ValueError``."""
    if _BASE64URL.fullmatch(value) is None or len(value) % 4 == 1:
        raise ValueError("Not canonical base64url")
    data = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if encode_base64url(data) != value:
        raise ValueError("Not canonical base64url")
    return data


def check_values(data: bytes, limit: int) -> None:
    """Raise ``ValueError`` for JSON with more than about ``limit`` values, before it is parsed.

    A value of two bytes can cost a thousand times as much as a letter of a text, so the size
    alone does not say how long the parsing takes, and while it does nothing else runs.
    Escaped characters are limited for the same reason.
    """
    if _count(data, b"\\") > _MAX_ESCAPES:
        raise ValueError("JSON has too many escaped characters")
    if _count(data, b",") + _count(data, b"[") + _count(data, b"{") <= limit:
        return
    # Some of them are in texts.
    found = start = 0
    in_text = False
    while start < len(data):
        part = data[start : start + _SLICE]
        if (len(part) - len(part.rstrip(b"\\"))) % 2:
            # The next character is escaped.
            part = data[start : start + _SLICE + 1]
        start += len(part)
        # What is escaped neither ends a text nor counts.
        marks = part.replace(b"\\\\", b"").replace(b'\\"', b"").translate(None, _NEITHER)
        pieces = marks.split(b'"')
        found += sum(map(len, pieces[in_text::2]))
        if found > limit:
            raise ValueError("JSON has too many values")
        in_text ^= len(pieces) % 2 == 0


def _count(data: bytes, mark: bytes) -> int:
    return sum(data.count(mark, at, at + _SLICE) for at in range(0, len(data), _SLICE))


def load_json_object(data: bytes, *, max_values: int = MAX_VALUES) -> dict[str, Any]:
    """Parse one UTF-8 JSON object, or raise ``ValueError``.

    Repeated members are refused because parsers disagree on which one counts. Half of an
    escaped surrogate pair and a number out of range are refused because they cannot be
    written as JSON again.
    """
    check_values(data, max_values)
    text = data.decode("utf-8")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_unique_members,
            parse_constant=_refuse_constant,
            parse_float=_finite,
        )
        if "\\ud" in text or "\\uD" in text:
            json.dumps(value, ensure_ascii=False).encode("utf-8")
    except RecursionError:
        raise ValueError("JSON is nested too deeply") from None
    if not isinstance(value, dict):
        raise ValueError("JSON is not an object")
    return value


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError("JSON repeats an object member")
    return members


def _finite(number: str) -> float:
    value = float(number)
    if math.isinf(value):
        raise ValueError("JSON contains a number out of range")
    return value


def _refuse_constant(name: str) -> None:
    raise ValueError(f"JSON contains {name}")
