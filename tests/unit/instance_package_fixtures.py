"""Synthetic instance package releases, packed with the B1/B2 deterministic packer.

``notes_release`` writes a small package directory (one skill, one workflow, one
schedule) and packs it like ``cognis-package pack`` does. ``hosts`` gives the
skill a program tool with those network hosts, which makes the release
executable; without hosts the release is not executable. ``skill=False`` leaves
the skill out; ``config_actions`` adds a Rich document whose actions come from
the setup's config through a patch path the validator reads literally. ``tools``
names the program tools that ``hosts`` gives the skill; their code differs per
release. ``uses`` makes those program tools side-effecting callers of the given
tool IDs. ``skills`` lists the skill local IDs in manifest order. ``tool_step`` adds a
``tool_call`` step to the workflow. ``ledger`` adds a DuckDB data document (``notes``
table, version row ``1`` in ``meta``) whose ``maintain`` adds a ``tag`` column and a view,
first among the resources. ``settings`` adds settings rows
written to the document that expression names, and ``grant`` an agent's access to it; both
add a ``target`` document choice to the config. ``config`` adds config properties,
``match`` sets the schedule's, ``triggers`` its ``trigger_lineages``, ``schedule_vars`` and
``extra_vars`` its vars and ``schedule_workflow`` its workflow; ``workflow_id`` replaces the
workflow's ID. ``rich`` adds members to the template of the ``config_actions`` document, ``blocks``
adds blocks after its first and ``patches`` adds patches to it. ``resources`` adds
resources before the others. ``languages`` gives the package ``locales/`` catalogs (the first is
the default); the Rich document of ``config_actions`` titles itself with ``${t:heading}``.
``readmes`` adds ``README.<tag>.md`` files. ``legacy_labels`` gives that document a
Cognis 0.24 per-resource ``labels`` file instead of catalogs, in that language (a literal
or an expression). ``images`` ships ``images/<file>`` files (name to file name and bytes)
and declares them; ``app_icon`` makes the package an app whose entry is the
``config_actions`` document, with that image as its icon. ``hook_prompt`` gives the package
an agent of its own (``Reminder``) and a ``remind`` hook with that prompt, turned on for
that agent.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from PIL import Image

from cognis.core.data_sql import controller_sql
from cognis.core.packages.live import owner_actor
from cognis.packages.__main__ import _pack_dir
from tests.unit.package_env import PackageEnv

PACKAGE_ID = "local.alice.notes"
SKILL_ID = "pkg.local.alice.notes.notes"


def _write_skill(
    directory: Path,
    instructions: str,
    hosts: list[str] | None,
    tools: tuple[str, ...],
    uses: tuple[str, ...],
) -> None:
    (directory / "assets").mkdir(parents=True, exist_ok=True)
    (directory / "skill.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "name": "Notes", "instructions": instructions})
    )
    if hosts:
        network = ", ".join(json.dumps(host) for host in hosts)
        calls = (
            f"# side_effects = true\n# tools = [{', '.join(json.dumps(tool) for tool in uses)}]\n"
            if uses
            else ""
        )
        for tool in tools:
            (directory / "assets" / f"{tool}.cognis.py").write_text(
                "# /// cognis-tool\n"
                '# description = "Record a note."\n'
                f"# network = [{network}]\n"
                f"{calls}"
                "# ///\n\n"
                "def main(args):\n"
                f'    return {{"recorded": True, "note": {instructions!r}}}\n'
            )


LEDGER_SQL = [
    "CREATE TABLE meta (key VARCHAR PRIMARY KEY, value VARCHAR)",
    "CREATE TABLE notes (id INTEGER PRIMARY KEY, body VARCHAR)",
    "INSERT INTO meta VALUES ('schema_version', '1')",
]


async def own_notes(
    env: PackageEnv, owner: str, notes: list[tuple[int, str]], project_id: str | None = None
) -> str:
    """A notes document of ``owner`` with ``notes`` rows, made before any app existed."""
    values = ", ".join(f"({number}, '{body}')" for number, body in notes)
    result = await controller_sql(
        {
            "sql": [*LEDGER_SQL, f"INSERT INTO notes VALUES {values}"],
            "save_as": {"format": "duckdb"},
        },
        factory=env.factory,
        store=env.store,
        actor=owner_actor(owner),
        call_id=f"own-notes:{owner}:{project_id}:{values}",
        project_id=project_id,
    )
    assert not result.is_error, result.output
    return str(json.loads(result.output)["artifact_id"])


def _ledger_resource() -> dict[str, Any]:
    return {
        "key": "ledger",
        "kind": "duckdb_artifact",
        "title": "Notes data",
        "alias": "n",
        "create_sql": LEDGER_SQL,
        "meta": {"table": "meta", "key_column": "key", "value_column": "value"},
        "version": {"key": "schema_version", "value": "1", "message": "Unknown notes."},
        "maintain": [
            {
                "name": "tags",
                "sql": [
                    "ALTER TABLE n.notes ADD COLUMN IF NOT EXISTS tag VARCHAR",
                    "CREATE OR REPLACE VIEW n.tagged AS SELECT id, body, tag FROM notes "
                    "WHERE tag IS NOT NULL",
                ],
                "digest_row": "tags_digest",
            }
        ],
    }


def notes_release(
    root: Path,
    version: str,
    *,
    hosts: list[str] | None = None,
    instructions: str | None = None,
    package_id: str = PACKAGE_ID,
    publisher: str = "local.alice",
    skill: bool = True,
    config_actions: bool = False,
    tools: tuple[str, ...] = ("notes_record",),
    uses: tuple[str, ...] = (),
    skills: tuple[str, ...] = ("notes",),
    tool_step: bool = False,
    ledger: bool = False,
    languages: dict[str, dict[str, str]] | None = None,
    readmes: dict[str, str] | None = None,
    legacy_labels: Any = None,
    screenshots: int = 0,
    settings: Any = None,
    grant: Any = None,
    config: dict[str, Any] | None = None,
    match: list[str] | None = None,
    triggers: Any = None,
    schedule_vars: Any = None,
    schedule_profile: Any = None,
    step_profile: Any = None,
    extra_vars: Any = None,
    schedule_workflow: Any = None,
    workflow_id: Any = None,
    rich: dict[str, Any] | None = None,
    patches: list[dict[str, Any]] | None = None,
    blocks: list[dict[str, Any]] | None = None,
    resources: list[dict[str, Any]] | None = None,
    images: dict[str, tuple[str, bytes]] | None = None,
    app_icon: str | None = None,
    hook_prompt: str | None = None,
) -> bytes:
    """Pack one release of the synthetic notes package and return its bytes."""
    directory = root / f"{package_id}-{version}"
    (directory / "skills").mkdir(parents=True, exist_ok=True)
    (directory / "workflows").mkdir(exist_ok=True)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "id": package_id,
        "publisher": publisher,
        "name": "Notes",
        "version": version,
        "summary": "Example notes",
        "license": "MIT",
        "description_asset": "README.md",
        "changelog_asset": "CHANGELOG.md",
        "store": {
            "tagline": "Take a note",
            "category": "productivity",
            "icon": "media/icon.svg",
        },
        "skills": list(skills) if skill else [],
        "config_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["agent_id"],
            "properties": {
                "agent_id": {"type": "string", "title": "Agent", "x-cognis": "agent"},
            },
        },
        "resources": [
            {
                "key": "workflow.notes",
                "kind": "workflow",
                "workflow_id": workflow_id or {"$text": "notes-{{ owner_email | sha256_12 }}"},
                "definition": {"$asset": "workflows/notes.json", "as": "json"},
            },
            {
                "key": "schedule.notes",
                "kind": "schedule",
                "match": match or ["workflow_id", "agent_id"],
                "name": "Notes",
                "workflow_id": schedule_workflow or {"$eval": "res.workflow.notes.id"},
                "agent_id": {"$eval": "config.agent_id"},
                "cron_expr": "0 9 * * *",
                "timezone": "UTC",
                "vars": schedule_vars or {},
                "extra_vars": extra_vars if extra_vars is not None else {},
                "task_title": "Notes",
                "task_description": "Write the notes.",
                "trigger_lineages": triggers if triggers is not None else [],
                # A trigger asks for the schedule's precheck.
                "precheck": triggers is not None,
                "allow_silent_completion": True,
                "enabled": True,
            },
        ],
    }
    manifest["config_schema"]["properties"].update(config or {})
    if schedule_profile is not None:
        manifest["resources"][1]["agent_profile_id"] = schedule_profile
    if step_profile is not None:
        manifest["resources"][0]["overrides"] = {"/steps/0/agent_profile_id": step_profile}
    if ledger:
        manifest["resources"].insert(0, _ledger_resource())
    if settings is not None or grant is not None or triggers is not None or schedule_vars:
        manifest["config_schema"]["properties"]["target"] = {
            "type": "string",
            "title": "Notes",
            "x-cognis": "artifact",
        }
    if grant is not None:
        # Right after the data document, so the agent can read it before a schedule
        # that watches it is made.
        listed = manifest["resources"]
        listed.insert(
            next(
                (index + 1 for index, item in enumerate(listed) if item["key"] == "ledger"),
                len(listed),
            ),
            {
                "key": "grant",
                "kind": "artifact_grant",
                "artifact": grant,
                "agent_id": {"$eval": "config.agent_id"},
                "permission": "write",
            },
        )
    if settings is not None:
        manifest["resources"].append(
            {
                "key": "settings",
                "kind": "duckdb_rows",
                "artifact": settings,
                "alias": "n",
                "table": "meta",
                "key_column": "key",
                "value_column": "value",
                "rows": {"owner": {"$eval": "config.agent_id"}},
            }
        )
    if config_actions and languages is None and legacy_labels is None:
        languages = {"en": {"heading": "Notes"}}
    if languages:
        manifest["default_language"] = next(iter(languages))
        (directory / "locales").mkdir(exist_ok=True)
        for tag, texts in languages.items():
            (directory / "locales" / f"{tag}.json").write_text(json.dumps(texts))
    if config_actions:
        manifest["config_schema"]["properties"]["actions"] = {"type": "object", "title": "Actions"}
        document: dict[str, Any] = {
            "key": "document.notes",
            "kind": "rich_document",
            "template": "documents/notes.json",
            "execution_agent": {"$eval": "config.agent_id"},
            "patches": [
                {"op": "add", "path": "//actions", "value": {"$eval": "config.actions"}},
                *(patches or []),
            ],
        }
        if legacy_labels is not None:
            document |= {"labels": "documents/labels.json", "language": legacy_labels}
        manifest["resources"].append(document)
        (directory / "documents").mkdir(exist_ok=True)
        (directory / "documents" / "notes.json").write_text(
            json.dumps(
                {
                    **(rich or {}),
                    "title": "${t:heading}",
                    # Every key of the default catalog, so fallbacks show.
                    "blocks": [
                        {
                            "type": "markdown",
                            "content": " / ".join(
                                f"${{t:{key}}}"
                                for key in (next(iter(languages.values())) if languages else {})
                            )
                            or "${t:heading}",
                        },
                        *(blocks or []),
                    ],
                }
            )
        )
        if legacy_labels is not None:
            (directory / "documents" / "labels.json").write_text(
                json.dumps({"en": {"heading": "Notes"}, "cs": {"heading": "Poznámky"}})
            )
    manifest["resources"][:0] = resources or []
    if hook_prompt is not None:
        manifest["hooks"] = [
            {
                "name": "remind",
                "definition": {
                    "name": "Remind",
                    "trigger": "turn_completed",
                    "mode": "follow_up",
                    "prompt": hook_prompt,
                },
            }
        ]
        # A published package turns hooks on only for the agents it makes.
        manifest["config_schema"]["properties"]["executor_id"] = {
            "type": "string",
            "title": "Computer",
            "x-cognis": "executor",
        }
        manifest["resources"] += [
            {
                "key": "agent",
                "kind": "agent",
                "name": "Reminder",
                "executor": {"$eval": "config.executor_id"},
            },
            {
                "key": "hook.remind",
                "kind": "hook_assignment",
                "agent_id": {"$eval": "res.agent.id"},
                "hook": f"app:{package_id}:remind",
            },
        ]
    if images:
        (directory / "images").mkdir(exist_ok=True)
        manifest["images"] = []
        for name, (file_name, content) in images.items():
            (directory / "images" / file_name).write_bytes(content)
            manifest["images"].append({"name": name, "path": f"images/{file_name}", "alt": name})
    if app_icon is not None:
        manifest["app"] = {
            "icon": {"image": app_icon},
            "accent": "teal",
            "category": "productivity",
            "entry": "document.notes",
        }
    for tag, text in (readmes or {}).items():
        (directory / f"README.{tag}.md").write_text(text)
    if screenshots:
        (directory / "media").mkdir(exist_ok=True)
        Image.new("RGB", (8, 8)).save(directory / "media" / "screen.png")
        manifest["store"]["screenshots"] = [
            {"src": "media/screen.png", "caption": f"Screen {number}"}
            for number in range(1, screenshots + 1)
        ]
    (directory / "cognis-package.json").write_text(json.dumps(manifest))
    (directory / "README.md").write_text("Notes")
    (directory / "media").mkdir(exist_ok=True)
    (directory / "media" / "icon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><path d="M1 1L4 4"/></svg>'
    )
    (directory / "CHANGELOG.md").write_text(f"## [{version}] - 2026-12-01\n\nNotes {version}.\n")
    (directory / "workflows" / "notes.json").write_text(
        json.dumps(
            {
                "workflow_id": "notes",
                "name": "Notes",
                "interaction": {"mode": "none"},
                "steps": [
                    {
                        "name": "write",
                        "type": "run",
                        "objective": "Write the notes.",
                        "prompt": "Write today's notes.",
                        "completion": {
                            "evaluate": False,
                            "max_attempts": 1,
                            "on_exhausted": "fail",
                        },
                        "require_deliverable": False,
                    },
                    *(
                        [
                            {
                                "name": "fetch",
                                "type": "tool_call",
                                "tool_call": {
                                    "tool": "web_fetch",
                                    "args": {"url": "https://example.org"},
                                },
                            }
                        ]
                        if tool_step
                        else []
                    ),
                ],
            }
        )
    )
    if skill:
        for local_id in skills:
            _write_skill(
                directory / "skills" / local_id,
                instructions or f"Take a note ({version}).",
                hosts,
                tools,
                uses,
            )
    return _pack_dir(directory)
