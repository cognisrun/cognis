"""Where a person's saved configuration uses their stored credentials and secrets.

One lookup for everybody who has to say what breaks when a stored value goes away. It reads
saved configuration only: a script, a note or a message that mentions a value is not found. When
several secrets share a name, a use is reported for each of them it could resolve to.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import ColumnElement, String, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis import json_codec as json
from cognis.core.mcp_reference_access import configured_values
from cognis.core.skill_access import skill_visibility_clause
from cognis.core.value_references import ValueReferenceError, parse_reference
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.federation_models import ExternalAgentRow
from cognis.store.models import (
    Agent,
    ChannelAccountRow,
    LLMProvider,
    ProjectRow,
    ProjectSourceRow,
    Schedule,
    SkillRow,
    SkillShareRow,
    SkillVersionRow,
    SystemAgentOverride,
    WorkflowRow,
)
from cognis.store.queries import (
    list_channel_accounts,
    list_mcp_servers,
    list_projects_for_user,
)

# Web search backends read these system secrets by name.
WEB_SEARCH_SECRETS = {"brave_api_key": "Brave", "tavily_api_key": "Tavily"}

NAMED_IN_TEXT = "named in its text"


@dataclass(frozen=True, order=True)
class ValueUse:
    """One saved object that uses a stored value; ``field`` says where in it, when that helps."""

    type: str
    id: str
    name: str
    field: str = ""

    def as_dict(self) -> dict[str, str]:
        """The use for a tool result."""

        result = {"type": self.type, "id": self.id, "name": self.name}
        return {**result, "field": self.field} if self.field else result


@dataclass(frozen=True)
class SecretReference:
    owner_email: str
    name: str
    # The agent whose own secret of that name would be used first.
    agent_id: str | None
    use: ValueUse


@dataclass
class StoredValueUses:
    """The uses found by ``find_stored_value_uses``."""

    credentials: list[tuple[str, ValueUse]] = field(default_factory=list)
    secrets: list[SecretReference] = field(default_factory=list)

    def of_credential(self, credential_id: str) -> list[ValueUse]:
        """The uses of one credential, sorted."""

        return sorted({use for used_id, use in self.credentials if used_id == credential_id})

    def of_secret(
        self, name: str, *, owner_email: str, scope: str, agent_id: str | None
    ) -> list[ValueUse]:
        """The uses of one stored secret, sorted. An agent's secret serves only that agent."""

        return sorted(
            {
                reference.use
                for reference in self.secrets
                if reference.name == name
                and reference.owner_email == owner_email
                and (scope != "agent" or reference.agent_id == agent_id)
            }
        )


async def find_stored_value_uses(
    session: AsyncSession, *, owner_email: str, credential_ids: Collection[str]
) -> StoredValueUses:
    """Find the uses of ``credential_ids`` and of every secret of ``owner_email`` and the system."""

    uses = StoredValueUses()
    await _add_agents(session, uses, owner_email, set(credential_ids))
    await _add_mcp_servers(session, uses, owner_email)
    await _add_channels(session, uses, owner_email)
    await _add_llm_providers(session, uses, owner_email)
    await _add_external_agents(session, uses, owner_email)
    for name, label in WEB_SEARCH_SECRETS.items():
        use = ValueUse("web_search", name.removesuffix("_api_key"), f"{label} web search")
        uses.secrets.append(SecretReference(SYSTEM_USER_EMAIL, name, None, use))
    if credential_ids:
        await _add_skills(session, uses, owner_email, credential_ids)
        await _add_texts(session, uses, owner_email, credential_ids)
    return uses


