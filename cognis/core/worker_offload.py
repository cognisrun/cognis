"""Rich data evaluation and document rendering on worker processes.

In the ``api`` process role a controller starts no DuckDB, PDF or image child process
of its own. Each such job goes to a ready ``worker`` process from the controller
directory, which serves ``POST /api/internal/offload/{operation}`` to live controllers
only: the caller presents a controller token whose subject is a reachable directory
incarnation, and names the worker incarnation it chose. Requests and replies are one
JSON header line followed by binary parts whose sizes the header lists, so document
and file content never travel inside JSON. Sources travel as artifact references; the
worker stages them from the artifact store and keeps the staged copies, kept catalogs
and evaluation caches of the jobs it runs.

When no worker is ready or one cannot be reached the job fails with a
``*_worker_unavailable`` error; an ``api`` process never runs it locally instead.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from collections.abc import Awaitable, Callable, Sequence
from time import monotonic
from types import SimpleNamespace
from typing import Any

import httpx

from cognis.core.controller_directory import ControllerInstance, ControllerInstanceDirectory
from cognis.core.evaluation_runtime import EvaluationError
from cognis.http_keepalive import service_limits
from cognis.models.deliverable import RichPayloadValidationError
from cognis.models.rich_data import DeliverableDataResponse

logger = logging.getLogger(__name__)

OFFLOAD_PATH = "/api/internal/offload/"
TARGET_HEADER = "X-Cognis-Offload-Target"
# A Rich payload is at most 1 MB; its parameters, inputs and SQL fit with room to spare.
MAX_HEADER_BYTES = 4_000_000
# Render inputs (20 MiB of HTML, a PDF to rasterize) and staged-source references.
MAX_REQUEST_BYTES = 160_000_000
# Written SQL outputs and live-export catalogs, each bounded by the evaluator.
MAX_REPLY_BYTES = 320_000_000
# How long the ready workers read from the directory are reused; its TTL is 20 s.
_DISCOVERY_SECONDS = 5.0
# How long a worker that could not be reached is passed over: its directory row can
# stay "ready" for up to the 20 s TTL after the process died.
_EXCLUDE_SECONDS = 20.0
# Worker HTTP statuses that prove the job never ran there.
_NOT_RUN_STATUSES = {404, 409, 503}
# A worker enforces every job's own deadlines; this only bounds a worker that stopped
# answering. A whole-document evaluation runs up to eight pages of 20 s each.
_RICH_TIMEOUT_SECONDS = 300.0
_ROW_FIELDS = (
    "deliverable_id",
    "rich_payload",
    "author_email",
    "owner_email",
    "author_agent_id",
    "owner_agent_id",
    "conversation_id",
    "configuration_id",
    "lineage_id",
)
_SOURCE_FIELDS = (
    "artifact_id",
    "content_hash",
    "object_id",
    "namespace",
    "filename",
    "mime_type",
    "size_bytes",
)


class OffloadUnavailable(Exception):
    """No worker ran the job: none is ready, the chosen one could not be reached or
    did not answer in time, or a limit refused the job's input or output."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _NotRun(Exception):
    """The chosen worker provably did not run the job; another one may."""


