"""Authorized immutable evaluation, bounded response cache and last-good data."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, perf_counter
from typing import TYPE_CHECKING, Any

from cognis.core.evaluation_runtime import (
    CATALOG_FILE,
    MAX_RESULT_BYTES,
    EvaluationError,
    EvaluationRuntime,
)
from cognis.core.packages.privacy import personal_setups, protecting_setup
from cognis.core.rich_sources import resolve_sources
from cognis.models.deliverable import RichPayloadValidationError
from cognis.models.rich_data import (
    OPTIONS_FAILED,
    BlockData,
    DeliverableDataResponse,
    LiveTheme,
    SourceRevision,
    block_definitions,
)
from cognis.models.rich_items import DETAIL_SECTIONS_PATH, detail_section_blocks
from cognis.models.rich_live import is_live_block, photo_refs
from cognis.rendering.chart_colors import SERIES_COLORS_KEY
from cognis.rendering.control_values import control_value_text
from cognis.rendering.rich_visuals import document_series_colors
from cognis.rendering.value_format import resolve_number_format

if TYPE_CHECKING:
    from cognis.core.worker_offload import WorkerOffload

EVALUATOR_VERSION = "rich-data-2"
# Exports, previews and authoring checks evaluate every page of a document, each in
# its own job with this timeout. The whole of a 6-page dashboard with 60 blocks and
# 49 queries per page took about 2.2 s on a loaded host, against the runtime's 10 s
# default for one viewer page.
DOCUMENT_EVALUATION_TIMEOUT_SECONDS = 20.0
# How long evaluated data is reused for the same document revision, source revisions
# and parameters; a value that depends on the clock may be this old.
RESPONSE_SECONDS = 60
# How long an options query's choices are reused for the same document revision and
# source revisions, whatever else changes (a reader picking a person in a tree).
OPTIONS_SECONDS = 300
# Most bytes of options outcomes kept per document revision and source revisions; a job
# learns at most MAX_RESULT_BYTES of them.
_OPTIONS_MAX_BYTES = 2 * MAX_RESULT_BYTES
# The fields of an evaluation's parameters, reused while they are recent.
_PARAMETER_FIELDS = (
    "params",
    "default_params",
    "options",
    "option_labels",
    "option_errors",
    "action_choices",
    "action_choice_sets",
    "action_choice_labels",
    "action_option_errors",
    "action_defaults",
    "invalid_params",
)

logger = logging.getLogger(__name__)

# Staged source files are immutable copies of immutable artifact revisions.
_STAGED_MAX_BYTES = 256_000_000
_STAGED_MAX_ENTRIES = 128
_STAGED_IDLE_SECONDS = 600
# Evaluation catalogs of source revisions this small in total are kept with the staged
# copies, under the same budget: a catalog is about as large as its sources.
_CATALOG_MAX_SOURCE_BYTES = 64_000_000


@dataclass
class _Staged:
    path: str
    format: str
    size: int
    users: int = 0
    used_at: float = 0.0


def source_format(source: Any, content: bytes) -> str:
    """The evaluation format of one source revision: the file type, by content first."""
    format = Path(source.filename).suffix.lower().lstrip(".")
    if source.mime_type == "application/json":
        format = "json"
    if content.startswith(b"SQLite format 3\0"):
        format = "sqlite"
    elif content[8:12] == b"DUCK":
        format = "duckdb"
    elif content[:4] == b"PAR1":
        format = "parquet"
    return format


def _remove(path: str) -> None:
    """Delete a staged copy, or a catalog's directory."""
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        Path(path).unlink(missing_ok=True)


def _remove_all(paths: list[str]) -> None:
    for path in paths:
        _remove(path)


def _catalog_size(directory: str) -> int | None:
    """Bytes of the complete catalog in ``directory``, or None when none was finished."""
    path = Path(directory)
    if not (path / CATALOG_FILE).exists():
        return None
    return sum(item.stat().st_size for item in path.iterdir())


