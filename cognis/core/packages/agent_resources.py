"""The agents a package sets up (``kind: agent``), as named field groups.

A package owns only the groups its manifest declares; every other field of the agent
is the person's. Each group's digest at the last apply is kept on the ledger row, so a
later plan tells a change the person made (live differs from the ledger) from one the
package makes (desired differs from the ledger). A changed group is never written
over: the plan keeps it and says so.

Pure functions: the planner and the applier read and write the agent row.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterable, Mapping
from types import SimpleNamespace
from typing import Any, get_args

from cognis.models.agent import AgentCapabilities, AgentRuntimeProfile

# Model grades a package names instead of a provider and model; each is the named
# inference route ``cognis/<grade>`` the instance maps to its own models.
GRADES = ("fast", "standard", "smart", "frontier")
# Profile fields a package sets; the rest of a profile (quick switch, memory) is the person's.
_PROFILE_FIELDS = (
    "provider_id",
    "model",
    "reasoning_effort",
    "description",
    "agent_switchable",
    "system_prompt_extra",
    "enabled",
)
# Groups the package takes back when it no longer declares them (if nobody changed
# them): a profile, a skill and who may direct the agent. Others (identity,
# instructions, executor, capabilities) only stop being tracked. No group grants the
# management tools: only the person turns those on, on the agent.
_REMOVABLE = ("profile:", "skill:", "directed_by")


def grade_model_reference(grade: str) -> dict[str, Any]:
    """The provider and model of a profile that runs on a model grade."""
    if grade not in GRADES:
        raise ValueError(f"unknown model grade {grade!r}")
    return {"provider_id": None, "model": f"cognis/{grade}"}


def platform_context(memory: Any) -> dict[str, Any]:
    """What this Cognis offers agents, as manifest expressions read it (``platform``):
    a template picks a setting only where this Cognis has it. ``memory`` is the
    controller's ``MemoryBackends``; only installed backends are offered."""
    from cognis.core.agent_writes import installed_memory_backends
    from cognis.models.intaris_policy import IntarisEvaluation

    return {
        "memory_backends": sorted(installed_memory_backends(memory)),
        "intaris_evaluations": list(get_args(IntarisEvaluation)),
        "agent_capabilities": sorted(AgentCapabilities.model_fields),
    }