def header_line(header: dict[str, Any], parts: Sequence[bytes] = ()) -> bytes:
    """The JSON header line of a frame whose parts follow it."""
    line = json.dumps(
        {**header, "sizes": [len(part) for part in parts]},
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    if len(line) > MAX_HEADER_BYTES:
        raise ValueError("offload_header_too_large")
    return line + b"\n"


def encode_frames(header: dict[str, Any], parts: Sequence[bytes] = ()) -> bytes:
    """One JSON header line, then the parts it sizes."""
    return b"".join([header_line(header, parts), *parts])


def decode_frames(body: bytes | bytearray) -> tuple[dict[str, Any], list[bytes]]:
    """The header and parts of one frame; a malformed frame raises ``ValueError``."""
    end = body.find(b"\n", 0, MAX_HEADER_BYTES + 1)
    if end < 0:
        raise ValueError("offload_header_too_large")
    view = memoryview(body)
    header = json.loads(bytes(view[:end]))
    if not isinstance(header, dict) or not isinstance(header.get("sizes"), list):
        raise ValueError("offload_header_invalid")
    sizes = header.pop("sizes")
    if not all(isinstance(size, int) and size >= 0 for size in sizes):
        raise ValueError("offload_header_invalid")
    if end + 1 + sum(sizes) != len(body):
        raise ValueError("offload_frame_size_mismatch")
    parts, offset = [], end + 1
    for size in sizes:
        parts.append(bytes(view[offset : offset + size]))
        offset += size
    return header, parts


def row_snapshot(row: Any) -> dict[str, Any]:
    """The fields of a document row that evaluation reads; the caller authorized it."""
    return {name: getattr(row, name, None) for name in _ROW_FIELDS}


def source_reference(source: Any) -> dict[str, Any]:
    """An authorized immutable source revision, as the worker stages it."""
    return {name: getattr(source, name, None) for name in _SOURCE_FIELDS}


class WorkerOffload:
    """Send evaluation and render jobs from an ``api`` process to a ready worker."""

    def __init__(
        self,
        directory: ControllerInstanceDirectory,
        auth_provider: Any,
        owner_id: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._directory = directory
        self._auth = auth_provider
        self._owner_id = owner_id
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=None, write=60.0, pool=10.0),
            limits=service_limits(max_connections=64, max_keepalive_connections=16),
            # Peer traffic carries document data and controller tokens: never through
            # an ambient proxy.
            trust_env=False,
        )
        self._workers: list[ControllerInstance] = []
        self._workers_at = -math.inf
        self._excluded: dict[str, float] = {}
        self._turn = 0

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._client.aclose()

    async def _choose(self, affinity: str | None, tried: set[str]) -> ControllerInstance | None:
        """A ready worker not yet tried and not recently unreachable."""
        if not self._workers or monotonic() - self._workers_at >= _DISCOVERY_SECONDS:
            self._workers = await self._directory.list_ready_workers()
            self._workers_at = monotonic()
        now = monotonic()
        self._excluded = {owner: until for owner, until in self._excluded.items() if until > now}
        candidates = [
            worker
            for worker in self._workers
            if worker.owner_id not in tried and worker.owner_id not in self._excluded
        ]
        if not candidates:
            return None
        if affinity is None:
            self._turn += 1
            return candidates[self._turn % len(candidates)]
        digest = hashlib.sha256(affinity.encode()).digest()
        return candidates[int.from_bytes(digest[:8], "big") % len(candidates)]

    def _exclude(self, worker: ControllerInstance) -> None:
        self._excluded[worker.owner_id] = monotonic() + _EXCLUDE_SECONDS
        self._workers_at = -math.inf

    async def call(
        self,
        operation: str,
        header: dict[str, Any],
        parts: Sequence[bytes] = (),
        *,
        affinity: str | None,
        timeout: float,
    ) -> tuple[dict[str, Any], list[bytes]]:
        """Run one operation on a worker; the same ``affinity`` keeps to the same worker.

        Without ``affinity`` jobs rotate over the ready workers. A worker that provably
        did not run the job is passed over and the next ready one is tried; a job that
        may have run is never sent twice. Returns the reply header and parts. Raises
        ``OffloadUnavailable`` when no worker ran the operation. A reply header may
        carry the operation's own ``error``. Cancelling the call disconnects, which
        cancels the job on the worker.
        """
        try:
            body = await asyncio.to_thread(encode_frames, header, parts)
        except ValueError as exc:
            raise OffloadUnavailable("worker_input_limit") from exc
        if len(body) > MAX_REQUEST_BYTES:
            raise OffloadUnavailable("worker_input_limit")
        tried: set[str] = set()
        try:
            async with asyncio.timeout(timeout):
                while (worker := await self._choose(affinity, tried)) is not None:
                    tried.add(worker.owner_id)
                    try:
                        return await self._send(worker, operation, body)
                    except _NotRun as exc:
                        self._exclude(worker)
                        logger.warning(
                            "worker offload: worker did not take the job",
                            extra={
                                "extra_data": {
                                    "operation": operation,
                                    "worker": worker.owner_id,
                                    "reason": str(exc),
                                }
                            },
                        )
        except TimeoutError as exc:
            logger.warning(
                "worker offload timed out", extra={"extra_data": {"operation": operation}}
            )
            raise OffloadUnavailable("worker_timeout") from exc
        logger.warning(
            "worker offload: no ready worker",
            extra={"extra_data": {"operation": operation, "tried": len(tried)}},
        )
        raise OffloadUnavailable("worker_unavailable")

    async def _send(
        self, worker: ControllerInstance, operation: str, body: bytes
    ) -> tuple[dict[str, Any], list[bytes]]:
        assert worker.internal_url is not None
        url = worker.internal_url.rstrip("/") + OFFLOAD_PATH + operation
        try:
            async with self._client.stream(
                "POST",
                url,
                content=body,
                headers={
                    "Authorization": "Bearer " + self._auth.sign_controller_jwt(self._owner_id, 60),
                    TARGET_HEADER: worker.owner_id,
                    "Content-Type": "application/octet-stream",
                },
            ) as response:
                status = response.status_code
                if status in _NOT_RUN_STATUSES:
                    # A stale directory entry: the worker restarted, is draining, or
                    # no longer runs as a worker.
                    raise _NotRun(f"status_{status}")
                if status != 200:
                    code = {413: "worker_input_limit", 507: "worker_output_limit"}.get(
                        status, "worker_failed"
                    )
                    logger.warning(
                        "worker offload refused",
                        extra={
                            "extra_data": {
                                "operation": operation,
                                "worker": worker.owner_id,
                                "status": status,
                            }
                        },
                    )
                    raise OffloadUnavailable(code)
                declared = response.headers.get("content-length", "")
                if not declared.isdigit() or int(declared) > MAX_REPLY_BYTES:
                    raise OffloadUnavailable("worker_output_limit")
                received = bytearray()
                async for chunk in response.aiter_bytes():
                    received += chunk
                    if len(received) > int(declared):
                        raise OffloadUnavailable("worker_failed")
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise _NotRun(type(exc).__name__) from exc
        except httpx.HTTPError as exc:
            # The job may have run: never sent again.
            self._exclude(worker)
            logger.warning(
                "worker offload connection lost",
                extra={
                    "extra_data": {
                        "operation": operation,
                        "worker": worker.owner_id,
                        "error_class": type(exc).__name__,
                    }
                },
            )
            raise OffloadUnavailable("worker_unavailable") from exc
        try:
            return await asyncio.to_thread(decode_frames, received)
        except ValueError as exc:
            raise OffloadUnavailable("worker_failed") from exc

    # ------------------------------------------------------------------ Rich data

    async def _rich(
        self,
        operation: str,
        header: dict[str, Any],
        *,
        affinity: str | None,
    ) -> tuple[dict[str, Any], list[bytes]]:
        try:
            reply, parts = await self.call(
                operation, header, affinity=affinity, timeout=_RICH_TIMEOUT_SECONDS
            )
        except OffloadUnavailable as exc:
            raise EvaluationError(f"evaluation_{exc.code}") from exc
        if "error" in reply:
            raise_remote_error(reply["error"])
        return reply, parts

    async def evaluate(
        self,
        row: Any,
        supplied: dict[str, Any],
        *,
        timing: dict[str, float] | None,
        **options: Any,
    ) -> DeliverableDataResponse:
        """``RichDataService.evaluate`` on a worker."""
        reply, (body,) = await self._rich(
            "rich.evaluate",
            {"row": row_snapshot(row), "supplied": supplied, **options},
            affinity=str(getattr(row, "lineage_id", None) or row.deliverable_id),
        )
        if timing is not None:
            timing.update(reply["timing"])
        return await asyncio.to_thread(DeliverableDataResponse.model_validate_json, body)

    async def live_catalog(self, row: Any) -> tuple[bytes, dict[str, Any], list[str]]:
        """``RichDataService.live_catalog`` on a worker."""
        reply, (catalog,) = await self._rich(
            "rich.live_catalog",
            {"row": row_snapshot(row)},
            affinity=str(getattr(row, "lineage_id", None) or row.deliverable_id),
        )
        return catalog, reply["plan"], reply["sources"]

    async def describe_source(self, source: Any, name: str) -> dict[str, Any]:
        """``RichDataService.describe_source`` on a worker."""
        reply, _ = await self._rich(
            "rich.describe_source",
            {"source": source_reference(source), "name": name},
            affinity=source.artifact_id,
        )
        result: dict[str, Any] = reply["result"]
        return result

    async def sources_containing(self, sources: list[Any], needles: list[str]) -> set[str]:
        """``RichDataService.sources_containing`` on a worker."""
        reply, _ = await self._rich(
            "rich.sources_containing",
            {"sources": [source_reference(source) for source in sources], "needles": needles},
            affinity=",".join(source.artifact_id for source in sources),
        )
        return set(reply["found"])

    async def schema_changes(self, sql: str | list[str]) -> set[str]:
        """``RichDataService.schema_changes`` on a worker."""
        # Parsing alone: no cache to keep to.
        reply, _ = await self._rich("rich.schema_changes", {"sql": sql}, affinity=None)
        return set(reply["names"])

    async def sql_job(
        self, sources: dict[str, Any], job: dict[str, Any], *, pinned: frozenset[str]
    ) -> tuple[dict[str, Any], dict[str, bytes], bytes | None]:
        """``RichDataService.sql_job`` on a worker; written outputs come back as parts."""
        reply, parts = await self._rich(
            "rich.sql_job",
            {
                "sources": {name: source_reference(row) for name, row in sources.items()},
                "job": job,
                "pinned": sorted(pinned),
            },
            affinity=",".join(sorted(row.artifact_id for row in sources.values())),
        )
        written = dict(zip(reply["written"], parts, strict=False))
        dataset = parts[len(reply["written"])] if reply["dataset"] else None
        return reply["result"], written, dataset

    # ------------------------------------------------------------------ rendering

    async def render_pdf(self, html_document: str, *, timeout: float) -> bytes:
        """``render_pdf_bytes`` on a worker; failures raise ``DeliverableRenderError``."""
        from cognis.rendering.deliverables import DeliverableRenderError

        try:
            reply, parts = await self.call(
                "render.pdf",
                {},
                [html_document.encode("utf-8")],
                affinity=None,
                timeout=timeout,
            )
        except OffloadUnavailable as exc:
            raise DeliverableRenderError(f"render_{exc.code}") from exc
        if "error" in reply:
            raise_remote_error(reply["error"])
        return parts[0]

    async def render_job(
        self, operation: str, data: bytes, options: dict[str, Any], *, timeout: float
    ) -> tuple[dict[str, Any], list[bytes]]:
        """``run_render_worker`` on a worker; failures raise ``RenderWorkerError``."""
        from cognis.rendering.render_worker import RenderWorkerError

        try:
            reply, parts = await self.call(
                "render.job",
                {"operation": operation, "options": options, "timeout": timeout},
                [data],
                affinity=None,
                # The caller's own deadline ends the job first.
                timeout=timeout + 5.0,
            )
        except OffloadUnavailable as exc:
            raise RenderWorkerError(exc.code) from exc
        if "error" in reply:
            raise_remote_error(reply["error"])
        return reply["result"], parts


