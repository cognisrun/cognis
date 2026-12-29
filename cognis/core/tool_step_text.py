"""The engine's own words for a tool step that has no summary of its own.

They tell an operator which tool ran. They are no result: a person never reads them.
"""

from __future__ import annotations

import re

_LINE = re.compile(r"\s*Tool '[^'\n]+' (?:completed\.|failed\.|failed: )")


def tool_completed(tool_name: str) -> str:
    """What a tool step without a summary says when its call succeeded."""
    return f"Tool '{tool_name}' completed."


def tool_failed(tool_name: str, detail: str = "") -> str:
    """What a tool step without a summary says when its call failed."""
    return f"Tool '{tool_name}' failed: {detail}" if detail else f"Tool '{tool_name}' failed."


def without_tool_line(text: str | None) -> str | None:
    """``text`` as a person reads it: without the engine's line, or None when that was all."""
    if not text:
        return None
    return _LINE.sub("", text, count=1).strip() or None if _LINE.match(text) else text