def group_digest(value: Any) -> str:
    """The digest of one group's value, as the ledger keeps it."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def assignment_value(enabled: bool, parameters: Any, run_separately: bool) -> dict[str, Any]:
    """What a package sets of a hook assignment."""
    return {
        "enabled": bool(enabled),
        "parameters": dict(parameters or {}),
        "run_separately": bool(run_separately),
    }


def assignment_digest(row: Any) -> str | None:
    """The digest of a stored hook assignment, or None when there is none."""
    if row is None:
        return None
    return group_digest(assignment_value(row.enabled, row.parameters, row.run_separately))


def removable(group: str) -> bool:
    """Whether the package takes this group back when it stops declaring it."""
    return any(group.startswith(prefix) for prefix in _REMOVABLE)


def hook_definition_digest(definition: Any) -> str | None:
    """The digest of a hook definition (a ``HookDefinition``), or None for none."""
    return None if definition is None else group_digest(definition.model_dump(mode="json"))


def plan_changes_agents(
    operations: list[dict[str, Any]],
    applying_agent_id: str,
    *,
    assignments: Iterable[tuple[str, str]],
    definitions: Mapping[str, tuple[str | None, str | None]],
) -> bool:
    """Whether a plan creates or changes an agent, or changes what a hook does for an
    agent other than ``applying_agent_id``: an agent applying it needs a person's
    approval, as for the same change through ``manage_agents``.

    A hook changes for an agent when the plan turns it on or changes its assignment,
    and also when the assignment stays but the plan's release defines the hook
    differently from the definition the agent runs now (``definition_digest`` and
    ``running_definition_digest``, recorded by the planner and covered by the plan
    hash); an assignment the person changed still runs the new definition. A plan
    without these digests (made before they were recorded) counts as changing it.
    A hook the person turned off, and removals, change nothing the agent runs.

    The same holds for every hook the owner assigned outside this plan:
    ``assignments`` are the owner's ``(agent ID, hook ID)`` pairs and ``definitions``
    the digests of each of the package's hooks once the plan is applied and now
    (``planned_hook_changes``). An assigned hook whose definition the plan changes
    for an agent other than the caller needs a person; one the plan takes away
    (no definition once applied) does not.

    Plans that install apps, skills of their release, schedules, MCP servers and
    channel accounts do not; neither does removing an app's agent or hook.
    """
    for agent_id, hook_id in assignments:
        after, before = definitions.get(hook_id, (None, None))
        if agent_id != applying_agent_id and after is not None and after != before:
            return True
    for op in operations:
        action = op.get("action")
        if op.get("kind") == "agent":
            if action in {"create", "update"}:
                return True
            continue
        if op.get("kind") != "hook_assignment":
            continue
        payload = op.get("payload") or {}
        if (
            payload.get("agent_id") == applying_agent_id
            or action == "delete"
            or op.get("detail") == "opted_out"
        ):
            continue
        if action in {"create", "update"}:
            return True
        if "definition_digest" not in payload or payload.get("definition_digest") != payload.get(
            "running_definition_digest"
        ):
            return True
    return False


# The agent settings a package may choose, each with the values it may choose (None:
# any value the agent model accepts). Everything else (outcome limits, unattended
# approvals, guardrails off, backend options) only the person sets, on the agent.
TEMPLATE_CAPABILITIES: dict[str, frozenset[Any] | None] = {
    "memory_backend": None,
    "guardrails_backend": frozenset({"intaris"}),
    "intaris_evaluation": frozenset({"strict", "balanced", "bounded_autonomy", "rules"}),
    "approval_mode": frozenset({"ask"}),
    "analytics_enabled": frozenset({True, False}),
}
# Every setting a package may choose has a baseline in the ledger from the agent's
# creation on, declared or not: a later release that starts to set one can tell the
# value the agent was made with (write it) from one the person chose (keep it).
# Undeclared baselines are only recorded, never written or taken back.
BASELINE_GROUPS = tuple(f"capability:{key}" for key in TEMPLATE_CAPABILITIES)


def template_capability_issue(key: str, value: Any) -> str | None:
    """Why a package may not set the agent setting ``key`` to ``value``; None if it may.

    ``value`` None means computed at plan time: only the key is checked.
    """
    if key not in TEMPLATE_CAPABILITIES:
        return f"may not set {key}; only the person sets it, on the agent"
    values = TEMPLATE_CAPABILITIES[key]
    if value is None or values is None:
        return None
    if isinstance(value, bool) != (values == frozenset({True, False})) or value not in values:
        return f"may not set {key} to {value!r}"
    return None


def _system_skill_carries_tools(skill_id: str) -> bool | None:
    """Whether a skill that comes with Cognis carries tools; None if none is called so.

    Reads packaged file names; call it off the event loop.
    """
    from cognis.core.system_skill_assets import system_skill_asset_names
    from cognis.core.system_skills import get_system_skill_default
    from cognis.tools.skill_tool_file import is_tool_file

    default = get_system_skill_default(skill_id)
    if default is None:
        return None
    # Tools the skill defines itself; its linked built-in tools stay under the agent's
    # own tool settings.
    return bool(default["tools"]) or any(
        is_tool_file(name) for name in system_skill_asset_names(skill_id)
    )


def template_skill_issue(skill_id: str, *, release_skills: set[str]) -> str | None:
    """Why a package's agent may not have ``skill_id``; None if it may.

    A skill comes with the same release (``release_skills``, whose tools the plan's
    capability review lists) or with Cognis. A skill with tools must come with the
    release: the review would not list the tools of any other.
    """
    if skill_id in release_skills:
        return None
    carries_tools = _system_skill_carries_tools(skill_id)
    if carries_tools is None:
        return f"may only use skills that come with Cognis or with this app, not {skill_id}"
    if carries_tools:
        return f"may only use a skill with tools that comes with this app, not {skill_id}"
    return None


def desired_groups(rendered: dict[str, Any]) -> dict[str, Any]:
    """The groups of a rendered agent resource (``AgentSpec`` with evaluated values)."""
    groups: dict[str, Any] = {
        "identity": {
            "name": rendered["name"],
            "description": rendered.get("description"),
            "personality": rendered.get("personality"),
        },
        "instructions": rendered.get("instructions"),
    }
    if rendered.get("executor") is not None:
        groups["executor"] = rendered["executor"]
    for key, value in sorted((rendered.get("capabilities") or {}).items()):
        if value is not None:
            groups[f"capability:{key}"] = value
    for profile_id, profile in sorted((rendered.get("profiles") or {}).items()):
        groups[f"profile:{profile_id}"] = {
            **grade_model_reference(profile["grade"]),
            "reasoning_effort": profile.get("effort"),
            "description": profile.get("description") or "",
            "agent_switchable": profile.get("agent_switchable", True),
            "system_prompt_extra": profile.get("instructions"),
            "enabled": True,
        }
    if rendered.get("default_profile"):
        groups["default_profile"] = rendered["default_profile"]
    skills = {
        item["skill_id"]: bool(item.get("auto_load")) for item in rendered.get("skills") or []
    }
    for skill_id, auto_load in sorted(skills.items()):
        groups[f"skill:{skill_id}"] = {"enabled": True, "auto_load_instructions": auto_load}
    if rendered.get("directed_by") is not None:
        groups["directed_by"] = rendered["directed_by"]
    return groups


def _skill_items(skills: Any) -> list[dict[str, Any]]:
    items = (skills or {}).get("items") if isinstance(skills, dict) else None
    return [dict(item) for item in items or [] if isinstance(item, dict) and item.get("skill_id")]


def _directed_by(permissions: Any) -> Any:
    delegation = (permissions or {}).get("delegation") or {}
    return (delegation.get("primary") or {}).get("directed_by")


def live_group(row: Any, group: str) -> Any:
    """The current value of one group on an agent row; None when it has none."""
    if group == "identity":
        return {
            "name": row.name,
            "display_name": row.display_name,
            "description": row.description,
            "personality": row.personality,
        }
    if group == "instructions":
        return row.system_prompt
    if group == "executor":
        return (row.execution or {}).get("executor_id")
    if group.startswith("capability:"):
        key = group.removeprefix("capability:")
        stored = row.capabilities or {}
        if key in stored:
            value = stored[key]
        else:
            field = AgentCapabilities.model_fields.get(key)
            # A setting the agent never stored has its model default.
            value = None if field is None else field.get_default(call_default_factory=True)
        if key == "memory_backend" and value is not None:
            # Writing a backend clears the options of the previous one.
            return {"backend": value, "options": stored.get("memory_backend_options")}
        return value
    if group.startswith("profile:"):
        stored = (row.agent_profiles or {}).get(group.removeprefix("profile:"))
        if stored is None:
            return None
        profile = AgentRuntimeProfile.model_validate(stored).model_dump(mode="json")
        return {field: profile.get(field) for field in _PROFILE_FIELDS}
    if group.startswith("skill:"):
        skill_id = group.removeprefix("skill:")
        item = next((i for i in _skill_items(row.skills) if i["skill_id"] == skill_id), None)
        if item is None:
            return None
        return {
            "enabled": bool(item.get("enabled", True)),
            "auto_load_instructions": bool(item.get("auto_load_instructions", False)),
        }
    if group == "directed_by":
        return _directed_by(row.permissions)
    if group == "default_profile":
        return row.default_agent_profile_id
    raise ValueError(f"unknown agent group {group!r}")


def live_digests(row: Any, groups: list[str]) -> dict[str, str | None]:
    """The digest of each group's current value; None for a group the agent lacks."""
    digests: dict[str, str | None] = {}
    for group in groups:
        value = live_group(row, group)
        digests[group] = None if value is None else group_digest(value)
    return digests


