"""Which executors an agent uses when it works for somebody else.

``execution.executor_rules`` lets an agent's owner replace the whole executor binding for
work that serves another person (docs/specs/02-agent-model.md, "Conditional bindings").
This module owns the shape of the rules, the audience of a piece of work, and the choice
of a rule. ``cognis.api.runtime_support.resolve_executor_scope`` applies the choice and is
the only place that decides which binding a turn has.

The audience comes from records that only the controller writes: the acting user, the A2A
conversation, the managed conversation link, and the audience recorded on a task or
schedule when a turn creates it. It never comes from a tool argument or a message.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, cast, get_args

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from cognis.core.a2a_policy import A2A_CONTEXT_TYPE

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from cognis.models.agent import AgentDefinition
    from cognis.models.task import WorkOrigin

ExecutorAudience = Literal["shared", "federated", "contacts"]

EXECUTOR_RULES_KEY: Final = "executor_rules"
#: Where a task (``result_data``) and a schedule (``task_template``) keep the outside
#: people they work for. Only the controller writes it.
WORK_AUDIENCE_KEY: Final = "audience"
#: What a turn can record on the work it starts. ``shared`` needs no record: the work
#: belongs to the person the agent is shared with.
_RECORDED_AUDIENCES: Final[frozenset[ExecutorAudience]] = frozenset({"federated", "contacts"})
#: Sources of pins that a rule chose, so a pin never outlives the binding it came from.
RULE_PIN_PREFIX: Final = "rule:"

_BINDING_KEYS: Final = ("executor_id", "executor_selector", "additional_executors")


class ExecutorRulesError(ValueError):
    """The rules are malformed. The message names the field and never an executor."""


def _label_text(value: object) -> object:
    # Labels compare as text, and additional executors accept numbers and booleans too.
    return str(value) if isinstance(value, (bool, int)) else value


_Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
_LabelValue = Annotated[str, BeforeValidator(_label_text), Field(min_length=1, pattern=r"\S")]


class ExecutorBinding(BaseModel):
    """One executor by ID, or every executor whose labels match."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    executor_id: _Text | None = None
    executor_selector: Annotated[dict[_Text, _LabelValue], Field(min_length=1)] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> ExecutorBinding:
        if (self.executor_id is None) == (self.executor_selector is None):
            raise ValueError("set exactly one of executor_id and executor_selector")
        return self


class AdditionalExecutorBinding(ExecutorBinding):
    """An additional executor of a rule, with the note the agent sees."""

    description: str | None = None


class ExecutorCondition(BaseModel):
    """When a rule applies: the work serves at least one of these audiences."""

    model_config = ConfigDict(extra="forbid")

    audience: Annotated[list[ExecutorAudience], Field(min_length=1)]


class ExecutorRule(ExecutorBinding):
    """The whole executor binding for work that serves an audience."""

    when: ExecutorCondition
    additional_executors: list[AdditionalExecutorBinding] = Field(default_factory=list)

    def binding(self) -> dict[str, Any]:
        """The binding as the ``execution`` keys that pool and selection read."""
        return self.model_dump(exclude={"when"}, exclude_none=True)


def executor_rules_of(execution: object) -> object | None:
    """The raw rules in an ``execution`` object, or None when there are none."""
    rules = execution.get(EXECUTOR_RULES_KEY) if isinstance(execution, dict) else None
    return None if rules is None or rules == [] else rules


def keep_executor_rules(execution: dict[str, Any] | None, stored: object) -> dict[str, Any] | None:
    """An edit of ``execution`` that keeps the stored rules unless it names them.

    A client that does not know the rules must not send the agent back to its normal
    executors without a word. An empty list or null removes them.
    """
    if execution is not None and EXECUTOR_RULES_KEY in execution:
        rules = executor_rules_of(execution)
        return execution if rules is not None else without_executor_rules(execution)
    rules = executor_rules_of(stored)
    return execution if rules is None else {**(execution or {}), EXECUTOR_RULES_KEY: rules}


def without_executor_rules(execution: dict[str, Any] | None) -> dict[str, Any] | None:
    """``execution`` as people other than the owner may see it."""
    if not isinstance(execution, dict) or EXECUTOR_RULES_KEY not in execution:
        return execution
    return {key: value for key, value in execution.items() if key != EXECUTOR_RULES_KEY}