async def _add_agents(
    session: AsyncSession, uses: StoredValueUses, owner_email: str, credential_ids: set[str]
) -> None:
    agents = (
        await session.execute(
            select(Agent.agent_id, Agent.name, Agent.permissions).where(
                Agent.owner_email == owner_email
            )
        )
    ).tuples()
    overrides = (
        await session.execute(
            select(
                SystemAgentOverride.agent_id,
                SystemAgentOverride.agent_id,
                SystemAgentOverride.permissions_override,
            ).where(SystemAgentOverride.owner_email == owner_email)
        )
    ).tuples()
    for agent_id, name, permissions in [*agents, *overrides]:
        if not isinstance(permissions, dict):
            continue
        use = ValueUse("agent", agent_id, name)
        for credential_id in permissions.get("allowed_credentials") or []:
            if credential_id in credential_ids:
                uses.credentials.append((credential_id, use))
        for secret_name in permissions.get("allowed_secrets") or []:
            uses.secrets.append(SecretReference(owner_email, str(secret_name), agent_id, use))


async def _add_mcp_servers(session: AsyncSession, uses: StoredValueUses, owner_email: str) -> None:
    # A shared server takes its secrets from whoever owns the executor it runs on.
    for server in await list_mcp_servers(session, owner_email=owner_email, include_shared=True):
        for field_name, raw in configured_values(server):
            reference = None
            with suppress(ValueReferenceError):
                reference = parse_reference(raw)
            if reference is None:
                continue
            use = ValueUse("mcp_server", server.server_id, server.name, field_name)
            if reference.kind == "secret":
                uses.secrets.append(SecretReference(owner_email, reference.name, None, use))
            elif server.owner_email == owner_email:
                uses.credentials.append((reference.name, use))


async def _add_channels(session: AsyncSession, uses: StoredValueUses, owner_email: str) -> None:
    accounts: list[ChannelAccountRow] = await list_channel_accounts(session, user_email=owner_email)
    for account in accounts:
        for field_name, secret_name in (account.credential_refs or {}).items():
            use = ValueUse("channel", account.account_id, account.display_name, field_name)
            uses.secrets.append(
                SecretReference(owner_email, str(secret_name), account.agent_id, use)
            )


async def _add_llm_providers(
    session: AsyncSession, uses: StoredValueUses, owner_email: str
) -> None:
    providers = (
        await session.execute(
            select(LLMProvider).where(LLMProvider.owner_email.in_({owner_email, SYSTEM_USER_EMAIL}))
        )
    ).scalars()
    for provider in providers:
        auth = (provider.config or {}).get("auth_config")
        if not isinstance(auth, dict):
            continue
        use = ValueUse("llm_provider", provider.provider_id, provider.display_name)
        for key in ("secret_name", "token_secret_name"):
            if isinstance(auth.get(key), str) and auth[key]:
                uses.secrets.append(SecretReference(provider.owner_email, auth[key], None, use))


async def _add_external_agents(
    session: AsyncSession, uses: StoredValueUses, owner_email: str
) -> None:
    agents = await session.scalars(
        select(ExternalAgentRow).where(
            ExternalAgentRow.owner_email == owner_email, ExternalAgentRow.removed_at.is_(None)
        )
    )
    for agent in agents:
        for field_name in ("credential", "client_id"):
            reference = None
            with suppress(ValueReferenceError):
                reference = parse_reference(str((agent.access or {}).get(field_name) or ""))
            if reference is not None and reference.kind == "credential":
                name = agent.name or str(agent.card.get("name") or agent.origin)
                use = ValueUse("external_agent", agent.external_agent_id, name, field_name)
                uses.credentials.append((reference.name, use))


