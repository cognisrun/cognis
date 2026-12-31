"""The protocol side of push notifications: how a program asks for them, and what they say."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from a2a.types import a2a_pb2
from google.protobuf.json_format import MessageToDict  # type: ignore[import-untyped]

from cognis.core.a2a.messages import MAX_MESSAGE_VALUES, TaskState
from cognis.core.federation.wire import MAX_VALUES
from cognis.providers.a2a.reading import read_message

if TYPE_CHECKING:
    from cognis.core.a2a.pushes import PushConfig, PushTarget

STATES: Final = {
    TaskState.SUBMITTED: a2a_pb2.TASK_STATE_SUBMITTED,
    TaskState.WORKING: a2a_pb2.TASK_STATE_WORKING,
    TaskState.INPUT_REQUIRED: a2a_pb2.TASK_STATE_INPUT_REQUIRED,
    TaskState.COMPLETED: a2a_pb2.TASK_STATE_COMPLETED,
    TaskState.FAILED: a2a_pb2.TASK_STATE_FAILED,
    TaskState.CANCELED: a2a_pb2.TASK_STATE_CANCELED,
    TaskState.REJECTED: a2a_pb2.TASK_STATE_REJECTED,
}


@dataclass(frozen=True, slots=True)
class SendOptions:
    """How a program wants the answer to a message."""

    # Once the task is over, and not at once.
    waits: bool
    push: PushTarget | None


def parse_options(body: bytes) -> SendOptions:
    """Read them from a ``SendMessage`` request that ``parse_send`` accepted."""
    options = read_message(
        body, a2a_pb2.SendMessageRequest(), max_values=MAX_MESSAGE_VALUES
    ).configuration
    push = None
    if options.HasField("task_push_notification_config"):
        push = _target(options.task_push_notification_config)
    return SendOptions(waits=not options.return_immediately, push=push)


def parse_config(body: bytes) -> PushTarget:
    """Read the body of a request for push notifications. Raises :class:`A2ARequestError`."""
    from cognis.providers.a2a.server import read_request

    return _target(
        read_request(
            a2a_pb2.TaskPushNotificationConfig(),
            lambda m: read_message(body, m, max_values=MAX_VALUES),
        )
    )


def _target(config: a2a_pb2.TaskPushNotificationConfig) -> PushTarget:
    from cognis.core.a2a.pushes import PushTarget

    return PushTarget(
        url=config.url,
        config_id=config.id,
        token=config.token,
        scheme=config.authentication.scheme,
        credentials=config.authentication.credentials,
    )


def render_config(config: PushConfig) -> bytes:
    """Describe an address, without what the program gave with it."""
    return _dump(_config(config))


def render_configs(configs: Sequence[PushConfig]) -> bytes:
    """Answer ``ListTaskPushNotificationConfigs``."""
    return _dump(
        a2a_pb2.ListTaskPushNotificationConfigsResponse(configs=[_config(one) for one in configs])
    )


def render_push(task_id: str, context_id: str, state: TaskState) -> bytes:
    """Say how a task is, as an event of a stream says it. It has nothing of the content."""
    status = a2a_pb2.TaskStatus(state=STATES[state])
    update = a2a_pb2.TaskStatusUpdateEvent(task_id=task_id, context_id=context_id, status=status)
    return _dump(a2a_pb2.StreamResponse(status_update=update))


def _config(config: PushConfig) -> a2a_pb2.TaskPushNotificationConfig:
    return a2a_pb2.TaskPushNotificationConfig(
        id=config.config_id, task_id=config.task_id, url=config.url
    )


def _dump(message: object) -> bytes:
    return json.dumps(MessageToDict(message), separators=(",", ":")).encode()
