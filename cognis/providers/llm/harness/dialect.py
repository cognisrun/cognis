"""Tool names and arguments a harness's model knows (spec 17, "Tool dialect").

Claude models are trained on Claude Code's own tool names. The dialect gives the
matching Cognis tools those names, in definitions, history and calls. The agent loop,
Intaris and the UI only see Cognis names.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from cognis import json_codec as json
from cognis.logging import get_logger
from cognis.providers.llm.harness_contracts import HarnessKind, HarnessTool

logger = get_logger(__name__)

# Cognis name -> name of the harness.
_CLAUDE_CODE_TOOLS = {
    "bash": "Bash",
    "read": "Read",
    "edit": "Edit",
    "write": "Write",
    "glob": "Glob",
    "grep": "Grep",
}
# Per Cognis tool: Cognis argument -> argument of the harness. Arguments that are not
# listed have the same name, or exist only in Cognis and keep it.
_CLAUDE_CODE_ARGUMENTS = {
    "grep": {
        "include": "glob",
        "case_insensitive": "-i",
        "context_lines": "-C",
        "file_type": "type",
        "max_results": "head_limit",
    },
}


class ToolNameCollision(ValueError):  # noqa: N818 - named after the spec's error
    """Two offered tools would have the same name in the harness."""


@dataclass(frozen=True, slots=True)
class ToolDialect:
    """Translate tools between Cognis and one harness, in both directions."""

    tools: Mapping[str, str] = field(default_factory=dict)
    arguments: Mapping[str, Mapping[str, str]] = field(default_factory=dict)

    @classmethod
    def of(cls, harness: HarnessKind) -> ToolDialect:
        """Return the dialect of a harness; Codex uses the Cognis names."""
        if harness is HarnessKind.CLAUDE_CODE:
            return cls(_CLAUDE_CODE_TOOLS, _CLAUDE_CODE_ARGUMENTS)
        return cls()

    def definitions(self, schemas: Sequence[Mapping[str, Any]]) -> list[HarnessTool]:
        """Return the exposed function schemas as the harness offers them."""
        offered: dict[str, HarnessTool] = {}
        for schema in schemas:
            function = schema["function"]
            name = function["name"]
            tool = HarnessTool(
                name=self.tools.get(name, name),
                description=function.get("description") or "",
                input_schema=self._schema(name, function.get("parameters")),
            )
            if tool.name in offered:
                raise ToolNameCollision(
                    f"Tool {name!r} has the name of another tool in this harness: {tool.name!r}"
                )
            offered[tool.name] = tool
        return list(offered.values())

    def call(self, name: str, arguments: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        """Translate a recorded Cognis call for the harness."""
        renamed = self.arguments.get(name, {})
        return self.tools.get(name, name), {
            renamed.get(key, key): value for key, value in arguments.items()
        }

    def _schema(self, name: str, parameters: Any) -> dict[str, Any]:
        schema = dict(parameters or {"type": "object", "properties": {}})
        renamed = self.arguments.get(name)
        if renamed:
            schema["properties"] = {
                renamed.get(key, key): value
                for key, value in (schema.get("properties") or {}).items()
            }
            if "required" in schema:
                schema["required"] = [renamed.get(key, key) for key in schema["required"]]
        return schema


class ToolCallStream:
    """Translate the tool calls of one streamed answer back to Cognis.

    Only tools the caller ``offered`` under their Cognis names come back renamed: a
    caller that offers its own ``Read`` gets ``Read``. Arguments pass unchanged while
    they stream when a tool's argument names match. The arguments of the other tools
    are held back until they are complete and can be translated; their pieces still
    pass on, with empty arguments, so the stream's idle watchdog sees the call progress.
    """

    def __init__(self, dialect: ToolDialect, offered: Iterable[str]) -> None:
        offered = set(offered)
        self._names = {theirs: ours for ours, theirs in dialect.tools.items() if ours in offered}
        self._arguments = {
            ours: {theirs: key for key, theirs in renamed.items()}
            for ours, renamed in dialect.arguments.items()
            if ours in offered
        }
        # By index: the Cognis name of a held call, and its argument pieces.
        self._held: dict[int, tuple[str, list[str]]] = {}

    def feed(self, deltas: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Return the deltas to pass on now."""
        passed = []
        for delta in deltas:
            index = int(delta.get("index") or 0)
            function: dict[str, Any] = dict(delta.get("function") or {})
            if name := function.get("name"):
                function["name"] = self._names.get(name, name)
                if function["name"] in self._arguments:
                    self._held[index] = (function["name"], [])
            if index in self._held:
                self._held[index][1].append(function.get("arguments") or "")
                function["arguments"] = ""
            passed.append({**delta, "function": function})
        return passed

    def finish(self) -> list[dict[str, Any]]:
        """Return the held arguments, translated, when the answer is complete."""
        deltas = []
        for index, (name, parts) in self._held.items():
            text = "".join(parts)
            try:
                arguments = json.loads(text)
            except ValueError:
                arguments = None
            # Broken arguments pass as they are: the agent loop reports them to the model.
            if isinstance(arguments, dict):
                text = json.dumps(_translated(name, arguments, self._arguments[name]))
            deltas.append({"index": index, "function": {"arguments": text}})
        self._held.clear()
        return deltas


def _translated(
    tool: str, arguments: Mapping[str, Any], renamed: Mapping[str, str]
) -> dict[str, Any]:
    """Return the arguments under Cognis names.

    The model may also use the Cognis name of an argument it was offered under the
    harness's name. The offered name wins, whatever the order.
    """

    twice = {ours for theirs, ours in renamed.items() if theirs in arguments and ours in arguments}
    if any(
        arguments[ours] != arguments[theirs] for theirs, ours in renamed.items() if ours in twice
    ):
        logger.warning(
            "harness tool call gave one argument two values; the offered name wins",
            extra={"extra_data": {"tool": tool, "arguments": sorted(twice)}},
        )
    return {renamed.get(key, key): value for key, value in arguments.items() if key not in twice}
