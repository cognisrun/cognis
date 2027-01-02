"""A2A routes: agents here for people on other instances (docs/specs/08-federation.md, 11).

Every request is signed, or has an access key. The routes check that before the A2A SDK sees
anything of it. A person who may not use the agent gets 404, as for an agent that does not
exist. A program gets the 401 of a wrong key for the same.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import select
from starlette.exceptions import HTTPException

from cognis.api.a2a_requests import A2ARequest, a2a_request, unauthorized
from cognis.api.artifact_responses import private_artifact_response
from cognis.api.federation import federation_service, not_found
from cognis.api.held_streams import HeldStreamResponse
from cognis.core.a2a.access_keys import KeyCaller
from cognis.core.a2a.agents import Caller
from cognis.core.a2a.messages import AGENTS_PATH, MAX_REQUEST_BYTES
from cognis.core.a2a.pushes import Pushes
from cognis.core.a2a.task_streams import WORKING_STATES, TaskStreams
from cognis.core.a2a.tasks import A2ATasks, Refusal, TaskRefusedError, TaskView
from cognis.core.a2a_policy import read_exposure
from cognis.core.federation.document_api import FILE_LENGTH_HEADER
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.streams import TooManyStreamsError
from cognis.core.federation.text import clean_line
from cognis.providers.a2a import server
from cognis.providers.a2a.pushes import parse_options
from cognis.store.models import Agent

# The contract is A2A and the specification, not this instance's OpenAPI file.
router = APIRouter(prefix=f"{AGENTS_PATH}/{{agent_id}}", include_in_schema=False)

_NOT_STORED = {"Cache-Control": "no-store"}
_MAX_DESCRIPTION = 2000
# Common proxies give up a request without an answer after a minute.
_LONGEST_WAIT_SECONDS = 50.0

Signed = Annotated[A2ARequest, Depends(a2a_request())]
SignedMessage = Annotated[A2ARequest, Depends(a2a_request(max_body_bytes=MAX_REQUEST_BYTES))]
# The protocol allows a body, of which nothing is used.
SignedCancel = Annotated[A2ARequest, Depends(a2a_request(max_body_bytes=64 * 1024))]


def _tasks(request: Request) -> A2ATasks:
    tasks: A2ATasks = request.app.state.a2a_tasks
    return tasks


def _url(request: Request, agent_id: str) -> str:
    origin = federation_service(request).public_origin
    # A request was verified, or came with a key, which needs a public address as well.
    assert origin is not None
    return f"{origin}{AGENTS_PATH}/{agent_id}"


def _answer(body: bytes) -> Response:
    return Response(body, media_type=server.MEDIA_TYPE, headers=_NOT_STORED)


async def refuse_request(_: Request, exc: Exception) -> Response:
    """Answer an ``A2ARequestError``. Registered for the application."""
    assert isinstance(exc, server.A2ARequestError)
    return JSONResponse(
        exc.payload,
        status_code=exc.status,
        media_type=server.MEDIA_TYPE,
        headers={**_NOT_STORED, **exc.headers},
    )


async def refuse_task(request: Request, exc: Exception) -> Response:
    """Answer a ``TaskRefusedError``. Registered for the application."""
    assert isinstance(exc, TaskRefusedError)
    if exc.reason is Refusal.AGENT_NOT_FOUND and hasattr(request.state, "has_access_key"):
        # The access ended after the key was checked.
        refusal: Response = await request.app.exception_handlers[HTTPException](
            request, unauthorized()
        )
        return refusal
    if exc.reason is Refusal.AGENT_NOT_FOUND:
        # Exactly what a path that does not exist answers.
        answer: Response = await request.app.exception_handlers[HTTPException](request, not_found())
        return answer
    return await refuse_request(request, server.refused(exc.reason))


@router.get("/agent-card.json")
async def agent_card(request: Request, agent_id: str, verified: Signed) -> Response:
    """Describe the agent."""
    caller = verified.caller
    access = await _tasks(request).access(caller, agent_id)
    async with request.app.state.session_factory() as session:
        description = await session.scalar(
            select(Agent.description).where(Agent.agent_id == access.resource.resource_id)
        )
        exposure = await read_exposure(session, access.resource.resource_id, access.principal_id)
    if exposure is None:
        raise TaskRefusedError(Refusal.AGENT_NOT_FOUND)
    return _answer(
        server.render_card(
            server.CardDetails(
                name=access.title,
                description=clean_line(description or "", _MAX_DESCRIPTION),
                url=_url(request, agent_id),
                returns_documents=exposure.returns_documents,
                with_access_key=isinstance(caller, KeyCaller),
                pushes=isinstance(caller, KeyCaller)
                and await request.app.state.a2a_pushes.origin(caller) is not None,
            )
        )
    )


@router.post("/message:send")
async def send_message(request: Request, agent_id: str, verified: SignedMessage) -> Response:
    """Accept a message and return its task at once; the result comes later.

    A program gets the task when it is over, as A2A says, unless it asks for it at once or the
    work takes too long. Another Cognis never says which one it wants, and expects it at once.
    """
    server.check_version(request.headers.get("a2a-version"))
    caller = verified.caller
    tasks = _tasks(request)
    # Before anything is said about the request, so that it tells nothing about the agent.
    await tasks.access(caller, agent_id)
    extensions = request.headers.getlist("a2a-extensions")
    task, waits = await _accept(request, caller, agent_id, verified.body, extensions)
    if isinstance(caller, KeyCaller) and waits and task.state in WORKING_STATES:
        streams: TaskStreams = request.app.state.a2a_task_streams
        with contextlib.suppress(TooManyStreamsError):
            task = await streams.until_over(caller, agent_id, task, _LONGEST_WAIT_SECONDS)
    return _answer(server.render_sent(task, _url(request, agent_id)))


async def _accept(
    request: Request, caller: Caller | KeyCaller, agent_id: str, body: bytes, extensions: list[str]
) -> tuple[TaskView, bool]:
    """Accept a message. Returns its task, and whether the caller waits for the result."""
    tasks = _tasks(request)
    by_program = isinstance(caller, KeyCaller)
    message = await foreign_work(
        caller.person, caller.place, server.parse_send, body, extensions, takes_push=by_program
    )
    if not isinstance(caller, KeyCaller):
        return await tasks.send(caller, agent_id, message), False
    options = await foreign_work(caller.person, caller.place, parse_options, body)
    pushes: Pushes = request.app.state.a2a_pushes
    if options.push is not None:
        # Before the message counts. A repetition of it brings the address again.
        await pushes.check(caller, options.push)
    task = await tasks.send(caller, agent_id, message)
    if options.push is not None:
        await pushes.set(caller, agent_id, task.task_id, options.push)
    return task, options.waits


@router.post("/message:stream")
async def send_streaming_message(
    request: Request, agent_id: str, verified: SignedMessage
) -> Response:
    """Accept a message like ``message:send``, and tell what happens until its task ends."""
    server.check_version(request.headers.get("a2a-version"))
    caller = verified.caller
    tasks = _tasks(request)
    await tasks.access(caller, agent_id)
    extensions = request.headers.getlist("a2a-extensions")
    task, _ = await _accept(request, caller, agent_id, verified.body, extensions)
    try:
        return _follow(request, caller, agent_id, task)
    except TooManyStreamsError:
        # The message is accepted, so say at least that, and end.
        async def only_the_task() -> AsyncIterator[TaskView]:
            yield task

        parts = server.render_updates(task, only_the_task(), _url(request, agent_id))
        return StreamingResponse(parts, media_type="text/event-stream", headers=_NOT_STORED)


# The protocol says GET, and its SDK sends POST. Before the route of one task, whose ID could
# otherwise end like this.
@router.api_route("/tasks/{task_id}:subscribe", methods=["GET", "POST"])
async def subscribe_to_task(
    request: Request, agent_id: str, task_id: str, verified: SignedCancel
) -> Response:
    """Tell what happens with a task from now on, until it ends."""
    server.check_version(request.headers.get("a2a-version"))
    caller = verified.caller
    looked = await _tasks(request).look(caller, agent_id, task_id)
    if looked.view.state not in WORKING_STATES:
        raise TaskRefusedError(Refusal.TASK_CLOSED)
    try:
        return _follow(request, caller, agent_id, looked.view)
    except TooManyStreamsError:
        raise TaskRefusedError(Refusal.TOO_MANY_STREAMS) from None


def _follow(
    request: Request, caller: Caller | KeyCaller, agent_id: str, task: TaskView
) -> Response:
    streams: TaskStreams = request.app.state.a2a_task_streams
    stream = streams.open(caller, agent_id, task)
    parts = server.render_updates(task, stream.updates(), _url(request, agent_id))
    return HeldStreamResponse(stream, parts, stream.close)


@router.get("/tasks")
async def list_tasks(request: Request, agent_id: str, verified: Signed) -> Response:
    """List the caller's tasks with this agent."""
    server.check_version(request.headers.get("a2a-version"))
    caller = verified.caller
    tasks = _tasks(request)
    await tasks.access(caller, agent_id)
    wanted = server.parse_list(request.url.query)
    page = await tasks.list_tasks(
        caller,
        agent_id,
        context_id=wanted.context_id,
        state=wanted.state,
        changed_after=wanted.changed_after,
        page_size=wanted.page_size,
        page_token=wanted.page_token,
        with_files=wanted.with_files,
    )
    return _answer(server.render_page(page, _url(request, agent_id)))


@router.get("/tasks/{task_id}")
async def get_task(request: Request, agent_id: str, task_id: str, verified: Signed) -> Response:
    """Return one task with its result."""
    server.check_version(request.headers.get("a2a-version"))
    task = await _tasks(request).get(verified.caller, agent_id, task_id)
    return _answer(server.render_task(task, _url(request, agent_id)))


@router.post("/tasks/{task_id}:cancel")
async def cancel_task(
    request: Request, agent_id: str, task_id: str, verified: SignedCancel
) -> Response:
    """Stop a task."""
    server.check_version(request.headers.get("a2a-version"))
    task = await _tasks(request).cancel(verified.caller, agent_id, task_id)
    return _answer(server.render_task(task, _url(request, agent_id)))


@router.get("/tasks/{task_id}/files/{file_id}")
async def result_file(
    request: Request, agent_id: str, task_id: str, file_id: str, verified: Signed
) -> Response:
    """Return a file of a task's result."""
    file, content = await _tasks(request).read_file(verified.caller, agent_id, task_id, file_id)
    response = private_artifact_response(content, file.media_type, file.filename)
    response.headers[FILE_LENGTH_HEADER] = str(len(content))
    return response
