"""Best-effort messages from one controller replica to the others, over a Redis channel.

Nothing is stored and nothing is repeated: a message is lost while Redis or a replica is
away. So it only carries previews of what every replica can also read from the durable owner.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Final

from cognis.core.redis_service import RedisService
from cognis.logging import get_logger

logger = get_logger(__name__)

PUBLISH_TIMEOUT_SECONDS: Final = 0.5
RECONNECT_MIN_SECONDS: Final = 0.05
RECONNECT_MAX_SECONDS: Final = 2.0


class RedisFanout:
    """One channel: publishes to it, and hands every message on it to ``receive``.

    A replica also receives what it published itself, and has to recognize that.
    """

    def __init__(
        self,
        redis_service: RedisService,
        channel: str,
        receive: Callable[[bytes], Awaitable[None]],
    ) -> None:
        self._redis = redis_service
        self._channel = channel
        self._receive = receive

    async def publish(self, payload: bytes, **identifiers: Any) -> None:
        """Send one message. A failure is logged with ``identifiers`` and goes no further."""
        error: str | None = None
        try:
            async with asyncio.timeout(PUBLISH_TIMEOUT_SECONDS):
                if not await self._redis.publish(self._channel, payload):
                    error = "RedisUnavailable"
        except Exception as exc:
            # Intentional failure isolation: a lost message only skips a preview.
            error = type(exc).__name__
        if error is not None:
            logger.warning(
                "redis fan-out: publish failed",
                extra={"extra_data": {"channel": self._channel, **identifiers, "error": error}},
            )

    async def listen(self) -> None:
        """Receive until cancelled, and come back whenever the subscription is lost."""
        delay = RECONNECT_MIN_SECONDS
        while True:
            consumer = self._redis.create_pubsub()
            if consumer is not None:
                try:
                    if await consumer.subscribe(self._channel):
                        delay = RECONNECT_MIN_SECONDS
                        async for message in consumer.listen():
                            data = message.get("data")
                            if isinstance(data, str):
                                data = data.encode()
                            if isinstance(data, bytes):
                                await self._receive(data)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "redis fan-out: subscription lost",
                        extra={
                            "extra_data": {"channel": self._channel, "error": type(exc).__name__}
                        },
                    )
                finally:
                    await consumer.aclose()
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_SECONDS)
