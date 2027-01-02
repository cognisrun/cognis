"""The hooks a person turned off on an agent after an app set them.

They are kept in the agent's ``tools`` (``HOOK_OPT_OUTS``, a sorted list of hook IDs).
Only ``hooks.write_hook_assignment`` changes the list: a person's off or remove adds
the hook, a person turning it on again takes it out. Every other agent write keeps it
as stored: ``queries.update_agent`` re-applies the stored list in its own transaction,
and a new agent starts without one.
"""

from __future__ import annotations

from typing import Any

HOOK_OPT_OUTS = "hook_opt_outs"


def hook_opt_outs(tools: Any) -> frozenset[str]:
    """The hooks no app may turn on for an agent with these ``tools``."""
    stored = tools.get(HOOK_OPT_OUTS) if isinstance(tools, dict) else None
    return frozenset(item for item in stored or [] if isinstance(item, str))


def keep_hook_opt_outs(tools: Any, stored_tools: Any) -> Any:
    """``tools`` of an agent write, with the opt-outs as stored (none for a new agent)."""
    if tools is None:
        tools = {} if hook_opt_outs(stored_tools) else None
    if not isinstance(tools, dict):
        return tools
    kept = {key: value for key, value in tools.items() if key != HOOK_OPT_OUTS}
    if opted := hook_opt_outs(stored_tools):
        kept[HOOK_OPT_OUTS] = sorted(opted)
    return kept
