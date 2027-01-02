"""Executor selection and tool enablement resolution.

Resolves which executor to use for a given agent and whether a specific
tool is enabled on that executor.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from cognis.core.executor_availability import is_executor_type_available
from cognis.core.executor_policy import (
    ExecutorPolicy,
    executor_is_inference_only,
    inference_only_refusal,
    is_executor_row_usable,
)
from cognis.logging import get_logger
from cognis.models.tool import ToolDefinition
from cognis.ownership import is_shared_owner_email

logger = get_logger(__name__)


def is_tool_enabled(
    tool: ToolDefinition,
    enabled_tools: list[str] | None,
    enabled_tool_groups: list[str] | None,
) -> bool:
    """Check if a tool is enabled on an executor.

    A tool is enabled if:
    - "*" is in enabled_tools, OR
    - tool.name is in enabled_tools, OR
    - tool.category is in enabled_tool_groups
    """
    tools = enabled_tools or []
    groups = enabled_tool_groups or []

    if "*" in tools:
        return True
    if tool.name in tools:
        return True
    return tool.category in groups or (
        tool.profile_group is not None and tool.profile_group in groups
    )


def filter_tools_by_executor[ToolDefinitionT: ToolDefinition](
    tools: Sequence[ToolDefinitionT],
    enabled_tools: list[str] | None,
    enabled_tool_groups: list[str] | None,
) -> list[ToolDefinitionT]:
    """Filter tool definitions to only those enabled on an executor."""
    return [t for t in tools if is_tool_enabled(t, enabled_tools, enabled_tool_groups)]


def labels_match(
    executor_labels: dict[str, Any] | None,
    selector: dict[str, str],
) -> bool:
    """Check if executor labels satisfy an agent's label selector.

    All selector key-value pairs must match (AND logic).
    Empty selector matches any executor.
    """
    if not selector:
        return True
    if not executor_labels:
        return False
    return all(str(executor_labels.get(key)) == str(value) for key, value in selector.items())


def select_executor_for_agent(
    executors: list[Any],
    agent_execution: dict[str, Any] | None,
    *,
    owner_email: str | None = None,
    policy: ExecutorPolicy | None = None,
) -> Any | None:
    """Select the best executor for an agent based on its execution config.

    Resolution order:
    1. If executor_id is set -> use that specific executor
    2. If executor_selector is set -> find executor matching all labels
    3. Else -> use the default executor (is_default=True)

    Returns the executor row or None if no match.
    """
    execution = agent_execution or {}
    explicit_id = execution.get("executor_id")
    selector = execution.get("executor_selector") or {}

    def _usable(executor: Any) -> bool:
        return (
            is_executor_type_available(getattr(executor, "executor_type", ""))
            and is_executor_row_usable(executor, policy, owner_email=owner_email)
            if policy is not None
            else is_executor_type_available(getattr(executor, "executor_type", ""))
            and getattr(executor, "status", None) == "active"
            and not executor_is_inference_only(executor)
            and (
                owner_email is None
                or getattr(executor, "owner_email", None) == owner_email
                or is_shared_owner_email(getattr(executor, "owner_email", None))
            )
        )

    # 1. Explicit executor ID
    if explicit_id:
        for ex in executors:
            if ex.executor_id == explicit_id and _usable(ex):
                return ex
        logger.warning(
            "executor_resolution: explicit executor not found or inactive",
            extra={"extra_data": {"executor_id": explicit_id}},
        )
        return None

    # 2. Label selector matching
    if selector:
        matches: list[Any] = []
        for ex in executors:
            usable = _usable(ex)
            if usable and labels_match(ex.labels, selector):
                matches.append(ex)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            logger.warning(
                "executor_resolution: selector matched multiple executors",
                extra={"extra_data": {"selector": selector, "count": len(matches)}},
            )
            return None
        logger.warning(
            "executor_resolution: no executor matches selector",
            extra={"extra_data": {"selector": selector}},
        )
        return None

    # 3. Default executor: prefer private owner default, then shared default.
    for ex in executors:
        if ex.is_default and _usable(ex) and getattr(ex, "owner_email", None) == owner_email:
            return ex

    for ex in executors:
        if (
            ex.is_default
            and _usable(ex)
            and is_shared_owner_email(getattr(ex, "owner_email", None))
        ):
            return ex

    # 4. Fallback: first private owner executor, then shared executor.
    for ex in executors:
        if _usable(ex) and getattr(ex, "owner_email", None) == owner_email:
            return ex

    for ex in executors:
        if _usable(ex) and is_shared_owner_email(getattr(ex, "owner_email", None)):
            return ex

    return None


def inference_only_binding_refusal(
    execution: dict[str, Any] | None, executors: Iterable[Any]
) -> str | None:
    """Why an agent's executor bindings would put an inference-only executor to tool work.

    Checks the primary binding, additional executors and every executor rule. A binding by
    ID to such an executor is refused, and so is a label selector that matches only such
    executors. A selector that also matches other executors is allowed: resolution never
    picks an inference-only executor for tool work.
    """

    from cognis.core.executor_rules import EXECUTOR_RULES_KEY

    rows = list(executors)
    by_id = {getattr(row, "executor_id", None): row for row in rows}

    def refusal(binding: object) -> str | None:
        if not isinstance(binding, dict):
            return None
        executor_id = binding.get("executor_id")
        if isinstance(executor_id, str):
            row = by_id.get(executor_id.strip())
            if row is not None and executor_is_inference_only(row):
                return inference_only_refusal(executor_id.strip())
        selector = binding.get("executor_selector")
        if isinstance(selector, dict) and selector:
            matches = [
                row
                for row in rows
                if labels_match(
                    getattr(row, "labels", None), {k: str(v) for k, v in selector.items()}
                )
            ]
            if matches and all(executor_is_inference_only(row) for row in matches):
                return (
                    f"The executor selector {selector} matches only executors that serve "
                    "inference only (COGNIS_EXECUTOR_MODE=inference on their hosts); they run "
                    "no tools. Choose labels of an executor that runs tools."
                )
        return None

    def holder_refusal(holder: object) -> str | None:
        if not isinstance(holder, dict):
            return None
        additional = holder.get("additional_executors")
        for binding in [holder, *(additional if isinstance(additional, list) else [])]:
            message = refusal(binding)
            if message is not None:
                return message
        return None

    if not isinstance(execution, dict):
        return None
    rules = execution.get(EXECUTOR_RULES_KEY)
    for holder in [execution, *(rules if isinstance(rules, list) else [])]:
        message = holder_refusal(holder)
        if message is not None:
            return message
    return None