# The agent fields groups live in; a plan works on a view of them, and an app's write
# of the agent applies only while they are still as it read them.
GROUP_FIELDS = (
    "name",
    "display_name",
    "description",
    "personality",
    "system_prompt",
    "execution",
    "capabilities",
    "agent_profiles",
    "skills",
    "permissions",
    "default_agent_profile_id",
)


def blank_agent() -> SimpleNamespace:
    """The fields of an agent that does not exist yet."""
    return SimpleNamespace(**dict.fromkeys(GROUP_FIELDS))


def after_writes(row: Any, writes: dict[str, Any]) -> SimpleNamespace:
    """The agent's fields as they are once ``writes`` are written."""
    view = SimpleNamespace(**{name: getattr(row, name) for name in GROUP_FIELDS})
    for name, value in written_fields(row, writes).items():
        if name in GROUP_FIELDS:
            setattr(view, name, value)
    return view


def created_agent(writes: dict[str, Any], memory: Any) -> SimpleNamespace:
    """The agent's fields as a new agent with ``writes`` stores them: with the
    capabilities every new agent gets (``agent_writes.new_agent_capabilities``) on a
    controller with the memory backends ``memory``."""
    from cognis.core.agent_writes import new_agent_capabilities

    view = after_writes(blank_agent(), writes)
    view.capabilities = AgentCapabilities.model_validate(
        new_agent_capabilities(view.capabilities, memory)
    ).model_dump(mode="json")
    return view