def _write_atomically(path: Path, content: bytes) -> None:
    partial = path.with_name(path.name + ".partial")
    try:
        partial.write_bytes(content)
        os.replace(partial, path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def data_service(session_factory: Any) -> RichDataService:
    """Get the explicitly configured controller service without a DB checkout."""
    session = session_factory()
    service = session.info.get("rich_data_service")
    if not isinstance(service, RichDataService):
        raise EvaluationError("evaluation_unavailable")
    return service


def _key(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


# A block diagnostic starts with its exception class ("OutOfMemoryException: ..."); only the
# class is logged, never the rest (engine text can quote values). A validation error's
# message starts with its fixed reason code ("rich_string_too_long at $.blocks[0]...").
_DIAGNOSTIC_CLASS = re.compile(r"([A-Za-z_][A-Za-z0-9_.]{0,79}): ")
_VALIDATION_REASON = re.compile(r"RichPayloadValidationError: (rich_[a-z0-9_]{1,60}) ")


def _log_failures(
    deliverable_id: str,
    blocks: dict[str, BlockData],
    sources: dict[str, str],
    *,
    page: str | None,
    strict: bool,
    error_class: str | None = None,
    reason: str | None = None,
) -> None:
    """One line per block a reader or author sees failed, stale or unavailable.

    ``error_class`` and ``reason`` describe blocks without a diagnostic of their own: a
    job that failed as a whole, or a source that could not be resolved or read.
    """
    for path, block in blocks.items():
        if block.status in {"fresh", "empty"}:
            continue
        diagnostic = block.diagnostic
        own_class = _DIAGNOSTIC_CLASS.match(diagnostic or "")
        own_reason = _VALIDATION_REASON.match(diagnostic or "")
        logger.warning(
            "rich data: block failed",
            extra={
                "extra_data": {
                    "deliverable_id": deliverable_id,
                    "block": path,
                    "page": page,
                    "status": block.status,
                    "code": block.error,
                    "error_class": (own_class and own_class.group(1))
                    if diagnostic
                    else error_class,
                    "reason": (own_reason and own_reason.group(1)) if diagnostic else reason,
                    "sources": sources,
                    "strict": strict,
                }
            },
        )


def bound_blocks(payload: dict[str, Any], page: str | None = None) -> dict[str, dict[str, Any]]:
    """The blocks that are evaluated, by their path."""
    result = {}

    def visit(items: list[dict[str, Any]], path: str) -> None:
        for index, block in enumerate(items):
            address = f"{path}[{index}]"
            if any(block_definitions(block)):
                result[address] = block
            for key in ("blocks", "children", "items"):
                if isinstance(block.get(key), list):
                    visit(
                        [item if isinstance(item, dict) else {} for item in block[key]],
                        f"{address}.{key}",
                    )
            if sections := detail_section_blocks(block):
                visit(
                    [item if isinstance(item, dict) else {} for item in sections],
                    f"{address}.{DETAIL_SECTIONS_PATH}",
                )

    from cognis.rendering.rich_pages import rich_page_roots

    for blocks, path in rich_page_roots(payload, page):
        visit(blocks, path)
    return result


class RichDataService:
    """Controller-local service; caches are reconstructable and never grant access.

    With ``offload`` (the ``api`` process role) every operation runs on a worker
    process, whose own service stages sources, re-resolves source authority and keeps
    the caches; this process then runs no evaluation of its own.
    """

    def __init__(
        self,
        session_factory: Any,
        artifact_store: Any,
        runtime: EvaluationRuntime,
        *,
        offload: WorkerOffload | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.artifact_store = artifact_store
        self.runtime = runtime
        self._offload = offload
        self._cache: OrderedDict[str, tuple[float, str, DeliverableDataResponse]] = OrderedDict()
        self._good: OrderedDict[str, tuple[float, str, DeliverableDataResponse]] = OrderedDict()
        # Resolved parameters by document, sources and supplied values, and the outcomes
        # of options queries by document and sources. Keys carry the source revisions.
        self._prepared: OrderedDict[str, tuple[float, str, dict[str, Any]]] = OrderedDict()
        self._options: OrderedDict[str, tuple[float, str, dict[str, Any]]] = OrderedDict()
        # Staged copies are reused only after fresh source authorization of each
        # evaluation; the evaluation worker opens them read-only. Files live in a
        # private directory and change only through this service, so pinning and
        # registration never await: cancellation cannot strand a pin or a file.
        # Evaluation catalogs live here too, keyed ("catalog", <source revisions>): a
        # catalog is a copy of exactly those immutable revisions, opened read-only.
        self._staged: OrderedDict[tuple[str, str], _Staged] = OrderedDict()
        # One staging per source revision; entries leave when no caller holds them.
        self._staging: dict[tuple[str, str], tuple[asyncio.Lock, list[int]]] = {}
        # Created once and owned by the service even if its first caller is cancelled.
        self._directory_task: asyncio.Future[str] | None = None
        # Files of cancelled or failed stagings, deleted on the next release.
        self._orphans: list[str] = []

    async def close(self) -> None:
        """Remove staged source copies; the service is not used afterwards."""
        task, self._directory_task = self._directory_task, None
        self._staged.clear()
        self._orphans.clear()
        if task is not None:
            directory = await asyncio.gather(task, return_exceptions=True)
            if isinstance(directory[0], str):
                await asyncio.to_thread(shutil.rmtree, directory[0], True)

    @property
    def _staged_directory(self) -> str | None:
        task = self._directory_task
        if task is None or not task.done() or task.cancelled() or task.exception():
            return None
        return task.result()

    async def _directory(self) -> str:
        task = self._directory_task
        if task is None or (task.done() and (task.cancelled() or task.exception())):
            task = asyncio.ensure_future(
                asyncio.to_thread(tempfile.mkdtemp, prefix="cognis-rich-sources-")
            )
            self._directory_task = task
        return await asyncio.shield(task)

    async def _stage(self, source: Any) -> tuple[_Staged, bool]:
        """Pin a staged copy of one authorized immutable source revision."""
        key = (source.artifact_id, source.content_hash or f"object:{source.object_id}")
        lock, holders = self._staging.setdefault(key, (asyncio.Lock(), [0]))
        holders[0] += 1
        try:
            async with lock:
                entry = self._staged.get(key)
                if entry is not None:
                    entry.users += 1
                    entry.used_at = monotonic()
                    self._staged.move_to_end(key)
                    return entry, True
                directory = await self._directory()
                content, _mime = await self.artifact_store.async_load(
                    source.namespace, source.object_id, source.filename
                )
                if len(content) > 128_000_000:
                    raise EvaluationError("evaluation_input_limit")
                # A unique name: an evicted copy of the same revision may still
                # be awaiting deletion.
                path = Path(directory) / uuid.uuid4().hex
                write = asyncio.ensure_future(asyncio.to_thread(_write_atomically, path, content))
                try:
                    await asyncio.shield(write)
                except BaseException:
                    # The thread may still finish the file after cancellation.
                    write.add_done_callback(lambda done: self._orphaned(done, str(path)))
                    raise
                entry = _Staged(
                    path=str(path),
                    format=source_format(source, content),
                    size=len(content),
                    users=1,
                    used_at=monotonic(),
                )
                del content
                self._staged[key] = entry
                return entry, False
        finally:
            holders[0] -= 1
            if not holders[0]:
                del self._staging[key]

    def _orphaned(self, write: asyncio.Future[None], path: str) -> None:
        if not write.cancelled():
            write.exception()
        self._orphans.append(path)

    async def _release(self, entries: list[_Staged]) -> None:
        now = monotonic()
        for entry in entries:
            entry.users -= 1
            entry.used_at = now
        total = sum(entry.size for entry in self._staged.values())
        removed, self._orphans = self._orphans, []
        for key, entry in list(self._staged.items()):
            over = total > _STAGED_MAX_BYTES or len(self._staged) > _STAGED_MAX_ENTRIES
            if entry.users or not (over or now - entry.used_at > _STAGED_IDLE_SECONDS):
                continue
            del self._staged[key]
            total -= entry.size
            removed.append(entry.path)
        if removed:
            # One thread deletes the whole batch: cancelling the caller cannot leave
            # untracked files behind once their entries are gone.
            await asyncio.to_thread(_remove_all, removed)

    def evict(self, deliverable_id: str) -> None:
        """Access loss deletes response and last-good entries, never serves stale."""
        for cache in self._caches():
            for key, (_, owner, _) in list(cache.items()):
                if owner == deliverable_id:
                    del cache[key]

    def _caches(self) -> tuple[OrderedDict[str, tuple[float, str, Any]], ...]:
        return (self._cache, self._good, self._prepared, self._options)

    @staticmethod
    def _recent(cache: OrderedDict[str, tuple[float, str, Any]], key: str, seconds: float) -> Any:
        """A cached value younger than ``seconds``, or None."""
        entry = cache.get(key)
        if entry is None or monotonic() - entry[0] >= seconds:
            return None
        cache.move_to_end(key)
        return entry[2]

    def _remember_options(self, key: str, owner: str, outcomes: dict[str, Any]) -> None:
        """Add a job's new options outcomes; none is reused longer than OPTIONS_SECONDS."""
        if not outcomes:
            return
        known = self._recent(self._options, key, OPTIONS_SECONDS)
        # Every job of the document carries the known outcomes, so they stay small.
        if known is not None and len(json.dumps({**known, **outcomes}).encode()) <= (
            _OPTIONS_MAX_BYTES
        ):
            # The entry keeps the time of its oldest outcome.
            known.update(outcomes)
        else:
            self._options[key] = (monotonic(), owner, dict(outcomes))

    def _bound(self) -> None:
        for cache in self._caches():
            while (
                len(cache) > 64
                or sum(
                    len(json.dumps(value[2], default=lambda v: v.model_dump()).encode())
                    for value in cache.values()
                )
                > 32_000_000
            ):
                cache.popitem(last=False)

    async def describe_source(self, source: Any, name: str) -> dict[str, Any]:
        """Describe one already authorized source revision in the worker."""
        if self._offload is not None:
            return await self._offload.describe_source(source, name)
        async with self.runtime.admit() as execute:
            directory = await asyncio.to_thread(tempfile.TemporaryDirectory, prefix="cognis-rich-")
            pinned: list[_Staged] = []
            try:
                if (source.size_bytes or 0) > 128_000_000:
                    raise EvaluationError("evaluation_input_limit")
                entry, _ = await self._stage(source)
                pinned.append(entry)
                result: dict[str, Any] = await execute(
                    {
                        "operation": "describe_source",
                        "name": name,
                        "source": {"path": entry.path, "format": entry.format},
                        "directory": directory.name,
                    }
                )
                return result
            finally:
                await self._release(pinned)
                await asyncio.to_thread(directory.cleanup)

    async def sources_containing(self, sources: list[Any], needles: list[str]) -> set[str]:
        """Needles that occur in any value of these source revisions, searched in the worker."""
        if self._offload is not None:
            return await self._offload.sources_containing(sources, needles)
        async with self.runtime.admit() as execute:
            directory = await asyncio.to_thread(tempfile.TemporaryDirectory, prefix="cognis-find-")
            entries: list[_Staged] = []
            try:
                if sum(row.size_bytes or 0 for row in sources) > 128_000_000:
                    raise EvaluationError("evaluation_input_limit")
                descriptors = {}
                for index, row in enumerate(sources):
                    entry, _ = await self._stage(row)
                    entries.append(entry)
                    descriptors[f"source_{index}"] = {"path": entry.path, "format": entry.format}
                result = await execute(
                    {
                        "operation": "find_strings",
                        "sources": descriptors,
                        "needles": needles,
                        "directory": directory.name,
                    }
                )
                return set(result["found"])
            finally:
                await self._release(entries)
                await asyncio.to_thread(directory.cleanup)

    async def schema_changes(self, sql: str | list[str]) -> set[str]:
        """Names whose schema the SQL's statements change, classified in the worker
        exactly as ``run_statements`` classifies them (``schema_change_targets``)."""
        if self._offload is not None:
            return await self._offload.schema_changes(sql)
        async with self.runtime.admit() as execute:
            result = await execute({"operation": "schema_changes", "sql": sql})
        return set(result["names"])

    async def sql_job(
        self,
        sources: dict[str, Any],
        job: dict[str, Any],
        *,
        pinned: frozenset[str] = frozenset(),
    ) -> tuple[dict[str, Any], dict[str, bytes], bytes | None]:
        """Stage authorized sources and collect bounded private SQL outputs.

        A job that publishes (``commit``, ``save_as``) or rehearses a write runs in a
        write slot with the longer write deadline; a read keeps the page deadline.
        """
        if self._offload is not None:
            return await self._offload.sql_job(sources, job, pinned=pinned)
        if job.get("commit") or job.get("save_as") or job.get("rehearsal"):
            async with self.runtime.write_slot() as timeout:
                return await self._sql_job(sources, job, pinned, timeout)
        return await self._sql_job(sources, job, pinned, None)

    async def _sql_job(
        self,
        sources: dict[str, Any],
        job: dict[str, Any],
        pinned: frozenset[str],
        timeout: float | None,
    ) -> tuple[dict[str, Any], dict[str, bytes], bytes | None]:
        async with self.runtime.admit() as execute:
            directory = await asyncio.to_thread(tempfile.TemporaryDirectory, prefix="cognis-sql-")
            entries: list[_Staged] = []
            try:
                if sum(row.size_bytes or 0 for row in sources.values()) > 128_000_000:
                    raise EvaluationError("evaluation_input_limit")
                descriptors = {}
                for name, row in sources.items():
                    entry, _ = await self._stage(row)
                    entries.append(entry)
                    descriptors[name] = {
                        "path": entry.path,
                        "format": entry.format,
                        "writable": name not in pinned,
                    }
                if sum(entry.size for entry in entries) > 128_000_000:
                    raise EvaluationError("evaluation_input_limit")
                result = await execute(
                    {
                        **job,
                        "operation": "data_sql",
                        "directory": directory.name,
                        "sources": descriptors,
                    },
                    timeout=timeout,
                )
                written = {
                    name: Path(directory.name) / filename
                    for name, filename in result.pop("written").items()
                }
                dataset = result.pop("dataset")
                dataset_path = Path(directory.name) / dataset if dataset else None
                paths = list(written.values()) + ([dataset_path] if dataset_path else [])
                if (
                    await asyncio.to_thread(lambda: sum(path.stat().st_size for path in paths))
                    > 128_000_000
                ):
                    raise EvaluationError("evaluation_output_limit")
                return (
                    result,
                    {
                        name: await asyncio.to_thread(path.read_bytes)
                        for name, path in written.items()
                    },
                    await asyncio.to_thread(dataset_path.read_bytes) if dataset_path else None,
                )
            finally:
                await self._release(entries)
                await asyncio.to_thread(directory.cleanup)

    async def live_catalog(self, row: Any) -> tuple[bytes, dict[str, Any], list[str]]:
        """Write the document's evaluation catalog for a live export.

        Sources are authorized with the author's authority, like evaluation. Returns
        the catalog file, what the browser needs to query it (see
        ``rich_evaluation.export_catalog``) and the source artifacts it contains.
        """
        if self._offload is not None:
            return await self._offload.live_catalog(row)
        payload = row.rich_payload
        async with self.session_factory() as session:
            sources = await resolve_sources(
                session,
                payload.get("data_sources", {}),
                owner_email=row.author_email or row.owner_email,
                agent_id=row.author_agent_id or row.owner_agent_id,
                conversation_id=row.conversation_id,
            )
            protected = await personal_setups(session, sources.values())
            for name, source in sources.items():
                if protected[source.lineage_id or source.artifact_id]:
                    raise RichPayloadValidationError(
                        reason="rich_source_unavailable",
                        path=f"$.data_sources.{name}",
                        expected="exportable source",
                    )
        async with self.runtime.admit() as execute:
            directory = await asyncio.to_thread(tempfile.TemporaryDirectory, prefix="cognis-live-")
            entries: list[_Staged] = []
            try:
                staged = {}
                for name, source in sources.items():
                    if (source.size_bytes or 0) > 128_000_000:
                        raise EvaluationError("evaluation_input_limit")
                    entry, _ = await self._stage(source)
                    entries.append(entry)
                    staged[name] = {"path": entry.path, "format": entry.format}
                if sum(entry.size for entry in entries) > 256_000_000:
                    raise EvaluationError("evaluation_input_limit")
                result: dict[str, Any] = await execute(
                    {
                        "operation": "export_catalog",
                        "payload": payload,
                        "sources": staged,
                        "directory": directory.name,
                    },
                    timeout=DOCUMENT_EVALUATION_TIMEOUT_SECONDS,
                )
                catalog = await asyncio.to_thread(
                    (Path(directory.name) / result.pop("catalog")).read_bytes
                )
                return catalog, result, [source.artifact_id for source in sources.values()]
            finally:
                await self._release(entries)
                await asyncio.to_thread(directory.cleanup)

    async def evaluate(
        self,
        row: Any,
        supplied: dict[str, Any],
        *,
        strict: bool = False,
        action: str | None = None,
        inputs: dict[str, Any] | None = None,
        page: str | None = None,
        timeout: float | None = None,
        viewer_email: str | None = None,
        last_good: bool = True,
        timing: dict[str, float] | None = None,
    ) -> DeliverableDataResponse:
        """Caller authorizes the deliverable first; source authority is always fresh.

        ``page`` evaluates only that page of a ``pages`` document (plus the header
        block a viewer shows above it); ``None`` evaluates the whole document.
        ``timeout`` replaces the runtime's per-job default. ``viewer_email`` is the
        authenticated reader, bound only in family tree ``home`` queries.
        ``last_good=False`` never shows earlier results in place of a failure: a failed
        block stays failed and a failed evaluation raises ``EvaluationError``.
        ``timing``, when given, receives the seconds of each stage and 1 for each cache
        that answered (``*_cache``), as the evaluation's log line reports them.
        """
        if page is not None:
            from cognis.rendering.rich_pages import rich_page_roots

            try:
                rich_page_roots(row.rich_payload, page)
            except ValueError as exc:
                logger.warning(
                    "rich data: evaluation failed",
                    extra={
                        "extra_data": {
                            "deliverable_id": row.deliverable_id,
                            "code": "invalid_page",
                            "error_class": type(exc).__name__,
                        }
                    },
                )
                raise EvaluationError("invalid_page") from exc
        if self._offload is not None:
            # The worker resolves the sources with the document's authority again
            # before it reads any cache.
            return await self._offload.evaluate(
                row,
                supplied,
                timing=timing,
                strict=strict,
                action=action,
                inputs=inputs,
                page=page,
                timeout=timeout,
                viewer_email=viewer_email,
                last_good=last_good,
            )
        deadline = self.runtime.timeout if timeout is None else timeout
        async with self.runtime.admit() as execute:

            async def run(job: dict[str, Any], jobs: int = 1) -> Any:
                # A job doing the work of several (the parameters and a page) gets theirs.
                return await execute(job, timeout=deadline * jobs)

            response = await self._evaluate(
                row,
                supplied,
                run,
                strict=strict,
                action=action,
                inputs=inputs,
                page=page,
                viewer_email=viewer_email,
                last_good=last_good,
                stages={} if timing is None else timing,
            )
        if action is None:
            response.series_colors = document_series_colors(
                row.rich_payload,
                {
                    path: block.fields
                    for path, block in response.blocks.items()
                    if block.status in {"fresh", "stale"}
                },
            )
        if action is None and getattr(row, "lineage_id", None):
            from cognis.core.deliverable_media import resolve_table_images

            async with self.session_factory() as session:
                await resolve_table_images(session, row, response)
        return response

    async def _evaluate(
        self,
        row: Any,
        supplied: dict[str, Any],
        dispatch: Callable[..., Awaitable[Any]],
        *,
        strict: bool,
        action: str | None = None,
        inputs: dict[str, Any] | None = None,
        page: str | None = None,
        viewer_email: str | None = None,
        last_good: bool = True,
        stages: dict[str, float],
    ) -> DeliverableDataResponse:
        payload = row.rich_payload
        # Only a family tree's home query reads the reader, so only such documents
        # evaluate (and cache) per reader.
        viewer = (viewer_email or "").lower() if _reads_viewer(payload) else ""
        now = datetime.now(UTC).isoformat()
        vector = {}
        started = mark = perf_counter()
        staged_hits = staged_misses = 0
        pinned: list[_Staged] = []
        # A catalog directory this evaluation builds and has not handed to the service.
        building: str | None = None

        async def execute(job: dict[str, Any], jobs: int = 1) -> Any:
            if reused is not None and job.get("catalog") == reused:
                stages["catalog_cache"] = 1
            try:
                result = await dispatch(job, jobs)
            except EvaluationError:
                await keep_catalog()
                raise
            await keep_catalog()
            return result

        async def keep_catalog() -> None:
            """Hand a catalog the last job finished building to the service for reuse."""
            nonlocal building
            if (
                building is None
                or catalog_key is None
                or (size := await asyncio.to_thread(_catalog_size, building)) is None
            ):
                return
            built, building = building, None
            if catalog_key in self._staged:
                # Another evaluation kept its catalog of the same revisions first; this
                # one's is still read by the jobs below and is removed afterwards.
                own.append(built)
                return
            entry = _Staged(path=built, format="catalog", size=size, users=1, used_at=monotonic())
            self._staged[catalog_key] = entry
            pinned.append(entry)

        own: list[str] = []
        catalog_key: tuple[str, str] | None = None
        # A kept catalog this evaluation's jobs open.
        reused: str | None = None

        def stage_done(name: str) -> None:
            nonlocal mark
            now_mark = perf_counter()
            stages[name] = round(stages.get(name, 0) + now_mark - mark, 4)
            mark = now_mark

        try:
            async with self.session_factory() as session:
                sources = await resolve_sources(
                    session,
                    payload.get("data_sources", {}),
                    owner_email=row.author_email or row.owner_email,
                    agent_id=row.author_agent_id or row.owner_agent_id,
                    conversation_id=row.conversation_id,
                )
                setups = await personal_setups(session, sources.values())
                document_setup = None
                if any(setups.values()):
                    document_setup = getattr(row, "configuration_id", None) or await session.scalar(
                        protecting_setup(row.deliverable_id).limit(1)
                    )
                for name, source in sources.items():
                    setup = setups[source.lineage_id or source.artifact_id]
                    if setup and (source.owner_email != row.owner_email or setup != document_setup):
                        raise RichPayloadValidationError(
                            reason="rich_source_unavailable",
                            path=f"$.data_sources.{name}",
                            expected="source in the same personal setup",
                        )
            vector = {
                name: SourceRevision(
                    lineage_id=source.lineage_id or source.artifact_id,
                    artifact_id=source.artifact_id,
                    revision=source.revision or 1,
                    source_time=source.created_at.isoformat(),
                )
                for name, source in sources.items()
            }
            stage_done("resolve")
        except RichPayloadValidationError as exc:
            self.evict(row.deliverable_id)
            unavailable = {
                path: BlockData(status="unavailable", error="source_unavailable")
                for path in bound_blocks(payload, page)
            }
            # The path names the declared source alias; the source is not resolved.
            _log_failures(
                row.deliverable_id,
                unavailable,
                {exc.path.removeprefix("$.data_sources."): ""},
                page=page,
                strict=strict,
                error_class=type(exc).__name__,
                reason=exc.reason,
            )
            if strict:
                raise
            return DeliverableDataResponse(
                deliverable_id=row.deliverable_id,
                source_vector={},
                params=supplied,
                blocks=unavailable,
                evaluated_at=now,
                evaluator_version=EVALUATOR_VERSION,
            )
        # The per-job directory holds only DuckDB spill files.
        directory = await asyncio.to_thread(tempfile.TemporaryDirectory, prefix="cognis-rich-")
        try:
            staged, total = {}, 0
            for name, source in sources.items():
                size = source.size_bytes or 0
                if size > 128_000_000:
                    raise EvaluationError("evaluation_input_limit")
                entry, hit = await self._stage(source)
                pinned.append(entry)
                staged_hits += hit
                staged_misses += not hit
                total += entry.size
                if total > 256_000_000:
                    raise EvaluationError("evaluation_input_limit")
                staged[name] = {"path": entry.path, "format": entry.format}
            catalog: str | None = None
            if sources and total <= _CATALOG_MAX_SOURCE_BYTES:
                # The catalog holds copies of exactly these revisions under these names; a
                # changed source is a new revision, so it never finds an older catalog.
                catalog_key = (
                    "catalog",
                    _key(
                        [
                            EVALUATOR_VERSION,
                            {
                                name: [
                                    source.artifact_id,
                                    source.content_hash or f"object:{source.object_id}",
                                    staged[name]["format"],
                                ]
                                for name, source in sources.items()
                            },
                        ]
                    ),
                )
                kept = self._staged.get(catalog_key)
                if kept is not None:
                    kept.users += 1
                    kept.used_at = monotonic()
                    self._staged.move_to_end(catalog_key)
                    pinned.append(kept)
                    catalog = reused = kept.path
                else:
                    building = catalog = str(
                        Path(await self._directory()) / f"catalog-{uuid.uuid4().hex}"
                    )
            stage_done("stage")
            job = {
                "payload": payload,
                "sources": staged,
                "directory": directory.name,
                "params": supplied,
                "now": now,
                "operation": "parameters",
                "action": action,
                "inputs": inputs or {},
                "page": page,
                "viewer_email": viewer,
                "catalog": catalog,
            }
            # A document scope evaluates each page in its own job, as a viewer does: one
            # page's spill, time and result budget never count against another's.
            pages: list[str | None] = (
                [item["id"] for item in payload["pages"]]
                if action is None and page is None and payload.get("pages")
                else [page]
            )
            evaluated: dict[str | None, dict[str, Any] | EvaluationError] = {}
            # Parameters and options outcomes depend on the document revision and the
            # source revisions (and the reader, for a document that reads the reader).
            sources_key = _key(
                [
                    row.deliverable_id,
                    {n: r.model_dump() for n, r in vector.items()},
                    viewer,
                    EVALUATOR_VERSION,
                ]
            )
            prepared_key = _key([sources_key, supplied])
            prepared: dict[str, Any] | None = None
            # A run's admission resolves its inputs against the sources anew, never cached.
            if action is None:
                known = self._recent(self._options, sources_key, OPTIONS_SECONDS)
                job["option_queries"] = dict(known) if known else None
                cached = self._recent(self._prepared, prepared_key, RESPONSE_SECONDS)
                if cached is not None:
                    prepared = copy.deepcopy(cached)
                    stages["prepared_cache"] = 1
                else:
                    try:
                        # The parameters and the first page share one job, so one catalog.
                        prepared = await execute(
                            {**job, "operation": "evaluate", "page": pages[0]}, 2
                        )
                        evaluated[pages[0]] = prepared
                        stage_done("evaluate")
                    except EvaluationError as exc:
                        if str(exc) == "invalid_parameters" or not last_good:
                            raise
                        # The page failed; its parameters may still resolve on their own.
                        evaluated[pages[0]] = exc
            if prepared is None:
                prepared = await execute(job)
                stage_done("parameters")
            if action is None and "option_queries" in prepared:
                self._remember_options(sources_key, row.deliverable_id, prepared["option_queries"])
                self._prepared[prepared_key] = (
                    monotonic(),
                    row.deliverable_id,
                    copy.deepcopy({name: prepared[name] for name in _PARAMETER_FIELDS}),
                )
                # Bounded now: a strict write can still refuse the document below.
                self._bound()
            canonical = prepared["params"]
            # Readers see only that an options query failed; the reason is the author's.
            option_failures = {
                **{
                    f"$.params.{name}.options": diagnostic
                    for name, diagnostic in prepared.get("option_errors", {}).items()
                },
                **{
                    f"$.actions.{name}.inputs.{key}.options": diagnostic
                    for name, inputs in prepared["action_option_errors"].items()
                    for key, diagnostic in inputs.items()
                },
            }
            choices = {
                "action_choices": prepared["action_choices"],
                "action_choice_sets": prepared["action_choice_sets"],
                "action_choice_labels": prepared["action_choice_labels"],
                "action_option_errors": {
                    name: dict.fromkeys(inputs, OPTIONS_FAILED)
                    for name, inputs in prepared["action_option_errors"].items()
                },
            }
            if action is not None:
                return DeliverableDataResponse(
                    deliverable_id=row.deliverable_id,
                    source_vector=vector,
                    params=canonical,
                    options=prepared["options"],
                    **choices,
                    action_defaults=prepared["action_defaults"],
                    inputs=prepared["inputs"],
                    blocks={},
                    evaluated_at=now,
                    evaluator_version=EVALUATOR_VERSION,
                )
            if strict and option_failures:
                issues = [
                    {
                        "reason": "rich_options_failed",
                        "path": path,
                        "expected": "options query that returns one column, or value and label, "
                        f"of at most 2000 rows (evaluation failed: {diagnostic[:300]})",
                    }
                    for path, diagnostic in option_failures.items()
                ]
                raise RichPayloadValidationError(
                    reason="rich_options_failed",
                    path=issues[0]["path"],
                    expected=issues[0]["expected"],
                    issues=issues,
                )
            cache_key = _key(
                [
                    row.deliverable_id,
                    {n: r.model_dump() for n, r in vector.items()},
                    canonical,
                    EVALUATOR_VERSION,
                    page,
                    viewer,
                ]
            )
            if not evaluated:
                recent: DeliverableDataResponse | None = self._recent(
                    self._cache, cache_key, RESPONSE_SECONDS
                )
                if recent is not None:
                    stages["response_cache"] = 1
                    return recent.model_copy(deep=True)
            good_key = _key([row.deliverable_id, canonical, page, viewer])
            for current in pages:
                if current in evaluated:
                    continue
                try:
                    evaluated[current] = await execute(
                        {
                            **job,
                            "operation": "evaluate",
                            "page": current,
                            "prepared": {
                                "params": canonical,
                                "invalid_params": prepared["invalid_params"],
                            },
                        }
                    )
                except EvaluationError as exc:
                    if not last_good:
                        raise
                    evaluated[current] = exc
                stage_done("evaluate")
            previous = self._good.get(good_key) if last_good else None
            merged: dict[str, dict[str, Any]] = {}
            visibility: dict[str, bool] = {}
            tabs: dict[str, Any] = {}
            block_visibility: dict[str, bool] = {}
            theme: LiveTheme | None = None
            for current, outcome in evaluated.items():
                if isinstance(outcome, EvaluationError):
                    results = {
                        path: {"status": "failed", "error": str(outcome)}
                        for path in bound_blocks(payload, current)
                    }
                else:
                    results = outcome["blocks"]
                    # Every job evaluates the whole navigation; any page's answer is the same.
                    visibility = outcome["page_visibility"]
                    tabs = outcome["page_tabs"]
                    # Each page's job decides the top-level blocks it evaluated.
                    block_visibility.update(outcome["block_visibility"])
                    if outcome.get("theme") is not None:
                        theme = LiveTheme.model_validate(outcome["theme"])
                for path, result in results.items():
                    # Every page's job evaluates the document header too: a page that
                    # failed as a whole never replaces another page's evaluation of it.
                    if path not in merged or (
                        merged[path]["status"] == "failed" and result["status"] != "failed"
                    ):
                        merged[path] = result
            blocks = {}
            for path, result in merged.items():
                block = BlockData.model_validate(result)
                block.source_time = max((r.source_time for r in vector.values()), default=now)
                if block.status == "failed" and previous and monotonic() - previous[0] < 300:
                    last = previous[2].blocks.get(path)
                    if last is not None:
                        block.fields = copy.deepcopy(last.fields)
                        block.status = "stale"
                        block.source_time = last.source_time
                blocks[path] = block
            _log_failures(
                row.deliverable_id,
                blocks,
                {name: source.artifact_id for name, source in vector.items()},
                page=page,
                strict=strict,
                # A block without a diagnostic belongs to a page job that failed as a whole.
                error_class=EvaluationError.__name__,
            )
            if strict:
                # The author's write: name every failed block and the evaluator's reason,
                # such as a forbidden construct or an undefined value, or else why the
                # evaluation stopped (a time or memory limit).
                issues = [
                    {
                        "reason": "rich_binding_failed",
                        "path": path,
                        # The evaluator's code (such as evaluation_memory_limit), never text.
                        "error": block.error or "",
                        "expected": "binding that evaluates to the concrete field contract"
                        + (
                            f" (evaluation failed: {(block.diagnostic or block.error or '')[:300]})"
                            if block.diagnostic or block.error
                            else ""
                        ),
                    }
                    for path, block in blocks.items()
                    if block.status in {"failed", "stale", "unavailable"}
                ]
                if issues:
                    raise RichPayloadValidationError(
                        reason="rich_binding_failed",
                        path=issues[0]["path"],
                        expected=issues[0]["expected"],
                        issues=issues,
                    )
            response = DeliverableDataResponse(
                deliverable_id=row.deliverable_id,
                source_vector=vector,
                params=canonical,
                options=prepared["options"],
                option_labels=prepared["option_labels"],
                option_errors=dict.fromkeys(prepared["option_errors"], OPTIONS_FAILED),
                **choices,
                action_defaults=prepared.get("action_defaults", {}),
                default_params=prepared["default_params"],
                invalid_params=prepared["invalid_params"],
                blocks=blocks,
                page_visibility=visibility,
                page_tabs=tabs,
                block_visibility=block_visibility,
                theme=theme,
                evaluated_at=now,
                evaluator_version=EVALUATOR_VERSION,
            )
            if all(block.status in {"fresh", "empty"} for block in blocks.values()):
                self._cache[cache_key] = (
                    monotonic(),
                    row.deliverable_id,
                    response.model_copy(deep=True),
                )
                self._good[good_key] = (
                    monotonic(),
                    row.deliverable_id,
                    response.model_copy(deep=True),
                )
            self._bound()
            return response
        except EvaluationError as exc:
            source_ids = {name: source.artifact_id for name, source in vector.items()}
            logger.warning(
                "rich data: evaluation failed",
                extra={
                    "extra_data": {
                        "deliverable_id": row.deliverable_id,
                        "page": page,
                        "code": str(exc),
                        "error_class": type(exc).__name__,
                        "sources": source_ids,
                        "strict": strict,
                        # How many names a reader sent that the document does not declare;
                        # the names themselves are the reader's text.
                        "unknown_params": len(set(supplied) - set(payload.get("params", {}))),
                    }
                },
            )
            if str(exc) == "invalid_parameters" or not last_good:
                raise
            if strict:
                raise RichPayloadValidationError(
                    reason="rich_binding_failed",
                    path="$.data_sources",
                    expected="sources and definitions that evaluate within resource limits",
                    issues=[
                        {
                            "reason": "rich_binding_failed",
                            "path": "$.data_sources",
                            # The evaluator's code, as for one block (never text).
                            "error": str(exc),
                            "expected": "sources and definitions that evaluate within "
                            "resource limits",
                        }
                    ],
                ) from exc
            candidates = [
                item
                for item in self._good.values()
                if item[1] == row.deliverable_id and monotonic() - item[0] < 300
            ]
            candidate = candidates[-1][2] if candidates else None
            canonical = supplied
            previous = None
            if candidate is not None:
                definitions = copy.deepcopy(payload.get("params", {}))
                for name, definition in definitions.items():
                    if isinstance(definition.get("options"), dict):
                        definition["options"] = candidate.options.get(name, [])
                # Resolve dates/types without reopening the failed source. Old bound
                # options are only used to locate the exact same last-good selection.
                prepared = await execute(
                    {
                        "operation": "parameters",
                        "payload": {
                            "blocks": [],
                            "params": definitions,
                            "timezone": payload.get("timezone", "UTC"),
                        },
                        "params": supplied,
                        "now": now,
                        "sources": {},
                        "directory": directory.name,
                    }
                )
                canonical = prepared["params"]
                # Options never depend on the reader (only a tree's home query does), so
                # any reader's candidate may locate the selection; its rows stay per reader.
                previous = self._good.get(_key([row.deliverable_id, canonical, page, viewer]))
            blocks = {}
            for path in bound_blocks(payload, page):
                last = (
                    previous[2].blocks.get(path)
                    if previous and monotonic() - previous[0] < 300
                    else None
                )
                blocks[path] = BlockData(
                    status="stale" if last else "failed",
                    error=str(exc),
                    fields=copy.deepcopy(last.fields) if last else {},
                    source_time=last.source_time if last else None,
                )
            _log_failures(
                row.deliverable_id,
                blocks,
                source_ids,
                page=page,
                strict=strict,
                error_class=type(exc).__name__,
            )
            return DeliverableDataResponse(
                deliverable_id=row.deliverable_id,
                source_vector=vector,
                params=canonical,
                options=previous[2].options if previous else {},
                option_labels=previous[2].option_labels if previous else {},
                option_errors=previous[2].option_errors if previous else {},
                invalid_params=previous[2].invalid_params if previous else [],
                blocks=blocks,
                evaluated_at=now,
                evaluator_version=EVALUATOR_VERSION,
            )
        except FileNotFoundError as exc:
            self.evict(row.deliverable_id)
            unavailable = {
                path: BlockData(status="unavailable", error="source_unavailable")
                for path in bound_blocks(payload, page)
            }
            _log_failures(
                row.deliverable_id,
                unavailable,
                {name: source.artifact_id for name, source in vector.items()},
                page=page,
                strict=strict,
                error_class=type(exc).__name__,
            )
            if strict:
                raise
            return DeliverableDataResponse(
                deliverable_id=row.deliverable_id,
                source_vector=vector,
                params=supplied,
                blocks=unavailable,
                evaluated_at=now,
                evaluator_version=EVALUATOR_VERSION,
            )
        finally:
            # A catalog nobody else may read: unfinished, or a second copy of a kept one.
            self._orphans.extend(own if building is None else [*own, building])
            # Pins are released before anything awaits, so cancellation cannot keep them.
            await self._release(pinned)
            await asyncio.to_thread(directory.cleanup)
            logger.info(
                "rich data: evaluation stages",
                extra={
                    "extra_data": {
                        "deliverable_id": row.deliverable_id,
                        "purpose": "action" if action is not None else "data",
                        "scope": "document" if page is None else "page",
                        "strict": strict,
                        "sources": len(vector),
                        "staged_hits": staged_hits,
                        "staged_misses": staged_misses,
                        "stage_seconds": stages,
                        "duration_seconds": round(perf_counter() - started, 4),
                    }
                },
            )


# What an entry has besides its author. Nothing else of it leaves this instance.
_NOTE_KEYS = ("id", "text", "at", "edited")


def _reads_viewer(payload: Any) -> bool:
    return isinstance(payload, dict) and any(
        block.get("type") == "family_tree" and "home" in block
        for block in bound_blocks(payload).values()
    )


def _note_columns(block: dict[str, Any]) -> dict[str, Any] | None:
    """The notes an item list declares (`item.detail.notes`), or None."""
    item = block.get("item") if block.get("type") == "data_table" else None
    detail = item.get("detail") if isinstance(item, dict) else None
    notes = detail.get("notes") if isinstance(detail, dict) else None
    return notes if isinstance(notes, dict) else None


def has_item_notes(payload: Any) -> bool:
    """Whether a document keeps notes on its items."""
    return isinstance(payload, dict) and any(
        _note_columns(block) for block in bound_blocks(payload).values()
    )


def _note_entries(cell: Any) -> list[dict[str, Any]] | None:
    """One row's notes, or None when it has no list of them."""
    entries = json.loads(cell) if isinstance(cell, str) and cell else cell
    if not isinstance(entries, list):
        return None
    return [entry for entry in entries if isinstance(entry, dict)]


def item_note_authors(payload: Any, response: DeliverableDataResponse) -> set[str]:
    """Who wrote the notes in the evaluated data, as it is stored with them."""
    return {
        str(entry["author"])
        for path, block in (bound_blocks(payload) if isinstance(payload, dict) else {}).items()
        if (notes := _note_columns(block)) and (data := response.blocks.get(path)) is not None
        for row in data.fields.get("rows") or ()
        if isinstance(row, dict)
        for entry in _note_entries(row.get(notes["list_column"])) or ()
        if entry.get("author")
    }


def item_notes_for(
    payload: Any,
    response: DeliverableDataResponse,
    reader: str | None,
    names: Mapping[str, tuple[str, str]] | None = None,
    *,
    outside: bool = False,
) -> DeliverableDataResponse:
    """The evaluated data with item notes as ``reader`` may have them.

    Notes are for the people of the document's project: the caller passes the reader's
    email only for its owner or a project member, whose own notes are then marked
    ``mine``. For everyone else (None) the notes and their search text are left out.
    The evaluation may be shared with other readers, so it is never changed in place.

    ``names`` has the name and handle of stored authors (``core/item_notes.py``). A project
    member on another instance is ``outside``: an author without a name stays unknown there,
    because what is stored is an email address.
    """
    names = names or {}

    def shown(entry: dict[str, Any]) -> dict[str, Any]:
        author = str(entry.get("author") or "")
        named = names.get(author, ("Someone", "") if outside else None)
        kept = {key: entry.get(key) for key in _NOTE_KEYS} if outside else entry
        return {
            **kept,
            **({"author": named[0], "author_handle": named[1]} if named else {}),
            "mine": author == reader,
        }

    changed: dict[str, Any] = {}
    for path, block in bound_blocks(payload).items() if isinstance(payload, dict) else ():
        notes = _note_columns(block)
        data = response.blocks.get(path)
        if notes is None or data is None or not isinstance(data.fields.get("rows"), list):
            continue
        listed, searched = notes["list_column"], notes.get("search_column")

        def cells(
            row: dict[str, Any], listed: str = listed, searched: str | None = searched
        ) -> dict[str, Any]:
            if reader is None:
                return {name: None for name in (listed, searched) if name in row}
            entries = _note_entries(row.get(listed))
            if entries is None:
                return {listed: None} if outside and listed in row else {}
            return {listed: [shown(entry) for entry in entries]}

        rows = [
            {**row, **cells(row)} if isinstance(row, dict) else row for row in data.fields["rows"]
        ]
        changed[path] = data.model_copy(update={"fields": {**data.fields, "rows": rows}})
    if not changed:
        return response
    return response.model_copy(update={"blocks": {**response.blocks, **changed}})


def evaluated_payload(
    payload: dict[str, Any], response: DeliverableDataResponse, *, keep_filter_blocks: bool = False
) -> dict[str, Any]:
    """Apply transient values to a copy for UI/export; definitions remain immutable."""
    from cognis.rendering.rich_pages import rich_block_roots

    # A copy leaves the document, so it never carries its items' notes.
    response = item_notes_for(payload, response, None)
    result = copy.deepcopy(payload)
    bound = bound_blocks(result)
    # Top-level blocks a query `when` hid, by identity: page filtering below moves addresses.
    hidden = {
        id(block)
        for blocks, root in rich_block_roots(result)
        for index, block in enumerate(blocks)
        if response.block_visibility.get(f"{root}[{index}]") is False
    }
    identity = (result.get("metadata") or {}).get("viewer_identity")
    if identity and identity.pop("theme", None) is not None:
        if response.theme and response.theme.accent:
            identity["accent"] = response.theme.accent
        if not set(identity) & {"label", "icon", "accent"}:
            result["metadata"].pop("viewer_identity")
    if "pages" in result:
        result["pages"] = [
            page
            for page in result["pages"]
            if ("when" not in page or response.page_visibility.get(page["id"]))
            and ("repeat" not in page or response.page_tabs.get(page["id"]))
        ]
        for page in result["pages"]:
            page.pop("when", None)
            # A static copy shows a repeated page once: the tab of the current selection.
            if rule := page.pop("repeat", None):
                selected = response.params.get(rule["param"])
                page["title"] = next(
                    (tab.label for tab in response.page_tabs[page["id"]] if tab.value == selected),
                    page["title"],
                )
    # Genealogy rows and photos stay in the live viewer: exports show the blocks' fallback,
    # so a photo only a genealogy block shows never enters an exported file.
    live_only = {
        "media_" + ref.removeprefix("art_")
        for path, block in bound.items()
        if is_live_block(block) and path in response.blocks
        for ref in photo_refs(block["type"], response.blocks[path].fields)
    } - {
        "media_" + cell.removeprefix("art_")
        for path, block in bound.items()
        if block.get("type") == "data_table" and path in response.blocks
        for column in block.get("columns", [])
        if isinstance(column, dict) and column.get("format") == "image"
        # An evaluated binding that found nothing leaves `rows` null.
        for row in response.blocks[path].fields.get("rows") or []
        if isinstance(row, dict) and isinstance(cell := row.get(column.get("key")), str)
    }
    result["media_manifest"] = {
        **result.get("media_manifest", {}),
        **{key: item for key, item in response.media_manifest.items() if key not in live_only},
    }
    # Static renderers colour charts with the evaluation's document map.
    result[SERIES_COLORS_KEY] = dict(response.series_colors)
    # Metrics with nothing to show, by identity: the loop below rewrites them in place.
    empty_metrics = {
        id(block)
        for path, block in bound.items()
        if block.get("type") == "metric"
        and (data := response.blocks.get(path)) is not None
        and data.status == "empty"
    }
    for path, block in bound.items():
        if block.get("type") == "custom" or is_live_block(block):
            # Static views never run custom code or show a family's rows; they render the
            # declared fallback. A map adds the labels and kinds of its points to it.
            data = response.blocks.get(path)
            if block.get("type") == "map" and data and data.status in {"fresh", "stale"}:
                from cognis.models.rich_map import static_point_list
                from cognis.rendering.rich_pages import live_block_static_note

                language = result.get("language")
                listed = static_point_list(block, data.fields.get("points"), language)
                if listed:
                    lead = block.get("fallback") or live_block_static_note("map", language)
                    block["fallback"] = f"{lead}\n\n{listed}"
            continue
        data = response.blocks.get(path)
        # A table that evaluated to no rows keeps its definition, so an export shows its
        # `empty` state like the viewer; other empty blocks fall back to a note.
        empty_rows = (
            data is not None
            and data.status == "empty"
            and block.get("type") == "data_table"
            and "rows" in data.fields
        )
        if data and (data.status in {"fresh", "stale"} or empty_rows):
            block.update(data.fields)
        else:
            block.clear()
            block.update(
                type="markdown",
                content=(
                    "No data for this selection."
                    if data and data.status == "empty"
                    else "Source unavailable."
                    if data and data.status == "unavailable"
                    else "Data evaluation failed."
                ),
            )

    def collapse_empty_metric_grids(blocks: list[dict[str, Any]]) -> None:
        """A grid whose metrics all have nothing to show is one empty state, as in the viewer."""
        for block in blocks:
            key = "blocks" if isinstance(block.get("blocks"), list) else "children"
            children = block.get(key)
            if (
                block.get("type") in {"grid", "columns", "card_grid"}
                and isinstance(children, list)
                and children
                and all(isinstance(item, dict) and id(item) in empty_metrics for item in children)
            ):
                block[key] = []
                block.setdefault("empty", {})
                continue
            # Also the typed items of tabs, accordions and the like: grids nest anywhere.
            for nested in ("blocks", "children", "items"):
                if isinstance(block.get(nested), list):
                    collapse_empty_metric_grids([i for i in block[nested] if isinstance(i, dict)])

    locale = resolve_number_format(result.get("number_format")).locale

    def snapshot_controls(blocks: list[Any]) -> None:
        unchosen: list[dict[str, Any]] = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") in {"select", "date_range", "toggle", "search", "segmented"}:
                value = response.params.get(block["param"])
                labels = response.option_labels.get(block["param"])
                if labels is not None:
                    # Options from a query show their label, as the viewer does.
                    shown = dict(zip(response.options[block["param"]], labels, strict=True))
                    value = (
                        [shown.get(item) or item for item in value]
                        if isinstance(value, list)
                        else shown.get(value) or value
                    )
                if keep_filter_blocks:
                    block["value"] = value
                    continue
                text = control_value_text(
                    block["type"], value, timezone=result.get("timezone") or "UTC", locale=locale
                )
                if not text:
                    # A control with nothing chosen has nothing to say in a snapshot.
                    unchosen.append(block)
                    continue
                label = block.get("title") or block["param"]
                block.clear()
                block.update(type="key_value", items=[{"label": label, "value": text}])
            else:
                for key in ("blocks", "children", "items"):
                    if isinstance(block.get(key), list):
                        snapshot_controls(block[key])
        blocks[:] = [block for block in blocks if not any(block is gone for gone in unchosen)]

    for blocks, _path in rich_block_roots(result):
        blocks[:] = [block for block in blocks if id(block) not in hidden]
        for block in blocks:
            if isinstance(block.get("when"), dict) and "query" in block["when"]:
                block.pop("when")
        collapse_empty_metric_grids(blocks)
        snapshot_controls(blocks)
    return result
