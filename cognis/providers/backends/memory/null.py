"""Memory backend: none — NullMemoryProvider (no-op).

Used for agents whose memory is switched off and for every agent whose memory
backend is not installed. The policy of this backend is disabled, so no prompt
section, recall, tool, or remembering ever reaches the provider; its methods only
satisfy the core MemoryProvider protocol.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cognis.models.config import ProviderHealth
from cognis.providers.backends import register_backend
from cognis.providers.memory.policy import MemoryRuntimePolicy, disabled_memory_policy

if TYPE_CHECKING:
    from cognis.providers.memory.backends import MemoryBackendDeps


class NullMemoryProvider:
    """No-op memory provider — satisfies the core MemoryProvider Protocol."""

    async def load_session_identity(
        self,
        *,
        session_id: str | None = None,
        labels: dict[str, Any] | None = None,
        context: str | None = None,
    ) -> dict[str, Any]:
        return {}

    async def recall(
        self,
        query: str,
        session_id: str | None = None,
        labels: dict[str, Any] | None = None,
        context: str | None = None,
        search_mode: str = "find",
        include_instructions: bool = False,
        managed: bool = False,
        instruction_mode: str | None = None,
        ttl: int | None = None,
    ) -> dict[str, Any]:
        return {
            "memories": [],
            "instructions": None,
            "core_memories": None,
        }

    async def bootstrap_agent(self, agent: Any) -> None:
        return

    async def replace_bootstrap_identity(
        self,
        agent: Any,
        previous_content: str | None = None,
        *,
        allow_legacy_cleanup: bool = False,
    ) -> None:
        return

    async def health(self) -> ProviderHealth:
        return ProviderHealth(name="null-memory", status="ok", latency_ms=0)

    async def aclose(self) -> None:
        return

    async def search_memories_tool(
        self, arguments: dict[str, Any], *, agent_id: str | None, user_email: str | None
    ) -> Any:
        return {"results": []}

    async def find_memories_tool(
        self, arguments: dict[str, Any], *, agent_id: str | None, user_email: str | None
    ) -> Any:
        return {"results": []}

    async def add_memory_tool(
        self, arguments: dict[str, Any], *, agent_id: str | None, user_email: str | None
    ) -> Any:
        raise RuntimeError("Memory is disabled for this agent.")

    async def add_memory_batch_tool(
        self, arguments: dict[str, Any], *, agent_id: str | None, user_email: str | None
    ) -> Any:
        raise RuntimeError("Memory is disabled for this agent.")

    async def update_memory_tool(
        self,
        memory_id: str,
        arguments: dict[str, Any],
        *,
        agent_id: str | None,
        user_email: str | None,
        expected_revision: str | None = None,
    ) -> Any:
        raise RuntimeError("Memory is disabled for this agent.")

    async def delete_memory_tool(
        self,
        memory_id: str,
        *,
        agent_id: str | None,
        user_email: str | None,
        expected_revision: str | None = None,
    ) -> Any:
        raise RuntimeError("Memory is disabled for this agent.")

    async def list_memories_tool(
        self, *, params: dict[str, Any], agent_id: str | None, user_email: str | None
    ) -> Any:
        return {"memories": []}

    async def recent_memories_tool(
        self, *, params: dict[str, Any], agent_id: str | None, user_email: str | None
    ) -> Any:
        return {"memories": []}

    async def get_memories_by_ids_tool(
        self, memory_ids: list[str], *, agent_id: str | None, user_email: str | None
    ) -> Any:
        return {"memories": []}


class NoMemoryOptions:
    """Descriptor contract for the hard-disabled memory backend."""

    defaults: dict[str, Any] = {}
    new_agent_options: dict[str, Any] = {}
    modes: tuple[Any, ...] = ()

    def validate_options(self, options: object) -> dict[str, Any]:
        if options not in ({}, None):
            raise ValueError("The none memory backend does not accept options")
        return {}

    def resolve_policy(
        self,
        options: dict[str, Any],
        *,
        profile_id: str | None,
    ) -> MemoryRuntimePolicy:
        del options
        return disabled_memory_policy(backend_id="none", profile_id=profile_id)


NONE_MEMORY_OPTIONS = NoMemoryOptions()


@register_backend(
    kind="memory",
    id="none",
    display_name="None",
    description="Stateless operation with no memory instructions, recall, tools, or remembering.",
    memory_options=NONE_MEMORY_OPTIONS,
)
def _factory(deps: MemoryBackendDeps) -> NullMemoryProvider:
    return NullMemoryProvider()
