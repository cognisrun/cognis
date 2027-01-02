"""Setup: the re-runnable first-run flow and the person's main assistant.

Setup state lives in the person's ``ui.onboarding`` UI state (the key of the earlier
onboarding flow, whose ``completed``/``dismissed`` values keep their meaning). Steps only
record progress and choices; providers, executors, agents and apps are owned by their
services and read live. Everyone gets every step: a person can bring their own model
subscription and computer to an instance that offers neither. The main assistant is the agent Setup configured, else the
person's default routing agent (``core/agent_routing.routing_candidates``), limited to
agents the person owns.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from babel import Locale, UnknownLocaleError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.agent_routing import routing_candidates
from cognis.core.message_envelope import message_metadata
from cognis.core.onboarding import ONBOARDING_STATE_KEY
from cognis.core.setup_starters import StarterOption, starter_options
from cognis.store.direct_turns import DirectTurnConflictError
from cognis.store.models import Agent
from cognis.store.queries import get_user_ui_state_value, upsert_user_ui_state

if TYPE_CHECKING:
    from cognis.core.turn_scheduler import TurnScheduler

SetupStep = Literal["models", "executor", "assistant", "starters", "chat"]
TIMEZONE_PATTERN = r"^[A-Za-z0-9_+./-]+$"
# A BCP-47 language tag; the kickoff names the language from server data, never from this.
LANGUAGE_PATTERN = r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$"
SetupStatus = Literal["pending", "in_progress", "completed", "dismissed"]


class SetupError(Exception):
    """A refused setup action; ``status_code`` and ``code`` map to the API error."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _is_known_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def _language_name(tag: str) -> str | None:
    """The English name of a BCP-47 tag, or None for one that names no language."""
    if re.fullmatch(LANGUAGE_PATTERN, tag) is None:
        return None
    try:
        return Locale.parse(tag, sep="-").get_display_name("en")
    except (UnknownLocaleError, ValueError):
        return None


class SetupState(BaseModel):
    """What the person chose and how far Setup got; never a copy of configuration."""

    model_config = ConfigDict(extra="ignore")

    version: Literal[1] = 1
    status: SetupStatus = "pending"
    run_id: str | None = None
    current_step: SetupStep | None = None
    agent_id: str | None = None
    # None until the person chose; then the starter IDs, possibly none.
    starters: list[str] | None = Field(default=None, max_length=20)
    timezone: str | None = Field(default=None, max_length=64)
    language: str | None = Field(default=None, max_length=64)
    kickoff_conversation_id: str | None = None
    completed_at: datetime | None = None


class SetupAction(BaseModel):
    """One change to Setup: start (or run again), move to a step, finish or dismiss."""

    model_config = ConfigDict(extra="forbid")

    # ``update`` records choices (the main assistant, starters) and moves nothing.
    action: Literal["start", "step", "update", "complete", "dismiss"]
    step: SetupStep | None = None
    agent_id: str | None = Field(default=None, max_length=200)
    starters: list[str] | None = Field(default=None, max_length=20)
    # Both end up in a message sent in the person's name, so only known values pass.
    timezone: str | None = Field(default=None, max_length=64, pattern=TIMEZONE_PATTERN)
    language: str | None = Field(default=None, max_length=64, pattern=LANGUAGE_PATTERN)

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str | None) -> str | None:
        if value is not None and not _is_known_timezone(value):
            raise ValueError("Unknown time zone")
        return value

    @field_validator("language")
    @classmethod
    def _known_language(cls, value: str | None) -> str | None:
        if value is not None and _language_name(value) is None:
            raise ValueError("Unknown language tag")
        return value


class MainAssistant(BaseModel):
    """The agent that receives Setup's first chat and every Fix it request."""

    agent_id: str
    name: str


class SetupView(BaseModel):
    """Setup as one person sees it."""

    state: SetupState
    main_assistant: MainAssistant | None = None
    starters: list[StarterOption]