def written_digest(row: Any, group: str, value: Any) -> str | None:
    """The digest a group has once ``value`` is written, as the stored agent reads back
    (models normalize some values)."""
    return live_digests(after_writes(row, {group: value}), [group])[group]


def group_label(group: str) -> str:
    """How a review names a group."""
    kind, _, name = group.partition(":")
    return {
        "identity": "name and description",
        "instructions": "instructions",
        "executor": "computer",
        "capability": f"setting {name}",
        "profile": f"profile {name}",
        "skill": f"skill {name}",
        "directed_by": "who may direct it",
        "default_profile": "default profile",
    }[kind]


def written_fields(row: Any, writes: dict[str, Any]) -> dict[str, Any]:
    """The agent fields that hold ``writes`` (group: value, None to take it back),
    merged into the row's current values; nothing else of the agent changes."""
    fields: dict[str, Any] = {}

    def current(name: str, default: Any) -> Any:
        if name not in fields:
            value = getattr(row, name)
            fields[name] = copy.deepcopy(value) if value is not None else default
        return fields[name]

    for group, value in writes.items():
        if group == "identity":
            fields["name"] = value["name"]
            fields["display_name"] = value["name"]
            fields["description"] = value["description"]
            fields["personality"] = value["personality"]
        elif group == "instructions":
            fields["system_prompt"] = value
        elif group == "executor":
            current("execution", {})["executor_id"] = value
        elif group.startswith("capability:"):
            capabilities = current("capabilities", {})
            key = group.removeprefix("capability:")
            if key == "memory_backend" and capabilities.get(key) != value:
                # Options belong to one backend; another backend starts with its
                # defaults, as the stored agent reads back.
                capabilities["memory_backend_options"] = AgentCapabilities.model_validate(
                    {"memory_backend": value}
                ).memory_backend_options
            capabilities[key] = value
        elif group.startswith("profile:"):
            profiles = current("agent_profiles", {})
            profile_id = group.removeprefix("profile:")
            if value is None:
                profiles.pop(profile_id, None)
            else:
                profiles[profile_id] = {**(profiles.get(profile_id) or {}), **value}
        elif group.startswith("skill:"):
            skills = current("skills", {})
            skill_id = group.removeprefix("skill:")
            items = _skill_items(skills)
            found = next((i for i in items if i["skill_id"] == skill_id), None)
            if value is None:
                items = [i for i in items if i is not found]
            elif found is not None:
                # Only the fields the group holds; the rest of the entry is the person's.
                found.update(value)
            else:
                items.append({"skill_id": skill_id, **value})
            skills["items"] = items
        elif group == "directed_by":
            permissions = current("permissions", {})
            delegation = permissions.setdefault("delegation", None) or {}
            primary = delegation.get("primary") or {}
            primary["directed_by"] = value
            delegation["primary"] = primary
            permissions["delegation"] = delegation
        elif group == "default_profile":
            fields["default_agent_profile_id"] = value
        else:
            raise ValueError(f"unknown agent group {group!r}")
    return fields
