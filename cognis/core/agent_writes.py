"""Validation and persistence of user agents shared by every writer.

The REST routes, ``manage_agents`` and package apply create and update agents through
these functions, so an agent written by any of them passes the same checks. Callers
own the transaction: ``insert_agent`` and ``prepare_agent_update`` never commit, so a
caller can write its own records (a package receipt) in the same transaction.
Identity sync to the memory provider runs after the commit.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from cognis.api.error_sanitizer import sanitize_client_error_detail
from cognis.api.serializers import agent_to_response
from cognis.core.agent_profiles import resolve_agent_profile, validate_agent_profile_configuration
from cognis.core.agent_registry import validate_agent_id
from cognis.core.executor_resolution import inference_only_binding_refusal
from cognis.core.executor_rules import (
    ExecutorRulesError,
    executor_rules_of,
    keep_executor_rules,
    validate_executor_rules,
)
from cognis.logging import get_logger
from cognis.models.agent import NEW_AGENT_CAPABILITIES, AgentDefinition
from cognis.providers.memory.backends import DISABLED_MEMORY_BACKEND, MemoryBackends
from cognis.providers.memory.policy import with_new_agent_memory_options
from cognis.store.hook_opt_outs import keep_hook_opt_outs
from cognis.store.queries import create_agent_if_absent, get_agent, list_executors

logger = get_logger(__name__)

# Fields of a new agent row, in the order create_agent takes them.
AGENT_ROW_FIELDS = (
    "description",
    "system_prompt",
    "personality",
    "skills",
    "tools",
    "permissions",
    "llm_config",
    "capabilities",
    "agent_profiles",
    "default_agent_profile_id",
    "execution",
    "avatar_image_id",
    "agent_type",
    "status",
)


class AgentWriteError(ValueError):
    """A refused agent write, with the HTTP status and code of the API."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class AgentExists(AgentWriteError):
    """A new agent's ID is taken, also by an agent made after the caller looked."""

    def __init__(self) -> None:
        super().__init__(409, "conflict", "Agent already exists")


def sync_metadata(synced: bool, error_detail: str | None = None) -> dict[str, object]:
    """The stored outcome of the last identity sync."""
    return {
        "personality_synced": synced,
        "personality_sync_error": error_detail,
        "personality_sync_checked_at": datetime.now(UTC).isoformat(),
    }


def validate_agent_definition(
    payload: dict[str, object],
    *,
    installed_memory_backends: frozenset[str],
    allowed_unavailable_memory_backend: str | None = None,
    allowed_unavailable_memory_options: dict[str, object] | None = None,
    allowed_unavailable_profile_memory_options: dict[str, dict[str, object]] | None = None,
) -> AgentDefinition:
    """Validate a whole agent definition; a memory backend this controller did not
    install (``MemoryBackends.installed``) may only round-trip unchanged."""
    try:
        definition = AgentDefinition.model_validate(payload)
        if definition.capabilities.memory_backend not in installed_memory_backends and (
            definition.capabilities.memory_backend != allowed_unavailable_memory_backend
            or definition.capabilities.memory_backend_options
            != (allowed_unavailable_memory_options or {})
            or {
                profile_id: dict(profile.memory_backend_options)
                for profile_id, profile in definition.agent_profiles.items()
                if profile.memory_backend_options
            }
            != (allowed_unavailable_profile_memory_options or {})
        ):
            raise ValueError(
                f"Unknown memory_backend {definition.capabilities.memory_backend!r}: "
                "not installed on this controller"
            )
        validate_agent_profile_configuration(definition)
        resolve_agent_profile(definition, None, source="agent_default")
    except (ValidationError, ValueError) as exc:
        raise AgentWriteError(400, "validation_error", str(exc)) from exc
    return definition


