# Work board collector: the program step of the sweep workflow.
#
# Inputs: ledger (lineage ID), sweep_id, mode, key, programs and feeds (the due
# sources of those kinds, from the plan step). Each program source calls its
# declared read-only builtin or MCP tool with those of mode, since and key that
# the tool's input schema declares in `properties` or `required` (a null value is
# left out unless the schema requires the argument), merged with
# the source's fixed `args` (which win), and stages the
# JSON rows it returns or, when the source has a `transform`, the rows that SQL
# SELECT yields over the tool's whole result (`result.data`, JSON); each feed
# source copies the contributor artifact's `items` table, only when that
# artifact belongs to the board's own project. Every
# source commits on its own and records one stage_status row, so a failing source
# becomes a gap of this sweep and never blocks the others. Nothing here writes
# the items table: the merge step does.
import asyncio
import json
from datetime import UTC, datetime
from time import monotonic

ledger = inputs["ledger"]
sweep_id = inputs["sweep_id"]
FIELDS = (
    "key",
    "system",
    "kind",
    "url",
    "title",
    "summary_md",
    "status",
    "owner",
    "waiting_on",
    "due_at",
    "priority",
    "last_verified_at",
    "evidence_line",
    "thread",
    "closes",
    "labels",
    "attrs",
    "updated_at",
    "last_activity_at",
    "last_actor",
    "last_comment",
    "asks_me",
)
COLUMNS = "sweep_id, source, " + ", ".join(FIELDS)
STAGE = (
    f"INSERT INTO w.stage_items ({COLUMNS}) SELECT $sweep, $source, r->>'key', coalesce(r->>'system', $system), "
    "r->>'kind', r->>'url', r->>'title', left(r->>'summary_md', 500), r->>'status', r->>'owner', "
    "r->>'waiting_on', TRY_CAST(r->>'due_at' AS TIMESTAMPTZ), TRY_CAST(r->>'priority' AS INTEGER), "
    "coalesce(TRY_CAST(r->>'last_verified_at' AS TIMESTAMPTZ), CAST($read_at AS TIMESTAMPTZ)), left(r->>'evidence_line', 300), "
    "left(r->>'thread', 300), left(r->>'closes', 300), "
    # labels and attrs may come as JSON or as JSON text; staged.sql keeps only a list
    # and an object.
    "CASE json_type(r->'labels') WHEN 'VARCHAR' THEN TRY_CAST(r->>'labels' AS JSON) ELSE r->'labels' END, "
    "CASE json_type(r->'attrs') WHEN 'VARCHAR' THEN TRY_CAST(r->>'attrs' AS JSON) ELSE r->'attrs' END, "
    "TRY_CAST(r->>'updated_at' AS TIMESTAMPTZ), TRY_CAST(r->>'last_activity_at' AS TIMESTAMPTZ), "
    "left(r->>'last_actor', 300), left(r->>'last_comment', 300), TRY_CAST(r->>'asks_me' AS BOOLEAN) "
    "FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)"
)
FEED = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, summary_md, status, "
    "owner, waiting_on, due_at, priority, last_verified_at) "
    "SELECT $sweep, $source, key, coalesce(system, $system), kind, url, "
    "title, left(summary_md, 500), status, owner, waiting_on, due_at, priority, "
    "coalesce(last_verified_at, now()) FROM f.items"
)
STATUS = "INSERT INTO w.stage_status VALUES ($sweep, $source, $ok, $error)"
# The transform yields stage columns by name. It runs on its own, with no source
# attached, so it reads only the tool's result; its rows are staged like a tool's.
TRANSFORM = "WITH result AS (SELECT CAST($result AS JSON) AS data) SELECT * FROM ({transform}) t"


def short(exc):
    value = getattr(exc, "value", None)
    if isinstance(value, dict):
        data = value.get("data")
        if isinstance(data, dict) and data.get("message"):
            # data_sql names the DuckDB error class; a parser error's message holds the
            # line of the transform it failed on.
            prefix = f"{data['error_class']}: " if data.get("error_class") else ""
            return (prefix + str(data["message"]))[:300]
    if type(exc) in (PermissionError, ValueError):
        # Raised here with a fixed message.
        return str(exc)[:300]
    return type(exc).__name__


# How long all sources of this run together may keep saving again after a conflict. It
# outlasts one quick sweep's check; the step's wall_seconds has room for it on top of
# the reads, so a busy ledger takes no time from the sources that come later.
retry_seconds = 90.0


