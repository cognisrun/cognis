"""Worker-side evaluation of stored definitions against authorized staged files."""

from __future__ import annotations

import json
import math
import os
import re
import string
import uuid
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from duckdb import CatalogException, OutOfMemoryException

from cognis.core.evaluation_runtime import CATALOG_FILE, LIVE_EXPORT_BOUND_PARAMETERS
from cognis.core.evaluation_worker import SPILL_LIMIT_BYTES
from cognis.core.workflow_rendering import AnalyticsRenderer, WorkflowRenderError
from cognis.data_sql import (
    SQL_ERRORS,
    UserErrors,
    copy_database,
    engine_error,
    export_source,
    export_table,
    run_statements,
    saves_result,
    schema_change_targets,
    select_cursor,
    stage_sources,
)
from cognis.models.deliverable import (
    RICH_PAGE_REPEAT_MAX,
    _normalize_block,
    _validate_canonical_chart,
)
from cognis.models.rich_actions import action_datetime, intake_value, validate_copy_text
from cognis.models.rich_custom import CUSTOM_DATA_MAX_BYTES
from cognis.models.rich_data import LAST_DAYS_PRESET, VIEWER_EMAIL_PARAM, block_definitions
from cognis.models.rich_items import DETAIL_SECTIONS_PATH, detail_section_blocks
from cognis.models.rich_live import LIVE_FORMS, check_photo_crops, crop_region, is_live_block
from cognis.models.rich_proposal import resolve_proposal_rows
from cognis.models.rich_step_timer import (
    STEP_KEYS,
    SUMMARY_KEYS,
    SUMMARY_PILLS_ADAPTER,
    Scale,
    project_rows,
)

MAX_ROWS = 20_000
_UNAVAILABLE_VIEWS_FILE = "unavailable.json"
_KEPT_CATALOG = "__cognis_kept"


class _InvalidSelection(ValueError):
    pass


def _parameter_dependencies(block: dict[str, Any], connection: Any) -> set[str]:
    result: set[str] = set()
    for _key, definition in block_definitions(block):
        if "query" in definition:
            result.update(_query_parameters(definition["query"], connection))
        elif "bind" in definition:
            result.update(_bind_parameters(definition["bind"]))
    return result


def _query_parameters(sql: str, connection: Any) -> list[str]:
    return sorted(
        {
            name
            for statement in connection.extract_statements(sql)
            for name in statement.named_parameters
        }
    )


def _bind_parameters(bind: str) -> set[str]:
    from jinja2 import Environment, nodes

    result: set[str] = set()
    for node in Environment().parse(bind).find_all((nodes.Getattr, nodes.Getitem)):
        assert isinstance(node, (nodes.Getattr, nodes.Getitem))
        if isinstance(node.node, nodes.Name) and node.node.name == "params":
            if isinstance(node, nodes.Getattr):
                result.add(node.attr)
            elif (
                isinstance(node, nodes.Getitem)
                and isinstance(node.arg, nodes.Const)
                and isinstance(node.arg.value, str)
            ):
                result.add(node.arg.value)
    return result


def _quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _connect(directory: str, database: str = ":memory:", *, read_only: bool = False) -> Any:
    """A DuckDB connection with the worker's memory and spill budgets."""
    import duckdb

    connection = duckdb.connect(
        database,
        read_only=read_only,
        config={
            "threads": "1",
            # A buffer budget, not a process cap. DuckDB 1.4.3 charges whole 256 KiB
            # blocks and keeps each hash-join build input's blocks pinned until the
            # statement ends: about 8 MiB per input (in measured plans, one per
            # UNION ALL branch of an IN/NOT IN subquery), however few rows it has. A
            # guard view of 56 integrity checks over a 4 MB file reserved ~385 MiB
            # (~120 MiB resident). 512 MB fits that; spilling joins and sorts then
            # peaked at ~1.7 GiB of address space, under the worker's 2 GiB ceiling.
            "memory_limit": "512MB",
            "temp_directory": str(Path(directory) / "spill"),
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
            **(
                {"extension_directory": os.environ["COGNIS_DUCKDB_EXTENSION_DIRECTORY"]}
                if "COGNIS_DUCKDB_EXTENSION_DIRECTORY" in os.environ
                else {}
            ),
        },
    )
    try:
        # DuckDB 1.4.3 lists max_temp_directory_size given at connect time but does not
        # enforce it; only SET does. Unbounded, a spill file outgrew the worker's file
        # size limit and failed with the OS's "File too large".
        connection.execute(f"SET max_temp_directory_size='{SPILL_LIMIT_BYTES}B'")
    except BaseException:
        connection.close()
        raise
    return connection


def _sql_connection(
    sources: dict[str, Any], directory: str, keep: Path | None = None
) -> tuple[Any, dict[tuple[str, str], str]]:
    """Open the locked evaluation catalog; also return why views were left out of it.

    With ``keep``, a copy of the finished catalog is also written there for later jobs.
    Keeping it is optional: when the copy cannot be written, this job evaluates anyway.
    """
    from duckdb import IOException

    connection = _connect(directory)
    partial = None
    try:
        if keep is not None:
            partial = keep / f"{uuid.uuid4().hex}.partial"
            try:
                keep.mkdir(parents=True, exist_ok=True)
                # Attached while files may still be opened; views never name another database.
                connection.execute(f"ATTACH {_literal(str(partial))} AS {_KEPT_CATALOG}")
            except (OSError, IOException):
                keep = partial = None
        views = _load_sources(connection, sources)
        connection.execute("SET enable_external_access=false")
        unavailable = _create_views(connection, views)
        if keep is not None and partial is not None:
            try:
                connection.execute(f"COPY FROM DATABASE memory TO {_KEPT_CATALOG}")
                connection.execute(f"CHECKPOINT {_KEPT_CATALOG}")
                copied = True
            except IOException:
                copied = False
            # Detached before any document SQL runs on this connection; a catalog that
            # stays attached would fail the job here rather than be readable by it.
            connection.execute(f"DETACH {_KEPT_CATALOG}")
            try:
                if copied:
                    # The catalog appears last: a job that finds it also finds why views
                    # are missing.
                    (keep / _UNAVAILABLE_VIEWS_FILE).write_text(
                        json.dumps(
                            [
                                [schema, view, message]
                                for (schema, view), message in unavailable.items()
                            ]
                        ),
                        encoding="utf-8",
                    )
                    os.replace(partial, keep / CATALOG_FILE)
            except OSError:
                pass
        connection.execute("SET lock_configuration=true")
        return connection, unavailable
    except BaseException:
        connection.close()
        raise
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)
            partial.with_name(partial.name + ".wal").unlink(missing_ok=True)


def _catalog_connection(job: dict[str, Any]) -> tuple[Any, dict[tuple[str, str], str]]:
    """The locked evaluation catalog of a job's sources, and why views were left out.

    ``catalog`` is a directory the controller keeps for exactly these source revisions.
    The first job builds the catalog in memory, as without one, and keeps a copy there;
    later jobs open that copy read-only, so no job's SQL can change what another reads.
    """
    if not job.get("catalog"):
        return _sql_connection(job["sources"], job["directory"])
    directory = Path(job["catalog"])
    if not (directory / CATALOG_FILE).exists():
        return _sql_connection(job["sources"], job["directory"], keep=directory)
    unavailable = {
        (schema, view): message
        for schema, view, message in json.loads(
            (directory / _UNAVAILABLE_VIEWS_FILE).read_text(encoding="utf-8")
        )
    }
    connection = _connect(job["directory"], str(directory / CATALOG_FILE), read_only=True)
    try:
        connection.execute("SET enable_external_access=false")
        connection.execute("SET lock_configuration=true")
    except BaseException:
        connection.close()
        raise
    return connection, unavailable


class _StoredView(NamedTuple):
    """A view of a DuckDB source, as DuckDB stored it, and its source's macro names."""

    schema: str
    name: str
    sql: str
    macros: frozenset[str]


