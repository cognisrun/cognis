"""Asks executors to install the harness that a provider selects them for.

Two events lead here: a provider was saved, or an executor applied its configuration. Each is
committed before the other side is read, so at least one of two concurrent events sees both.
Nothing is polled and no claim is needed between controllers: the executor owns the
installation, and ``harness.prepare`` does nothing while it runs or once it is done.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Iterable
from typing import Any

from sqlalchemy import select

from cognis.logging import get_logger
from cognis.providers.llm.harness_contracts import HARNESS_PREPARE_METHOD, HarnessKind
from cognis.providers.llm.harness_presets import harness_kind_for_preset
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.store.models import LLMProvider

_logger = get_logger(__name__)

PREPARE_TIMEOUT_SECONDS = 30.0


def _selection(provider: LLMProvider) -> tuple[HarnessKind, Any, Any, str] | None:
    """The harness, executor selector and owner of an enabled harness provider."""

    config = provider.config or {}
    harness = harness_kind_for_preset(config.get("preset"))
    if harness is None or provider.status != "active" or provider.location != "executor":
        return None
    return harness, config.get("executor_id"), config.get("executor_labels"), provider.owner_email


class HarnessPreparation:
    """Sends ``harness.prepare`` to exactly the eligible executors that providers select."""

    def __init__(self, session_factory: Any, router: InferenceRouter) -> None:
        self._session_factory = session_factory
        self._router = router
        self._tasks: set[asyncio.Task[Any]] = set()

    def provider_saved(self, provider_id: str) -> None:
        """Prepare the executors of a saved provider without delaying the save."""

        self._schedule(self.prepare_provider(provider_id))

    def executor_changed(self, executor_id: str) -> None:
        """Prepare an executor that connected or whose configuration changed."""

        self._schedule(self._prepare_executor(executor_id))

    async def prepare_provider(self, provider_id: str) -> list[str]:
        """Start missing installations and return the executors that were asked."""

        async with self._session_factory() as session:
            provider = await session.get(LLMProvider, provider_id)
        return await self._prepare([provider] if provider is not None else [])

    async def stop(self) -> None:
        """Cancel pending requests; the executors keep installing."""

        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _prepare_executor(self, executor_id: str) -> None:
        async with self._session_factory() as session:
            providers = list(
                await session.scalars(select(LLMProvider).where(LLMProvider.location == "executor"))
            )
        await self._prepare(providers, only=executor_id)

    async def _prepare(
        self, providers: Iterable[LLMProvider], *, only: str | None = None
    ) -> list[str]:
        selections = {
            provider.provider_id: selection
            for provider in providers
            if (selection := _selection(provider)) is not None
        }
        selected = {
            provider_id: await self._router.harness_targets(
                harness, executor_id=executor_id, executor_labels=labels, provider_owner=owner
            )
            for provider_id, (harness, executor_id, labels, owner) in selections.items()
        }
        if not any(selected.values()):
            return []
        # A provider that changed meanwhile has its own event with the new selection.
        async with self._session_factory() as session:
            current = {
                provider.provider_id: _selection(provider)
                for provider in await session.scalars(
                    select(LLMProvider).where(LLMProvider.provider_id.in_(selected))
                )
            }
        targets: dict[tuple[HarnessKind, str], Any] = {
            (selections[provider_id][0], handle.executor_id): connection
            for provider_id, found in selected.items()
            if current.get(provider_id) == selections[provider_id]
            for connection, handle in found
            if only is None or handle.executor_id == only
        }
        await asyncio.gather(
            *(
                self._request(connection, harness, executor_id)
                for (harness, executor_id), connection in targets.items()
            )
        )
        return sorted({executor_id for _, executor_id in targets})

    async def _request(self, connection: Any, harness: HarnessKind, executor_id: str) -> None:
        context = {"executor_id": executor_id, "harness": harness.value}
        try:
            await connection.rpc_call(
                HARNESS_PREPARE_METHOD,
                {"harness": harness.value},
                timeout=PREPARE_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            # A lost connection repeats the request when the executor returns; a failed
            # installation is reported by the executor's own status.
            _logger.warning(
                "harness prepare request failed",
                extra={"extra_data": {**context, "error_type": type(exc).__name__}},
            )
        else:
            _logger.info("harness prepare requested", extra={"extra_data": context})

    def _schedule(self, work: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.create_task(work, name="harness-prepare")
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            _logger.error("harness preparation failed", exc_info=task.exception())
