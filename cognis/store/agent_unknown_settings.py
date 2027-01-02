"""Agent settings a newer release stored, kept by every agent write of this one.

During a rolling upgrade a newer replica can store keys in an agent's ``permissions``
and ``tools`` that this release does not know, and its models and clients drop them
when they write those settings back. ``update_agent`` merges every key this release
does not know from the stored row into a write that leaves it out, so only a release
that knows a key removes it.
"""

from __future__ import annotations

import types
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel

from cognis.models.agent import AgentPermissions

# Keys of ``agent.tools`` this release writes. Leaving one of them out of a write
# clears it; every other stored key is kept.
AGENT_TOOLS_KEYS = frozenset(
    {
        "allow_tools",
        "builtin_tools",
        "delegation_tools",
        "deny_tools",
        "disabled_categories",
        "disabled_mcp_servers",
        "disabled_tools",
        "intaris_mcp_servers",
        "mcp_servers",
        "opt_in_builtin_tools",
        "step_profile_id",
        "tool_groups",
    }
)


def _model_of(annotation: Any) -> type[BaseModel] | None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    if get_origin(annotation) in (Union, types.UnionType):
        return next((model for arg in get_args(annotation) if (model := _model_of(arg))), None)
    return None


def _keep_unknown(new: Any, stored: Any, model: type[BaseModel]) -> Any:
    if not isinstance(new, dict) or not isinstance(stored, dict):
        return new
    kept = dict(new)
    for key, value in stored.items():
        field = model.model_fields.get(key)
        if field is None:
            kept.setdefault(key, value)
        elif (nested := _model_of(field.annotation)) is not None and key in kept:
            kept[key] = _keep_unknown(kept[key], value, nested)
    return kept


def keep_unknown_permissions(permissions: Any, stored: Any) -> Any:
    """``permissions`` of a write, with the stored keys this release does not know."""
    return _keep_unknown(permissions, stored, AgentPermissions)


def keep_unknown_tools(tools: Any, stored: Any) -> Any:
    """``tools`` of a write, with the stored keys this release does not know."""
    if not isinstance(tools, dict) or not isinstance(stored, dict):
        return tools
    return {
        **{key: value for key, value in stored.items() if key not in AGENT_TOOLS_KEYS},
        **tools,
    }
