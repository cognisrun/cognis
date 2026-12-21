"""Keep the edited edition in the ledger for the publish step, which reads it back by reference.

The publish step's arguments already hold its program, so they cannot also carry the edition
under the 65,536-character limit on tool arguments. This step is small, so it can. It writes
the draft format publish.py reads (keep_draft and kept_draft there).
"""

import hashlib
import json
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

ARGS_BUDGET = 56_000
DRAFT_PART = 11_000
DRAFT_PARTS = 64
WRITE_ATTEMPTS = 5


def settled_conflict(exc):
    value = getattr(exc, "value", None)
    return (
        isinstance(value, dict)
        and value.get("outcome_certainty") == "known"
        and isinstance(value.get("data"), dict)
        and value["data"].get("code") == "conflict"
    )


async def write(statements, params):
    # New keys only, so a write that lost a concurrent commit is simply repeated.
    for attempt in range(WRITE_ATTEMPTS):
        try:
            return await cognis.tools.data_sql(
                sources={"b": inputs["ledger"]},
                sql="; ".join(statements),
                params=params,
                commit="My Day draft",
            )
        except Exception as exc:
            if attempt == WRITE_ATTEMPTS - 1 or not settled_conflict(exc):
                raise


edition = inputs["edition"]
fire = datetime.fromisoformat(inputs["fire"])
if not isinstance(edition, dict) or fire.tzinfo is None:
    raise ValueError("edition must be an object")
day = fire.astimezone(ZoneInfo(inputs["zone"])).date().isoformat()
prefix = f"draft:{inputs['setup']}:{day}:{inputs['phase']}:{secrets.token_hex(8)}:"
body = json.dumps(edition, separators=(",", ":"), allow_nan=False)
parts = [body[i : i + DRAFT_PART] for i in range(0, len(body), DRAFT_PART)]
if len(parts) > DRAFT_PARTS:
    raise ValueError("The edition is too large to keep")
statements, params = [], {}
for i, part in enumerate(parts):
    row = {f"k{i}": f"{prefix}{i:02d}", f"v{i}": part}
    if params and len(json.dumps([statements, params, row])) > ARGS_BUDGET:
        await write(statements, params)
        statements, params = [], {}
    statements.append(f"INSERT INTO b.meta VALUES ($k{i}, $v{i})")
    params.update(row)
await write(statements, params)
await cognis.emit(
    {"key": prefix, "parts": len(parts), "sha256": hashlib.sha256(body.encode()).hexdigest()}
)