def _load_sources(connection: Any, sources: dict[str, Any]) -> list[_StoredView]:
    """Build the evaluation catalog: a table per file source, a schema per database.

    Returns the views of each DuckDB source. They are untrusted definitions: listing
    them binds nothing, and they are created only by ``_create_views``.
    """
    views: list[_StoredView] = []
    if any(source["format"] == "sqlite" for source in sources.values()):
        connection.execute("LOAD sqlite")
    for name, source in sources.items():
        target, path = _quote(name), _literal(source["path"])
        format = source["format"]
        readers = {
            "csv": "read_csv_auto",
            "json": "read_json_auto",
            "ndjson": "read_ndjson_auto",
            "parquet": "read_parquet",
        }
        if format in readers:
            connection.execute(f"CREATE TABLE {target} AS SELECT * FROM {readers[format]}({path})")
        elif format in {"duckdb", "sqlite"}:
            catalog = _quote("attached_" + name)
            options = "READ_ONLY, TYPE SQLITE" if format == "sqlite" else "READ_ONLY"
            connection.execute(f"ATTACH {path} AS {catalog} ({options})")
            # Views/macros are untrusted definitions, never materialized during setup.
            tables = connection.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_catalog = ? AND table_type = 'BASE TABLE'",
                ["attached_" + name],
            ).fetchall()
            connection.execute(f"CREATE SCHEMA {target}")
            for schema, table in tables:
                connection.execute(
                    f"CREATE TABLE {target}.{_quote(table)} AS SELECT * FROM "
                    f"{catalog}.{_quote(schema)}.{_quote(table)}"
                )
            if format == "duckdb":
                # The catalog has no macros of the source, so a view calling one would
                # silently get the builtin of the same name (abs) instead.
                macros = frozenset(
                    _fold(macro)
                    for (macro,) in connection.execute(
                        "SELECT function_name FROM duckdb_functions() WHERE database_name = ? "
                        "AND function_type IN ('macro', 'table_macro')",
                        ["attached_" + name],
                    ).fetchall()
                )
                views.extend(
                    _StoredView(name, view, sql, macros)
                    for view, sql in connection.execute(
                        "SELECT view_name, sql FROM duckdb_views() WHERE database_name = ? "
                        "AND NOT internal AND NOT temporary ORDER BY schema_name, view_name",
                        ["attached_" + name],
                    ).fetchall()
                )
            connection.execute(f"DETACH {catalog}")
        else:
            raise ValueError("unsupported source format")
    return views


# Table functions a document's view may read. The others read files, settings,
# secrets or the catalog, or run SQL text (query, query_table).
_VIEW_TABLE_FUNCTIONS = frozenset({"generate_series", "json_each", "json_tree", "range", "unnest"})
# Settings, variables and the environment (getenv exists in the DuckDB CLI) belong to
# the engine, not the document, and error() would carry row values into a block's
# diagnostic (guards call it; dashboards need not).
_VIEW_REFUSED_FUNCTIONS = frozenset({"current_setting", "error", "getenv", "getvariable"})
# DuckDB folds only ASCII case in identifiers.
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _fold(name: str) -> str:
    return name.translate(_ASCII_LOWER)


def _nodes(tree: Any) -> Iterator[dict[str, Any]]:
    """Every object in a DuckDB JSON parse tree or plan."""
    pending = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            yield node
            pending.extend(node.values())


def _view_parts(sql: str) -> tuple[list[str], str] | None:
    """Split DuckDB's ``CREATE VIEW name [(aliases)] AS body;`` into aliases and body."""
    import duckdb

    encoded = sql.encode()
    tokens = duckdb.tokenize(sql)
    ends = [start for start, _ in tokens[1:]] + [len(encoded)]
    aliases: list[str] = []
    in_aliases = False
    for (start, kind), end in zip(tokens, ends, strict=True):
        text = encoded[start:end].decode().strip()
        operator = kind == duckdb.token_type.operator
        if in_aliases:
            if operator and text == ")":
                in_aliases = False
            elif kind in (duckdb.token_type.identifier, duckdb.token_type.keyword):
                aliases.append(text[1:-1].replace('""', '"') if text.startswith('"') else text)
            elif not (operator and text == ","):
                return None
        elif operator and text == "(":
            in_aliases = True
        elif kind == duckdb.token_type.keyword and text.upper() == "AS":
            return aliases, encoded[end:].decode()
    return None


def _view_refusal(
    connection: Any, body: str, macros: frozenset[str]
) -> tuple[str | None, set[str]]:
    """Why one view's own SQL may not run in a dashboard, and the relations it names."""
    tree = json.loads(connection.execute("SELECT json_serialize_sql(?)", [body]).fetchone()[0])
    if tree["error"] or len(tree["statements"]) != 1:
        return "DuckDB does not read its stored definition back as one SELECT query", set()
    names: set[str] = set()
    for node in _nodes(tree["statements"]):
        kind = node.get("type")
        if kind == "JOIN":
            # DuckDB 1.4 writes a CROSS JOIN it read from a file back as a comma, which
            # binds looser than JOIN: next to another join the text means another query.
            joins = {node["ref_type"]} | {
                child["ref_type"]
                for child in (node["left"], node["right"])
                if child.get("type") == "JOIN"
            }
            if "CROSS" in joins and len(joins) > 1:
                return (
                    "DuckDB cannot reproduce a CROSS JOIN next to another join from the stored "
                    "view; write JOIN … ON true instead"
                ), names
        elif kind == "BASE_TABLE":
            if node["catalog_name"] or node["schema_name"]:
                qualified = ".".join(
                    part
                    for part in (node["catalog_name"], node["schema_name"], node["table_name"])
                    if part
                )
                return (
                    f"it names {qualified} with a schema or database; name the source's own "
                    "tables and views without one"
                ), names
            names.add(_fold(node["table_name"]))
        elif kind == "SHOW_REF":
            return "it describes or summarizes a table", names
        elif kind == "TABLE_FUNCTION":
            function = node["function"]
            name = function.get("function_name", "")
            if function.get("class") != "FUNCTION" or _fold(name) not in _VIEW_TABLE_FUNCTIONS:
                return f"it reads the table function {name}", names
        # Names only: the catalog has no macros but the builtin ones, and DuckDB itself
        # writes some builtins qualified (main.struct_pack for a struct literal).
        if "function_name" in node:
            name = node["function_name"]
            if _fold(name) in macros:
                return f"it calls {name}, a macro of its source", names
            if _fold(name) in _VIEW_REFUSED_FUNCTIONS:
                return f"it calls {name}()", names
    return None, names


def _plan_refusal(connection: Any, schema: str, view: str) -> str | None:
    """Why a created view may not stay: as DuckDB bound it, it reads outside its source.

    A view binds its names in its own schema first, then in ``main``, ``temp`` and the
    system catalog, so a name its source lacks can reach another source's table or a
    system view such as ``pg_settings``.
    """
    [(database, plan)] = connection.execute(
        "SELECT current_database(), json_serialize_plan(?)",
        [f"SELECT * FROM {_quote(schema)}.{_quote(view)}"],
    ).fetchall()
    tree = json.loads(plan)
    if tree["error"]:
        return "its plan could not be checked"
    for node in _nodes(tree["plans"]):
        if node.get("type") != "LOGICAL_GET":
            continue
        name, data = node.get("name"), node.get("function_data") or {}
        if name == "seq_scan":
            if (_fold(data.get("catalog", "")), _fold(data.get("schema", ""))) != (
                _fold(database),
                _fold(schema),
            ):
                return (
                    f"it reads {data.get('schema')}.{data.get('table')}, which is not a table "
                    "of its source"
                )
        elif not isinstance(name, str) or _fold(name) not in _VIEW_TABLE_FUNCTIONS:
            return f"it reads the table function {name}"
    return None


