"""Waiting for work that must end before its files or its process may go away."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any


async def settle(task: asyncio.Task[Any]) -> None:
    """Wait for ``task`` whatever happens to the caller, then re-raise its cancellation."""

    cancelled = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


async def in_thread(function: Callable[..., Any], *args: Any) -> Any:
    """Run ``function`` in a thread, which cannot be stopped, and always wait for it.

    With ``asyncio.to_thread`` a cancelled caller would delete a directory while the
    thread still writes to it.
    """

    task = asyncio.create_task(asyncio.to_thread(function, *args))
    await settle(task)
    return task.result()
