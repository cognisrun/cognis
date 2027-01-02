"""The memory backends installed on this controller and per-agent resolution.

Each agent's ``capabilities.memory_backend`` selects its provider here; nothing
else reads a memory provider from global state. A backend that is unknown, not
installed, or switched off for the agent resolves to the no-op provider.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from cognis.models.config import ProviderHealth
from cognis.providers.backends import registered_backends

if TYPE_CHECKING:
    from cognis.config import CognisConfig
    from cognis.providers.base import MemoryProvider, RememberingMemoryProvider

DISABLED_MEMORY_BACKEND = "none"
# Preferred backend for new agents when the operator names none.
BUILT_IN_MEMORY_BACKEND = "notes"


@dataclass(frozen=True)
class MemoryBackendDeps:
    """What a memory backend factory may use to build its provider."""

    config: CognisConfig
    auth_provider: Any
    session_factory: Any
    artifact_store: Any | None = None


def _new_agent_backend(configured: str, installed: frozenset[str]) -> str:
    """The backend new agents get: ``configured``, else notes when installed, else none."""

    if not configured:
        return (
            BUILT_IN_MEMORY_BACKEND
            if BUILT_IN_MEMORY_BACKEND in installed
            else DISABLED_MEMORY_BACKEND
        )
    if configured not in installed:
        raise ValueError(
            f"COGNIS_DEFAULT_MEMORY_BACKEND names {configured!r}, "
            "which is not installed on this controller"
        )
    return configured


class MemoryBackends:
    """One provider per installed memory backend."""

    def __init__(
        self,
        providers: Mapping[str, MemoryProvider],
        *,
        new_agent_backend: str = "",
    ) -> None:
        """``new_agent_backend`` empty picks ``notes`` when installed, else ``none``."""

        if DISABLED_MEMORY_BACKEND not in providers:
            from cognis.providers.backends.memory.null import NullMemoryProvider

            providers = {**providers, DISABLED_MEMORY_BACKEND: NullMemoryProvider()}
        self._providers = dict(providers)
        self._capabilities = {d.id: d.capabilities for d in registered_backends("memory")}
        self.new_agent_backend = _new_agent_backend(new_agent_backend, self.installed)

    @classmethod
    def build(cls, deps: MemoryBackendDeps) -> MemoryBackends:
        """Build every registered backend that ``deps`` install.

        The configured default is checked against the installed set before any
        client is allocated, so a bad default leaks nothing.
        """

        descriptors = [d for d in registered_backends("memory") if d.is_installed(deps)]
        new_agent_backend = _new_agent_backend(
            deps.config.default_memory_backend,
            frozenset(d.id for d in descriptors) | {DISABLED_MEMORY_BACKEND},
        )
        providers = {d.id: d.factory(deps) for d in descriptors}
        return cls(providers, new_agent_backend=new_agent_backend)

    @property
    def installed(self) -> frozenset[str]:
        """Ids of the installed backends, always including ``none``."""

        return frozenset(self._providers)

    def provider(self, backend_id: str) -> MemoryProvider:
        """The provider of ``backend_id``; the no-op provider when it is not installed."""

        return self._providers.get(backend_id) or self._providers[DISABLED_MEMORY_BACKEND]

    def for_agent(self, agent: Any) -> MemoryProvider:
        """The provider that the agent's capabilities select."""

        capabilities = getattr(agent, "capabilities", None)
        if capabilities is None or not capabilities.memory_enabled:
            return self._providers[DISABLED_MEMORY_BACKEND]
        return self.provider(capabilities.memory_backend)

    def capabilities(self, backend_id: str) -> frozenset[str]:
        """Optional capabilities of an installed backend; none when it is not installed."""

        if backend_id not in self._providers:
            return frozenset()
        return self._capabilities.get(backend_id, frozenset())

    def remembering(self) -> tuple[str, RememberingMemoryProvider] | None:
        """The installed backend that remembers completed turns, if any."""

        for backend_id, provider in self._providers.items():
            if "remember" in self.capabilities(backend_id):
                return backend_id, provider  # type: ignore[return-value]
        return None

    async def health(self) -> ProviderHealth:
        """Health of the installed external memory services.

        ``disabled`` means that no external memory service is installed; the
        built-in backends need none.
        """

        remembering = self.remembering()
        if remembering is None:
            return ProviderHealth(name="memory", status="disabled")
        return await remembering[1].health()

    async def aclose(self) -> None:
        """Close every provider's connections."""

        await asyncio.gather(*(provider.aclose() for provider in self._providers.values()))