def _create_views(connection: Any, views: list[_StoredView]) -> dict[tuple[str, str], str]:
    """Create the views that read only their own source; return why the others are not.

    Call only when every source is detached and external access is off. DuckDB 1.4
    keeps a database file attached at the time external access is turned off
    readable (allowed_paths), even after DETACH, and binds a view's body when the
    view is created. The returned messages are keyed by folded (schema, view).
    """
    import duckdb

    unavailable: dict[tuple[str, str], str] = {}

    def refuse(schema: str, view: str, reason: str) -> None:
        unavailable[(_fold(schema), _fold(view))] = (
            f"View {schema}.{view} is not available to dashboard queries: {reason}."
        )

    pending: list[tuple[str, str, str, set[str], Any]] = []
    for schema, view, sql, macros in views:
        parts = _view_parts(sql)
        if parts is None:
            refuse(schema, view, "its definition could not be read")
            continue
        aliases, body = parts
        reason, names = _view_refusal(connection, body, macros)
        if reason is not None:
            refuse(schema, view, reason)
            continue
        columns = f" ({', '.join(map(_quote, aliases))})" if aliases else ""
        statements = connection.extract_statements(
            f"CREATE VIEW {_quote(schema)}.{_quote(view)}{columns} AS {body}"
        )
        if len(statements) != 1:
            refuse(schema, view, "its definition could not be read")
            continue
        pending.append((schema, view, body, names, statements[0]))
    # A view binds the views it reads when it is created, so it waits for them.
    while pending:
        waiting = []
        failures: dict[tuple[str, str], Exception] = {}
        for item in pending:
            schema, view, body, names, statement = item
            try:
                connection.execute(statement)
            except duckdb.CatalogException as exc:
                waiting.append(item)
                failures[(schema, view)] = exc
                continue
            except OutOfMemoryException:
                raise
            except duckdb.Error as exc:
                refuse(schema, view, f"DuckDB could not bind it ({_bind_error(exc, body)})")
                continue
            reason = _plan_refusal(connection, schema, view)
            if reason is not None:
                connection.execute(f"DROP VIEW {_quote(schema)}.{_quote(view)}")
                refuse(schema, view, reason)
        if len(waiting) == len(pending):
            for schema, view, body, names, _ in waiting:
                missing = sorted(name for name in names if (_fold(schema), name) in unavailable)
                refuse(
                    schema,
                    view,
                    f"it reads the unavailable view {schema}.{missing[0]}"
                    if missing
                    else f"DuckDB could not bind it ({_bind_error(failures[(schema, view)], body)})",
                )
            break
        pending = waiting
    return unavailable


def _bind_error(exc: Exception, body: str) -> str:
    """DuckDB's text only when it names nothing but what the view's SQL says."""
    return str(engine_error(exc, None, body).details["message"])


def _unavailable_view(
    connection: Any, queries: Iterable[str], unavailable: dict[tuple[str, str], str]
) -> str | None:
    """The message of a view left out of the catalog that one of the queries reads."""
    for query in queries:
        tree = json.loads(connection.execute("SELECT json_serialize_sql(?)", [query]).fetchone()[0])
        for node in _nodes(tree.get("statements", [])):
            if node.get("type") == "BASE_TABLE":
                key = (_fold(node["schema_name"]), _fold(node["table_name"]))
                if key in unavailable:
                    return unavailable[key]
    return None


SOURCE_SAMPLE_ROWS = 20


def describe_source(job: dict[str, Any]) -> dict[str, Any]:
    """Tables, columns, row counts and a few rows of one staged tabular source."""
    name = job["name"]
    connection, _ = _sql_connection({name: job["source"]}, job["directory"])
    try:
        columns = connection.execute(
            "SELECT table_schema, table_name, column_name, data_type "
            "FROM information_schema.columns JOIN information_schema.tables "
            "USING (table_catalog, table_schema, table_name) "
            "WHERE table_catalog = current_database() AND table_type = 'BASE TABLE' "
            "ORDER BY table_schema, table_name, ordinal_position"
        ).fetchall()
        tables: dict[str, dict[str, Any]] = {}
        for schema, table, column, kind in columns:
            target = _quote(table) if schema == "main" else f"{_quote(schema)}.{_quote(table)}"
            tables.setdefault(target, {"table": target, "columns": []})["columns"].append(
                {"name": column, "type": kind}
            )
        for target, table in tables.items():
            table["rows"] = connection.execute(f"SELECT count(*) FROM {target}").fetchone()[0]
            table["sample"] = execute_query(
                connection, f"SELECT * FROM {target} LIMIT {SOURCE_SAMPLE_ROWS}", {}
            )
        return {"tables": list(tables.values())}
    finally:
        connection.close()


def find_strings(job: dict[str, Any]) -> dict[str, Any]:
    """Which needles occur in any value of any table of the staged sources."""
    connection, _ = _sql_connection(job["sources"], job["directory"])
    try:
        tables = connection.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_catalog = current_database() AND table_type = 'BASE TABLE'"
        ).fetchall()
        found: set[str] = set()
        for schema, table in tables:
            target = _quote(table) if schema == "main" else f"{_quote(schema)}.{_quote(table)}"
            for needle in job["needles"]:
                # A row cast to text renders every column, nested values included.
                if (
                    needle not in found
                    and connection.execute(
                        f"SELECT 1 FROM {target} AS row_value "
                        "WHERE contains(CAST(row_value AS VARCHAR), ?) LIMIT 1",
                        [needle],
                    ).fetchone()
                ):
                    found.add(needle)
        return {"found": sorted(found)}
    finally:
        connection.close()


LIVE_CATALOG = "catalog.duckdb"


def _reads_params(bind: str) -> bool:
    """Whether a binding mentions `params` at all, also through an alias or a filter."""
    from jinja2 import Environment, nodes

    return any(node.name == "params" for node in Environment().parse(bind).find_all(nodes.Name))


