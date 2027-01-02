"""Pluggable provider backend registry.

Backends are self-registering modules. Adding a new backend requires only:
1. Create ``cognis/providers/backends/{kind}/{id}.py``.
2. Implement the relevant Provider Protocol.
3. Decorate the factory with ``@register_backend(kind="...", id="...")``.

No core edits are required. The registry is shaped so that external packages
can also register backends via Python entrypoints without breaking changes.

Current backends
----------------
memory:
  mnemory  — Mnemory HTTP provider (installed when COGNIS_MNEMORY_URL is set)
  none     — NullMemoryProvider (no-op, for testing / trusted agents)

A memory backend's ``installed(deps)`` predicate says whether this controller
installs it (default: always), without allocating anything; its factory then
receives ``MemoryBackendDeps`` and returns the provider. Descriptors are
process-wide metadata; which backends one application installed is owned by its
``MemoryBackends`` (``cognis.providers.memory.backends``), never by this module.

guardrails:
  intaris  — Intaris HTTP provider (default)
  none     — NoGuardrailsProvider (auto-approve all, event store still used)
"""

from __future__ import annotations

from pkgutil import extend_path

__path__ = extend_path(__path__, __name__)

import importlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Registry internals
# ---------------------------------------------------------------------------


@dataclass
class BackendDescriptor:
    kind: str  # "memory" | "guardrails"
    id: str  # e.g. "mnemory", "none", "native"
    factory: Callable[..., Any]
    display_name: str = ""
    description: str = ""
    memory_options: Any | None = None
    # Optional memory capabilities the backend offers: "remember", "ask",
    # "categories", "artifacts". Tools of a missing capability are hidden.
    capabilities: frozenset[str] = frozenset()
    # Memory: whether this controller installs the backend, decided from its
    # dependencies before any client is allocated. None means always.
    installed: Callable[[Any], bool] | None = None
    # Memory: the backend's own definitions of memory tools. When set, they
    # replace the shared memory tool schemas for its agents, name by name, and
    # memory tools it does not define are not offered.
    tools: tuple[Any, ...] = ()

    def is_installed(self, deps: Any) -> bool:
        """Whether ``deps`` install this backend."""
        return self.installed is None or self.installed(deps)


_registry: dict[tuple[str, str], BackendDescriptor] = {}


def register_backend(
    kind: str,
    id: str,
    display_name: str = "",
    description: str = "",
    memory_options: Any | None = None,
    capabilities: frozenset[str] = frozenset(),
    installed: Callable[[Any], bool] | None = None,
    tools: tuple[Any, ...] = (),
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator that registers a backend factory.

    Usage::

        @register_backend(kind="memory", id="none", display_name="No memory")
        def _factory(config: CognisConfig, registry: ProviderRegistry):
            return NullMemoryProvider()
    """

    def decorator(factory: Callable[..., Any]) -> Callable[..., Any]:
        key = (kind, id)
        if key in _registry:
            logger.warning(
                "Backend %s/%s already registered — overwriting with %s",
                kind,
                id,
                factory,
            )
        _registry[key] = BackendDescriptor(
            kind=kind,
            id=id,
            factory=factory,
            display_name=display_name or id,
            description=description,
            memory_options=memory_options,
            capabilities=capabilities,
            installed=installed,
            tools=tools,
        )
        return factory

    return decorator


def get_backend(kind: str, id: str) -> BackendDescriptor:
    """Return the descriptor for a backend, raising ValueError if unknown."""
    _ensure_loaded()
    key = (kind, id)
    if key not in _registry:
        known = sorted(bid for (k, bid) in _registry if k == kind)
        raise ValueError(
            f"Unknown {kind} backend {id!r}. "
            f"Known backends: {known}. "
            f"To add a new backend, create cognis/providers/backends/{kind}/{id}.py "
            f"and decorate the factory with @register_backend(kind={kind!r}, id={id!r})."
        )
    return _registry[key]


def list_backends(kind: str) -> list[str]:
    """Return sorted list of registered backend ids for a given kind."""
    _ensure_loaded()
    return sorted(bid for (k, bid) in _registry if k == kind)


def registered_backends(kind: str) -> list[BackendDescriptor]:
    """Every registered backend of ``kind``."""
    _ensure_loaded()
    return [_registry[key] for key in sorted(_registry) if key[0] == kind]


# ---------------------------------------------------------------------------
# Lazy load — import all built-in backend modules on first use
# ---------------------------------------------------------------------------

_loaded = False

_BUILTIN_MODULES = [
    "cognis.providers.backends.memory.mnemory",
    "cognis.providers.backends.memory.notes",
    "cognis.providers.backends.memory.null",
    "cognis.providers.backends.guardrails.intaris",
    "cognis.providers.backends.guardrails.null",
]


def _ensure_loaded() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    for module_path in _BUILTIN_MODULES:
        try:
            importlib.import_module(module_path)
        except Exception:
            logger.exception("Failed to load backend module %s", module_path)