def raise_remote_error(error: dict[str, Any]) -> None:
    """Raise the exception a worker reported, as the local code would have raised it."""
    kind = error.get("type")
    if kind == "evaluation":
        raise EvaluationError(error["code"], error.get("message"), error.get("details"))
    if kind == "validation":
        exc = RichPayloadValidationError(
            reason=error["issues"][0]["reason"],
            path=error["issues"][0]["path"],
            expected=error["issues"][0]["expected"],
            issues=error["issues"],
            descriptor=error.get("descriptor"),
        )
        exc.received_type = error.get("received_type")
        raise exc
    if kind == "not_found":
        raise FileNotFoundError("source_unavailable")
    if kind == "render":
        from cognis.rendering.deliverables import DeliverableRenderError

        raise DeliverableRenderError(error["reason"])
    if kind == "render_worker":
        from cognis.rendering.render_worker import RenderWorkerError

        raise RenderWorkerError(error["category"])
    if kind == "timeout":
        raise TimeoutError
    raise EvaluationError("evaluation_worker_failed")


# ---------------------------------------------------------------------- worker side

_RENDER_SLOTS: dict[str, asyncio.Semaphore] = {}


async def serve(
    rich: Any, operation: str, header: dict[str, Any], parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    """Run one offloaded operation in this (worker) process.

    The operation's own failures are returned as the reply's ``error``; anything else
    propagates. Raises ``LookupError`` for an unknown operation.
    """
    handler = _HANDLERS.get(operation)
    if handler is None:
        raise LookupError(operation)
    from cognis.rendering.deliverables import DeliverableRenderError
    from cognis.rendering.render_worker import RenderWorkerError

    try:
        return await handler(rich, header, parts)
    except EvaluationError as exc:
        error: dict[str, Any] = {
            "type": "evaluation",
            "code": str(exc),
            "message": exc.message,
            "details": exc.details,
        }
    except RichPayloadValidationError as exc:
        error = {
            "type": "validation",
            "issues": exc.issues,
            "descriptor": exc.descriptor,
            "received_type": exc.received_type,
        }
    except FileNotFoundError:
        error = {"type": "not_found"}
    except DeliverableRenderError as exc:
        error = {"type": "render", "reason": exc.reason}
    except RenderWorkerError as exc:
        error = {"type": "render_worker", "category": exc.category}
    except TimeoutError:
        error = {"type": "timeout"}
    return {"error": error}, []


def _row(header: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(**{name: header["row"].get(name) for name in _ROW_FIELDS})


async def _evaluate(
    rich: Any, header: dict[str, Any], _parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    timing: dict[str, float] = {}
    response = await rich.evaluate(
        _row(header),
        header["supplied"],
        strict=header["strict"],
        action=header["action"],
        inputs=header["inputs"],
        page=header["page"],
        timeout=header["timeout"],
        viewer_email=header["viewer_email"],
        last_good=header["last_good"],
        timing=timing,
    )
    body = await asyncio.to_thread(response.model_dump_json)
    return {"timing": timing}, [body.encode()]


async def _live_catalog(
    rich: Any, header: dict[str, Any], _parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    catalog, plan, sources = await rich.live_catalog(_row(header))
    return {"plan": plan, "sources": sources}, [catalog]


async def _describe_source(
    rich: Any, header: dict[str, Any], _parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    result = await rich.describe_source(SimpleNamespace(**header["source"]), header["name"])
    return {"result": result}, []


async def _sources_containing(
    rich: Any, header: dict[str, Any], _parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    found = await rich.sources_containing(
        [SimpleNamespace(**source) for source in header["sources"]], header["needles"]
    )
    return {"found": sorted(found)}, []


async def _schema_changes(
    rich: Any, header: dict[str, Any], _parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    return {"names": sorted(await rich.schema_changes(header["sql"]))}, []


async def _sql_job(
    rich: Any, header: dict[str, Any], _parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    result, written, dataset = await rich.sql_job(
        {name: SimpleNamespace(**source) for name, source in header["sources"].items()},
        header["job"],
        pinned=frozenset(header["pinned"]),
    )
    names = list(written)
    parts = [written[name] for name in names] + ([dataset] if dataset is not None else [])
    return {"result": result, "written": names, "dataset": dataset is not None}, parts


async def _render_pdf(
    _rich: Any, _header: dict[str, Any], parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    from cognis.rendering.deliverables import render_pdf_bytes

    rendered = await render_pdf_bytes(parts[0].decode("utf-8"))
    return {}, [rendered.content]


async def _render_job(
    _rich: Any, header: dict[str, Any], parts: list[bytes]
) -> tuple[dict[str, Any], list[bytes]]:
    from cognis.rendering.render_worker import RENDER_OPERATIONS, run_render_worker

    operation = header["operation"]
    if operation not in RENDER_OPERATIONS:
        raise LookupError(operation)
    # Each child has its own address-space ceiling; two at a time per operation bound
    # the worker's memory as the callers' own slots bounded each controller's.
    slot = _RENDER_SLOTS.setdefault(operation, asyncio.Semaphore(2))
    if operation == "document_text":
        # The worker's own extractions and the offloaded ones share one limit of two.
        from cognis.knowledgebase.extraction import heavy_extraction_slots

        slot = heavy_extraction_slots
    result, outputs = await run_render_worker(
        operation, parts[0], timeout=float(header["timeout"]), slot=slot, options=header["options"]
    )
    return {"result": result}, outputs


_HANDLERS: dict[
    str,
    Callable[[Any, dict[str, Any], list[bytes]], Awaitable[tuple[dict[str, Any], list[bytes]]]],
] = {
    "rich.evaluate": _evaluate,
    "rich.live_catalog": _live_catalog,
    "rich.describe_source": _describe_source,
    "rich.sources_containing": _sources_containing,
    "rich.schema_changes": _schema_changes,
    "rich.sql_job": _sql_job,
    "render.pdf": _render_pdf,
    "render.job": _render_job,
}
