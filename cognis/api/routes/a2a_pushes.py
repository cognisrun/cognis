"""Push notifications of A2A for programs with an access key (docs/specs/08-federation.md, 11.6).

People on other instances have none: their instance gets an event instead. For a request
without a key these paths do not exist.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from cognis.api.a2a_requests import ProgramRequest, program_request
from cognis.core.a2a.messages import AGENTS_PATH
from cognis.core.a2a.pushes import Pushes
from cognis.providers.a2a import pushes as protocol
from cognis.providers.a2a import server

router = APIRouter(
    prefix=f"{AGENTS_PATH}/{{agent_id}}/tasks/{{task_id}}/pushNotificationConfigs",
    include_in_schema=False,
)

Asked = Annotated[ProgramRequest, Depends(program_request())]
AskedWithBody = Annotated[ProgramRequest, Depends(program_request(max_body_bytes=64 * 1024))]


def _pushes(request: Request) -> Pushes:
    server.check_version(request.headers.get("a2a-version"))
    pushes: Pushes = request.app.state.a2a_pushes
    return pushes


def _answer(body: bytes) -> Response:
    return Response(body, media_type=server.MEDIA_TYPE, headers={"Cache-Control": "no-store"})


@router.post("")
async def set_push(request: Request, agent_id: str, task_id: str, asked: AskedWithBody) -> Response:
    """Store an address at the registered origin, or replace the one with the same ID."""
    pushes = _pushes(request)
    config = await pushes.set(asked.caller, agent_id, task_id, protocol.parse_config(asked.body))
    return _answer(protocol.render_config(config))


@router.get("")
async def list_pushes(request: Request, agent_id: str, task_id: str, asked: Asked) -> Response:
    """List the addresses of a task."""
    configs = await _pushes(request).list_for(asked.caller, agent_id, task_id)
    return _answer(protocol.render_configs(configs))


@router.get("/{config_id}")
async def get_push(
    request: Request, agent_id: str, task_id: str, config_id: str, asked: Asked
) -> Response:
    """Return one address."""
    config = await _pushes(request).get(asked.caller, agent_id, task_id, config_id)
    return _answer(protocol.render_config(config))


@router.delete("/{config_id}")
async def delete_push(
    request: Request, agent_id: str, task_id: str, config_id: str, asked: Asked
) -> Response:
    """Forget an address."""
    await _pushes(request).delete(asked.caller, agent_id, task_id, config_id)
    return _answer(b"{}")
