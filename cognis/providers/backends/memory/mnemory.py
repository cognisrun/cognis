"""Memory backend: mnemory — the Mnemory HTTP provider, when Mnemory is installed."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.backends import register_backend
from cognis.providers.memory.policy import (
    MemoryModeDescriptor,
    MemoryRuntimePolicy,
    fingerprint_policy,
)

if TYPE_CHECKING:
    from cognis.providers.memory.backends import MemoryBackendDeps

# ``write`` option: "extract" lets Mnemory's memory model turn text into facts,
# "verbatim" stores explicit memories as written (infer=false), and "auto"
# lets the turn decide: verbatim when no model serves the mnemory_extraction
# route, so a Mnemory without a memory model still stores what agents save.
# Agents created since "auto" exists get it; an agent without the option
# extracts, as agents always did (Mnemory may have its own model configured).
WRITE_MODES = ("extract", "verbatim", "auto")
EXTRACTION_ROUTE = "mnemory_extraction"


_PROACTIVE_INSTRUCTIONS = """Mnemory is available as explicit tools.

Your core memories are already loaded into this conversation. Do not repeat automatic recall.
Search or find memories when they would materially improve the answer, and store durable user
facts, decisions, preferences, or reusable conclusions when useful. Avoid storing transient work."""

_ON_DEMAND_INSTRUCTIONS = """Mnemory is available on demand.

Use memory tools only when the user explicitly asks or when memory is clearly necessary to answer
correctly. Search before asking for previously known context. Store information only when requested
or when it is clearly durable and valuable."""


class MnemoryOptions:
    """Strict provider-owned Mnemory mode configuration."""

    defaults = {"mode": "full_auto"}
    new_agent_options: dict[str, Any] = {"write": "auto"}
    modes = (
        MemoryModeDescriptor(
            id="full_auto",
            label="Full auto",
            description="Automatic recall and remembering with managed personality.",
            recommended_for="Personal assistants and long-lived general agents.",
            tooltip="Bootstrap instructions and core, recall every turn, and remember completed turns.",
            behavior={
                "core_bootstrap": True,
                "auto_recall": True,
                "auto_remember": True,
                "tools": True,
            },
        ),
        MemoryModeDescriptor(
            id="proactive",
            label="Proactive",
            description="Core context is loaded once; the agent uses memory tools when useful.",
            recommended_for="Coding agents and focused specialists.",
            tooltip="No automatic recall or remembering. Explicit memory tools remain available.",
            behavior={
                "core_bootstrap": True,
                "auto_recall": False,
                "auto_remember": False,
                "tools": True,
            },
        ),
        MemoryModeDescriptor(
            id="on_demand",
            label="On demand",
            description="Compact guidance only; memory is used only when clearly needed.",
            recommended_for="Small-context agents and occasional memory access.",
            tooltip="No core bootstrap, automatic recall, or automatic remembering.",
            behavior={
                "core_bootstrap": False,
                "auto_recall": False,
                "auto_remember": False,
                "tools": True,
            },
        ),
    )

    def validate_options(self, options: object) -> dict[str, Any]:
        if not isinstance(options, dict):
            raise ValueError("memory_backend_options must be an object")
        unknown = sorted(set(options) - {"mode", "write"})
        if unknown:
            raise ValueError(f"Unknown Mnemory option(s): {', '.join(unknown)}")
        mode = options.get("mode", "full_auto")
        if mode not in {item.id for item in self.modes}:
            raise ValueError("Mnemory mode must be one of: full_auto, proactive, on_demand")
        write = options.get("write")
        if write is None:
            # Leaving it out keeps the stored options (and the policy fingerprint)
            # of existing agents unchanged.
            return {"mode": mode}
        if write not in WRITE_MODES:
            raise ValueError("Mnemory write must be one of: extract, verbatim, auto")
        return {"mode": mode, "write": write}

    def resolve_policy(
        self,
        options: dict[str, Any],
        *,
        profile_id: str | None,
    ) -> MemoryRuntimePolicy:
        mode = str(options["mode"])
        settings = {
            "full_auto": (True, True, True, True, True, None),
            "proactive": (True, True, False, False, True, _PROACTIVE_INSTRUCTIONS),
            "on_demand": (True, False, False, False, True, _ON_DEMAND_INSTRUCTIONS),
        }[mode]
        enabled, bootstrap_instructions, auto_recall, auto_remember, tools, instructions = settings
        bootstrap_core = mode in {"full_auto", "proactive"}
        fingerprint = fingerprint_policy(
            backend_id="mnemory",
            options=options,
            enabled=enabled,
            bootstrap_instructions=bootstrap_instructions,
            bootstrap_core=bootstrap_core,
            auto_recall=auto_recall,
            auto_remember=auto_remember,
            tools_enabled=tools,
            instructions=instructions,
        )
        return MemoryRuntimePolicy(
            backend_id="mnemory",
            enabled=enabled,
            bootstrap_instructions=bootstrap_instructions,
            bootstrap_core=bootstrap_core,
            auto_recall=auto_recall,
            auto_remember=auto_remember,
            tools_enabled=tools,
            instructions=instructions,
            policy_fingerprint=fingerprint,
            mode_id=mode,
            profile_id=profile_id,
            write_mode=options.get("write"),
        )


MNEMORY_OPTIONS = MnemoryOptions()


async def extraction_available(llm: Any, session_factory: Any) -> bool:
    """Whether Mnemory's own extraction requests would find a model.

    Resolves the route exactly as the inference endpoint does for the Mnemory
    companion (global routes only, companion-model inheritance, provider
    checks), without sending a request.
    """
    from cognis.providers.llm.inference_api import (
        InferenceAPIService,
        InferenceError,
        InferencePrincipal,
    )

    principal = InferencePrincipal(
        owner=SYSTEM_USER_EMAIL,
        client_id="mnemory",
        auth_type="inference_companion",
        service="mnemory",
    )
    try:
        await InferenceAPIService(llm, session_factory).resolve(
            principal, f"routes/{EXTRACTION_ROUTE}", "chat"
        )
    except (InferenceError, ValueError):
        return False
    return True


async def settle_write_mode(
    policy: MemoryRuntimePolicy, llm: Any, session_factory: Any
) -> MemoryRuntimePolicy:
    """Decide how this turn's Mnemory writes are stored.

    Without a ``write`` option the agent extracts, as before the option existed.
    ``auto`` is verbatim when Mnemory's extraction route would find no model
    (``extraction_available``). Verbatim turns do not remember automatically:
    turn remembering always extracts, so without a memory model it could only
    fail.
    """
    if policy.backend_id != "mnemory" or not policy.enabled:
        return policy
    write = policy.write_mode or "extract"
    if write == "auto":
        write = "extract" if await extraction_available(llm, session_factory) else "verbatim"
    return replace(
        policy,
        write_mode=write,
        auto_remember=policy.auto_remember and write == "extract",
    )


@register_backend(
    kind="memory",
    id="mnemory",
    display_name="Mnemory",
    description="Persistent personal and agent memory backed by Mnemory.",
    memory_options=MNEMORY_OPTIONS,
    capabilities=frozenset({"remember", "ask", "categories", "artifacts"}),
    installed=lambda deps: bool(deps.config.mnemory_url),
)
def _factory(deps: MemoryBackendDeps) -> Any:
    """Build the Mnemory client (installed only when COGNIS_MNEMORY_URL is set)."""
    from cognis.providers.memory.mnemory import MnemoryProvider

    return MnemoryProvider(deps.config.mnemory_url, deps.auth_provider)
