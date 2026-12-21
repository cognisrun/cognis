"""Opt-in Rich math. Only verified renderer output bypasses prose escaping."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import secrets
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

type Formula = tuple[str, bool]
COMMAND_NAMES = (
    r"frac sqrt int sum prod lim infty pi alpha beta gamma delta theta lambda mu sigma "
    r"omega phi rho Delta Sigma Omega pm mp times div cdot le ge leq geq neq approx "
    r"sin cos tan log ln exp to rightarrow partial nabla mathrm mathbb text "
    r"begin end , ; ! : \ "
)
COMMANDS = frozenset(COMMAND_NAMES.split())
SKIP = re.compile(
    r"^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^ {0,3}\1[ \t]*$|\Z)"
    r"|^(?: {4}|\t|\[[^\n]*\]:)[^\n]*|(`+)[^\n]*?\2|<[^>\n]*>"
    r"|\]\((?:[^()\n]|\([^()\n]*\))*\)|\\\\|\\[([]|^\$\$$",
    re.M,
)


def tokens(text: str) -> list[tuple[int, int, Formula]]:
    """Scan literal text before Markdown consumes delimiter escapes."""
    found = []
    pos = 0
    while m := SKIP.search(text, pos):
        pos = m.end()
        if m[0] not in (r"\(", r"\[", "$$"):
            continue
        display = m[0] != r"\("
        end = text.find({r"\(": r"\)", r"\[": r"\]", "$$": "$$"}[m[0]], pos)
        if end < 0 or end - pos > 514:
            raise ValueError("Missing or oversized math expression")
        raw = text[pos:end]
        pos = end + 2
        if display:
            if not (
                (not m.start() or text[m.start() - 1] == "\n")
                and raw.startswith("\n")
                and raw.endswith("\n")
                and (pos == len(text) or text[pos] == "\n")
            ):
                raise ValueError("Put display delimiters on separate lines")
            raw = raw[1:-1]
        elif "\n" in raw:
            raise ValueError("Inline math cannot span lines")
        if (
            not raw.strip()
            or len(raw) > 512
            or not re.fullmatch(r"[a-zA-Z0-9+*/.,:;=!?(){}\[\]^_ |\\&'\n-]+", raw)
        ):
            raise ValueError("Invalid math characters or length")
        depth = 0
        for char in raw:
            depth += (char == "{") - (char == "}")
            if not 0 <= depth <= 16:
                raise ValueError("Invalid math nesting")
        if depth:
            raise ValueError("Unbalanced math braces")
        for command in re.finditer(r"\\([A-Za-z]+|[\s\S]|\Z)", raw):
            if command[1] not in COMMANDS or (
                command[1] in {"begin", "end"}
                and not raw.startswith(("{pmatrix}", "{bmatrix}", "{matrix}"), command.end())
            ):
                raise ValueError("Unsupported math command")
        found.append((m.start(), pos, (raw, display)))
        if len(found) > 32:
            raise ValueError("At most 32 expressions")
    return found


def formulas(payload: dict[str, Any]) -> dict[Formula, str]:
    """Collect expressions in document order with paths, including solution prose."""
    from cognis.models.deliverable import RichPayloadValidationError

    result: dict[Formula, str] = {}
    count = 0

    def reject(path: str, reason: str) -> None:
        raise RichPayloadValidationError(
            reason="invalid_math", path=path, expected=reason, received=None
        )

    def collect(text: str, path: str, inline: bool = False) -> None:
        nonlocal count
        try:
            entries = tokens(text)
        except ValueError as exc:
            reject(path, str(exc))
            return
        for _, _, key in entries:
            if inline and key[1]:
                reject(path, "Use only inline math in options")
            count += 1
            if count > 32:
                reject(path, "At most 32 expressions per document")
            result.setdefault(key, path)

    def walk(block: dict[str, Any], path: str) -> None:
        if "math" in block and not isinstance(block["math"], bool):
            reject(path + ".math", "Use a boolean")
        if block.get("math"):
            if block.get("type") == "markdown" and isinstance(block.get("content"), str):
                collect(block["content"], path + ".content")
            elif block.get("type") == "quiz":
                for i, question in enumerate(block["questions"]):
                    base = f"{path}.questions[{i}]"
                    collect(question["prompt"], base + ".prompt")
                    for j, option in enumerate(question.get("options", [])):
                        collect(option["label"], f"{base}.options[{j}].label", True)
                    solution = question.get("solution", {})
                    collect(solution.get("explanation", ""), base + ".solution.explanation")
                    for answer in solution.get("answer", []) if question["kind"] == "short" else []:
                        if r"\(" in answer or r"\[" in answer or "$$" in answer:
                            reject(base + ".solution.answer", "Use plain answers")
            else:
                reject(path, "Math requires literal Markdown content or a quiz")
        for name in ("blocks", "children", "pages", "items"):
            children = block.get(name)
            if isinstance(children, list):
                for i, item in enumerate(children):
                    if isinstance(item, dict):
                        walk(item, f"{path}.{name}[{i}]")

    walk(payload, "$")
    return result


class MathWorkerError(RuntimeError):
    """Content-free worker failure."""

    def __init__(self, exit_code: int | None) -> None:
        super().__init__("Math renderer unavailable; check bundled assets")
        self.exit_code = exit_code


async def typeset(keys: dict[Formula, str]) -> dict[Formula, str]:
    """Run a single isolated batch. Always reap the worker on cancellation."""
    if not keys:
        return {}
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(Path(__file__).with_name("math_worker.py")),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={},
    )
    try:
        async with asyncio.timeout(4):
            output, _ = await proc.communicate(json.dumps(list(keys)).encode())
    except TimeoutError as exc:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise MathWorkerError(proc.returncode) from exc
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode or len(output) > 4 << 20:
        raise MathWorkerError(proc.returncode)
    try:
        return {k: v for k, v in zip(keys, json.loads(output), strict=True) if isinstance(v, str)}
    except (ValueError, TypeError) as exc:
        raise MathWorkerError(proc.returncode) from exc


@dataclass(frozen=True)
class MathPage:
    """Verified output scoped to one publication, never deserialized from a block."""

    markup: dict[Formula, str]
    css: str

    def prose(
        self, text: str, language: str | None, render: Callable[[str], str] = html.escape
    ) -> str:
        """Insert generated math only into text, after normal prose sanitization."""
        message = "Vzorec není dostupný" if language == "cs" else "Formula unavailable"
        try:
            entries = tokens(text)
        except ValueError:
            return f"{message}: {html.escape(text)}"
        if not entries:
            return render(text)
        prefix = "COGNISMATH" + secrets.token_hex(16)
        parts: list[str] = []
        replacements = {}
        cursor = 0
        for i, (start, end, key) in enumerate(entries):
            marker = f"{prefix}X{i}Z"
            parts.extend((text[cursor:start], marker))
            replacements[marker] = self.markup.get(key) or f"{message}: {html.escape(key[0])}"
            cursor = end
        parts.append(text[cursor:])
        output = render("".join(parts))
        return re.sub(
            rf"<[^>]*>|{prefix}X\d+Z",
            lambda m: replacements.get(m[0], m[0]),
            output,
        )


EMPTY = MathPage({}, "")


async def prepare(row: Any) -> MathPage:
    """Typeset before synchronous assembly. Missing assets leave visible text."""
    from cognis.rendering.math_worker import assets

    try:
        keys = formulas(getattr(row, "rich_payload", None) or {})
        if not keys:
            return EMPTY
        rendered = await typeset(keys)
        _, css = await asyncio.to_thread(assets)
        return MathPage(
            rendered,
            css + ".katex{display:inline-block;white-space:nowrap}"
            "@media print{.katex-mathml{display:none!important}}",
        )
    except (RuntimeError, ValueError, TimeoutError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "Rich math fallback operation=prepare exit_code=%s error=%s",
            exc.exit_code if isinstance(exc, MathWorkerError) else None,
            type(exc).__name__,
        )
        return EMPTY
