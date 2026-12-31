"""Conversation topic icons: the allowlist, parsing, validation and lazy backfill.

Icons are Lucide names from a curated allowlist, stored as ``lucide:<name>``.
``ui/scripts/generate-conversation-icons.mjs`` writes the allowlist file this
module reads and the UI chunk that renders the same names.
"""

from __future__ import annotations

import json
import logging
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any

from sqlalchemy.orm.attributes import flag_modified

from cognis.core.a2a_remote import is_remote_agent_conversation

logger = logging.getLogger(__name__)

ICON_PREFIX = "lucide:"
ICON_SOURCES = ("unset", "cognis", "manual")

_ALLOWLIST_PATH = Path(__file__).with_name("conversation_icon_names.json")
ALLOWED_ICON_NAMES: tuple[str, ...] = tuple(
    json.loads(_ALLOWLIST_PATH.read_text(encoding="utf-8"))["names"]
)
_ALLOWED = frozenset(ALLOWED_ICON_NAMES)


def icon_id(name: str) -> str:
    """Return the stored ID for an allowlisted icon name."""

    return f"{ICON_PREFIX}{name}"


def normalize_icon_input(value: str | None) -> str | None:
    """Validate a caller-supplied icon; return its stored ID, or None to clear it.

    Accepts ``lucide:<name>`` or a bare allowlisted name. Raises ``ValueError``
    for anything else, so REST and agent tools reject the same values.
    """

    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    name = text[len(ICON_PREFIX) :] if text.startswith(ICON_PREFIX) else text
    if name not in _ALLOWED:
        raise ValueError(
            f"Unknown conversation icon {value!r}; use lucide:<name> with a name from the allowlist"
        )
    return icon_id(name)


def parse_model_icon_line(line: str) -> str | None:
    """Return the stored ID for a model-written icon line, or None when it is not allowlisted."""

    name = line.strip().strip("`'\".").strip().lower()
    if name.startswith(ICON_PREFIX):
        name = name[len(ICON_PREFIX) :]
    return icon_id(name) if name in _ALLOWED else None


ICON_LINE_LABEL = "Icon:"
_ICON_LINE = re.compile(r"\s*icon\s*:(.*)", re.IGNORECASE)


def split_title_and_icon(output: str) -> tuple[str, str | None]:
    """Split a title-call output into the raw title text and an optional icon ID.

    The icon slot is a last line labelled ``Icon:`` after at least one title
    line: an allowlisted name there becomes the icon, anything else means no
    icon. Every other line is title text, joined as before, so a missing or bad
    icon line never loses or changes the title.
    """

    lines = [line for line in output.splitlines() if line.strip()]
    match = _ICON_LINE.fullmatch(lines[-1]) if len(lines) > 1 else None
    if match is not None:
        return " ".join(lines[:-1]), parse_model_icon_line(match.group(1))
    return " ".join(lines), None


def apply_manual_title_and_icon(
    row: Any, *, title: str | None, set_icon: bool, icon: str | None
) -> None:
    """Apply a person's or agent's title/icon change to a conversation row.

    ``icon`` must already be normalized with :func:`normalize_icon_input`. A
    manual icon, including an explicit "no icon", is never regenerated; a
    rename leaves the icon alone.
    """

    if title is not None:
        row.title = title
        row.title_source = "manual" if title.strip() else "unset"
    if set_icon:
        row.icon = icon
        row.icon_source = "manual"
        # Always write the icon: assigning the loaded value is no change for the
        # ORM, and a generated icon committed meanwhile must not survive as manual.
        flag_modified(row, "icon")


def icon_prompt_names() -> str:
    """Return the allowlist as the comma-separated names the prompt lists."""

    return ", ".join(ALLOWED_ICON_NAMES)


class ConversationIconBackfill:
    """Queue icon-only generation for titled conversations that are displayed.

    List views call :meth:`request`; it never blocks the response. The title
    maintenance pass drains the queue while its controller holds the title
    lease, through :meth:`ConversationTitleService.generate_icon`, whose row
    CAS and per-user claim count enforce one attempt per row and the hourly
    cap in the database. The queue is process-local and bounded; a dropped or
    lost entry is requested again the next time the conversation is displayed.
    """

    def __init__(self, titles: Any, *, max_pending: int = 200) -> None:
        self._titles = titles
        self._max_pending = max_pending
        self._pending: OrderedDict[str, str] = OrderedDict()

    def request_displayed(self, user_email: str, rows: list[Any]) -> None:
        """Queue the caller's own displayed rows that are titled but have no icon yet."""

        from cognis.core.agent_direct import is_agent_direct_context

        self.request(
            user_email,
            [
                row.conversation_id
                for row in rows
                if row.user_email == user_email
                and (row.title or "").strip()
                and row.icon is None
                and (row.icon_source or "unset") == "unset"
                and row.status != "deleted"
                and not is_agent_direct_context(row.context_type, row.context_data)
                and not is_remote_agent_conversation(row)
            ],
        )

    def request(self, user_email: str, conversation_ids: list[str]) -> None:
        """Queue conversations for one icon attempt each, dropping the overflow."""

        for conversation_id in conversation_ids:
            if conversation_id in self._pending or len(self._pending) >= self._max_pending:
                continue
            self._pending[conversation_id] = user_email

    async def drain(self, max_attempts: int = 20) -> int:
        """Attempt up to ``max_attempts`` queued conversations; return how many got an icon.

        The budget keeps one maintenance pass bounded while list views refill
        the queue, so title generation in the same pass still runs.
        """

        generated = 0
        for _ in range(max_attempts):
            if not self._pending:
                break
            conversation_id, user_email = self._pending.popitem(last=False)
            try:
                if await self._titles.generate_icon(
                    conversation_id=conversation_id, user_email=user_email
                ):
                    generated += 1
            except Exception as exc:
                logger.debug(
                    "Conversation icon backfill failed",
                    extra={"conversation_id": conversation_id, "error_type": type(exc).__name__},
                )
        return generated