async def commit(sources, sql, params, message):
    """Commit one batch. A conflict means that another save came first and nothing was
    written, so it runs again: once at once, then every few seconds while time is left."""
    global retry_seconds
    attempt = 0
    while True:
        started = monotonic()
        try:
            return await cognis.tools.data_sql(
                sources=sources, sql=sql, params=params, commit=message
            )
        except Exception as exc:
            value = getattr(exc, "value", None)
            data = value.get("data") if isinstance(value, dict) else None
            known = isinstance(value, dict) and value.get("outcome_certainty", "known") == "known"
            if not known or not isinstance(data, dict) or data.get("code") != "conflict":
                raise
            pause = 5 if attempt else 0
            retry_seconds -= monotonic() - started + pause
            if attempt and retry_seconds <= 0:
                raise
        attempt += 1
        await asyncio.sleep(pause)


async def record(source, ok, error=None):
    params = {"sweep": sweep_id, "source": source, "ok": ok, "error": error}
    await commit({"w": ledger}, STATUS, params, "work board: source status")


results = []
for source in json.loads(inputs["programs"]):
    try:
        descriptor = await cognis.tools.describe(source["ref"])
        if not descriptor.get("read_only"):
            raise PermissionError("a program collector must be a read-only tool")
        tool = cognis.tools.load(descriptor["tool_id"])
        # A tool whose schema refuses extra properties would refuse undeclared ones.
        schema = descriptor.get("input_schema") or {}
        required = set(schema.get("required") or ())
        declared = set(schema.get("properties") or ()) | required
        # A full read reads everything the tool returns, never only changes since the
        # last read: the merge closes what a full read does not return. A fixed
        # args.mode is the read's mode (plan.sql records it the same way).
        mode = (source.get("args") or {}).get("mode", inputs["mode"])
        since = None if mode == "full" else source.get("since")
        offered = {"mode": inputs["mode"], "since": since, "key": inputs.get("key")}
        arguments = {
            n: v for n, v in offered.items() if n in declared and (v is not None or n in required)
        }
        arguments.update(source.get("args") or {})
        # A save that lands later must not make this read look newer than it is.
        read_at = datetime.now(UTC).isoformat()
        result = await tool(**arguments)
        if result.truncated:
            raise ValueError("the collector must return a complete result")
        params = {
            "sweep": sweep_id,
            "source": source["id"],
            "system": source.get("system"),
            "ok": True,
            "error": None,
        }
        if source.get("transform"):
            transformed = await cognis.tools.data_sql(
                sql=TRANSFORM.format(transform=source["transform"]),
                params={"result": json.dumps(result.data, default=str)},
            )
            if transformed.truncated:
                raise ValueError("the transform must return a complete result")
            rows = transformed.data.get("rows")
        else:
            rows = result.data.get("rows") if isinstance(result.data, dict) else result.data
        if not isinstance(rows, list):
            raise ValueError("the collector must return a list of rows or have a transform")
        rows = [{name: row.get(name) for name in FIELDS} for row in rows if isinstance(row, dict)]
        params["rows"] = json.dumps(rows, default=str)
        params["read_at"] = read_at
        await commit({"w": ledger}, [STAGE, STATUS], params, "work board: stage " + source["id"])
        results.append({"source": source["id"], "rows": len(rows)})
    except Exception as exc:
        await record(source["id"], False, short(exc))
        results.append({"source": source["id"], "error": short(exc)})

feeds = json.loads(inputs["feeds"])
project = None
if feeds:
    project = (await cognis.tools.artifact_get_metadata(artifact_id=ledger)).data.get("project_id")
for source in feeds:
    try:
        # The board agent may read artifacts of other projects; a feed from one must
        # not copy its rows to this project's members.
        feed = await cognis.tools.artifact_get_metadata(artifact_id=source["ref"])
        if not project or feed.data.get("project_id") != project:
            raise PermissionError("a feed must belong to the board's project")
        params = {
            "sweep": sweep_id,
            "source": source["id"],
            "system": source.get("system"),
            "ok": True,
            "error": None,
        }
        await commit(
            {"w": ledger, "f": source["ref"]},
            [FEED, STATUS],
            params,
            "work board: stage " + source["id"],
        )
        results.append({"source": source["id"]})
    except Exception as exc:
        await record(source["id"], False, short(exc))
        results.append({"source": source["id"], "error": short(exc)})

await cognis.emit({"sources": results})