class SetupChat(BaseModel):
    """The chat that finishes a setup run."""

    conversation_id: str


async def read_setup_state(
    session: AsyncSession, user_email: str, *, for_update: bool = False
) -> SetupState:
    """The stored state; an unreadable value counts as not started."""
    value = await get_user_ui_state_value(
        session, user_email, ONBOARDING_STATE_KEY, for_update=for_update
    )
    try:
        return SetupState.model_validate(value or {})
    except ValidationError:
        return SetupState()


async def _own_assistants(session: AsyncSession, user_email: str) -> list[Agent]:
    """Agents that may be the person's main assistant: their own active primary agents."""
    return [
        agent
        for agent in await routing_candidates(session, user_email=user_email, project_id=None)
        if agent.owner_email == user_email
    ]


async def resolve_main_assistant(session: AsyncSession, user_email: str) -> Agent | None:
    """The person's main assistant: the one Setup configured, else their default agent.

    Only active primary agents the person owns qualify, so Fix it never sends work to
    somebody else's agent.
    """
    owned = await _own_assistants(session, user_email)
    chosen = (await read_setup_state(session, user_email)).agent_id
    for agent in owned:
        if agent.agent_id == chosen:
            return agent
    return owned[0] if owned else None


async def set_main_assistant(session: AsyncSession, user_email: str, agent_id: str) -> Agent:
    """Make ``agent_id`` the person's main assistant in the caller's transaction.

    Only one of the person's own active primary agents qualifies; anything else raises
    :class:`SetupError` ``agent_not_available``. The caller commits.
    """
    agent = next(
        (a for a in await _own_assistants(session, user_email) if a.agent_id == agent_id), None
    )
    if agent is None:
        raise SetupError(422, "agent_not_available", "Choose one of your active agents")
    state = await read_setup_state(session, user_email, for_update=True)
    state.agent_id = agent_id
    await upsert_user_ui_state(
        session, user_email, ONBOARDING_STATE_KEY, state.model_dump(mode="json")
    )
    return agent


async def set_main_assistant_if_unset(
    session: AsyncSession, user_email: str, agent_id: str
) -> Agent | None:
    """Make ``agent_id`` the main assistant unless the person chose one that still
    qualifies; returns the agent when it was set, else None. The caller commits.

    The setup-state row is locked (and created when missing) before the check, so a
    choice the person makes meanwhile either commits first and is seen here, or waits
    for this transaction and then wins.
    """
    state = await read_setup_state(session, user_email, for_update=True)
    owned = await _own_assistants(session, user_email)
    if state.agent_id is not None and any(a.agent_id == state.agent_id for a in owned):
        return None
    agent = next((a for a in owned if a.agent_id == agent_id), None)
    if agent is None:
        raise SetupError(422, "agent_not_available", "Choose one of your active agents")
    state.agent_id = agent_id
    await upsert_user_ui_state(
        session, user_email, ONBOARDING_STATE_KEY, state.model_dump(mode="json")
    )
    return agent


async def setup_view(
    session_factory: async_sessionmaker[AsyncSession], *, user_email: str
) -> SetupView:
    """Setup for ``user_email``."""
    async with session_factory() as session:
        state = await read_setup_state(session, user_email)
        main = await resolve_main_assistant(session, user_email)
    return SetupView(
        state=state,
        main_assistant=MainAssistant(agent_id=main.agent_id, name=main.display_name or main.name)
        if main is not None
        else None,
        starters=starter_options(),
    )