def export_catalog(job: dict[str, Any]) -> dict[str, Any]:
    """Write the evaluation catalog to a file a live export queries in the browser.

    The catalog holds the same tables and views as evaluation's. Also returns what
    the browser needs besides the payload: each block's query
    parameters and parameter dependencies, the blocks of each page, the session
    time zone and the artifact references the data contains. Bindings run only
    here, so a definition whose bindings read parameters cannot be exported live.
    """
    from cognis.rendering.rich_pages import rich_block_roots, rich_page_roots

    payload = job["payload"]
    for definition in payload.get("params", {}).values():
        for key in ("options", "default"):
            value = definition.get(key)
            if isinstance(value, dict) and "bind" in value and _reads_params(value["bind"]):
                raise ValueError(LIVE_EXPORT_BOUND_PARAMETERS)
    directory = Path(job["directory"])
    connection = _connect(job["directory"], str(directory / LIVE_CATALOG))
    try:
        # The browser keeps the options of export time, like bound options.
        if any(
            isinstance(definition.get("options"), dict)
            and "query" in definition["options"]
            and _query_parameters(definition["options"]["query"], connection)
            for definition in payload.get("params", {}).values()
        ):
            raise ValueError(LIVE_EXPORT_BOUND_PARAMETERS)
        views = _load_sources(connection, job["sources"])
        connection.execute("SET enable_external_access=false")
        _create_views(connection, views)
        blocks: dict[str, Any] = {}

        def visit(items: list[Any], path: str, page: list[str]) -> None:
            for index, block in enumerate(items):
                if not isinstance(block, dict):
                    continue
                address = f"{path}[{index}]"
                # Like evaluation: custom blocks show their fallback offline, and neither
                # they nor live blocks have evaluated children.
                if block.get("type") == "custom":
                    continue
                if any(block_definitions(block)):
                    if address not in blocks:
                        queries: dict[str, list[str]] = {}
                        binds: list[str] = []
                        for key, definition in block_definitions(block):
                            if "query" in definition:
                                queries[key] = _query_parameters(definition["query"], connection)
                            elif _reads_params(definition["bind"]):
                                raise ValueError(LIVE_EXPORT_BOUND_PARAMETERS)
                            else:
                                binds.append(key)
                        blocks[address] = {
                            "queries": queries,
                            "binds": binds,
                            "depends": sorted(_parameter_dependencies(block, connection)),
                        }
                    page.append(address)
                if is_live_block(block):
                    continue
                for key in ("blocks", "children", "items"):
                    if isinstance(block.get(key), list):
                        visit(block[key], f"{address}.{key}", page)
                if sections := detail_section_blocks(block):
                    visit(sections, f"{address}.{DETAIL_SECTIONS_PATH}", page)

        pages: dict[str, list[str]] = {}
        for page in payload.get("pages") or [{"id": ""}]:
            paths: list[str] = []
            for items, root in rich_page_roots(payload, page["id"] or None):
                visit(items, root, paths)
            pages[page["id"]] = paths
        # Query conditions of top-level blocks and the live theme run in the browser too.
        conditions: dict[str, list[str]] = {}
        for items, root in rich_block_roots(payload):
            for index, block in enumerate(items):
                rule = block.get("when") if isinstance(block, dict) else None
                if isinstance(rule, dict) and "query" in rule:
                    conditions[f"{root}[{index}]"] = _query_parameters(rule["query"], connection)
        theme = (payload.get("metadata", {}).get("viewer_identity") or {}).get("theme")
        refs: set[str] = set()
        for schema, table in connection.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_catalog = current_database() AND table_type = 'BASE TABLE'"
        ).fetchall():
            target = _quote(table) if schema == "main" else f"{_quote(schema)}.{_quote(table)}"
            refs.update(
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT unnest(regexp_extract_all(CAST(row_value AS VARCHAR), "
                    f"'art_[0-9a-f]{{32}}')) FROM {target} AS row_value"
                ).fetchall()
            )
        theme_parameters = _query_parameters(theme["query"], connection) if theme else None
        [(timezone,)] = connection.execute("SELECT current_setting('TimeZone')").fetchall()
        connection.execute("CHECKPOINT")
    finally:
        connection.close()
    return {
        "catalog": LIVE_CATALOG,
        "timezone": timezone,
        "viewer_param": VIEWER_EMAIL_PARAM,
        "blocks": blocks,
        "pages": pages if payload.get("pages") else None,
        "conditions": conditions,
        "theme": theme_parameters,
        "refs": sorted(refs),
    }


def execute_query(connection: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Gate with DuckDB's parser, bind parameters, and bound serialized results."""
    cursor = select_cursor(connection, sql, params)
    columns = [item[0] for item in cursor.description]
    if len(columns) != len(set(columns)):
        raise ValueError("duplicate result column")
    rows = cursor.fetchmany(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("query row limit exceeded")
    return [
        {name: _json_value(value) for name, value in zip(columns, row, strict=True)} for row in rows
    ]


def _json_value(value: Any) -> Any:
    from datetime import date
    from decimal import Decimal

    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    return value


def data_sql(job: dict[str, Any]) -> dict[str, Any]:
    """Execute SQL in the existing isolated worker over staged files only."""
    import duckdb

    directory = Path(job["directory"])
    connection = _connect(str(directory))
    sources = job["sources"]
    save = job.get("save_as")
    outputs = {name: directory / f"output-{index}" for index, name in enumerate(sources)}
    published = directory / "dataset"
    try:
        user_errors = UserErrors(connection)
        query = save is not None and saves_result(connection, save, job["sql"])
        if any(source["format"] == "sqlite" for source in sources.values()):
            connection.execute("LOAD sqlite")
        try:
            state = stage_sources(
                connection, sources, directory, mutable=not job.get("read_only", False)
            )
        except OutOfMemoryException:
            raise
        except (duckdb.Error, OSError) as exc:
            raise ValueError("sql_invalid_source") from exc
        if save and save["format"] == "duckdb":
            connection.execute(f"ATTACH {_literal(str(published))} AS __cognis_export")
        # A changed DuckDB source is written into a newly attached output and its WAL.
        paths = [str(path) + suffix for path in outputs.values() for suffix in ("", ".wal")]
        if save and save["format"] == "parquet":
            paths.append(str(published))
        if paths:
            connection.execute("SET allowed_paths=[" + ", ".join(map(_literal, paths)) + "]")
        connection.execute("SET enable_external_access=false")
        connection.execute("SET lock_configuration=true")
        result, dirty, _ = run_statements(
            connection,
            job["sql"],
            job.get("params", {}),
            state,
            user_errors=user_errors,
            actor=job["actor"],
            read_only=job.get("read_only", False),
            result_table="__cognis_result" if query else None,
        )
        written = {}
        if job.get("commit"):
            for name, path in outputs.items():
                if name.lower() in dirty:
                    export_source(connection, name, state[name.lower()], path)
                    written[name] = path.name
        if save:
            if save["format"] == "duckdb":
                if query:
                    connection.execute(
                        "CREATE TABLE __cognis_export.data AS SELECT * FROM __cognis_result"
                    )
                else:
                    copy_database(connection, "__cognis_export")
                connection.execute("DETACH __cognis_export")
            else:
                export_table(connection, "__cognis_result", "parquet", published)
        return {**result, "written": written, "dataset": published.name if save else None}
    except OutOfMemoryException:
        raise
    except duckdb.Error as exc:
        raise ValueError("sql_invalid_statement") from exc
    except ValueError as exc:
        if str(exc) in SQL_ERRORS:
            raise
        raise ValueError("sql_invalid_statement") from exc
    finally:
        connection.close()


MAX_OPTIONS = 2000
MAX_OPTION_CHARS = 2048


class _OptionsFailed(Exception):
    """An options query failed: its control shows the failure, the rest still evaluates."""

    def __init__(self, diagnostic: str) -> None:
        super().__init__(diagnostic)
        self.diagnostic = diagnostic


def _query_options(
    connection: Any, sql: str, params: dict[str, Any], unavailable: dict[tuple[str, str], str]
) -> tuple[list[Any], list[str | None] | None]:
    """Distinct values of one column, or of ``value`` with its ``label``, in query order."""
    import duckdb

    try:
        cursor = select_cursor(connection, sql, params)
        columns = [item[0] for item in cursor.description]
        rows = cursor.fetchmany(MAX_OPTIONS + 1)
    except OutOfMemoryException:
        raise
    except (duckdb.Error, ValueError) as exc:
        message = None
        if isinstance(exc, CatalogException):
            message = _unavailable_view(connection, [sql], unavailable)
        raise _OptionsFailed(
            message or f"{type(exc).__name__}: {str(exc).partition(chr(10))[0][:1000]}"
        ) from exc
    if len(columns) == 1:
        labelled = False
    elif sorted(columns) == ["label", "value"]:
        labelled = True
    else:
        raise _OptionsFailed("an options query returns one column, or columns value and label")
    if len(rows) > MAX_OPTIONS:
        raise _OptionsFailed(f"an options query returns at most {MAX_OPTIONS} rows")
    values: list[Any] = []
    labels: list[str | None] = []
    seen: set[Any] = set()
    for row in rows:
        record = dict(zip(columns, row, strict=True))
        value = _json_value(record["value"] if labelled else row[0])
        if value is not None and (
            type(value) not in (str, int, float)
            or (isinstance(value, float) and not math.isfinite(value))
            or (isinstance(value, str) and len(value) > MAX_OPTION_CHARS)
        ):
            raise _OptionsFailed(
                f"option values are text of at most {MAX_OPTION_CHARS} characters or numbers"
            )
        if value is None or value in seen:
            continue
        label = record.get("label")
        text = None if label is None else str(_json_value(label))
        if text is not None and len(text) > MAX_OPTION_CHARS:
            raise _OptionsFailed(f"option labels have at most {MAX_OPTION_CHARS} characters")
        seen.add(value)
        values.append(value)
        labels.append(text)
    return values, labels if labelled else None


class _Catalog(NamedTuple):
    """One evaluation's SQL catalog and what it ran of options queries."""

    connection: Any
    unavailable: dict[tuple[str, str], str]
    # The outcome of each options query by its SQL and the values of the parameters it
    # reads (``_option_key``), so the choices an evaluation offers are the choices it
    # validates against.
    options: dict[str, tuple[list[Any], list[str | None] | None] | _OptionsFailed]


def _option_key(connection: Any, sql: str, params: dict[str, Any]) -> str:
    """An options query's identity: its SQL and the values of the parameters it binds."""
    import duckdb

    try:
        names = _query_parameters(sql, connection)
    except duckdb.Error:
        # SQL that does not parse fails the same way whatever the parameters are.
        names = []
    return json.dumps([sql, [[name, name in params, params.get(name)] for name in names]])


def _known_options(entries: dict[str, Any]) -> dict[str, Any]:
    """Options outcomes as ``option_queries`` carries them, back into a catalog's memo."""
    return {
        key: _OptionsFailed(entry["failed"])
        if "failed" in entry
        else (entry["values"], entry["labels"])
        for key, entry in entries.items()
    }


def _option_queries(catalog: _Catalog) -> dict[str, Any]:
    """The outcomes of a catalog's options queries, as JSON for the next job's memo."""
    return {
        key: {"failed": outcome.diagnostic}
        if isinstance(outcome, _OptionsFailed)
        else {"values": outcome[0], "labels": outcome[1]}
        for key, outcome in catalog.options.items()
    }


def _enum_options(
    definition: dict[str, Any],
    data: dict[str, Any],
    params: dict[str, Any],
    renderer: AnalyticsRenderer,
    catalog: _Catalog,
) -> tuple[list[Any], list[str | None] | None]:
    """An enum's choices and, for a query with a label column, their labels."""
    # Literal and bound options that cannot be produced are a source failure
    # (stale/last-good), not invalid caller parameters, so these raise RuntimeError.
    choices = definition["options"]
    if isinstance(choices, dict) and "query" in choices:
        key = _option_key(catalog.connection, choices["query"], params)
        if key not in catalog.options:
            try:
                catalog.options[key] = _query_options(
                    catalog.connection, choices["query"], params, catalog.unavailable
                )
            except _OptionsFailed as exc:
                catalog.options[key] = exc
        outcome = catalog.options[key]
        if isinstance(outcome, _OptionsFailed):
            raise _OptionsFailed(outcome.diagnostic)
        return outcome
    if isinstance(choices, dict):
        try:
            choices = renderer.render_native(choices["bind"], {"data": data, "params": params})
        except (TypeError, ValueError, KeyError) as exc:
            raise RuntimeError("enum options unavailable") from exc
    if (
        not isinstance(choices, list)
        or len(choices) > 2000
        or any(
            type(item) not in (str, int, float) or (isinstance(item, str) and len(item) > 2048)
            for item in choices
        )
    ):
        raise RuntimeError("invalid enum options")
    return choices, None


def resolve_date_preset(value: str, now: datetime) -> tuple[datetime, datetime]:
    """Resolve a preset to a half-open local-midnight range around aware `now`."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow = today + timedelta(days=1)
    week = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    year = today.replace(month=1, day=1)
    match = LAST_DAYS_PRESET.fullmatch(value)
    if match:
        return tomorrow - timedelta(days=int(match[1])), tomorrow
    ranges = {
        "today": (today, tomorrow),
        "this_week": (week, tomorrow),
        "last_week": (week - timedelta(days=7), week),
        "this_month": (month, tomorrow),
        "last_month": ((month - timedelta(days=1)).replace(day=1), month),
        "this_year": (year, tomorrow),
        "last_year": (year.replace(year=year.year - 1), year),
    }
    if value not in ranges:
        raise ValueError("invalid date range preset")
    return ranges[value]


def bound_default(
    definition: dict[str, Any],
    data: dict[str, Any],
    params: dict[str, Any],
    renderer: AnalyticsRenderer,
) -> Any:
    """Evaluate a bound number/text default, or None when it cannot prefill."""
    default = definition.get("default")
    if not isinstance(default, dict):
        return default
    try:
        value = renderer.render_native(default["bind"], {"data": data, "params": params})
    except (WorkflowRenderError, TypeError, ValueError, KeyError):
        # A broken binding only loses the prefill; the field opens empty.
        return None
    if definition["type"] == "number":
        valid = type(value) in (int, float) and definition["min"] <= value <= definition["max"]
        if valid and (definition.get("integer") or definition.get("display") == "stars"):
            valid = float(value).is_integer()
            if valid:
                value = int(value)
    else:
        valid = isinstance(value, str) and len(value) <= definition["max_length"]
    return value if valid else None


class _Parameters(NamedTuple):
    values: dict[str, Any]
    options: dict[str, list[Any]]
    invalid: list[str]
    labels: dict[str, list[str | None]]
    # Why an options query failed, per enum; such a value is invalid.
    errors: dict[str, str]


def _parameters(
    definitions: dict[str, Any],
    supplied: dict[str, Any],
    data: dict[str, Any],
    renderer: AnalyticsRenderer,
    now: str,
    timezone: str,
    catalog: _Catalog,
    params_context: dict[str, Any] | None = None,
) -> _Parameters:
    """Canonical values of document params, or of one action's inputs (``params_context``)."""
    if supplied.keys() - definitions.keys():
        raise ValueError("unknown parameter")
    result: dict[str, Any] = {}
    options: dict[str, list[Any]] = {}
    invalid: list[str] = []
    labels: dict[str, list[str | None]] = {}
    errors: dict[str, str] = {}
    for name, definition in definitions.items():
        kind = definition["type"]
        value = (
            supplied[name]
            if name in supplied
            else bound_default(
                definition,
                data,
                result if params_context is None else params_context,
                renderer,
            )
        )
        if kind == "enum":
            try:
                choices, choice_labels = _enum_options(
                    definition,
                    data,
                    result if params_context is None else params_context,
                    renderer,
                    catalog,
                )
            except _OptionsFailed as exc:
                choices, choice_labels = [], None
                errors[name] = exc.diagnostic
            options[name] = choices
            if choice_labels is not None:
                labels[name] = choice_labels
            if value is None:
                value = [] if definition.get("multiple") else (choices[0] if choices else None)
            selected = value if definition.get("multiple") else [value]
            # A document param with nothing to choose from yet (an empty source) is unset,
            # not invalid; an action input still needs one of its choices. Null, supplied
            # or not, is the omitted value: with choices it already became the first.
            unset = value is None and params_context is None
            if not unset and (
                not isinstance(selected, list)
                or len(selected) > 2000
                or any(type(item) not in (str, int, float) for item in selected)
            ):
                raise ValueError("invalid enum selection")
            if name in errors or (not unset and any(item not in choices for item in selected)):
                invalid.append(name)
        elif kind == "date_range":
            zone = ZoneInfo(timezone)
            if isinstance(value, str):
                start, end = resolve_date_preset(
                    value, datetime.fromisoformat(now).astimezone(zone)
                )
            elif isinstance(value, list) and len(value) == 2:
                start, end = (datetime.fromisoformat(item) for item in value)
                start = (
                    start.replace(tzinfo=zone) if start.tzinfo is None else start.astimezone(zone)
                )
                end = end.replace(tzinfo=zone) if end.tzinfo is None else end.astimezone(zone)
            else:
                raise ValueError("invalid date range")
            if end <= start or (end.date() - start.date()).days > definition["max_span_days"]:
                raise ValueError("date range exceeds bounds")
            value = [start.isoformat(), end.isoformat()]
        elif kind == "number":
            if value is None and definition.get("required", True) is False:
                pass
            elif (
                type(value) not in (int, float)
                or not definition["min"] <= value <= definition["max"]
            ):
                raise ValueError("number outside bounds")
            elif definition.get("integer") or definition.get("display") == "stars":
                if not float(value).is_integer():
                    raise ValueError("whole number required")
                value = int(value)
            elif params_context is not None and (
                definition.get("required", True)
                and type(definition.get("default")) in (int, float)
                and all(float(definition[key]).is_integer() for key in ("min", "max", "default"))
                and definition["max"] - definition["min"] <= 9
                and float(value).is_integer()
            ):
                value = int(value)
        elif kind == "boolean":
            value = False if value is None else value
            if type(value) is not bool:
                raise ValueError("boolean required")
        elif kind == "text":
            value = "" if value is None else value
            if not isinstance(value, str) or len(value) > definition["max_length"]:
                raise ValueError("text exceeds bounds")
            if definition.get("required") is True and not value.strip():
                raise ValueError("required text is empty")
        elif kind == "datetime":
            value = action_datetime(value)
        elif kind == "image_crop":
            if value is not None or definition.get("required", True):
                value = crop_region(value)
        elif kind == "file":
            optional = definition.get("required", True) is False
            if value is None and optional:
                value = []
            if (
                not isinstance(value, list)
                or not (0 if optional else 1) <= len(value) <= definition["max_files"]
                or any(
                    not isinstance(item, str) or re.fullmatch(r"art_[0-9a-f]{32}", item) is None
                    for item in value
                )
                or len(set(value)) != len(value)
            ):
                raise ValueError("staged file references required")
        elif kind == "intake":
            value = intake_value(value, definition)
        result[name] = value
    return _Parameters(result, options, invalid, labels, errors)


def _mapped(rows: list[dict[str, Any]], kind: str, key: str) -> Any:
    if kind == "step_timer" and key == "scale":
        if not rows:
            return None
        if len(rows) != 1:
            raise ValueError("step_timer scale query requires one row with base and value")
        return {key: rows[0][key] for key in ("base", "value") if key in rows[0]}
    if kind == "hero":
        # The dek is one sentence: the `value` column of the first row.
        if not rows:
            return None
        if len(rows) != 1 or not isinstance(rows[0].get("value"), str):
            raise ValueError("hero dek query requires one row with a text value")
        return rows[0]["value"]
    if kind == "actions":
        # The copied text: the `value` column of the only row; NULL or no row copies nothing.
        if len(rows) > 1 or (rows and "value" not in rows[0]):
            raise ValueError("copy_text query requires at most one row with a value column")
        return rows[0]["value"] if rows else None
    if kind == "markdown":
        # Markdown text: the `value` column of the only row; NULL or no row shows nothing.
        if len(rows) > 1 or (
            rows and ("value" not in rows[0] or not isinstance(rows[0]["value"], str | None))
        ):
            raise ValueError("markdown content query requires at most one row with a text value")
        return rows[0]["value"] if rows else None
    if kind == "metric" and key == "sparkline":
        if any(not {"x", "y"} <= row.keys() for row in rows):
            raise ValueError("metric sparkline query requires x and y columns")
        # A NULL reading (no data that day) is a missing point, not a broken sparkline.
        return [{"x": row["x"], "y": row["y"]} for row in rows if row["y"] is not None]
    if kind == "metric":
        if not rows:
            return None
        if len(rows) != 1 or key not in rows[0]:
            raise ValueError("metric query requires one row with value or delta")
        return rows[0][key]
    if kind == "chart":
        series: dict[str, Any] = {}
        for row in rows:
            name = str(row.get("series", ""))
            series.setdefault(name, {"label": name, "points": []})["points"].append(
                {"x": row["x"], "y": row["y"]}
            )
        return list(series.values())
    return rows


def over_result_limit(job: dict[str, Any], value: Any) -> bool:
    """Whether a job's result is over its budget.

    Evaluated blocks may take one page's worth for each page the job evaluates; the
    parameters an evaluation resolves itself take their own page's worth, as a
    separate parameters job would.
    """
    from cognis.core.evaluation_runtime import MAX_RESULT_BYTES

    def size(item: Any) -> int:
        return len(json.dumps(item, allow_nan=False, separators=(",", ":")).encode())

    if isinstance(value, dict) and "option_queries" in value:
        # Learned options outcomes are bounded on their own (``_learned_options``).
        value = {key: item for key, item in value.items() if key != "option_queries"}
    if job.get("operation") != "evaluate":
        return size(value) > MAX_RESULT_BYTES
    pages = job.get("payload", {}).get("pages")
    evaluated = len(pages) if job.get("page") is None and pages else 1
    page = {key: value[key] for key in ("blocks", "page_visibility", "page_tabs")}
    parameters = {key: item for key, item in value.items() if key not in page}
    return size(page) > MAX_RESULT_BYTES * evaluated or size(parameters) > MAX_RESULT_BYTES


def evaluate_job(job: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one immutable vector; a fresh SQL catalog is discarded afterwards."""
    if job.get("operation") == "describe_source":
        return describe_source(job)
    if job.get("operation") == "data_sql":
        return data_sql(job)
    if job.get("operation") == "schema_changes":
        # Only classifies the submitted SQL; nothing is attached or run.
        return {"names": sorted(schema_change_targets(job["sql"]))}
    if job.get("operation") == "find_strings":
        return find_strings(job)
    if job.get("operation") == "export_catalog":
        return export_catalog(job)
    renderer = AnalyticsRenderer(now=job["now"])
    data = {}
    for name, source in job["sources"].items():
        path = Path(source["path"])
        if source["format"] == "json" and path.stat().st_size <= 5_000_000:
            data[name] = json.loads(path.read_bytes())
        elif source["format"] == "ndjson" and path.stat().st_size <= 5_000_000:
            data[name] = [
                json.loads(line) for line in path.read_text().splitlines() if line.strip()
            ]
    payload = job["payload"]
    connection = None
    unavailable: dict[tuple[str, str], str] = {}
    try:
        # Tabular sources are made available to both engines, under the same caps.
        if any(source["format"] != "json" for source in job["sources"].values()) or _has_query(
            payload
        ):
            connection, unavailable = _catalog_connection(job)
            for name, source in job["sources"].items():
                if source["format"] in {"csv", "parquet", "ndjson"}:
                    count = connection.execute(f"SELECT count(*) FROM {_quote(name)}").fetchone()[0]
                    if count <= MAX_ROWS:
                        data[name] = execute_query(connection, f"SELECT * FROM {_quote(name)}", {})
        catalog = _Catalog(connection, unavailable, _known_options(job.get("option_queries") or {}))
        # Another page's job of the same vector already resolved the parameters.
        prepared = job.get("prepared")
        if prepared is None:
            prepared = _prepare(job, data, renderer, catalog)
            if job.get("action") is not None or job.get("operation") == "parameters":
                return prepared
        params, invalid = prepared["params"], prepared["invalid_params"]
        blocks = {}
        block_visibility: dict[str, bool] = {}
        from cognis.rendering.rich_pages import rich_block_roots, rich_page_roots

        roots = {path for _, path in rich_block_roots(payload)}

        def visit(items: list[dict[str, Any]], path: str) -> None:
            for index, block in enumerate(items):
                address = f"{path}[{index}]"
                fields = {}
                rule = block.get("when")
                try:
                    if path in roots and isinstance(rule, dict) and "query" in rule:
                        # Hidden blocks are not evaluated; a failed condition fails the block.
                        shown = execute_query(connection, rule["query"], params)
                        block_visibility[address] = (
                            len(shown) == 1 and shown[0].get("value") is True
                        )
                        if not block_visibility[address]:
                            continue
                    if invalid and set(invalid) & _parameter_dependencies(block, connection):
                        raise _InvalidSelection
                    if block.get("type") == "custom":
                        if block.get("data"):
                            blocks[address] = _custom_data(
                                block, data, params, renderer, connection
                            )
                        continue
                    if is_live_block(block):
                        blocks[address] = _live_data(
                            block, data, params, renderer, connection, job.get("viewer_email", "")
                        )
                        continue
                    for key, definition in block_definitions(block):
                        if "bind" in definition:
                            fields[key] = renderer.render_native(
                                definition["bind"],
                                {"data": data, "params": params},
                            )
                            if block["type"] == "metric" and key == "sparkline":
                                bound = fields[key]
                                if isinstance(bound, list) and all(
                                    isinstance(row, dict) for row in bound
                                ):
                                    # Bound rows may carry other columns, like query rows.
                                    fields[key] = _mapped(bound, "metric", "sparkline")
                        else:
                            rows = execute_query(connection, definition["query"], params)
                            fields[key] = _mapped(rows, block["type"], key)
                            if block["type"] == "metric" and key == "value" and len(rows) == 1:
                                # The value row may carry its companions, like key_value items.
                                for companion in ("delta", "tone"):
                                    if companion in rows[0] and companion not in block:
                                        fields[companion] = rows[0][companion]
                                # Optional and new: a column of another type is ignored, as it
                                # was before delta_detail existed, instead of failing the value.
                                detail = rows[0].get("delta_detail")
                                if (
                                    type(detail) in (int, float, str)
                                    and "delta_detail" not in block
                                ):
                                    fields["delta_detail"] = detail
                    if block.get("type") == "step_timer":
                        if "scale" in fields:
                            scale = fields["scale"]
                            if "value" in block["scale"]:
                                scale = {"base": block["scale"]["base"], "value": scale}
                            fields["scale"] = (
                                Scale.model_validate(scale).model_dump()
                                if scale is not None
                                else None
                            )
                        # Rows may carry other columns; the block takes the ones it names.
                        for key, columns in (("steps", STEP_KEYS), ("summary", SUMMARY_KEYS)):
                            if key in fields:
                                fields[key] = project_rows(fields[key], columns)
                        if "summary" in fields:
                            SUMMARY_PILLS_ADAPTER.validate_python(fields["summary"], strict=True)
                    if block.get("type") == "proposal" and "rows" in fields:
                        fields["rows"] = resolve_proposal_rows(fields["rows"])
                    if block.get("type") == "actions" and fields.get("copy_text") is not None:
                        validate_copy_text(fields["copy_text"])
                    if fields:
                        if block["type"] == "data_table" and isinstance(fields.get("rows"), list):
                            fields["rows"] = _project_rows(block, fields["rows"])
                        # A NULL delta (no previous period), tone or delta detail, bound or
                        # queried, and an empty sparkline resolve their field; only content
                        # fields make a block empty. A video block is never empty: without a
                        # video it keeps its title and caption and shows its own quiet note.
                        # A proposal without rows shows its own authored empty state. An actions
                        # panel keeps its other buttons when there is no text to copy.
                        empty_keys = {
                            key
                            for key, value in fields.items()
                            if block["type"] not in {"video", "proposal", "actions"}
                            and (value is None or value == [] or value == "")
                            # No scale is the original amounts; only steps make a timer empty.
                            and not (block["type"] == "step_timer" and key != "steps")
                            and not (
                                block["type"] == "metric"
                                and key in {"delta", "tone", "delta_detail", "sparkline"}
                            )
                        }
                        empty = bool(empty_keys)
                        if block["type"] == "metric" and any(
                            value is not None and type(value) not in (int, float, str)
                            for key, value in fields.items()
                            if key != "sparkline" and key not in empty_keys
                        ):
                            raise ValueError("metric fields must be scalar")
                        # An empty selection is a state, not a malformed block: the empty
                        # content fields stand in as their neutral value, every other field
                        # is still validated. Bound markdown has no other field.
                        if block["type"] not in {"markdown", "step_timer"} or not empty:
                            neutral = "" if block["type"] == "metric" else []
                            concrete = {
                                **block,
                                **fields,
                                **dict.fromkeys(empty_keys, neutral),
                            }
                            if block.get("row_key") and "rows" in fields and not empty:
                                keys = [row[block["row_key"]] for row in fields["rows"]]
                                if len(set(keys)) != len(keys) or any(
                                    type(key) not in (str, int) for key in keys
                                ):
                                    raise ValueError("row keys must be unique strings or integers")
                            if block["type"] == "chart":
                                _validate_canonical_chart(concrete, address, allow_empty=True)
                            else:
                                normalized = _normalize_block(concrete, address, None)
                                if block["type"] == "video" and "video" in fields:
                                    # A blank bound video is no video (normalization gives None).
                                    fields["video"] = normalized["video"]
                                if block["type"] == "step_timer":
                                    # The viewer gets the contract's fields only, as numbers.
                                    for key in fields:
                                        fields[key] = normalized.get(key)
                        blocks[address] = {
                            "status": "empty" if empty else "fresh",
                            "fields": fields,
                            "error": None,
                        }
                except _InvalidSelection:
                    blocks[address] = {
                        "status": "empty",
                        "fields": {},
                        "error": "no_data_for_selection",
                    }
                except MemoryError:
                    raise
                except OutOfMemoryException:
                    # DuckDB undid the statement within its memory or spill budget and the
                    # connection stays usable: only this block is too large to evaluate.
                    blocks[address] = {
                        "status": "failed",
                        "fields": {},
                        "error": "evaluation_memory_limit",
                        "diagnostic": "OutOfMemoryException: the query needs more memory "
                        "and spill space than one evaluation may use",
                    }
                except Exception as exc:
                    diagnostic = (
                        exc.__cause__
                        if isinstance(exc, WorkflowRenderError) and exc.__cause__ is not None
                        else exc
                    )
                    message = f"{type(diagnostic).__name__}: {str(diagnostic).partition(chr(10))[0][:1000]}"
                    if unavailable and isinstance(exc, CatalogException):
                        # The query reads a view the catalog left out: say why.
                        queries = [d["query"] for _, d in block_definitions(block) if "query" in d]
                        view = _unavailable_view(connection, queries, unavailable)
                        if view:
                            message = f"{type(exc).__name__}: {view}"
                    blocks[address] = {
                        "status": "failed",
                        "fields": {},
                        "error": "binding_failed",
                        "diagnostic": message,
                    }
                for key in ("blocks", "children", "items"):
                    if isinstance(block.get(key), list):
                        visit(
                            [item if isinstance(item, dict) else {} for item in block[key]],
                            f"{address}.{key}",
                        )
                # The open item's detail sections, evaluated with the list's page.
                if sections := detail_section_blocks(block):
                    visit(
                        [item if isinstance(item, dict) else {} for item in sections],
                        f"{address}.{DETAIL_SECTIONS_PATH}",
                    )

        for page_blocks, root_path in rich_page_roots(payload, job.get("page")):
            visit(page_blocks, root_path)
        # Navigation is shared even when the request evaluates only one page.
        visibility = {}
        for page in payload.get("pages", []):
            rule = page.get("when")
            if not rule:
                continue
            if "query" in rule:
                rows = execute_query(connection, rule["query"], params)
                visible = len(rows) == 1 and rows[0].get("value") is True
            else:
                visible = (
                    rule["param"] not in invalid and params.get(rule["param"]) == rule["equals"]
                )
            visibility[page["id"]] = visible
        tabs: dict[str, list[dict[str, Any]]] = {}
        for page in payload.get("pages", []):
            if "repeat" in page:
                tabs[page["id"]] = _page_tabs(
                    execute_query(connection, page["repeat"]["query"], params)
                )
        result = {
            **prepared,
            "blocks": blocks,
            "page_visibility": visibility,
            "page_tabs": tabs,
            "block_visibility": block_visibility,
        }
        theme = (payload.get("metadata", {}).get("viewer_identity") or {}).get("theme")
        if theme:
            try:
                result["theme"] = _theme(execute_query(connection, theme["query"], params))
            except (MemoryError, OutOfMemoryException):
                raise
            except Exception as exc:
                result["theme"] = {"error": f"{type(exc).__name__}: {str(exc)[:500]}"}
        return result
    finally:
        if connection:
            connection.close()


def _page_tabs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tabs a repeated page generates: one per distinct non-empty text `value`, capped."""
    tabs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        value = row.get("value")
        if not isinstance(value, str) or not value or value in seen:
            continue
        label = row.get("label")
        text = label.strip() if isinstance(label, str) and label.strip() else str(value)
        tabs.append({"value": value, "label": text[:80]})
        seen.add(value)
        if len(tabs) == RICH_PAGE_REPEAT_MAX:
            break
    return tabs


def _prepare(
    job: dict[str, Any], data: dict[str, Any], renderer: AnalyticsRenderer, catalog: _Catalog
) -> dict[str, Any]:
    """Resolve the document's parameters and action choices, or a run's inputs."""
    payload = job["payload"]
    try:
        document = _parameters(
            payload.get("params", {}),
            job.get("params", {}),
            data,
            renderer,
            job["now"],
            payload.get("timezone", "UTC"),
            catalog,
        )
        params, options, invalid = document.values, document.options, document.invalid
        if job.get("action") is None:
            defaults = _parameters(
                payload.get("params", {}),
                {},
                data,
                renderer,
                job["now"],
                payload.get("timezone", "UTC"),
                catalog,
            ).values
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError("invalid_parameters") from exc
    # A run needs only its own action; other actions' bound options must not
    # make it fail or count toward its result limit.
    actions = {
        name: action
        for name, action in payload.get("actions", {}).items()
        if job.get("action") is None or name == job["action"]
    }
    # Many actions often bind the same list (people, products): each distinct
    # list is returned once and inputs refer to it by index.
    action_choice_sets: list[list[Any]] = []
    action_choice_labels: list[list[str | None] | None] = []
    set_indexes: dict[str, int] = {}
    action_option_errors: dict[str, dict[str, str]] = {}

    def option_set(action: str, key: str, definition: dict[str, Any]) -> int:
        try:
            choices, labels = _enum_options(definition, data, params, renderer, catalog)
        except _OptionsFailed as exc:
            choices, labels = [], None
            action_option_errors.setdefault(action, {})[key] = exc.diagnostic
        identity = json.dumps([choices, labels], separators=(",", ":"))
        if identity not in set_indexes:
            set_indexes[identity] = len(action_choice_sets)
            action_choice_sets.append(choices)
            action_choice_labels.append(labels)
        return set_indexes[identity]

    action_choices = {
        name: {
            key: option_set(name, key, definition)
            for key, definition in action.get("inputs", {}).items()
            if definition["type"] == "enum"
        }
        for name, action in actions.items()
    }
    choice_fields = {
        "action_choices": action_choices,
        "action_choice_sets": action_choice_sets,
        "action_choice_labels": action_choice_labels,
        "action_option_errors": action_option_errors,
    }
    action_defaults = {
        name: {
            key: value
            for key, definition in action.get("inputs", {}).items()
            if isinstance(definition.get("default"), dict)
            and (value := bound_default(definition, data, params, renderer)) is not None
        }
        for name, action in actions.items()
    }
    if job.get("action") is not None:
        try:
            # Submitted values are checked against the choices this evaluation offers,
            # so a value an options query does not return (or cannot return) is refused.
            submitted = _parameters(
                payload["actions"][job["action"]].get("inputs", {}),
                job.get("inputs", {}),
                data,
                renderer,
                job["now"],
                payload.get("timezone", "UTC"),
                catalog,
                params,
            )
            if invalid or submitted.invalid:
                raise ValueError("invalid action selection")
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError("invalid_parameters") from exc
        return {
            "params": params,
            "inputs": submitted.values,
            **choice_fields,
            "action_defaults": action_defaults,
            "options": options,
            "invalid_params": [],
        }
    return {
        "params": params,
        "default_params": defaults,
        "options": options,
        "option_labels": document.labels,
        "option_errors": document.errors,
        **choice_fields,
        "action_defaults": action_defaults,
        "invalid_params": invalid,
        "option_queries": _learned_options(catalog, job.get("option_queries") or {}),
    }


def _learned_options(catalog: _Catalog, known: dict[str, Any]) -> dict[str, Any]:
    """The options outcomes this job added, for later jobs of the same vector.

    Only a cache: outcomes beyond one page's worth of bytes are left out, and the result
    limit does not count them (they repeat choices the parameters already carry).
    """
    from cognis.core.evaluation_runtime import MAX_RESULT_BYTES

    learned: dict[str, Any] = {}
    room = MAX_RESULT_BYTES
    for key, entry in _option_queries(catalog).items():
        size = len(json.dumps([key, entry], separators=(",", ":")).encode())
        if key not in known and size <= room:
            learned[key] = entry
            room -= size
    return learned


_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def _theme(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The reader's live accent from ``viewer_identity.theme``: one row, checked columns.

    ``accent`` (hue token, ``#rrggbb`` or ``none``), optional ``accent_end`` (``#rrggbb``, the
    band's second stop), ``band_tone`` (``dark`` paints a deep band in light themes too),
    ``celestial`` (``sun``/``moon``) with ``arc`` (0..1 along the arc),
    and ``refresh_at`` (when the reader should evaluate again). A wrong row is an error the
    viewer ignores: the authored accent stays.
    """
    from cognis.rendering.chart_colors import is_color_pin

    if len(rows) != 1:
        return {"error": f"theme query returned {len(rows)} rows, expected 1"}
    row = rows[0]
    accent = row.get("accent")
    if not isinstance(accent, str) or not (accent == "none" or is_color_pin(accent)):
        return {"error": "theme accent must be a hue token, #rrggbb or none"}
    theme: dict[str, Any] = {"accent": accent.lower()}
    end = row.get("accent_end")
    if end is not None:
        if not isinstance(end, str) or not _HEX_COLOR.fullmatch(end):
            return {"error": "theme accent_end must be #rrggbb"}
        theme["accent_end"] = end.lower()
    tone = row.get("band_tone")
    if tone is not None:
        if tone not in ("light", "dark"):
            return {"error": "theme band_tone must be light or dark"}
        theme["band_tone"] = tone
    celestial = row.get("celestial")
    if celestial is not None:
        arc = row.get("arc")
        if celestial not in ("sun", "moon") or not isinstance(arc, (int, float)):
            return {"error": "theme celestial must be sun or moon with a numeric arc"}
        theme["celestial"] = celestial
        theme["arc"] = min(1.0, max(0.0, float(arc)))
    refresh = row.get("refresh_at")
    if refresh is not None:
        try:
            stamp = datetime.fromisoformat(refresh) if isinstance(refresh, str) else None
        except ValueError:
            stamp = None
        if stamp is None or stamp.tzinfo is None:
            return {"error": "theme refresh_at must be a TIMESTAMPTZ"}
        theme["refresh_at"] = stamp.isoformat()
    return theme


def _js_string(value: Any) -> str:
    """Return JavaScript ``String(value)`` for a JSON value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ",".join("" if item is None else _js_string(item) for item in value)
    if isinstance(value, dict):
        return "[object Object]"
    # A JSON integer beyond 2**53 is a rounded double in JavaScript.
    if isinstance(value, int) and abs(value) <= 2**53:
        return str(value)
    try:
        value = float(value)
    except OverflowError:
        value = float("inf") if value > 0 else float("-inf")
    if value in (float("inf"), float("-inf")):
        return "Infinity" if value > 0 else "-Infinity"
    # Number::toString: the shortest round-trip digits, positional for exponents -7..20.
    sign = "-" if value < 0 else ""
    if value == 0:
        return "0"
    digits_tuple = Decimal(repr(abs(value))).as_tuple()
    digits = "".join(map(str, digits_tuple.digits)).rstrip("0") or "0"
    point = len(digits_tuple.digits) + int(digits_tuple.exponent)
    if len(digits) <= point <= 21:
        return sign + digits + "0" * (point - len(digits))
    if 0 < point <= 21:
        return f"{sign}{digits[:point]}.{digits[point:]}"
    if -6 < point <= 0:
        return f"{sign}0.{'0' * -point}{digits}"
    mantissa = digits[0] + (f".{digits[1:]}" if len(digits) > 1 else "")
    return f"{sign}{mantissa}e{'+' if point > 0 else '-'}{abs(point - 1)}"


def _project_rows(block: dict[str, Any], rows: list[Any]) -> list[Any]:
    """Keep the row fields a data_table declares or references.

    Bound JSON records and query rows often carry more fields than the table shows;
    those are neither cells to validate nor data to send to viewers.
    """
    columns = block.get("columns")
    if not isinstance(columns, list):
        return rows
    # Column keys as the viewers resolve them (`tableColumns`: key, id or label as
    # JavaScript text); the viewer drops a column whose key is empty.
    keep = {block.get("row_key")}
    for column in columns:
        if isinstance(column, dict):
            name = next(
                (column[name] for name in ("key", "id", "label") if column.get(name) is not None),
                "",
            )
        elif isinstance(column, str):
            name = column
        else:
            continue
        key = _js_string(name)
        if not key:
            continue
        keep.add(key)
        link = column.get("link") if isinstance(column, dict) else None
        if isinstance(link, dict):
            keep.add(link.get("value"))
    for row_action in block.get("row_actions") or []:
        if isinstance(row_action, dict):
            for column in (row_action.get("inputs") or {}).values():
                # An image_crop input also starts from the row's `<column>_crop`.
                keep.update((column, f"{column}_crop"))
            when = row_action.get("when")
            if isinstance(when, dict):
                keep.add(when.get("column"))
    # The tone field colours the badge and icon of cards and list rows (also the phone default
    # of an image table). It is not a column, so only a status tone that is shown reaches a viewer.
    tone_key = block.get("tone_column") if isinstance(block.get("tone_column"), str) else "tone"
    shows_tone = block.get("layout") in {"cards", "list"} or (
        block.get("layout") != "table"
        and any(isinstance(c, dict) and c.get("format") == "image" for c in columns)
    )
    # A list row's kind icon, its hue and the icon's name are row fields too; text only.
    row_fields = (
        {
            block[field]
            for field in ("icon_column", "color_column", "icon_label_column")
            if isinstance(block.get(field), str)
        }
        if block.get("layout") == "list"
        else set()
    )
    return [
        {
            key: value
            for key, value in row.items()
            # A `values` array holds the row's positional cells.
            if key in keep
            or (key == "values" and isinstance(value, list))
            or (key in row_fields and isinstance(value, str))
            or (
                shows_tone and key == tone_key and isinstance(value, str) and value in _STATUS_TONES
            )
        }
        if isinstance(row, dict)
        else row
        for row in rows
    ]


_STATUS_TONES = frozenset({"positive", "warning", "critical", "info", "success", "danger"})


def _custom_data(
    block: dict[str, Any],
    data: dict[str, Any],
    params: dict[str, Any],
    renderer: AnalyticsRenderer,
    connection: Any,
) -> dict[str, Any]:
    """Evaluate a custom block's named results; empty results are the frame's to show."""
    values: dict[str, Any] = {}
    for name, definition in block["data"].items():
        if "bind" in definition:
            values[name] = renderer.render_native(
                definition["bind"], {"data": data, "params": params}
            )
        else:
            values[name] = execute_query(connection, definition["query"], params)
    if len(json.dumps(values, separators=(",", ":")).encode()) > CUSTOM_DATA_MAX_BYTES:
        raise ValueError(f"custom block data exceeds {CUSTOM_DATA_MAX_BYTES} bytes")
    return {"status": "fresh", "fields": {"data": values}, "error": None}


def _live_data(
    block: dict[str, Any],
    data: dict[str, Any],
    params: dict[str, Any],
    renderer: AnalyticsRenderer,
    connection: Any,
    viewer_email: str,
) -> dict[str, Any]:
    """Evaluate a live-only block's rows; an empty result is still fresh."""
    fields: dict[str, Any] = {}
    for key, definition in block_definitions(block):
        if "bind" in definition:
            fields[key] = renderer.render_native(
                definition["bind"], {"data": data, "params": params}
            )
        elif key == "home":
            # The reader's email reaches only this query; the result is the reader's own row.
            fields[key] = execute_query(
                connection, definition["query"], {**params, VIEWER_EMAIL_PARAM: viewer_email}
            )
        else:
            fields[key] = execute_query(connection, definition["query"], params)
    LIVE_FORMS[block["type"]].validate_rows(block["type"], fields)
    check_photo_crops(block["type"], fields)
    return {"status": "fresh", "fields": fields, "error": None}


def _has_query(value: Any) -> bool:
    if isinstance(value, dict):
        return "query" in value or any(_has_query(item) for item in value.values())
    return isinstance(value, list) and any(_has_query(item) for item in value)