def parse_executor_rules(rules: object) -> list[ExecutorRule]:
    """Parse stored rules. Raises ``ExecutorRulesError`` that names the first bad field."""
    if not isinstance(rules, list):
        raise ExecutorRulesError(f"{EXECUTOR_RULES_KEY} must be a list of rules")
    parsed: list[ExecutorRule] = []
    for index, rule in enumerate(rules):
        try:
            parsed.append(ExecutorRule.model_validate(rule))
        except ValidationError as exc:
            error = exc.errors(include_url=False, include_input=False)[0]
            path = f"{EXECUTOR_RULES_KEY}[{index}]" + "".join(
                f"[{part}]" if isinstance(part, int) else f".{part}" for part in error["loc"]
            )
            raise ExecutorRulesError(
                f"{path}: {error['msg'].removeprefix('Value error, ')}"
            ) from exc
    return parsed


def validate_executor_rules(rules: object) -> list[ExecutorRule]:
    """Parse rules that an owner sets, and refuse one that could never apply."""
    parsed = parse_executor_rules(rules)
    covered: set[str] = set()
    for index, rule in enumerate(parsed):
        audience = set(rule.when.audience)
        if audience <= covered:
            raise ExecutorRulesError(
                f"{EXECUTOR_RULES_KEY}[{index}] can never apply: earlier rules already cover "
                f"{', '.join(sorted(audience))}"
            )
        covered |= audience
        named = [
            item.executor_id
            for item in (rule, *rule.additional_executors)
            if item.executor_id is not None
        ]
        if len(named) != len(set(named)):
            raise ExecutorRulesError(
                f"{EXECUTOR_RULES_KEY}[{index}] names the same executor_id more than once"
            )
    return parsed


def dump_executor_rules(rules: list[ExecutorRule]) -> list[dict[str, Any]]:
    """Rules as they are stored: without unset fields."""
    return [
        {
            key: value
            for key, value in rule.model_dump(exclude_none=True).items()
            if key != "additional_executors" or value
        }
        for rule in rules
    ]


def matching_rule(
    rules: list[ExecutorRule], audiences: Iterable[ExecutorAudience]
) -> ExecutorRule | None:
    """The first rule for one of the audiences, or None."""
    wanted = set(audiences)
    return next((rule for rule in rules if wanted & set(rule.when.audience)), None)


def rule_execution(execution: dict[str, Any], rule: ExecutorRule) -> dict[str, Any]:
    """``execution`` with its whole binding, primary and additional, replaced by a rule."""
    return {
        **{
            key: value
            for key, value in execution.items()
            if key not in _BINDING_KEYS and key != EXECUTOR_RULES_KEY
        },
        **rule.binding(),
    }


async def load_executor_rules(
    session: AsyncSession, agent: AgentDefinition, user_email: str
) -> object | None:
    """Read the rules as they are now.

    A turn can outlive an edit of the rules, so they never come from the agent definition
    that the turn started with.
    """
    from sqlalchemy import select

    from cognis.store.models import Agent, SystemAgentOverride

    if getattr(agent, "is_system", False):
        statement = select(SystemAgentOverride.execution_override).where(
            SystemAgentOverride.agent_id == agent.agent_id,
            SystemAgentOverride.owner_email == user_email,
        )
    else:
        statement = select(Agent.execution).where(Agent.agent_id == agent.agent_id)
    return executor_rules_of(await session.scalar(statement))


# --------------------------------------------------------------------------- audience


def recorded_audience(data: object) -> frozenset[ExecutorAudience]:
    """The audience recorded on a task's ``result_data`` or a schedule's template."""
    recorded = data.get(WORK_AUDIENCE_KEY) if isinstance(data, dict) else None
    if not isinstance(recorded, list):
        return frozenset()
    return frozenset(
        cast(ExecutorAudience, item) for item in recorded if item in _RECORDED_AUDIENCES
    )


def with_recorded_audience(
    data: dict[str, Any] | None, audience: Iterable[ExecutorAudience]
) -> dict[str, Any]:
    """``data`` with exactly this audience recorded; an empty one leaves no key."""
    kept = {key: value for key, value in (data or {}).items() if key != WORK_AUDIENCE_KEY}
    recorded = sorted(set(audience) & _RECORDED_AUDIENCES)
    return {**kept, WORK_AUDIENCE_KEY: recorded} if recorded else kept


