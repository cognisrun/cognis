"""Best-effort Redis fan-out of side-thread live answer text between replicas.

A side-thread turn runs on one controller replica while its requester may be
connected to another. The running replica delivers each ``side_thread_delta``
to its own sockets through the local event bus and also hands it to this relay,
which publishes it once on a Redis channel. Every other replica re-publishes a
received delta on its local event bus, where the WebSocket adapter sends it to
the requester's sockets only. A replica skips its own messages, so no socket
receives a delta twice.

Nothing is stored: there is no latest-value key, a lost message is simply not
shown, and the saved answer segment (announced through the cluster signal)
remains the authoritative result. Publishing never waits on the turn: deltas go
through a bounded queue drained by one publisher task, and a full queue drops.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from typing import Any

from pydantic import ValidationError

from cognis.api.chat_v2.schemas import SideThreadDeltaMessage, StrictModel
from cognis.core.events import Event, EventBus, EventType
from cognis.core.redis_fanout import RedisFanout
from cognis.core.redis_service import RedisService
from cognis.logging import get_logger

logger = get_logger(__name__)

CHANNEL = "cognis:side-thread-delta:v1"
QUEUE_MAX_ITEMS = 256


class _RelayedDelta(StrictModel):
    origin: str
    user_email: str
    delta: SideThreadDeltaMessage


class SideThreadDeltaRelay:
    """Publish local side-thread deltas to Redis and deliver remote ones locally."""

    def __init__(self, *, redis_service: RedisService, event_bus: EventBus) -> None:
        self._fanout = RedisFanout(redis_service, CHANNEL, self.receive)
        self._event_bus = event_bus
        # Unique per process: a restarted replica never mistakes old messages for its own.
        self.origin = secrets.token_urlsafe(12)
        # (payload, thread_id, turn_id); the ids correlate failures in logs.
        self._queue: asyncio.Queue[tuple[bytes, str, str]] = asyncio.Queue(maxsize=QUEUE_MAX_ITEMS)
        self._tasks: list[asyncio.Task[None]] = []

    def enqueue(self, data: dict[str, Any]) -> None:
        """Queue one delta (the ``SIDE_THREAD_DELTA`` event data) without waiting."""
        payload = _RelayedDelta(
            origin=self.origin,
            user_email=data["user_email"],
            delta=SideThreadDeltaMessage(
                type="side_thread_delta",
                **{key: value for key, value in data.items() if key != "user_email"},
            ),
        )
        with contextlib.suppress(asyncio.QueueFull):
            # Each delta carries the whole text, so a dropped one loses nothing
            # a later delta or the saved segment does not carry.
            self._queue.put_nowait(
                (payload.model_dump_json().encode(), data["thread_id"], data["turn_id"])
            )

    async def start(self) -> None:
        """Start the publisher and the receiver."""
        if not self._tasks:
            self._tasks = [
                asyncio.create_task(self._publisher_loop()),
                asyncio.create_task(self._fanout.listen()),
            ]

    async def stop(self) -> None:
        """Stop both loops; queued deltas are dropped."""
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def receive(self, payload: bytes) -> None:
        """Deliver one delta published by another replica to local subscribers.

        Marked ``relayed``: the WebSocket adapter authorizes it against the
        stored thread before sending, since only the turn's replica knows its
        requester first-hand.
        """
        try:
            relayed = _RelayedDelta.model_validate_json(payload)
        except ValidationError:
            logger.warning("side threads: invalid relayed delta dropped")
            return
        if relayed.origin == self.origin:
            return
        data = relayed.delta.model_dump(exclude={"type"})
        await self._event_bus.publish(
            Event(
                type=EventType.SIDE_THREAD_DELTA,
                data={**data, "user_email": relayed.user_email, "relayed": True},
            )
        )

    async def _publisher_loop(self) -> None:
        while True:
            payload, thread_id, turn_id = await self._queue.get()
            await self._fanout.publish(payload, thread_id=thread_id, turn_id=turn_id)
