"""Rich math. Only verified renderer output bypasses prose escaping.

Markdown blocks typeset formulas by default (``math`` omitted), leniently: a
formula that cannot be typeset stays visible as its source. ``math: true``
opts into strict authoring validation and ``math: false`` turns math off.
Only writes validate (``validate``); reading and exporting a stored document
collects its formulas without raising (``formulas``).
The scanner mirrors ``ui/src/lib/components/rich/math.ts``; both share
``tests/fixtures/rich_math.json``.
"""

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
from typing import Any, Literal

type Formula = tuple[str, bool]
MAX_FORMULAS = 128
MAX_LENGTH = 512
BATCH_SIZE = 32
UNCLOSED = "Missing closing delimiter"
COMMAND_NAMES = (
    r"frac sqrt int sum prod lim infty pi alpha beta gamma delta theta lambda mu sigma "
    r"omega phi rho Delta Sigma Omega pm mp times div cdot le ge leq geq neq approx "
    r"sin cos tan log ln exp to rightarrow partial nabla mathrm mathbb text "
    r"left right dots ldots cdots in notin cup cap emptyset subset subseteq "
    r"Rightarrow Leftrightarrow implies iff overline quad qquad circ angle perp "
    r"parallel lt gt begin end , ; ! : { } | \ "
)
COMMANDS = frozenset(COMMAND_NAMES.split())
# A code span may continue on the next line of its paragraph, never past a blank line.
# Every alternative stops at the next ``<``, ``(`` or line end, so one scan stays linear;
# ``(?=(…))\1`` takes a fence opener whole, as in the TS scanner, which has no possessive form.
SKIP = re.compile(
    r"^ {0,3}(?=(`{3,}|~{3,}))\1[^\n]*\n[\s\S]*?(?:^ {0,3}\1[ \t]*$|\Z)"
    r"|^(?: {4}|\t|\[[^\n]*\]:)[^\n]*"
    r"|(?<!`)(`+)(?!`)(?:[^\n]|\n(?![ \t]*$))*?(?<!`)\2(?!`)|<[^<>\n]*>"
    r"|\]\((?:[^()\n]|\([^()\n]*\))*\)|\\\\|\\\$|\\[([]|\$\$|\$",
    re.M,
)
CLOSERS = {r"\(": r"\)", r"\[": r"\]", "$$": "$$"}
# A ``$`` right after a backslash never closes inline math, even after ``\\``.
UNESCAPED_DOLLAR = re.compile(r"(?<!\\)\$")
ALLOWED = re.compile(r"[a-zA-Z0-9+*/.,:;=!?(){}\[\]^_ |\\&'<>\n-]+")


@dataclass(frozen=True)
class Token:
    """One delimited candidate: a formula (valid or not) or an escaped dollar."""

    start: int
    end: int
    tex: str
    display: bool
    error: str | None = None
    kind: Literal["math", "escape"] = "math"

    @property
    def key(self) -> Formula:
        """Typesetting identity of a formula."""
        return (self.tex, self.display)


def check(tex: str) -> str | None:
    """Why an expression is not admitted, or None."""
    if not tex.strip() or len(tex) > MAX_LENGTH or not ALLOWED.fullmatch(tex):
        return "Invalid math characters or length"
    depth = 0
    escaped = False
    for char in tex:
        if escaped:
            escaped = False
            continue
        escaped = char == "\\"
        depth += (char == "{") - (char == "}")
        if not 0 <= depth <= 16:
            return "Invalid math nesting"
    if depth:
        return "Unbalanced math braces"
    for command in re.finditer(r"\\([A-Za-z]+|[\s\S]|\Z)", tex):
        if command[1] not in COMMANDS or (
            command[1] in {"begin", "end"}
            and not tex.startswith(("{pmatrix}", "{bmatrix}", "{matrix}"), command.end())
        ):
            return "Unsupported math command"
    return None