def validate_agent_execution(execution: object) -> None:
    """Validate an agent's ``execution`` object.

    ``additional_executors`` entries must be objects with exactly one of
    ``executor_id`` (non-empty string) or ``executor_selector`` (non-empty mapping)
    and an optional string ``description``.
    """

    def invalid(message: str) -> AgentWriteError:
        return AgentWriteError(400, "validation_error", message)

    if execution is None:
        return
    if not isinstance(execution, dict):
        raise invalid("execution must be an object")

    primary_id = execution.get("executor_id")
    if primary_id is not None and not (isinstance(primary_id, str) and primary_id.strip()):
        raise invalid("execution.executor_id must be a non-empty string")
    primary_selector = execution.get("executor_selector")
    if primary_selector is not None and (
        not isinstance(primary_selector, dict) or not primary_selector
    ):
        raise invalid("execution.executor_selector must be a non-empty object")

    rules = executor_rules_of(execution)
    if rules is not None:
        try:
            validate_executor_rules(rules)
        except ExecutorRulesError as exc:
            raise invalid(f"execution.{exc}") from exc

    raw_additional = execution.get("additional_executors")
    if raw_additional is None:
        return
    if not isinstance(raw_additional, list):
        raise invalid("execution.additional_executors must be a list")
    seen_ids: set[str] = set()
    if isinstance(primary_id, str) and primary_id.strip():
        seen_ids.add(primary_id.strip())
    for index, entry in enumerate(raw_additional):
        path = f"execution.additional_executors[{index}]"
        if not isinstance(entry, dict):
            raise invalid(f"{path} must be an object")
        entry_id = entry.get("executor_id")
        entry_selector = entry.get("executor_selector")
        has_id = isinstance(entry_id, str) and bool(entry_id.strip())
        has_selector = isinstance(entry_selector, dict) and bool(entry_selector)
        if has_id == has_selector:
            raise invalid(f"{path} must specify exactly one of executor_id or executor_selector")
        if isinstance(entry_id, str) and has_id:
            normalized_id = entry_id.strip()
            if normalized_id in seen_ids:
                raise invalid(
                    f"{path} duplicates executor_id '{normalized_id}' "
                    "(also a primary or earlier additional binding)"
                )
            seen_ids.add(normalized_id)
        if isinstance(entry_selector, dict) and has_selector:
            for k, v in entry_selector.items():
                if not isinstance(k, str) or not k.strip():
                    raise invalid(f"{path}.executor_selector keys must be non-empty strings")
                if not isinstance(v, (str, int, bool)):
                    raise invalid(
                        f"{path}.executor_selector values must be strings, ints, or bools"
                    )
        description = entry.get("description")
        if description is not None and not isinstance(description, str):
            raise invalid(f"{path}.description must be a string")


def _require_executor_for_active(agent_type: str, status: str, execution: object) -> None:
    if agent_type != "primary" or status != "active":
        return
    from cognis.core.runtime import ExecutorConfigurationError, require_explicit_executor

    try:
        require_explicit_executor(execution)  # type: ignore[arg-type]
    except ExecutorConfigurationError as exc:
        raise AgentWriteError(400, "executor_configuration_invalid", str(exc)) from exc


async def refuse_inference_only_bindings(session: Any, owner_email: str, execution: object) -> None:
    """Refuse executor bindings that would put an inference-only executor to tool work."""

    if not isinstance(execution, dict):
        return
    executors = await list_executors(
        session, owner_email=owner_email, include_shared=True, defer_observed_tools=True
    )
    message = inference_only_binding_refusal(execution, executors)
    if message is not None:
        raise AgentWriteError(400, "executor_inference_only", message)


def installed_memory_backends(memory: MemoryBackends | None) -> frozenset[str]:
    """The memory backends this controller installed; only ``none`` without any."""
    if memory is None:
        return frozenset({DISABLED_MEMORY_BACKEND})
    return memory.installed


