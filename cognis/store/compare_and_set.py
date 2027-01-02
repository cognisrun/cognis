"""Writes that apply only while the row is still as the writer read it.

SQLite runs a SELECT outside the write transaction and ignores FOR UPDATE, so a
value a writer decided on can change before its write. Such a writer reads the
stored text of the columns it decided on (``stored_text``) with the row, then makes
its write conditional on them (``unchanged``), or inserts only while the row is absent
(``queries.insert_row_if_absent``); no affected row means the row changed since the
read. PostgreSQL keeps FOR UPDATE for ordering; the condition holds there too.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa


def _text(column: Any) -> Any:
    return sa.cast(column, sa.Text)


def stored_text(column: Any) -> Any:
    """Select the column's value as the database stores it, comparable on every backend."""
    return _text(column).label(None)


def unchanged(seen: Mapping[Any, str | None]) -> list[Any]:
    """Conditions that hold while each column still stores the text read before."""
    return [_text(column).is_not_distinct_from(text) for column, text in seen.items()]