class _Next:
    """First position of each needle at or after a non-decreasing position.

    A scan only moves forward, so a cached hit at or after ``pos`` is still the
    first one and every needle is searched across the text once.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.found: dict[str | re.Pattern[str], int] = {}

    def __call__(self, needle: str | re.Pattern[str], pos: int) -> int:
        at = self.found.get(needle)
        if at is None or 0 <= at < pos:
            if isinstance(needle, str):
                at = self.text.find(needle, pos)
            else:
                match = needle.search(self.text, pos)
                at = match.start() if match else -1
            self.found[needle] = at
        return at


def _closing_dollar(text: str, pos: int, following: _Next) -> int:
    """Pandoc rule: the closing ``$`` follows a non-space and precedes no digit.

    Only the next ``$`` not preceded by a backslash can close, because math never
    contains one; a ``$`` right at ``pos`` (``$$``) never does. The caller still
    checks that it lies on the same line and before any code span.
    """
    at = following(UNESCAPED_DOLLAR, pos)
    if at <= pos or text[at - 1].isspace() or "0" <= text[at + 1 : at + 2] <= "9":
        return -1
    return at


def scan(text: str) -> list[Token]:
    """Scan literal text before Markdown consumes delimiter escapes.

    Code, HTML tags and link targets are skipped. ``$…$`` follows Pandoc's
    rules, so amounts such as "$5 and $10" stay text. An unclosed delimiter
    yields an ``UNCLOSED`` token that renderers leave as written.
    """
    found: list[Token] = []
    count = 0
    pos = 0
    following = _Next(text)
    while m := SKIP.search(text, pos):
        pos = m.end()
        mark = m[0]
        if mark == r"\$":
            found.append(Token(m.start(), pos, "$", False, kind="escape"))
            continue
        if mark not in (r"\(", r"\[", "$$", "$"):
            continue
        if mark == "$":
            if pos >= len(text) or text[pos].isspace():
                continue
            end = _closing_dollar(text, pos, following)
            if end < 0 or any(0 <= following(stop, pos) < end for stop in ("\n", "`")):
                continue
            closer = 1
        else:
            end = following(CLOSERS[mark], pos)
            closer = 2
            if end < 0:
                found.append(Token(m.start(), pos, "", mark != r"\(", UNCLOSED))
                continue
        display = mark in (r"\[", "$$")
        raw = text[pos:end]
        pos = end + closer
        tex = raw.strip() if display else raw
        error = "Inline math cannot span lines" if not display and "\n" in raw else check(tex)
        count += 1
        if error is None and count > MAX_FORMULAS:
            error = f"At most {MAX_FORMULAS} expressions"
        found.append(Token(m.start(), pos, tex, display, error))
    return found


def tokens(text: str) -> list[tuple[int, int, Formula]]:
    """Strict formulas of one text; any invalid or unclosed candidate raises."""
    result = []
    for token in scan(text):
        if token.kind != "math":
            continue
        if token.error:
            raise ValueError(token.error)
        result.append((token.start, token.end, token.key))
    return result


def has_math(text: str) -> bool:
    """Whether text contains any formula candidate, valid or not."""
    return any(token.kind == "math" for token in scan(text))


type _Entries = list[tuple[Formula, str]]


def _collect(payload: dict[str, Any], *, validating: bool) -> tuple[_Entries, _Entries]:
    """Strict (``math: true``) and automatic formula occurrences in document order.

    When ``validating``, the first invalid strict candidate raises; otherwise it is
    skipped, so a stored document always renders.
    """
    from cognis.models.deliverable import RichPayloadValidationError

    strict: _Entries = []
    automatic: _Entries = []

    def reject(path: str, reason: str) -> None:
        if validating:
            raise RichPayloadValidationError(
                reason="invalid_math", path=path, expected=reason, received=None
            )

    def collect(text: Any, path: str, inline: bool = False) -> None:
        if not isinstance(text, str):
            return
        for token in scan(text):
            if token.kind != "math":
                continue
            if token.error or (inline and token.display):
                reject(path, token.error or "Use only inline math in options")
                continue
            strict.append((token.key, path))
            if len(strict) > MAX_FORMULAS:
                reject(path, f"At most {MAX_FORMULAS} expressions per document")

    def walk(block: dict[str, Any], path: str) -> None:
        if "math" in block and not isinstance(block["math"], bool):
            reject(path + ".math", "Use a boolean")
        if block.get("math") is True:
            if block.get("type") == "markdown" and isinstance(block.get("content"), str):
                collect(block["content"], path + ".content")
            elif block.get("type") == "quiz":
                for i, question in enumerate(block.get("questions") or []):
                    base = f"{path}.questions[{i}]"
                    collect(question.get("prompt"), base + ".prompt")
                    for j, option in enumerate(question.get("options") or []):
                        collect(option.get("label"), f"{base}.options[{j}].label", True)
                    solution = question.get("solution") or {}
                    collect(solution.get("explanation"), base + ".solution.explanation")
                    short = question.get("kind") == "short"
                    answers = (solution.get("answer") or []) if short else []
                    if validating and any(has_math(answer) for answer in answers):
                        reject(base + ".solution.answer", "Use plain answers")
            else:
                reject(path, "Math requires literal Markdown content or a quiz")
        elif (
            "math" not in block
            and block.get("type") == "markdown"
            and isinstance(block.get("content"), str)
        ):
            automatic.extend(
                (token.key, path + ".content")
                for token in scan(block["content"])
                if token.kind == "math" and token.error is None
            )
        for name in ("blocks", "children", "pages", "items"):
            children = block.get(name)
            if isinstance(children, list):
                for i, item in enumerate(children):
                    if isinstance(item, dict):
                        walk(item, f"{path}.{name}[{i}]")

    walk(payload, "$")
    return strict, automatic


def validate(payload: dict[str, Any]) -> dict[Formula, str]:
    """Write-time check: raise on invalid ``math: true`` content; return its formulas.

    Only strict formulas count toward the ``MAX_FORMULAS`` limit, so automatic
    math elsewhere in the document never rejects it.
    """
    strict, _ = _collect(payload, validating=True)
    result: dict[Formula, str] = {}
    for key, path in strict:
        result.setdefault(key, path)
    return result


def formulas(payload: dict[str, Any]) -> dict[Formula, str]:
    """Formulas a stored document shows, with paths; never raises on its math.

    Strict formulas come first; automatic ones fill the rest of ``MAX_FORMULAS``
    occurrences and any further ones stay text.
    """
    strict, automatic = _collect(payload, validating=False)
    result: dict[Formula, str] = {}
    for key, path in (strict + automatic)[:MAX_FORMULAS]:
        result.setdefault(key, path)
    return result


def row_formulas(row: Any) -> dict[Formula, str]:
    """Formulas a rendered deliverable shows: its Rich blocks or its Markdown text."""
    payload = getattr(row, "rich_payload", None)
    if isinstance(payload, dict):
        return formulas(payload)
    if str(getattr(row, "format", "") or "markdown").lower() == "markdown":
        content = str(getattr(row, "content", "") or "")
        return formulas({"blocks": [{"type": "markdown", "content": content}]})
    return {}


class MathWorkerError(RuntimeError):
    """Content-free worker failure."""

    def __init__(self, exit_code: int | None) -> None:
        super().__init__("Math renderer unavailable; check bundled assets")
        self.exit_code = exit_code


async def _typeset_batch(keys: list[Formula]) -> dict[Formula, str]:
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
            output, _ = await proc.communicate(json.dumps(keys).encode())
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


async def typeset(keys: dict[Formula, str]) -> dict[Formula, str]:
    """Typeset in isolated worker batches of at most ``BATCH_SIZE`` expressions."""
    ordered = list(keys)
    result: dict[Formula, str] = {}
    for start in range(0, len(ordered), BATCH_SIZE):
        result.update(await _typeset_batch(ordered[start : start + BATCH_SIZE]))
    return result


@dataclass(frozen=True)
class MathPage:
    """Verified output scoped to one publication, never deserialized from a block."""

    markup: dict[Formula, str]
    css: str

    def prose(
        self, text: str, language: str | None, render: Callable[[str], str] = html.escape
    ) -> str:
        """Insert generated math only into text, after normal prose sanitization.

        A formula without verified markup is shown as its escaped source.
        """
        entries = [token for token in scan(text) if token.error != UNCLOSED]
        if not entries:
            return render(text)
        title = "Vzorec se nepodařilo vysázet" if language == "cs" else "Formula not typeset"
        prefix = "COGNISMATH" + secrets.token_hex(16)
        parts: list[str] = []
        replacements = {}
        # Inside a tag or code, a marker becomes the text it stands for: "$" or the source.
        plain = {}
        cursor = 0
        for i, token in enumerate(entries):
            marker = f"{prefix}X{i}Z"
            parts.extend((text[cursor : token.start], marker))
            source = html.escape(text[token.start : token.end])
            plain[marker] = "$" if token.kind == "escape" else source
            markup = self.markup.get(token.key) if token.error is None else None
            if token.kind == "escape":
                replacements[marker] = "$"
            elif markup:
                kind = "math-display" if token.display else "math-inline"
                focus = ' tabindex="0"' if token.display else ""
                replacements[marker] = (
                    f'<span class="{kind}" data-math-source="{source}"{focus}>{markup}</span>'
                )
            else:
                replacements[marker] = (
                    f'<code class="math-source" data-math-source="{source}" '
                    f'title="{title}">{source}</code>'
                )
            cursor = token.end
        parts.append(text[cursor:])
        output = render("".join(parts))
        markers = re.compile(rf"{prefix}X\d+Z")

        def restore(match: re.Match[str]) -> str:
            if match[0] in replacements:
                return replacements[match[0]]
            return markers.sub(lambda m: plain.get(m[0], m[0]), match[0])

        return re.sub(
            rf"<(pre|code)\b[^>]*>[\s\S]*?</\1>|<[^>]*>|{markers.pattern}",
            restore,
            output,
        )


EMPTY = MathPage({}, "")
STYLES = (
    ".math-inline,.math-display{max-width:100%;overflow-x:auto;overflow-y:hidden;"
    "vertical-align:middle}"
    ".math-inline{display:inline-block}.math-display{display:block}"
    ".math-inline>.katex{white-space:nowrap}"
    ".math-source{white-space:pre-wrap}"
    # The PDF engine has no inline-flex: KaTeX's zero-width overlay (\neq, \not) uses inline-block.
    "@media print{.katex .katex-vbox,.katex .katex-thinbox{display:inline-block}"
    ".katex-mathml{display:none!important}"
    ".math-inline,.math-display{overflow:visible}}"
)


async def prepare(row: Any) -> MathPage:
    """Typeset before synchronous assembly. Missing assets leave visible source."""
    from cognis.rendering.math_worker import assets

    try:
        keys = row_formulas(row)
        if not keys:
            return EMPTY
        rendered = await typeset(keys)
        _, css = await asyncio.to_thread(assets)
        return MathPage(rendered, css + STYLES)
    except (RuntimeError, ValueError, TimeoutError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "Rich math fallback operation=prepare exit_code=%s error=%s",
            exc.exit_code if isinstance(exc, MathWorkerError) else None,
            type(exc).__name__,
        )
        return EMPTY