def new_agent_capabilities(
    capabilities: dict[str, Any] | None, memory: MemoryBackends | None
) -> dict[str, Any]:
    """The capabilities a new agent stores, before validation: ``NEW_AGENT_CAPABILITIES``
    and the memory backend new agents get, unless ``capabilities`` sets them, with
    that backend's ``new_agent_options`` under the memory options given."""
    return with_new_agent_memory_options(
        {
            **NEW_AGENT_CAPABILITIES,
            "memory_backend": (
                memory.new_agent_backend if memory is not None else DISABLED_MEMORY_BACKEND
            ),
            **(capabilities or {}),
        }
    )


def new_agent_definition(
    *,
    agent_id: str,
    owner_email: str,
    name: str,
    fields: dict[str, Any],
    memory: MemoryBackends | None,
) -> AgentDefinition:
    """Validate a new agent; ``fields`` are the ``AGENT_ROW_FIELDS`` the caller sets.

    ``memory`` is the controller's ``MemoryBackends``: the backends it installed.

    New agents get ``NEW_AGENT_CAPABILITIES`` unless ``fields`` sets them.
    """
    try:
        validate_agent_id(agent_id)
    except ValueError as exc:
        raise AgentWriteError(400, "validation_error", str(exc)) from exc
    validate_agent_execution(fields.get("execution"))
    payload: dict[str, object] = {
        "agent_id": agent_id,
        "owner_email": owner_email,
        "name": name,
        "display_name": name,
        **{key: fields.get(key) for key in AGENT_ROW_FIELDS},
        "capabilities": new_agent_capabilities(fields.get("capabilities"), memory),
        "agent_profiles": fields.get("agent_profiles") or {},
    }
    for key in ("agent_type", "status"):
        if payload[key] is None:
            payload.pop(key)
    definition = validate_agent_definition(
        payload, installed_memory_backends=installed_memory_backends(memory)
    )
    _require_executor_for_active(definition.agent_type, definition.status, definition.execution)
    return definition


async def insert_agent(
    session: Any,
    definition: AgentDefinition,
    fields: dict[str, Any],
) -> Any:
    """Insert a validated new agent without committing; ``AgentExists`` (409) when the
    ID is taken, decided by the insert itself, so also for an agent another transaction
    made since the caller looked."""
    await refuse_inference_only_bindings(session, definition.owner_email, fields.get("execution"))
    row_fields = {key: fields.get(key) for key in AGENT_ROW_FIELDS}
    # A new agent has turned no hook off (``store.hook_opt_outs``).
    row_fields["tools"] = keep_hook_opt_outs(row_fields["tools"], None)
    row_fields["capabilities"] = definition.capabilities.model_dump(mode="json")
    row_fields["agent_type"] = definition.agent_type
    row_fields["status"] = definition.status
    row = await create_agent_if_absent(
        session,
        agent_id=definition.agent_id,
        owner_email=definition.owner_email,
        name=definition.name,
        display_name=definition.name,
        **row_fields,
    )
    if row is None:
        raise AgentExists()
    return row