async def apply_setup_action(
    session_factory: async_sessionmaker[AsyncSession], *, user_email: str, action: SetupAction
) -> SetupView:
    """Validate and store one action, then return the new view."""
    if action.starters is not None:
        known = {option.starter_id for option in starter_options()}
        if unknown := sorted(set(action.starters) - known):
            raise SetupError(422, "unknown_starter", f"Unknown starter: {', '.join(unknown)}")
    async with session_factory() as session:
        state = await read_setup_state(session, user_email, for_update=True)
        if action.agent_id is not None:
            await set_main_assistant(session, user_email, action.agent_id)
            state.agent_id = action.agent_id
        if action.starters is not None:
            state.starters = list(dict.fromkeys(action.starters))
        state.timezone = action.timezone or state.timezone
        state.language = action.language or state.language
        if action.action == "start":
            state.status = "in_progress"
            state.run_id = f"setup_{uuid.uuid4().hex}"
            state.current_step = action.step or "models"
            state.kickoff_conversation_id = None
            state.completed_at = None
        elif action.action == "step":
            if state.status != "in_progress":
                raise SetupError(409, "setup_not_started", "Start setup first")
            if action.step is None:
                raise SetupError(422, "step_required", "Name the step to move to")
            state.current_step = action.step
        elif action.action == "complete":
            state.status = "completed"
            state.current_step = None
            state.completed_at = datetime.now(UTC)
        elif action.action == "dismiss":
            state.status = "dismissed"
            state.current_step = None
        await upsert_user_ui_state(
            session, user_email, ONBOARDING_STATE_KEY, state.model_dump(mode="json")
        )
        await session.commit()
    return await setup_view(session_factory, user_email=user_email)


def _kickoff_text(state: SetupState) -> str:
    """The person's first message: what they chose, and the skill that finishes setup."""
    chosen = {option.starter_id: option for option in starter_options()}
    lines = ["Help me finish setting up Cognis. Use the instance-setup skill."]
    picked = [chosen[item] for item in state.starters or [] if item in chosen]
    if picked:
        lines.append("I want to start with:")
        for option in picked:
            packages = ", ".join(package.package_id for package in option.apps)
            lines.append(f"- {option.title}" + (f" ({packages})" if packages else ""))
    # Stored state can be older than the validation of SetupAction.
    if state.timezone and _is_known_timezone(state.timezone):
        lines.append(f"My time zone is {state.timezone}.")
    if state.language and (language := _language_name(state.language)):
        lines.append(f"My language is {language}; please use it.")
    return "\n".join(lines)


async def start_setup_chat(
    session_factory: async_sessionmaker[AsyncSession],
    scheduler: TurnScheduler,
    *,
    user_email: str,
    main_chat: Callable[[str, str], Awaitable[str]],
) -> str:
    """Send the running setup's first message to the main assistant and finish setup.

    One message per setup run and chat: a repeat returns the same chat.
    """
    async with session_factory() as session:
        state = await read_setup_state(session, user_email)
        main = await resolve_main_assistant(session, user_email)
    if state.kickoff_conversation_id is not None:
        return state.kickoff_conversation_id
    if state.status != "in_progress" or state.run_id is None:
        raise SetupError(409, "setup_not_started", "Start setup first")
    if main is None:
        raise SetupError(409, "no_main_assistant", "Create your assistant first")
    conversation_id = await main_chat(user_email, main.agent_id)
    try:
        error = await scheduler.submit_turn(
            conversation_id,
            _kickoff_text(state),
            user_email=user_email,
            user_message_metadata=message_metadata(channel="web"),
            idempotency_scope=f"setup-chat:{user_email}",
            idempotency_key=f"{state.run_id}:{conversation_id}",
        )
    except DirectTurnConflictError:
        # An earlier attempt was admitted with other choices; that message stands.
        error = None
    if error is not None:
        raise SetupError(409, error.code, error.message)
    async with session_factory() as session:
        current = await read_setup_state(session, user_email, for_update=True)
        if current.run_id == state.run_id:
            current.status = "completed"
            current.current_step = None
            current.completed_at = datetime.now(UTC)
            current.kickoff_conversation_id = conversation_id
            await upsert_user_ui_state(
                session, user_email, ONBOARDING_STATE_KEY, current.model_dump(mode="json")
            )
            await session.commit()
    return conversation_id
