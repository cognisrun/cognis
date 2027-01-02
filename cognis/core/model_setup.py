"""Discovery and planning together: what runs when providers change.

The planner itself is idempotent; this owner only decides when it runs and keeps the
background tasks it starts so shutdown can cancel them.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.model_discovery import DiscoveryResult, ModelDiscovery, bundled_catalog_digest
from cognis.core.model_planner import ModelPlanner
from cognis.providers.llm.codex import load_bundled_codex_catalog
from cognis.providers.llm.model_plans import catalog

if TYPE_CHECKING:
    from cognis.core.inbox import InboxService

logger = logging.getLogger(__name__)


class ModelSetup:
    """Keeps provider models, grades and automatic roles current."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        llm: Any,
        *,
        inbox: InboxService | None = None,
        mnemory_installed: bool = True,
    ) -> None:
        self.planner = ModelPlanner(
            session_factory, inbox=inbox, mnemory_installed=mnemory_installed
        )
        self.discovery = ModelDiscovery(session_factory, llm, on_changed=self._discovered)
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopped = False

    @staticmethod
    async def preload() -> None:
        """Read the bundled model catalogs in a thread, before anything needs them.

        Each reader caches its result, so plans, discovery, the Codex fallback list
        and API requests on the event loop never read these files themselves. Runs
        on every replica.
        """
        await asyncio.to_thread(catalog)
        await asyncio.to_thread(bundled_catalog_digest)
        await asyncio.to_thread(load_bundled_codex_catalog)

    async def start(self) -> None:
        """Start periodic discovery (one owner across replicas)."""
        self._stopped = False
        await self.discovery.start()

    async def stop(self) -> None:
        """Stop discovery and follow-up reconciliations."""
        self._stopped = True
        await self.discovery.stop()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _discovered(self, results: list[DiscoveryResult]) -> None:
        await self.planner.reconcile()

    def provider_changed(self, provider_id: str) -> None:
        """After a provider was saved: discover its models, then plan."""
        if self._stopped:
            return
        task = asyncio.create_task(self._after_change(provider_id), name="model-setup")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _after_change(self, provider_id: str) -> None:
        try:
            # What the provider listed under its old configuration stopped counting
            # with the edit. Plan once, after the fresh list or its failure, so the
            # grades leave the old models and take the new ones in one pass.
            await self.discovery.run_provider(provider_id, force=True)
            await self.planner.reconcile()
        except asyncio.CancelledError:
            raise
        except Exception:
            # The periodic run repeats both steps; a failure here loses nothing.
            logger.warning("Model setup after provider change failed", exc_info=True)