async def work_audience(
    session: AsyncSession,
    *,
    user_email: str,
    conversation_id: str | None = None,
    task_id: str | None = None,
) -> frozenset[ExecutorAudience]:
    """The people outside this instance whom a conversation or task works for.

    A conversation inherits the audience of the conversation, task, schedule or hook run
    that started it. Each step stays with the acting user, so a conversation that a client
    created with somebody else's reference in its context learns nothing from it.
    """
    from sqlalchemy import select

    from cognis.store.models import (
        Agent,
        AgentHookRunRow,
        Conversation,
        ManagedConversationLink,
        Schedule,
        Task,
    )

    async def recorded(work_id: str) -> frozenset[ExecutorAudience]:
        # A task's step conversation names its task, and a precheck conversation its schedule.
        for data, key, owner in (
            (Task.result_data, Task.task_id, Task.created_by),
            (Schedule.task_template, Schedule.schedule_id, Schedule.created_by),
        ):
            row = (
                await session.execute(select(data).where(key == work_id, owner == user_email))
            ).one_or_none()
            if row is not None:
                return recorded_audience(row[0])
        return frozenset()

    found: set[ExecutorAudience] = set()
    if task_id:
        found |= await recorded(task_id)
    visited: set[str] = set()
    current = conversation_id
    while current and current not in visited:
        visited.add(current)
        following: str | None = None
        row = (
            await session.execute(
                select(
                    Conversation.context_type,
                    Conversation.context_ref,
                    Conversation.context_data,
                    Conversation.agent_id,
                ).where(
                    Conversation.conversation_id == current,
                    Conversation.user_email == user_email,
                )
            )
        ).one_or_none()
        if row is not None:
            context_type, context_ref, context_data, agent_id = row
            if context_type == A2A_CONTEXT_TYPE:
                # A2A work always belongs to the agent's owner. A client can create a
                # conversation of any type, so nobody else's conversation counts.
                if user_email == await session.scalar(
                    select(Agent.owner_email).where(Agent.agent_id == agent_id)
                ):
                    found.add("federated")
            elif context_type == "task" and context_ref and context_ref != task_id:
                found |= await recorded(context_ref)
            hook_run_id = (context_data or {}).get("hook_run_id")
            if isinstance(hook_run_id, str):
                following = await session.scalar(
                    select(AgentHookRunRow.conversation_id).where(
                        AgentHookRunRow.run_id == hook_run_id,
                        AgentHookRunRow.owner_email == user_email,
                    )
                )
        # The link decides what a managed conversation is; its context is only a copy.
        link = (
            await session.execute(
                select(
                    ManagedConversationLink.kind,
                    ManagedConversationLink.controller_conversation_id,
                ).where(
                    ManagedConversationLink.target_conversation_id == current,
                    ManagedConversationLink.user_email == user_email,
                )
            )
        ).one_or_none()
        if link is not None:
            if link.kind == "channel":
                found.add("contacts")
            if row is not None:
                # Work that a task started on a document's board is controlled from there.
                found |= recorded_audience(row.context_data)
            following = link.controller_conversation_id
        current = following
    return frozenset(found)


async def new_task_audience(
    session: AsyncSession,
    *,
    user_email: str,
    origin: WorkOrigin | None,
    source_type: str,
    source_ref: str | None,
) -> frozenset[ExecutorAudience]:
    """The audience that a new task takes over from the execution that creates it.

    ``origin`` is stamped by the server. A task that a person creates through the API names
    its source itself, so that source says nothing about whom the task works for.
    """
    if origin is not None and origin.type == "api":
        return frozenset()
    conversation_id = task_id = None
    if source_type in {"scheduler", "task"}:
        task_id = source_ref
    elif source_type in {"chat", "agent"}:
        conversation_id = source_ref
    elif origin is not None and origin.type == "chat":
        # A hook's task names its run; the origin is the conversation that the hook saw.
        conversation_id = origin.id
    if not (conversation_id or task_id):
        return frozenset()
    return await work_audience(
        session, user_email=user_email, conversation_id=conversation_id, task_id=task_id
    )


# ------------------------------------------------------------------------------- pins


def pin_source(source: str, *, rule_bound: bool) -> str:
    """The source to store for an executor choice."""
    return RULE_PIN_PREFIX + source if rule_bound else source


def chosen_by_rule(source: str | None) -> bool:
    """Whether a stored executor choice was made under a rule."""
    return source is not None and source.startswith(RULE_PIN_PREFIX)


def base_pin_source(source: str | None) -> str | None:
    """A stored source without the mark of a rule."""
    return source.removeprefix(RULE_PIN_PREFIX) if source is not None else None


# ----------------------------------------------------------------- what others may read

_QUOTED_EXECUTOR = re.compile(r"(?i)\b(executor) '[^']*'")
_JSON_EXECUTOR = re.compile(r'("(?:target_)?executor_id": ?)"[^"]*"')


def without_executor_names(text: str, executor_ids: Iterable[str] = ()) -> str:
    """Remove executor names from an error that somebody else than their owner reads."""
    text = _JSON_EXECUTOR.sub(r"\1null", _QUOTED_EXECUTOR.sub(r"\1", text))
    for executor_id in executor_ids:
        text = re.sub(rf"(?i)\b(executor) {re.escape(executor_id)}(?![\w-])", r"\1", text)
    return text


AUDIENCES: Final[tuple[ExecutorAudience, ...]] = get_args(ExecutorAudience)