async def _add_skills(
    session: AsyncSession,
    uses: StoredValueUses,
    owner_email: str,
    credential_ids: Collection[str],
) -> None:
    declares = cast(SkillVersionRow.tools, String).contains('"credentials"')
    projects = await list_projects_for_user(session, owner_email, status=None)
    # A skill that was never versioned keeps its text on the skill itself.
    text = func.coalesce(SkillVersionRow.instructions, SkillRow.instructions)
    rows = await session.execute(
        select(SkillRow.skill_id, SkillRow.name, text, SkillVersionRow.tools)
        .outerjoin(SkillVersionRow, SkillVersionRow.version_id == SkillRow.current_version_id)
        .where(
            or_(
                await skill_visibility_clause(
                    session, actor_email=owner_email, work_project_id=None
                ),
                # A skill shared with a project runs in every chat of its members there.
                exists().where(
                    SkillShareRow.skill_id == SkillRow.skill_id,
                    SkillShareRow.revoked_at.is_(None),
                    SkillShareRow.audience_type == "project",
                    SkillShareRow.audience_id.in_([project.project_id for project in projects]),
                ),
            ),
            # A skill shipped with Cognis cannot know a person's credentials.
            SkillRow.owner_email.is_not(None),
            or_(declares, _contains_any(text, credential_ids)),
        )
    )
    for skill_id, name, instructions, tools in rows.tuples():
        use = ValueUse("skill", skill_id, name)
        for tool in tools or []:
            program = ((tool or {}).get("recipe") or {}).get("program") or {}
            for declared in program.get("credentials") or []:
                uses.credentials.append((str(declared.get("id")), use))
        _add_mentions(uses, use, instructions, credential_ids)


async def _add_texts(
    session: AsyncSession,
    uses: StoredValueUses,
    owner_email: str,
    credential_ids: Collection[str],
) -> None:
    workflows = await session.execute(
        select(WorkflowRow.workflow_id, WorkflowRow.name, WorkflowRow.definition).where(
            WorkflowRow.owner_email == owner_email,
            WorkflowRow.lifecycle == "persistent",
            WorkflowRow.archived_at.is_(None),
            _contains_any(cast(WorkflowRow.definition, String), credential_ids),
        )
    )
    for workflow_id, name, definition in workflows.tuples():
        use = ValueUse("workflow", workflow_id, name)
        _add_mentions(uses, use, _json_text(definition), credential_ids)
    schedules = await session.execute(
        select(
            Schedule.schedule_id,
            Schedule.name,
            Schedule.task_template,
            Schedule.on_finish_instructions,
        ).where(
            Schedule.created_by == owner_email,
            or_(
                _contains_any(cast(Schedule.task_template, String), credential_ids),
                _contains_any(Schedule.on_finish_instructions, credential_ids),
            ),
        )
    )
    for schedule_id, name, template, on_finish in schedules.tuples():
        use = ValueUse("schedule", schedule_id, name)
        _add_mentions(uses, use, f"{_json_text(template)}\n{on_finish or ''}", credential_ids)
    sources = await session.execute(
        select(ProjectSourceRow.source_id, ProjectSourceRow.name, ProjectSourceRow.credential_ref)
        .join(ProjectRow, ProjectRow.project_id == ProjectSourceRow.project_id)
        .where(ProjectRow.owner_email == owner_email, ProjectSourceRow.credential_ref.is_not(None))
    )
    for source_id, name, credential_ref in sources.tuples():
        use = ValueUse("project_source", source_id, name)
        if credential_ref in credential_ids:
            uses.credentials.append((str(credential_ref), use))
        _add_mentions(uses, use, credential_ref or "", credential_ids)


def _json_text(value: Any) -> str:
    return json.dumps(value)


def _contains_any(column: Any, credential_ids: Iterable[str]) -> ColumnElement[bool]:
    """A cheap filter; ``_add_mentions`` decides."""

    return or_(
        *(column.contains(credential_id, autoescape=True) for credential_id in credential_ids)
    )


def _add_mentions(
    uses: StoredValueUses, use: ValueUse, text: str, credential_ids: Iterable[str]
) -> None:
    """Text uses a credential by a ``$credential:<id>`` reference or by its ID in backticks.

    A name in backticks can also mean something else, so the use says how it was found.
    """

    for credential_id in credential_ids:
        if re.search(rf"\$credential:{re.escape(credential_id)}(?![\w-])", text):
            uses.credentials.append((credential_id, use))
        elif f"`{credential_id}`" in text:
            uses.credentials.append((credential_id, replace(use, field=NAMED_IN_TEXT)))
