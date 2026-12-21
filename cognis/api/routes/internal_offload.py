"""Worker-process endpoint that runs evaluation and render jobs for API controllers.

Mounted only in the ``worker`` process role. The protocol and the jobs are owned by
``cognis.core.worker_offload``; this module authenticates the calling controller and
adapts HTTP.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from jose import JWTError

from cognis.core.worker_offload import (
    MAX_REPLY_BYTES,
    MAX_REQUEST_BYTES,
    OFFLOAD_PATH,
    TARGET_HEADER,
    decode_frames,
    header_line,
    serve,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _refuse(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": code})


async def _disconnected(request: Request) -> None:
    """Return once the caller has gone; the request body was read before."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


@router.post(OFFLOAD_PATH + "{operation}", include_in_schema=False)
async def run_offloaded(operation: str, request: Request) -> Response:
    """Run one job for a live controller; its own failures travel in the reply.

    A caller that disconnects (its deadline passed or its request was cancelled)
    cancels the job, so the job's slot and child processes are released.
    """
    state = request.app.state
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Bearer "):
        return _refuse(401, "controller_token_required")
    try:
        claims = state.auth_provider.verify_controller_jwt(
            authorization.removeprefix("Bearer ").strip()
        )
    except JWTError:
        return _refuse(401, "controller_token_invalid")
    # A request meant for an earlier incarnation of this pod never runs here.
    if request.headers.get(TARGET_HEADER) != state.controller_runtime.owner_id:
        return _refuse(409, "offload_target_mismatch")
    if await state.controller_directory.get_reachable(str(claims["sub"])) is None:
        logger.warning(
            "worker offload: requester is not a live controller",
            extra={"extra_data": {"operation": operation}},
        )
        return _refuse(403, "requester_not_live")
    declared = request.headers.get("content-length", "")
    if not declared.isdigit() or int(declared) > MAX_REQUEST_BYTES:
        return _refuse(413, "offload_request_too_large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > int(declared):
            return _refuse(400, "offload_request_invalid")
    try:
        header, parts = await asyncio.to_thread(decode_frames, body)
    except ValueError:
        return _refuse(400, "offload_request_invalid")
    del body
    job = asyncio.ensure_future(serve(state.rich_data_service, operation, header, parts))
    caller_left = asyncio.ensure_future(_disconnected(request))
    try:
        await asyncio.wait({job, caller_left}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        caller_left.cancel()
        if not job.done():
            job.cancel()
            # The job's own cleanup (child processes, slots, staged pins) finishes first.
            with contextlib.suppress(asyncio.CancelledError):
                await job
    if job.cancelled():
        logger.info(
            "worker offload: caller left, job cancelled",
            extra={"extra_data": {"operation": operation}},
        )
        return Response(status_code=499)
    try:
        reply, outputs = job.result()
    except LookupError:
        return _refuse(404, "offload_operation_unknown")
    try:
        line = header_line(reply, outputs)
    except ValueError:
        return _refuse(507, "offload_reply_too_large")
    total = len(line) + sum(len(part) for part in outputs)
    if total > MAX_REPLY_BYTES:
        return _refuse(507, "offload_reply_too_large")

    async def frames() -> AsyncIterator[bytes]:
        yield line
        for part in outputs:
            yield part

    return StreamingResponse(
        frames(),
        media_type="application/octet-stream",
        headers={"Content-Length": str(total)},
    )
