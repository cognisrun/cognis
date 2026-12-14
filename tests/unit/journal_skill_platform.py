"""In-memory Cognis platform for running the journal skill's tool programs.

The nested workflow, schedule and document tools are stand-ins with the result
shapes of the real builtins; workflows go through the real workflow validation
and digest, so what the tools store is what Cognis would accept.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from cognis.core.management import validate_workflow_definition
from cognis.core.workflow_management import workflow_definition_digest
from cognis.tools.skill_tool_file import derive_program_tool_specs
from tests.unit.journal_skill_support import (
    SKILL_DIR,
    JournalStore,
    ProgramRun,
    ToolExecutionError,
    data_sql_tool,
    run_program,
    skill_text,
    tool_value,
)

GMAIL = "mcp:mcp_0000000000aa:search_gmail_messages"
CATALOG = [
    {"tool_id": f"builtin:{name}", "name": name, "alias": name}
    for name in (
        "data_sql",
        "get_workflow",
        "update_workflow",
        "manage_schedules",
        "artifact_write",
        "artifact_get_content",
    )
] + [
    {
        "tool_id": GMAIL,
        "name": "mcp_googleworkspace__search_gmail_messages",
        "alias": "mcp_googleworkspace__search_gmail_messages",
    }
]


def declared_assets(tool: str) -> list[str]:
    """The assets a tool file's header declares, read by Cognis's own tool-file parser."""
    files = {
        str(path.relative_to(SKILL_DIR)): path.read_bytes()
        for path in SKILL_DIR.rglob("*")
        if path.is_file()
    }
    spec = next(item for item in derive_program_tool_specs(files) if item.name == tool)
    return list(spec.recipe.program.assets)


def failure(message: str, **fields: Any) -> ToolExecutionError:
    return ToolExecutionError(
        {"text": json.dumps({"error": message, **fields}), "outcome_certainty": "known"}
    )


class Platform:
    """In-memory workflows, schedules and documents of one user."""

    def __init__(self, tmp_path: Path, stores: dict[str, JournalStore], actor: str) -> None:
        self.stores = stores
        self.workflows: dict[str, dict[str, Any]] = {}
        self.schedules: dict[str, dict[str, Any]] = {}
        self.documents: dict[str, list[dict[str, Any]]] = {}
        self.mutations: list[str] = []
        self.tools = {
            "builtin:data_sql": data_sql_tool(stores, actor=actor, workdir=tmp_path),
            "builtin:get_workflow": self.get_workflow,
            "builtin:update_workflow": self.update_workflow,
            "builtin:manage_schedules": self.manage_schedules,
            "builtin:artifact_write": self.artifact_write,
            "builtin:artifact_get_content": self.artifact_get_content,
        }

    def install_collect(self, journal: str, store: JournalStore) -> str:
        """The journal's collect workflow, as the Journal package installs it."""
        workflow_id = f"journal-collect-{journal[4:16]}"
        definition = json.loads(skill_text("workflows/journal-collect.json"))
        program = definition["steps"][0]["program"]
        program["code"] = skill_text("programs/collect.py")
        tools = store.query("SELECT DISTINCT tool FROM j.checks WHERE enabled ORDER BY tool")
        program["tools"] = ["builtin:data_sql", *[row["tool"] for row in tools]]
        self.workflows[workflow_id] = validate_workflow_definition(
            {**definition, "workflow_id": workflow_id}
        )
        store.sql(
            "INSERT INTO j.meta VALUES ('collect_workflow', $id)",
            {"id": workflow_id},
            actor="riker",
            commit="package: settings",
        )
        return workflow_id

    async def get_workflow(self, workflow_id: str) -> Any:
        if workflow_id not in self.workflows:
            raise failure("Workflow not found.")
        definition = copy.deepcopy(self.workflows[workflow_id])
        return tool_value(
            {**definition, "definition_digest": workflow_definition_digest(definition)}
        )

    async def update_workflow(self, workflow_id: str, **changes: Any) -> Any:
        current = copy.deepcopy(self.workflows[workflow_id])
        expected = changes.pop("expected_digest", None)
        if expected is not None and expected != workflow_definition_digest(current):
            raise failure("Workflow changed since it was read.", code="workflow_changed")
        for patch in changes.pop("step_patches", []):
            step = next(item for item in current["steps"] if item["name"] == patch["name"])
            step.update(patch["set"])
        current.update(changes)
        self.workflows[workflow_id] = validate_workflow_definition(current)
        self.mutations.append(f"update_workflow {workflow_id}")
        return tool_value({"status": "updated"})

    async def manage_schedules(self, action: str, **arguments: Any) -> Any:
        # Checks only read schedules.
        assert action == "list"
        if not self.schedules:
            return tool_value(None, text="No schedules found.")
        return tool_value(copy.deepcopy(list(self.schedules.values())))

    async def artifact_write(self, **arguments: Any) -> Any:
        if "supersedes" in arguments:
            lineage = next(
                key
                for key, revisions in self.documents.items()
                if revisions[-1]["artifact_id"] == arguments["supersedes"]
            )
            revision = {**self.documents[lineage][-1], "content": arguments["content"]}
        else:
            lineage = f"art_{len(self.documents) + 0xD000:032x}"
            revision = {"content": arguments["content"], "mime_type": arguments["mime_type"]}
            self.documents[lineage] = []
        revision["artifact_id"] = f"{lineage[:-4]}{len(self.documents[lineage]):04x}"
        self.documents[lineage].append(revision)
        self.mutations.append(f"write {lineage}")
        return tool_value({"status": "saved", "artifact_id": revision["artifact_id"]})

    async def artifact_get_content(self, artifact_id: str, latest: bool) -> Any:
        assert latest is True
        lineage = next(
            key
            for key, revisions in self.documents.items()
            if any(item["artifact_id"] == artifact_id for item in revisions)
        )
        head = self.documents[lineage][-1]
        return tool_value({"artifact_id": head["artifact_id"], "content": head["content"]})

    async def run(self, tool: str, inputs: dict[str, Any]) -> ProgramRun:
        """Run one tool file with the assets its header declares, as dispatch supplies them."""
        return await run_program(
            f"tools/{tool}.cognis.py",
            {**inputs, "_assets": {name: skill_text(name) for name in declared_assets(tool)}},
            self.tools,
            CATALOG,
        )
