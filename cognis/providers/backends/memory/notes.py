"""Memory backend: notes, the built-in memory kept in Cognis artifacts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cognis.providers.backends import register_backend
from cognis.providers.memory.notes.tools import NOTES_TOOLS
from cognis.providers.memory.policy import (
    MemoryModeDescriptor,
    MemoryRuntimePolicy,
    fingerprint_policy,
)

if TYPE_CHECKING:
    from cognis.providers.memory.backends import MemoryBackendDeps

_PROACTIVE_INSTRUCTIONS = """You keep your own memory as short notes.

The sections "About the person" and "Memory index" in this prompt are your memory as it was when
this conversation started. Read a note in full with memory_search or memory_list before you rely
on details. Save what will matter in a later conversation with memory_add: facts about the person
only when they said so themselves (about=person, with their own words as evidence, which become
the note), your own decisions, procedures and lessons as agent notes (about=agent). Correct a note with memory_update instead of adding a second
one. Do not save transient work, secrets or things the person asked you to forget."""

_ON_DEMAND_INSTRUCTIONS = """You keep your own memory as short notes, used on demand.

Search your notes with memory_search only when the person refers to something earlier or when
memory is clearly needed to answer correctly. Save notes with memory_add only when the person asks
or when the information is clearly durable. Facts about the person need about=person with the
person's own words as evidence."""


class NotesOptions:
    """Strict options of the notes backend."""

    defaults = {"mode": "proactive"}
    new_agent_options: dict[str, Any] = {}
    modes = (
        MemoryModeDescriptor(
            id="proactive",
            label="Proactive",
            description="The profile and an index of notes are in the prompt; the agent keeps notes.",
            recommended_for="Most agents.",
            tooltip="Loads About the person and the Memory index at the start of each session.",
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
            description="Nothing is loaded; the agent searches its notes when needed.",
            recommended_for="Small-context agents and occasional memory access.",
            tooltip="No memory in the prompt. Memory tools remain available.",
            behavior={
                "core_bootstrap": False,
                "auto_recall": False,
                "auto_remember": False,
                "tools": True,
            },
        ),
    )

    def validate_options(self, options: object) -> dict[str, Any]:
        """Accept only ``mode``."""
        if not isinstance(options, dict):
            raise ValueError("memory_backend_options must be an object")
        unknown = sorted(set(options) - {"mode"})
        if unknown:
            raise ValueError(f"Unknown notes memory option(s): {', '.join(unknown)}")
        mode = options.get("mode", "proactive")
        if mode not in {item.id for item in self.modes}:
            raise ValueError("Notes memory mode must be one of: proactive, on_demand")
        return {"mode": mode}

    def resolve_policy(
        self,
        options: dict[str, Any],
        *,
        profile_id: str | None,
    ) -> MemoryRuntimePolicy:
        """Notes never recall or remember by themselves; the agent writes its notes."""
        mode = str(options["mode"])
        bootstrap_core = mode == "proactive"
        instructions = _PROACTIVE_INSTRUCTIONS if bootstrap_core else _ON_DEMAND_INSTRUCTIONS
        fingerprint = fingerprint_policy(
            backend_id="notes",
            options=options,
            enabled=True,
            bootstrap_instructions=False,
            bootstrap_core=bootstrap_core,
            auto_recall=False,
            auto_remember=False,
            tools_enabled=True,
            instructions=instructions,
        )
        return MemoryRuntimePolicy(
            backend_id="notes",
            enabled=True,
            bootstrap_instructions=False,
            bootstrap_core=bootstrap_core,
            auto_recall=False,
            auto_remember=False,
            tools_enabled=True,
            instructions=instructions,
            policy_fingerprint=fingerprint,
            mode_id=mode,
            profile_id=profile_id,
            session_bound=False,
        )


NOTES_OPTIONS = NotesOptions()


@register_backend(
    kind="memory",
    id="notes",
    display_name="Notes",
    description="Built-in memory: the agent keeps short notes in your Library.",
    memory_options=NOTES_OPTIONS,
    tools=NOTES_TOOLS,
    installed=lambda deps: deps.artifact_store is not None,
)
def _factory(deps: MemoryBackendDeps) -> Any:
    """Build notes memory over the controller's artifact store."""
    from cognis.providers.memory.notes.provider import NotesMemoryProvider
    from cognis.providers.memory.notes.store import NotesStores

    return NotesMemoryProvider(
        NotesStores(session_factory=deps.session_factory, artifact_store=deps.artifact_store)
    )
