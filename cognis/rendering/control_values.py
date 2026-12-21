"""What a filter control chose, said the way a reader would, for exports and snapshots."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def control_value_text(control_type: str, value: object, *, timezone: str, locale: str) -> str:
    """The chosen value of a control as text; empty when nothing is chosen.

    A `date_range` is a half-open pair of ISO datetimes whose end is the next local midnight,
    so one day prints as that day and a longer range as its first and last day.
    """

    if control_type == "date_range" and isinstance(value, list) and len(value) == 2:
        zone = ZoneInfo(timezone)
        start, end = (datetime.fromisoformat(str(part)).astimezone(zone) for part in value)
        last = end - timedelta(days=1)

        def day(moment: datetime) -> str:
            if locale.lower().startswith("cs"):
                return f"{moment.day}. {moment.month}. {moment.year}"
            return moment.strftime("%Y-%m-%d")

        return day(start) if last.date() <= start.date() else f"{day(start)} – {day(last)}"
    parts = value if isinstance(value, list) else [value]
    return ", ".join(text for text in (_scalar(part) for part in parts) if text)


def _scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip() if isinstance(value, str | int | float) else ""