async def prepare_agent_update(
    session: Any,
    row: Any,
    updates: dict[str, Any],
    *,
    memory: MemoryBackends | None,
) -> tuple[dict[str, Any], AgentDefinition]:
    """Validate ``updates`` of a stored agent and return them as they will be written.

    Returns the updates and the previous definition. Disabling a runtime profile that
    live work still references is refused with 409 ``profile_in_use``.
    """
    from cognis.core.agent_management import live_agent_profile_references

    previous_definition = AgentDefinition.model_validate(agent_to_response(row).model_dump())
    updates = dict(updates)
    if "execution" in updates:
        validate_agent_execution(updates["execution"])
        updates["execution"] = keep_executor_rules(updates["execution"], row.execution)
        await refuse_inference_only_bindings(session, row.owner_email, updates["execution"])
    if isinstance(updates.get("capabilities"), dict):
        capabilities = dict(updates["capabilities"])
        capabilities.setdefault(
            "intaris_evaluation", previous_definition.capabilities.intaris_evaluation
        )
        capabilities.setdefault(
            "guardrails_preset", previous_definition.capabilities.guardrails_preset
        )
        capabilities.setdefault("approval_mode", previous_definition.capabilities.approval_mode)
        capabilities.setdefault(
            "analytics_enabled", previous_definition.capabilities.analytics_enabled
        )
        if "memory_backend" not in capabilities:
            # The model default names a backend; a partial update keeps the stored one.
            capabilities["memory_backend"] = previous_definition.capabilities.memory_backend
            capabilities.setdefault(
                "memory_backend_options",
                dict(previous_definition.capabilities.memory_backend_options),
            )
        elif capabilities["memory_backend"] != previous_definition.capabilities.memory_backend:
            # Switching backends starts from the new backend's settings for new agents;
            # the old backend's options never carry over (only options the update gives).
            capabilities = with_new_agent_memory_options(capabilities)
        updates["capabilities"] = capabilities
    if row.agent_type == "primary" and updates.get("status") == "active":
        _require_executor_for_active("primary", "active", updates.get("execution", row.execution))
    if {
        "agent_profiles",
        "default_agent_profile_id",
        "llm_config",
        "capabilities",
    } & updates.keys():
        candidate = agent_to_response(row).model_dump()
        candidate.update(updates)
        candidate_definition = validate_agent_definition(
            candidate,
            installed_memory_backends=installed_memory_backends(memory),
            allowed_unavailable_memory_backend=previous_definition.capabilities.memory_backend,
            allowed_unavailable_memory_options=(
                previous_definition.capabilities.memory_backend_options
            ),
            allowed_unavailable_profile_memory_options={
                profile_id: dict(profile.memory_backend_options)
                for profile_id, profile in previous_definition.agent_profiles.items()
                if profile.memory_backend_options
            },
        )
        if "agent_profiles" in updates:
            for profile_id, previous_profile in previous_definition.agent_profiles.items():
                candidate_profile = candidate_definition.agent_profiles.get(profile_id)
                if previous_profile.enabled and (
                    candidate_profile is None or not candidate_profile.enabled
                ):
                    references = await live_agent_profile_references(
                        session, row.agent_id, profile_id
                    )
                    if references:
                        details = ", ".join(
                            f"{kind}={count}" for kind, count in sorted(references.items())
                        )
                        raise AgentWriteError(
                            409, "profile_in_use", f"Runtime profile is in use: {details}"
                        )
        if "capabilities" in updates:
            updates["capabilities"] = candidate_definition.capabilities.model_dump(mode="json")
    return updates, previous_definition


def identity_changed(row: Any, updates: dict[str, Any]) -> bool:
    """Whether ``updates`` change what the memory provider holds as the agent's identity."""
    return any(
        field in updates and getattr(row, field) != updates[field]
        for field in ("system_prompt", "personality")
    )


async def sync_agent_identity(
    session_factory: Any,
    memory: Any,
    row: Any,
    *,
    previous_content: str | None,
) -> dict[str, object] | None:
    """Write the agent's identity to the memory provider and record the outcome.

    A failure is recorded on the agent (and can be retried with sync-personality); it
    never fails the write that caused it. Returns the recorded metadata, or None
    without a memory provider.
    """
    if memory is None:
        return None
    definition = AgentDefinition.model_validate(agent_to_response(row).model_dump())
    try:
        await asyncio.wait_for(
            memory.for_agent(definition).replace_bootstrap_identity(
                definition, previous_content=previous_content, allow_legacy_cleanup=True
            ),
            timeout=60.0,
        )
        metadata = sync_metadata(True)
    except Exception as exc:
        safe_detail = sanitize_client_error_detail(exc, fallback="Memory bootstrap failed")
        logger.warning(
            "Mnemory personality sync failed for agent (retry via sync-personality)",
            extra={"extra_data": {"agent_id": row.agent_id}},
            exc_info=True,
        )
        metadata = sync_metadata(False, safe_detail)
    async with session_factory() as session:
        stored = await get_agent(session, row.agent_id)
        if stored is not None:
            stored.sync_metadata = metadata
            await session.commit()
    return metadata
