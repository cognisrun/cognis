"""Middle-truncation utility for tool outputs.

Preserves the head and tail of large text, removing the middle.
This keeps headers/initial output and final results/exit codes —
both more useful than arbitrary middle content.

When a token counter is available, callers can provide a token budget so the
result stays under an approximate token ceiling instead of only a char ceiling.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from cognis.core.tool_output_recovery import format_recovery_hint

# Minimum size below which middle-truncation is pointless — just
# return the full text.  The marker itself takes ~120-200 chars.
_MIN_TRUNCATION_SIZE = 500

_SAFE_ANCHOR_RE = re.compile(r"[^A-Za-z0-9._:-]+")


def middle_truncate(
    text: str,
    max_chars: int,
    *,
    call_id: str | None = None,
    head_ratio: float = 0.5,
    token_counter: Callable[[str], int] | None = None,
    max_tokens: int | None = None,
    anchors: Sequence[str] | None = None,
    anchors_available: bool | None = None,
    continuation: str | None = None,
) -> tuple[str, bool]:
    """Truncate *text* preserving head and tail, removing the middle.

    Returns ``(truncated_text, was_truncated)``.

    *head_ratio* controls the split between head and tail (default 50/50).
    With *continuation* only the head is kept, followed by a partial-view
    notice that ends with that text (how the producer continues past the cut):
    for paged output such as a file, a missing middle would mislead.
    If *call_id* is provided, the truncation marker tells the LLM how to
    recover the full output via ``read_tool_output``.
    *anchors* is an optional sequence of real anchor names discovered for
    this output; up to ``_MAX_INLINE_ANCHORS`` of them are listed inline so
    the model can recall a specific section without first calling
    ``list_tool_output_anchors``.
    """

    if len(text) <= max_chars or max_chars < _MIN_TRUNCATION_SIZE:
        return text, False

    if token_counter is not None and max_tokens is not None and max_tokens > 0:
        return _middle_truncate_by_tokens(
            text,
            max_chars=max_chars,
            max_tokens=max_tokens,
            token_counter=token_counter,
            call_id=call_id,
            head_ratio=head_ratio,
            anchors=anchors,
            anchors_available=anchors_available,
            continuation=continuation,
        )

    return _middle_truncate_chars(
        text,
        max_chars,
        call_id=call_id,
        head_ratio=head_ratio,
        anchors=anchors,
        anchors_available=anchors_available,
        continuation=continuation,
    )


def _middle_truncate_chars(
    text: str,
    max_chars: int,
    *,
    call_id: str | None = None,
    head_ratio: float = 0.5,
    anchors: Sequence[str] | None = None,
    anchors_available: bool | None = None,
    continuation: str | None = None,
) -> tuple[str, bool]:
    """Char-budget middle truncation helper."""

    if continuation is not None:
        return _head_truncate_chars(
            text,
            max_chars,
            call_id=call_id,
            anchors=anchors,
            continuation=continuation,
        )
    # Reserve space for the marker line
    marker = _build_marker(len(text), call_id, anchors=anchors, anchors_available=anchors_available)
    available = max_chars - len(marker)
    if available < 100:
        # Not enough room for meaningful head+tail — fall back to head-only
        return text[:max_chars], True

    head_size = _snap_head_to_newline(text, int(available * head_ratio))
    tail_size = _snap_tail_to_newline(text, available - head_size)

    # Not text[-tail_size:]: an empty tail (the window's only newline ends the
    # text) would slice the whole text back in.
    return text[:head_size] + marker + text[len(text) - tail_size :], True


def _head_truncate_chars(
    text: str,
    max_chars: int,
    *,
    call_id: str | None,
    anchors: Sequence[str] | None,
    continuation: str,
) -> tuple[str, bool]:
    # Reserve the notice at its largest (the shown count has at most as many
    # digits as the total), then cut after the last whole line: the notice
    # tells the reader to continue at the next line, so a partial last line
    # would be skipped.
    reserve = len(_build_head_marker(len(text), len(text), call_id, anchors, continuation))
    available = max_chars - reserve
    if available < 100:
        return text[:max_chars], True
    newline = text.rfind("\n", 0, available)
    head_size = newline + 1 if newline >= 0 else available
    marker = _build_head_marker(head_size, len(text), call_id, anchors, continuation)
    return text[:head_size] + marker, True


def _build_head_marker(
    shown_chars: int,
    total_chars: int,
    call_id: str | None,
    anchors: Sequence[str] | None,
    continuation: str,
) -> str:
    parts = [
        f"\n\n[Partial view: the first {shown_chars:,} of {total_chars:,} characters "
        f"are shown. {continuation}"
    ]
    if call_id:
        anchor_names = _safe_anchors(anchors)
        parts.append(
            " "
            + format_recovery_hint(
                call_id, anchor_names=anchor_names, anchors_available=bool(anchor_names)
            )
        )
    parts.append("]\n")
    return "".join(parts)


def _snap_head_to_newline(text: str, size: int) -> int:
    if size <= 0 or size >= len(text):
        return size
    window_start = max(0, size - 2000)
    newline = text.rfind("\n", window_start, size)
    return newline + 1 if newline >= 0 else size


def _snap_tail_to_newline(text: str, size: int) -> int:
    if size <= 0 or size >= len(text):
        return size
    start = len(text) - size
    window_end = min(len(text), start + 2000)
    newline = text.find("\n", start, window_end)
    return len(text) - newline - 1 if newline >= 0 else size


def _middle_truncate_by_tokens(
    text: str,
    *,
    max_chars: int,
    max_tokens: int,
    token_counter: Callable[[str], int],
    call_id: str | None,
    head_ratio: float,
    anchors: Sequence[str] | None = None,
    anchors_available: bool | None = None,
    continuation: str | None = None,
) -> tuple[str, bool]:
    """Approximate token-budget truncation using iterative char scaling.

    Only candidates are counted, never the whole text: each is at most
    ``max_chars`` long, while counting a multi-megabyte output held the event
    loop for seconds.
    """

    candidate_chars = max_chars
    truncated, _ = _middle_truncate_chars(
        text,
        candidate_chars,
        call_id=call_id,
        head_ratio=head_ratio,
        anchors=anchors,
        anchors_available=anchors_available,
        continuation=continuation,
    )

    for _ in range(5):
        try:
            current_tokens = token_counter(truncated)
        except Exception:
            break
        if current_tokens <= max_tokens:
            return truncated, True
        scale = max_tokens / max(1, current_tokens)
        candidate_chars = max(_MIN_TRUNCATION_SIZE, int(candidate_chars * scale * 0.95))
        truncated, _ = _middle_truncate_chars(
            text,
            candidate_chars,
            call_id=call_id,
            head_ratio=head_ratio,
            anchors=anchors,
            anchors_available=anchors_available,
            continuation=continuation,
        )

    return truncated, True


def _build_marker(
    total_chars: int,
    call_id: str | None,
    *,
    anchors: Sequence[str] | None = None,
    anchors_available: bool | None = None,
) -> str:
    parts = [f"\n\n... [middle truncated: {total_chars:,} chars total"]
    if call_id:
        anchor_names = _safe_anchors(anchors)
        parts.append(
            ". "
            + format_recovery_hint(
                call_id, anchor_names=anchor_names, anchors_available=bool(anchor_names)
            )
        )
    parts.append("] ...\n\n")
    return "".join(parts)


def _safe_anchors(anchors: Sequence[str] | None) -> list[str]:
    anchor_names: list[str] = []
    seen: set[str] = set()
    for value in anchors or []:
        if not isinstance(value, str):
            continue
        name = _SAFE_ANCHOR_RE.sub("-", value.strip()).strip("-")[:120].rstrip("-")
        if name and name not in seen:
            anchor_names.append(name)
            seen.add(name)
    return anchor_names
