"""A journal deployment built the way the retired journal_setup tool built one.

Everything goes through the real services an agent's tool calls used: data_sql
as the agent in its chat, workflow and schedule management, document sharing
and the deliverable writer. The data is synthetic.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from cognis.core.artifact_revisions import ContentActor, write_artifact_document
from cognis.core.artifact_sharing import manage_document_shares
from cognis.core.data_sql import controller_sql
from cognis.core.deliverable_writes import write_deliverable_source
from cognis.core.workflow_management import create_user_workflow
from cognis.tools.builtin.schedule import handle_schedule_tool
from tests.unit.journal_skill_support import skill_text
from tests.unit.package_env import ATLAS, BROOK, CEDAR, OWNER, PackageEnv

RICH = "application/vnd.cognis.rich+json"


def legacy_digest(value: Any) -> str:
    """journal_setup's digest: sorted-key JSON with default separators."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]


def legacy_dashboard(journal: str, timezone: str, agents: list[str], language: str) -> str:
    """The dashboard payload journal_setup rendered."""
    labels = {
        **json.loads(skill_text("locales/en.json")),
        **json.loads(skill_text(f"locales/{language}.json")),
    }

    def fill(text: str) -> str:
        def one(match: re.Match[str]) -> str:
            kind, name = match[1], match[2]
            if kind is None:
                return {"journal": journal, "timezone": timezone}[name]
            value = labels[name]
            return value.replace("'", "''") if kind == "q" else value

        return re.sub(r"\$\{(?:([tq]):)?([a-z_]+)\}", one, text)

    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return fill(value) if isinstance(value, str) else value

    payload = walk(json.loads(skill_text("dashboard/dashboard.rich.json")))
    payload["params"]["agent"]["options"] = agents
    return json.dumps(payload, ensure_ascii=False)


def legacy_workflow(role: str, workflow_id: str, tools: list[str] | None = None) -> dict[str, Any]:
    """A workflow definition with journal_setup's digest tag."""
    definition = json.loads(skill_text(f"workflows/journal-{role}.json"))
    if role == "collect":
        definition["steps"][0]["program"]["code"] = skill_text("programs/collect.py")
        definition["steps"][0]["program"]["tools"] = tools
    if role == "export":
        definition["steps"][0]["program"]["code"] = skill_text("tools/journal_export.cognis.py")
    definition = {**definition, "workflow_id": workflow_id}
    definition["tags"] = [*definition["tags"], "cognis-journal:" + legacy_digest(definition)]
    return definition


@dataclass
class LegacyJournal:
    """What the fixture created."""

    journal: str
    dashboard: str
    workflows: dict[str, str]
    export: str
    schedules: dict[str, str] = field(default_factory=dict)


