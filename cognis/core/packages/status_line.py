"""The one short status line an installed app publishes for the dashboard.

Stored on the setup (``package_configurations.status_line``) next to its other
state; a write never changes the setup's ``updated_at``. Readers get a line only
while it is fresh.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from cognis.api.package_models import PackageStatusLine, PackageStatusTone

STATUS_LINE_MAX_CHARS = 80
STATUS_LINE_MAX_AGE = timedelta(hours=18)


def stored_status_line(text: str, tone: PackageStatusTone, now: datetime) -> dict[str, Any]:
    """The value written to the setup row."""
    return {"text": text, "tone": tone, "updated_at": now.isoformat()}


def fresh_status_line(
    stored: dict[str, Any] | None, now: datetime | None = None
) -> PackageStatusLine | None:
    """The stored line when it is younger than 18 hours, else None."""
    if not stored:
        return None
    line = PackageStatusLine.model_validate(stored)
    stamp = line.updated_at if line.updated_at.tzinfo else line.updated_at.replace(tzinfo=UTC)
    return line if (now or datetime.now(UTC)) - stamp <= STATUS_LINE_MAX_AGE else None