class Legacy:
    """Calls as ATLAS in its own chat, like journal_setup's nested tools."""

    def __init__(self, env: PackageEnv) -> None:
        self.env = env
        self.actor = ContentActor(OWNER, ATLAS, env.conversations[ATLAS], None)
        # SQL receipts are keyed by call ID; every instance needs its own.
        self.prefix = uuid.uuid4().hex
        self.calls = 0

    async def sql(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        result = await controller_sql(
            arguments,
            factory=self.env.factory,
            store=self.env.store,
            actor=self.actor,
            call_id=f"legacy:{self.prefix}:{self.calls}",
        )
        assert not result.is_error, result.output
        return dict(json.loads(result.output))

    async def schedule(self, arguments: dict[str, Any], origin: str | None) -> str:
        result = await handle_schedule_tool(
            "manage_schedules",
            {"action": "create", **arguments},
            session_factory=self.env.factory,
            scheduler=None,
            user_email=OWNER,
            agent_id=ATLAS,
            creation_origin=origin,
        )
        assert not result.is_error, result.output
        return re.search(r"\(ID: (sched_[0-9a-f]+)\)", result.output)[1]  # type: ignore[index]

    async def checks(self, journal: str, tool: str) -> None:
        await self.sql(
            {
                "sources": {"j": journal},
                "sql": [
                    "UPDATE j.meta SET value = $allowed WHERE key = 'allowed_tools'",
                    "INSERT INTO j.checks VALUES ('crew-health', 'Crew health', NULL, NULL, "
                    "NULL, $tool, '{}', 'SELECT * FROM raw WHERE false', false, 60, true, "
                    "'atlas', NULL, false, NULL, NULL, NULL, 0)",
                ],
                "params": {"allowed": json.dumps([tool]), "tool": tool},
                "commit": "journal: check crew-health",
            }
        )


async def build_legacy_journal(
    env: PackageEnv,
    *,
    timezone: str = "Europe/Prague",
    check_tool: str = "builtin:manage_schedules",
    second_collect: bool = False,
    language: str = "en",
) -> LegacyJournal:
    """Create a v2 journal and its setup exactly as journal_setup did, then let it age.

    Handlers atlas (Mon-Fri, its own cron) and brook (its schedule last changed
    by an agent outside the owner's chat), collector atlas on a custom cron, a
    disabled review by cedar, one installed check with a canonical tool ID and
    a dashboard revised after it was created.
    """
    legacy = Legacy(env)
    created = await legacy.sql(
        {"sql": skill_text("schema/v2.sql"), "save_as": {"format": "duckdb"}}
    )
    journal = created["artifact_id"]
    await legacy.sql(
        {
            "sources": {"j": journal},
            "sql": [
                skill_text("schema/guard.sql"),
                skill_text("schema/export.sql"),
                skill_text("schema/notice.sql"),
                skill_text("schema/attention.sql"),
                "INSERT INTO j.meta VALUES ('schema_version', '2'), ('timezone', $tz), "
                "('quiet_hours', '22-7'), ('check_failure_limit', '5'), ('allowed_tools', '[]')",
            ],
            "params": {"tz": timezone},
            "commit": "journal: create",
        }
    )
    owner_key = hashlib.sha256(OWNER.encode()).hexdigest()[:12]
    ids = {
        "handler": f"journal-handler-{owner_key}",
        "collect": f"journal-collect-{journal[4:16]}",
        "review": f"journal-review-{journal[4:16]}",
        "export": f"journal-export-{journal[4:16]}",
    }
    await legacy.checks(journal, check_tool)

    written, _view = await write_deliverable_source(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=legacy.actor,
        content=legacy_dashboard(journal, timezone, sorted({ATLAS, BROOK}), language).encode(),
        mime_type=RICH,
        supersedes=None,
        project_id=None,
        staged=None,
        transaction_participant=None,
        agent_ids=None,
    )
    dashboard = written.artifact_id
    meta = {
        "owner": "user:" + OWNER,
        "collector": ATLAS,
        "collect_workflow": ids["collect"],
        "guard_digest": legacy_digest(skill_text("schema/guard.sql")),
        "views_digest": legacy_digest(
            [
                skill_text("schema/export.sql"),
                skill_text("schema/notice.sql"),
                skill_text("schema/attention.sql"),
            ]
        ),
        "dashboard": dashboard,
    }
    statements, params = [], {}
    for index, (name, value) in enumerate(meta.items()):
        params[f"k{index}"], params[f"v{index}"] = name, value
        statements += [
            f"UPDATE j.meta SET value = $v{index} WHERE key = $k{index}",
            f"INSERT INTO j.meta SELECT $k{index}, $v{index} "
            f"WHERE NOT EXISTS (SELECT 1 FROM j.meta WHERE key = $k{index})",
        ]
    statements.append(
        "INSERT INTO j.events VALUES (now(), NULL, current_actor(), 'setup', 'journal_setup')"
    )
    await legacy.sql(
        {"sources": {"j": journal}, "sql": statements, "params": params, "commit": "journal: setup"}
    )

    async with env.factory() as db:
        await manage_document_shares(
            db,
            owner_email=OWNER,
            owner_agent_id=ATLAS,
            content_ref=journal,
            action="grant",
            agent_id=BROOK,
            permission="write",
        )
        await db.commit()

    export_target, _view = await write_artifact_document(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=legacy.actor,
        content=b"# Journal\n",
        filename="journal.md",
        mime_type="text/markdown",
        kind="file",
        purpose="artifact_write",
    )
    for role, tools in (
        ("handler", None),
        ("collect", ["builtin:data_sql", check_tool]),
        ("review", None),
        ("export", None),
    ):
        await create_user_workflow(
            session_factory=env.factory,
            owner_email=OWNER,
            payload=legacy_workflow(role, ids[role], tools),
        )

    common = {
        "schedule_type": "cron",
        "timezone": timezone,
        "precheck": True,
        "allow_silent_completion": True,
        "enabled": True,
    }
    result = LegacyJournal(
        journal=journal, dashboard=dashboard, workflows=ids, export=export_target.artifact_id
    )
    granting = "owner_delegated"
    # Every role carries a variable journal_setup kept but does not manage.
    result.schedules["collect"] = await legacy.schedule(
        {
            **common,
            "name": "Journal collect",
            "task_title": "Journal collect",
            "task_description": f"Run {ids['collect']} for journal {journal}.",
            "workflow_id": ids["collect"],
            "agent_id": ATLAS,
            "cron_expr": "*/20 8-20 * * *",
            "trigger_lineages": [],
            "vars": {"journal": journal, "note": "collect"},
        },
        granting,
    )
    result.schedules["export"] = await legacy.schedule(
        {
            **common,
            "name": "Journal export",
            "task_title": "Journal export",
            "task_description": f"Run {ids['export']} for journal {journal}.",
            "workflow_id": ids["export"],
            "agent_id": ATLAS,
            "cron_expr": "0 5 * * *",
            "trigger_lineages": [],
            "vars": {"journal": journal, "export": result.export, "note": "export"},
        },
        granting,
    )
    for agent, cron, days, origin in (
        (ATLAS, "0 8-20 * * 1-5", [1, 2, 3, 4, 5], granting),
        # Last changed by an agent outside the owner's chat: prechecks bypassed.
        (BROOK, "0 7-21 * * *", [1, 2, 3, 4, 5, 6, 7], None),
    ):
        result.schedules[f"handler[{agent}]"] = await legacy.schedule(
            {
                **common,
                "name": f"Journal handler - {agent}",
                "task_title": f"Journal handler - {agent}",
                "task_description": f"Run {ids['handler']} for journal {journal}.",
                "workflow_id": ids["handler"],
                "agent_id": agent,
                "cron_expr": cron,
                "trigger_lineages": [journal],
                "vars": {"active_days": days, "journal": journal, "note": f"handler {agent}"},
            },
            origin,
        )
    result.schedules["review"] = await legacy.schedule(
        {
            **common,
            "name": "Journal review",
            "task_title": "Journal review",
            "task_description": f"Run {ids['review']} for journal {journal}.",
            "workflow_id": ids["review"],
            "agent_id": CEDAR,
            "cron_expr": "0 17 * * 5",
            "trigger_lineages": [],
            "vars": {"journal": journal, "note": "review"},
            "enabled": False,
        },
        granting,
    )
    if second_collect:
        result.schedules["collect-2"] = await legacy.schedule(
            {
                **common,
                "name": "Journal collect (copy)",
                "task_title": "Journal collect",
                "task_description": f"Run {ids['collect']} for journal {journal}.",
                "workflow_id": ids["collect"],
                "agent_id": BROOK,
                "cron_expr": "15 * * * *",
                "trigger_lineages": [],
                "vars": {"journal": journal},
            },
            granting,
        )

    # The owner's agent revised the dashboard later; the revision is the live head.
    await write_deliverable_source(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=legacy.actor,
        content=legacy_dashboard(journal, timezone, sorted({ATLAS, BROOK}), language).encode(),
        mime_type=RICH,
        supersedes=dashboard,
        project_id=None,
        staged=None,
        transaction_participant=None,
        agent_ids=None,
    )
    return result
