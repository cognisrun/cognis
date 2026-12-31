"""Executor-native search tools: glob, grep."""

from __future__ import annotations

import asyncio
import base64
import bisect
import contextlib
import fnmatch
import itertools
import os
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from cognis import json_codec as json
from cognis.models.tool import ToolResult
from cognis.tools.executor.paths import resolve_path
from cognis.tools.registry import ToolExecutionContext

_MAX_RESULTS = 200
_MAX_LINE_LENGTH = 2000
_MAX_MATCHES = 500
# rg reports a path it cannot read on its own stderr line, ending with the OS error.
_RG_PATH_ERROR = re.compile(r"^rg: .+ \(os error \d+\)$", re.MULTILINE)
# The statistics rg --stats appends to its stdout outside --json.
_RG_STATS = re.compile(
    r"^\d+ matches\n\d+ matched lines\n\d+ files contained matches\n(\d+) files searched$.*",
    re.MULTILINE | re.DOTALL,
)
_RG_PATH = shutil.which("rg")
_FD_PATH = shutil.which("fd") or shutil.which("fdfind")


@dataclass(slots=True)
class _GrepOptions:
    case_insensitive: bool = False
    context_lines: int = 0
    output_mode: str = "content"
    max_per_file: int = 10
    single_file_target: bool = False
    file_type: str | None = None
    multiline: bool = False
    max_results: int | None = None


# File types for searches without ripgrep, with ripgrep's names and globs.
_FILE_TYPE_GLOBS: dict[str, tuple[str, ...]] = {
    name: tuple(globs.split())
    for names, globs in (
        ("c", "*.[chH] *.[chH].in *.cats"),
        (
            "cpp",
            "*.[ChH] *.[ChH].in *.[ch]pp *.[ch]pp.in *.[ch]xx *.[ch]xx.in "
            "*.cc *.cc.in *.hh *.hh.in *.inl",
        ),
        ("cs csharp", "*.cs"),
        ("css", "*.css *.scss"),
        ("dart", "*.dart"),
        ("docker", "*Dockerfile*"),
        ("elixir", "*.eex *.ex *.exs *.heex *.leex *.livemd"),
        ("go", "*.go"),
        ("haskell", "*.c2hs *.cpphs *.hs *.hsc *.lhs"),
        ("html", "*.ejs *.htm *.html"),
        ("java", "*.java *.jsp *.jspx *.properties"),
        ("js", "*.cjs *.js *.jsx *.mjs *.vue"),
        ("json", "*.json *.sarif composer.lock"),
        ("kotlin", "*.kt *.kts"),
        ("less", "*.less"),
        ("lua", "*.lua"),
        (
            "make",
            "*.mak *.mk [Gg][Nn][Uu]makefile [Gg][Nn][Uu]makefile.am "
            "[Gg][Nn][Uu]makefile.in [Mm]akefile [Mm]akefile.am [Mm]akefile.in",
        ),
        ("markdown md", "*.markdown *.md *.mdown *.mdwn *.mdx *.mkd *.mkdn"),
        ("nix", "*.nix"),
        ("objc", "*.h *.m"),
        ("perl", "*.PL *.perl *.pl *.plh *.plx *.pm *.t"),
        ("php", "*.php *.php3 *.php4 *.php5 *.php7 *.php8 *.pht *.phtml"),
        ("protobuf", "*.proto"),
        ("py python", "*.py *.pyi"),
        ("r", "*.R *.Rmd *.Rnw *.r"),
        ("ruby", "*.gemspec *.rb *.rbw .irbrc Gemfile Rakefile config.ru"),
        ("rust", "*.rs"),
        ("sass", "*.sass *.scss"),
        ("scala", "*.sbt *.scala"),
        (
            "sh",
            "*.bash *.bashrc *.csh *.cshrc *.ksh *.kshrc *.sh *.tcsh *.zsh .bash_login "
            ".bash_logout .bash_profile .bashrc .cshrc .kshrc .login .logout .profile .tcshrc "
            ".zlogin .zlogout .zprofile .zshenv .zshrc bash_login bash_logout bash_profile "
            "bashrc profile zlogin zlogout zprofile zshenv zshrc",
        ),
        ("sql", "*.psql *.sql"),
        ("swift", "*.swift"),
        (
            "tf",
            "*.auto.tfvars *.auto.tfvars.json *.terraform.lock.hcl *.terraformrc *.tf "
            "*.tf.json *.tfrc terraform.rc terraform.tfvars terraform.tfvars.json",
        ),
        ("toml", "*.toml Cargo.lock"),
        ("ts typescript", "*.cts *.mts *.ts *.tsx"),
        ("txt", "*.txt"),
        ("xml", "*.dtd *.rng *.sch *.xhtml *.xjb *.xml *.xml.dist *.xsd *.xsl *.xslt"),
        ("yaml", "*.yaml *.yml"),
        ("zig", "*.zig"),
    )
    for name in names.split()
}


_SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    "target",
    "vendor",
}

_BINARY_EXTENSIONS = {
    ".pyc",
    ".pyo",
    ".so",
    ".dylib",
    ".dll",
    ".exe",
    ".bin",
    ".o",
    ".a",
    ".class",
    ".jar",
    ".war",
    ".zip",
    ".tar",
    ".gz",
    ".bz2",
    ".xz",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".svg",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".mp3",
    ".mp4",
    ".avi",
    ".mov",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
}


async def handle_glob(arguments: dict[str, Any], context: ToolExecutionContext) -> ToolResult:
    """Find files matching a glob pattern, sorted by modification time."""
    pattern = arguments.get("pattern", "")
    search_path = arguments.get("path")

    if not pattern:
        return ToolResult(output="No pattern provided.", is_error=True)

    try:
        base = resolve_path(search_path, context=context, default_to_home=True).absolute()
    except ValueError as exc:
        return ToolResult(output=str(exc), is_error=True)
    if not base.is_dir():
        return ToolResult(output=f"Not a directory: {search_path}", is_error=True)

    pattern = str(pattern)
    if pattern.startswith("/"):
        # base can be the target of a link in the path the caller used.
        named = os.path.expandvars(os.path.expanduser(str(search_path or base)))
        roots = [f"{str(root).rstrip('/')}/" for root in (base, named)]
        root = next((root for root in roots if pattern.startswith(root)), None)
        if root is None:
            return _format_glob_results(base, [])
        pattern = f"./{pattern[len(root) :]}"
    try:
        glob = _compile_glob(pattern)
    except ValueError as exc:
        return ToolResult(output=f"Glob error: {exc}", is_error=True)

    if _FD_PATH is not None:
        fd_result = await _glob_with_fd(base, glob.regex)
        if fd_result is not None:
            return fd_result

    return await _glob_with_python(base, glob)


async def handle_grep(arguments: dict[str, Any], context: ToolExecutionContext) -> ToolResult:
    """Search file contents using regex patterns."""
    pattern = arguments.get("pattern", "")
    search_path = arguments.get("path")
    include = arguments.get("include")
    include_patterns = _normalize_include_patterns(include)
    output_mode = str(arguments.get("output_mode") or "content")
    if output_mode not in {"content", "files_with_matches", "count"}:
        return ToolResult(
            output="output_mode must be one of: content, files_with_matches, count.",
            is_error=True,
        )
    context_lines, context_error = _parse_non_negative_int(
        arguments.get("context_lines", 0), "context_lines"
    )
    if context_error:
        return ToolResult(output=context_error, is_error=True)
    raw_max_per_file = arguments.get("max_per_file")
    case_insensitive = bool(arguments.get("case_insensitive", False))
    file_type = str(arguments.get("file_type") or "").strip() or None
    multiline = bool(arguments.get("multiline", False))
    max_results: int | None = None
    if arguments.get("max_results") is not None:
        max_results, max_results_error = _parse_non_negative_int(
            arguments["max_results"], "max_results"
        )
        if max_results_error:
            return ToolResult(output=max_results_error, is_error=True)
        if max_results < 1:
            return ToolResult(output="max_results must be >= 1.", is_error=True)

    if not pattern:
        return ToolResult(output="No pattern provided.", is_error=True)

    try:
        base = resolve_path(search_path, context=context, default_to_home=True)
        is_file = base.is_file()
        is_dir = base.is_dir()
    except ValueError as exc:
        return ToolResult(output=str(exc), is_error=True)
    except OSError as exc:
        return ToolResult(output=f"Search error: {exc}", is_error=True)

    max_per_file, max_error = _parse_max_per_file(raw_max_per_file, single_file=is_file)
    if max_error:
        return ToolResult(output=max_error, is_error=True)
    options = _GrepOptions(
        case_insensitive=case_insensitive,
        context_lines=context_lines,
        output_mode=output_mode,
        max_per_file=max_per_file,
        single_file_target=is_file,
        file_type=file_type,
        multiline=multiline,
        max_results=max_results,
    )

    if is_file:
        if _RG_PATH is not None:
            rg_result = await _grep_with_rg(base.parent, str(pattern), [], options, target=base)
            if rg_result is not None:
                return _grep_result_with_trust(rg_result, options)
        return _grep_result_with_trust(
            await _grep_file_with_python(base, str(pattern), options), options
        )

    if not is_dir:
        return ToolResult(output=f"Not a directory or file: {search_path}", is_error=True)

    if _RG_PATH is not None:
        rg_result = await _grep_with_rg(base, str(pattern), include_patterns, options)
        if rg_result is not None:
            return _grep_result_with_trust(rg_result, options)

    return _grep_result_with_trust(
        await _grep_with_python(base, str(pattern), include_patterns, options), options
    )


def _grep_result_with_trust(result: ToolResult, options: _GrepOptions) -> ToolResult:
    if options.output_mode != "content" or result.is_error:
        return result
    metadata = dict(result.metadata or {})
    metadata["content_trust"] = "untrusted"
    return result.model_copy(update={"metadata": metadata})


_ANY_DIRECTORY = "(?:[^/]*/)*"
_ANY_NAME = "[^/]*"


@dataclass(frozen=True, slots=True)
class _Glob:
    """A glob as a regex for fd, and as the parts of that regex for Python.

    Python would backtrack through the regex, in a thread that nobody can stop.
    """

    regex: re.Pattern[str]
    # Regexes for runs of single characters between wildcards and group syntax.
    steps: tuple[re.Pattern[str] | str, ...]

    def matches(self, path: str) -> bool:
        """Match like ``regex.fullmatch``, with every position reached so far at once."""
        reached = {0}
        # Where each open group started, and where its finished alternatives ended.
        groups: list[tuple[set[int], set[int]]] = []
        for step in self.steps:
            if step == "(?:":
                groups.append((reached, set()))
            elif step == "|":
                start, ends = groups[-1]
                ends |= reached
                reached = start
            elif step == ")":
                reached = reached | groups.pop()[1]
            elif step == _ANY_DIRECTORY:
                first = min(reached, default=len(path))
                reached = reached | {
                    index + 1 for index in range(first, len(path)) if path[index] == "/"
                }
            elif step == _ANY_NAME:
                extended: set[int] = set()
                for position in sorted(reached):
                    if position not in extended:
                        end = path.find("/", position)
                        extended.update(range(position, (len(path) if end < 0 else end) + 1))
                reached = extended
            elif isinstance(step, re.Pattern):
                found = (step.match(path, position) for position in reached)
                reached = {match.end() for match in found if match}
        return len(path) in reached


def _compile_glob(pattern: str) -> _Glob:
    """Translate a glob for file paths relative to the search directory.

    Both engines use the result, so it keeps to syntax that Python and Rust share.
    Raises ValueError when the glob is malformed.
    """
    # Like fd: case matters only when the pattern has an uppercase letter.
    flags = 0 if any(char.isupper() for char in pattern) else re.IGNORECASE
    parts = [] if "/" in pattern else [_ANY_DIRECTORY]
    text = pattern
    while text.startswith("./"):
        text = text[2:]
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char == "*":
            end = index
            while text[end : end + 1] == "*":
                end += 1
            starts_segment = index == 0 or text[index - 1] in "/{,"
            if end - index == 2 and starts_segment and text[end : end + 1] == "/":
                parts.append(_ANY_DIRECTORY)
                end += 1
            elif end - index == 2 and starts_segment and text[end : end + 1] in {"", ",", "}"}:
                parts += [_ANY_DIRECTORY, _ANY_NAME]
            else:
                parts.append(_ANY_NAME)
            index = end
            continue
        index += 1
        if char == "?":
            parts.append("[^/]")
        elif char == "[":
            char_class, index = _translate_glob_class(text, index)
            parts.append(char_class)
        elif char == "{":
            depth += 1
            parts.append("(?:")
        elif char == "}" and depth:
            depth -= 1
            parts.append(")")
        elif char == "," and depth:
            parts.append("|")
        elif char == "\\" and index < len(text):
            parts.append(re.escape(text[index]))
            index += 1
        else:
            parts.append(re.escape(char))
    if depth:
        raise ValueError(f"missing '}}' in {pattern}")
    try:
        regex = re.compile("".join(parts), flags)
    except re.error as exc:
        raise ValueError(f"{exc} in {pattern}") from exc
    special = {_ANY_DIRECTORY, _ANY_NAME, "(?:", "|", ")"}
    steps: list[re.Pattern[str] | str] = []
    for is_special, run in itertools.groupby(parts, special.__contains__):
        if is_special:
            steps += run
        else:
            steps.append(re.compile("".join(run), flags))
    return _Glob(regex, tuple(steps))


def _translate_glob_class(text: str, start: int) -> tuple[str, int]:
    """Translate the character class after ``[``; return its regex and the next index."""
    negated = text[start : start + 1] in {"!", "^"}
    start += negated
    # A bracket directly after the opening one is a member of the class.
    end = text.find("]", start + 1)
    if end == -1:
        raise ValueError(f"missing ']' in {text}")
    members: list[str] = []
    index = start
    while index < end:
        member = re.sub(r"[\\\[\]^&~-]", r"\\\g<0>", text[index])
        if index + 2 < end and text[index + 1] == "-":
            member += "-" + re.sub(r"[\\\[\]^&~-]", r"\\\g<0>", text[index + 2])
            index += 2
        members.append(member)
        index += 1
    prefix = "[^/" if negated else "["
    return f"{prefix}{''.join(members)}]", end + 1


async def _glob_with_fd(base: Path, regex: re.Pattern[str]) -> ToolResult | None:
    fd_path = _FD_PATH
    if fd_path is None:
        return None
    command = [
        fd_path,
        "--absolute-path",
        "--type",
        "f",
        "--color",
        "never",
        "--ignore-case" if regex.flags & re.IGNORECASE else "--case-sensitive",
        "--full-path",
        "--regex",
        f"^{re.escape(str(base).rstrip('/'))}/(?:{regex.pattern})$",
        str(base),
    ]
    for skip_dir in sorted(_SKIP_DIRS):
        command.extend(["--exclude", skip_dir])
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        return None
    try:
        stdout, stderr = await process.communicate()
    finally:
        await _stop_search_process(process)

    if process.returncode not in {0, 1}:
        error = stderr.decode("utf-8", errors="replace").strip()
        return ToolResult(output=f"Glob error: {error or 'fd failed'}", is_error=True)

    return await asyncio.to_thread(_glob_fd_results_sync, base, stdout)


def _glob_fd_results_sync(base: Path, stdout: bytes) -> ToolResult:
    matches = [
        Path(line)
        for line in stdout.decode("utf-8", errors="replace").splitlines()
        if line and Path(line).is_file()
    ]
    return _format_glob_results(base, matches)


async def _stop_search_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.communicate(), timeout=1)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.communicate()


async def _glob_with_python(base: Path, glob: _Glob) -> ToolResult:
    return await asyncio.to_thread(_glob_with_python_sync, base, glob)


def _glob_with_python_sync(base: Path, glob: _Glob) -> ToolResult:
    """List the files fd would: no links, hidden files or skipped names."""
    matches = [
        path
        for path in _walk_files(base, [], hidden=False)
        if path.name not in _SKIP_DIRS
        and glob.matches(path.relative_to(base).as_posix())
        and path.is_file()
        and not path.is_symlink()
    ]
    return _format_glob_results(base, matches)


def _format_glob_results(base: Path, matches: list[Path]) -> ToolResult:
    if not matches:
        return ToolResult(output="No files found matching the pattern.")

    try:
        # The path decides between equal times, so both engines give the same order.
        matches.sort(key=lambda path: (-path.stat().st_mtime_ns, str(path)))
    except OSError:
        matches.sort(key=lambda path: str(path))

    lines: list[str] = []
    for match in matches[:_MAX_RESULTS]:
        lines.append(str(match.resolve()))

    result = "\n".join(lines)
    if len(matches) > _MAX_RESULTS:
        result += f"\n\n({len(matches)} total matches, showing first {_MAX_RESULTS})"
    return ToolResult(output=result)


async def _grep_with_rg(
    base: Path,
    pattern: str,
    include_patterns: list[str],
    options: _GrepOptions,
    *,
    target: Path | None = None,
) -> ToolResult | None:
    rg_path = _RG_PATH
    if rg_path is None:
        return None
    command = [
        rg_path,
        "--line-number",
        "--hidden",
        "--color",
        "never",
    ]
    if options.case_insensitive:
        command.append("-i")
    if options.multiline:
        command.extend(["--multiline", "--multiline-dotall"])
    if options.file_type:
        command.append(f"--type={options.file_type}")
    if options.output_mode == "content":
        command.extend(["--max-count", str(options.max_per_file)])
        command.append("--json")
        if options.context_lines:
            command.extend(["-C", str(options.context_lines)])
    elif options.output_mode == "files_with_matches":
        command.append("--files-with-matches")
    else:
        # rg leaves out the path when the target is a single file.
        command.extend(["--count-matches", "--with-filename"])
    if options.output_mode != "content":
        # Tells how many files were read. --json counts only files with a match.
        command.append("--stats")
    # An include glob overrides --type in rg, so with both, rg filters by type
    # and include is applied to its results.
    include_globs = [] if options.file_type else include_patterns
    post_filter = include_patterns if options.file_type else []

    def is_included(path_text: str) -> bool:
        return not post_filter or _matches_any_include(base, Path(path_text), post_filter)

    for include in include_globs:
        command.extend(["--glob", include])
    for skip_dir in sorted(_SKIP_DIRS):
        command.extend(["--glob", f"!**/{skip_dir}/**"])
    command.extend(["--", pattern, str(target or base)])

    try:
        # rg matches --glob patterns relative to its working directory. Running in
        # the search directory keeps the skipped directory names from applying to
        # the path the caller named.
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(base),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        return None
    try:
        stdout, stderr = await process.communicate()
    finally:
        await _stop_search_process(process)

    output = stdout.decode("utf-8", errors="replace")
    error = stderr.decode("utf-8", errors="replace").strip()
    unreadable = 0
    if process.returncode not in {0, 1}:
        unreadable = len(_RG_PATH_ERROR.findall(error))
        stats = _RG_STATS.search(output)
        nothing_read = stats is not None and stats.group(1) == "0"
        if not unreadable or nothing_read:
            return ToolResult(output=f"Search error: {error or 'rg failed'}", is_error=True)

    if options.output_mode == "files_with_matches":
        paths = [
            line for line in _RG_STATS.sub("", output).splitlines() if line and is_included(line)
        ]
        return _with_unreadable_note(_format_files_with_matches(paths, options), unreadable)
    if options.output_mode == "count":
        count_lines = [
            line
            for line in _RG_STATS.sub("", output).splitlines()
            if is_included(line.rpartition(":")[0])
        ]
        counted = _format_count_results("\n".join(count_lines), options)
        return _with_unreadable_note(counted, unreadable)

    results: dict[str, list[tuple[int, str, bool]]] = {}
    total_matches = 0
    for raw_line in output.splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        with contextlib.suppress(json.JSONDecodeError):
            payload = json.loads(raw_line)
            payload_type = payload.get("type")
            if payload_type not in {"match", "context"}:
                continue
            data = payload.get("data", {})
            path_info = data.get("path", {})
            line_number = data.get("line_number")
            if not isinstance(line_number, int):
                continue
            path_text = str(path_info.get("text", "")).strip()
            if not path_text or not is_included(path_text):
                continue
            is_match = payload_type == "match"
            per_file = results.setdefault(path_text, [])
            # A multiline match arrives as one block covering several lines.
            block = _rg_json_text(data.get("lines", {})).removesuffix("\n").split("\n")
            for number, text in enumerate(block, start=line_number):
                if len(text) > _MAX_LINE_LENGTH:
                    text = text[:_MAX_LINE_LENGTH] + "..."
                # rg can repeat a context line after a multiline match.
                if options.multiline and any(entry[0] == number for entry in per_file):
                    continue
                if is_match:
                    total_matches += 1
                if is_match or options.context_lines:
                    per_file.append((number, text, is_match))
            if total_matches >= _MAX_MATCHES:
                break

    if unreadable and not results:
        # Only the statistics tell "no match" from "nothing could be read".
        files_options = replace(options, output_mode="files_with_matches")
        return await _grep_with_rg(base, pattern, include_patterns, files_options, target=target)
    return _with_unreadable_note(
        _format_grep_results(base, results, total_matches, options), unreadable
    )


def _with_unreadable_note(result: ToolResult, unreadable: int) -> ToolResult:
    if not unreadable:
        return result
    paths = "path" if unreadable == 1 else "paths"
    note = f"({unreadable} {paths} could not be read)"
    return result.model_copy(update={"output": f"{result.output}\n\n{note}"})


def _walk_files(base: Path, errors: list[OSError], *, hidden: bool = True) -> Iterator[Path]:
    """Yield the entries below base that are not directories, outside skipped directories.

    Directory links are not followed. Unreadable directories are added to errors.
    """
    for directory, dir_names, file_names in os.walk(base, onerror=errors.append):
        dir_names[:] = [
            name
            for name in dir_names
            if name not in _SKIP_DIRS and (hidden or not name.startswith("."))
        ]
        for name in file_names:
            if hidden or not name.startswith("."):
                yield Path(directory, name)


def _rg_json_text(value: dict[str, Any]) -> str:
    """Decode a text field of rg --json, which sends invalid UTF-8 as base64."""
    if "text" in value:
        return str(value["text"])
    return base64.b64decode(value.get("bytes", "")).decode("utf-8", errors="replace")


async def _grep_with_python(
    base: Path, pattern: str, include_patterns: list[str], options: _GrepOptions
) -> ToolResult:
    return await asyncio.to_thread(_grep_with_python_sync, base, pattern, include_patterns, options)


def _grep_with_python_sync(
    base: Path, pattern: str, include_patterns: list[str], options: _GrepOptions
) -> ToolResult:
    if type_error := _unknown_file_type_error(options.file_type):
        return type_error
    type_globs = _FILE_TYPE_GLOBS[options.file_type] if options.file_type else ()
    regex = _compile_grep_regex(pattern, options)
    if isinstance(regex, ToolResult):
        return regex
    results: dict[str, list[tuple[int, str, bool]]] = {}
    counts: dict[str, int] = {}
    total_matches = 0
    searched = 0
    errors: list[OSError] = []

    for file_path in _walk_files(base, errors):
        if file_path.suffix.lower() in _BINARY_EXTENSIONS:
            continue
        if include_patterns and not _matches_any_include(base, file_path, include_patterns):
            continue
        if type_globs and not any(fnmatch.fnmatch(file_path.name, glob) for glob in type_globs):
            continue
        try:
            if not file_path.is_file():
                continue
            if options.multiline and options.output_mode == "count":
                if count := _count_multiline_matches(file_path, regex):
                    counts[str(file_path)] = count
                searched += 1
                continue
            file_matches = _grep_python_file_matches(file_path, regex, options)
        except OSError as exc:
            errors.append(exc)
            continue
        searched += 1
        if file_matches:
            results[str(file_path)] = file_matches
        total_matches += sum(1 for _, _, is_match in file_matches if is_match)
        if total_matches >= _MAX_MATCHES:
            break

    if errors and not searched:
        return ToolResult(output=f"Search error: {errors[0]}", is_error=True)
    if options.output_mode == "files_with_matches":
        result = _format_files_with_matches(results, options)
    elif options.output_mode == "count":
        result = _format_count_results(counts if options.multiline else results, options)
    else:
        result = _format_grep_results(base, results, total_matches, options)
    return _with_unreadable_note(result, len(errors))


def _unknown_file_type_error(file_type: str | None) -> ToolResult | None:
    if file_type is None or file_type in _FILE_TYPE_GLOBS:
        return None
    known = ", ".join(sorted(_FILE_TYPE_GLOBS))
    return ToolResult(
        output=f"Search error: unrecognized file type: {file_type}. Known types: {known}.",
        is_error=True,
    )


def _compile_grep_regex(pattern: str, options: _GrepOptions) -> re.Pattern[str] | ToolResult:
    """Compile the pattern for the Python fallback; rg judges it on its own."""
    flags = re.IGNORECASE if options.case_insensitive else 0
    if options.multiline:
        flags |= re.MULTILINE | re.DOTALL
    try:
        return re.compile(pattern, flags=flags)
    except re.error as exc:
        return ToolResult(output=f"Invalid regex: {exc}", is_error=True)


def _count_multiline_matches(file_path: Path, regex: re.Pattern[str]) -> int:
    content = file_path.read_text(encoding="utf-8", errors="replace")
    return sum(1 for _ in regex.finditer(content))


def _parse_non_negative_int(value: Any, name: str) -> tuple[int, str | None]:
    try:
        if isinstance(value, bool):
            raise TypeError
        parsed = int(value)
    except (TypeError, ValueError):
        return 0, f"{name} must be an integer."
    if parsed < 0:
        return 0, f"{name} must be >= 0."
    return parsed, None


def _parse_max_per_file(value: Any, *, single_file: bool) -> tuple[int, str | None]:
    if value is None:
        return (_MAX_MATCHES if single_file else 10), None
    parsed, error = _parse_non_negative_int(value, "max_per_file")
    if error:
        return 0, error
    if parsed < 1:
        return 0, "max_per_file must be >= 1."
    return min(parsed, _MAX_MATCHES), None


def _normalize_include_patterns(include: Any) -> list[str]:
    """Return include globs, accepting either brace syntax or comma lists."""
    if include is None:
        return []
    return [part for part in _split_top_level_commas(str(include)) if part]


def _split_top_level_commas(value: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    brace_depth = 0

    for char in value:
        if char == "{":
            brace_depth += 1
        elif char == "}" and brace_depth > 0:
            brace_depth -= 1

        if char == "," and brace_depth == 0:
            part = "".join(current).strip()
            if part:
                parts.append(part)
            current = []
            continue
        current.append(char)

    part = "".join(current).strip()
    if part:
        parts.append(part)
    return parts


def _matches_any_include(base: Path, file_path: Path, include_patterns: list[str]) -> bool:
    try:
        rel = file_path.relative_to(base).as_posix()
    except ValueError:
        rel = file_path.as_posix()
    name = file_path.name

    for pattern in include_patterns:
        for expanded in _expand_brace_pattern(pattern):
            if "/" in expanded:
                if fnmatch.fnmatch(rel, expanded):
                    return True
            elif fnmatch.fnmatch(name, expanded):
                return True
    return False


def _expand_brace_pattern(pattern: str) -> list[str]:
    start = pattern.find("{")
    if start == -1:
        return [pattern]

    depth = 0
    end = -1
    for index, char in enumerate(pattern[start:], start=start):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                end = index
                break
    if end == -1:
        return [pattern]

    prefix = pattern[:start]
    suffix = pattern[end + 1 :]
    expanded: list[str] = []
    for option in _split_top_level_commas(pattern[start + 1 : end]):
        expanded.extend(_expand_brace_pattern(f"{prefix}{option}{suffix}"))
    return expanded or [pattern]


async def _grep_file_with_python(
    file_path: Path, pattern: str, options: _GrepOptions
) -> ToolResult:
    # Like include, file_type does not filter an explicitly named file.
    if type_error := _unknown_file_type_error(options.file_type):
        return type_error
    regex = _compile_grep_regex(pattern, options)
    if isinstance(regex, ToolResult):
        return regex
    try:
        if options.multiline and options.output_mode == "count":
            count = _count_multiline_matches(file_path, regex)
            return _format_count_results({str(file_path): count} if count else {}, options)
        matches = _grep_python_file_matches(file_path, regex, options)
    except (OSError, PermissionError) as exc:
        return ToolResult(output=f"Search error: {exc}", is_error=True)
    if options.output_mode == "files_with_matches":
        return _format_files_with_matches({str(file_path): matches} if matches else {}, options)
    if options.output_mode == "count":
        return _format_count_results({str(file_path): matches} if matches else {}, options)
    return _format_grep_results(
        file_path.parent,
        {str(file_path): matches} if matches else {},
        sum(1 for _, _, is_match in matches if is_match),
        options,
    )


def _grep_python_file_matches(
    file_path: Path, regex: re.Pattern[str], options: _GrepOptions
) -> list[tuple[int, str, bool]]:
    content = file_path.read_text(encoding="utf-8", errors="replace")
    if options.multiline:
        # Offsets in content must map to line numbers, so split on newlines only.
        lines = content.removesuffix("\n").split("\n") if content else []
        spans = _multiline_match_spans(content, regex)
    else:
        lines = content.splitlines()
        spans = ((index, index) for index, line in enumerate(lines) if regex.search(line))
    emitted: dict[int, bool] = {}
    for match_count, (first, last) in enumerate(spans):
        if first >= len(lines):
            break
        if match_count >= options.max_per_file or match_count >= _MAX_MATCHES:
            break
        start = max(0, first - options.context_lines)
        end = min(len(lines), last + options.context_lines + 1)
        for line_index in range(start, end):
            # A match can already be emitted as context of an earlier match.
            is_match = first <= line_index <= last
            emitted[line_index] = is_match or emitted.get(line_index, False)
    file_matches: list[tuple[int, str, bool]] = []
    for line_index, is_match in sorted(emitted.items()):
        display = lines[line_index][:_MAX_LINE_LENGTH]
        if len(lines[line_index]) > _MAX_LINE_LENGTH:
            display += "..."
        file_matches.append((line_index + 1, display, is_match))
    return file_matches


def _multiline_match_spans(content: str, regex: re.Pattern[str]) -> Iterator[tuple[int, int]]:
    """Yield the first and last zero-based line of each match."""
    newlines = [index for index, char in enumerate(content) if char == "\n"]
    for match in regex.finditer(content):
        first = bisect.bisect_left(newlines, match.start())
        last = bisect.bisect_left(newlines, max(match.start(), match.end() - 1))
        yield first, last


def _format_grep_results(
    base: Path,
    results: dict[str, list[tuple[int, str, bool]]],
    total_matches: int,
    options: _GrepOptions,
) -> ToolResult:
    del base
    if not results:
        return ToolResult(output="No matches found.")

    paths = [Path(path_text) for path_text in results]
    try:
        paths.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        paths.sort(key=lambda path: str(path))

    lines: list[str] = []
    remaining = options.max_results
    limited = False
    for file_path in paths[:_MAX_RESULTS]:
        matches = results.get(str(file_path), [])
        if remaining is not None:
            matches, remaining, cut = _limit_matches(matches, remaining, options.context_lines)
            limited = limited or cut
            if not matches:
                continue
        path_text = str(file_path.resolve())
        for line_num, line_text, is_match in matches:
            separator = ":" if is_match else "-"
            lines.append(f"{path_text}{separator}{line_num}{separator} {line_text}")
        actual_matches = sum(1 for _, _, is_match in matches if is_match)
        if actual_matches >= options.max_per_file and not options.single_file_target:
            lines.append(
                f"  ... more matches may exist in {path_text}. Re-run with path='{path_text}' "
                f"or increase max_per_file (current {options.max_per_file})."
            )

    result = "\n".join(lines)
    if limited:
        result += f"\n\n(Results limited to max_results={options.max_results} matching lines)"
    elif total_matches >= _MAX_MATCHES:
        result += f"\n\n(Search truncated at {_MAX_MATCHES} matches)"
    return ToolResult(output=result)


def _limit_matches(
    matches: list[tuple[int, str, bool]], remaining: int, context_lines: int
) -> tuple[list[tuple[int, str, bool]], int, bool]:
    """Keep at most ``remaining`` matching lines of one file and their context.

    Returns the kept lines, the unused limit and whether matches were dropped.
    """
    match_numbers = [number for number, _, is_match in matches if is_match]
    if len(match_numbers) <= remaining:
        return matches, remaining - len(match_numbers), False
    if not remaining:
        return [], 0, True
    dropped = match_numbers[remaining]
    end = match_numbers[remaining - 1] + context_lines
    kept = [entry for entry in matches if entry[0] <= end and entry[0] < dropped]
    return kept, 0, True


def _format_files_with_matches(
    results: dict[str, list[tuple[int, str, bool]]] | list[str],
    options: _GrepOptions,
) -> ToolResult:
    if isinstance(results, list):
        paths = [Path(path) for path in results]
    else:
        paths = [
            Path(path) for path, matches in results.items() if any(item[2] for item in matches)
        ]
    if not paths:
        return ToolResult(output="No matches found.")
    paths.sort(key=lambda path: str(path))
    limit = min(options.max_results or _MAX_RESULTS, _MAX_RESULTS)
    result = "\n".join(str(path.resolve()) for path in paths[:limit])
    if options.max_results is not None and len(paths) > limit:
        result += f"\n\n({len(paths)} files matched, showing first {limit})"
    return ToolResult(output=result)


def _format_count_results(
    results: dict[str, list[tuple[int, str, bool]]] | dict[str, int] | str,
    options: _GrepOptions,
) -> ToolResult:
    counts: dict[str, int] = {}
    if isinstance(results, str):
        for line in results.splitlines():
            if not line:
                continue
            path, separator, count_text = line.rpartition(":")
            if not separator:
                continue
            with contextlib.suppress(ValueError):
                counts[path] = int(count_text)
    else:
        for path, matches in results.items():
            count = (
                matches
                if isinstance(matches, int)
                else sum(1 for _, _, is_match in matches if is_match)
            )
            if count:
                counts[path] = count
    if not counts:
        return ToolResult(output="No matches found.")
    lines = [f"{Path(path).resolve()}: {count}" for path, count in sorted(counts.items())]
    total = f"Total matches: {sum(counts.values())}"
    if options.max_results is not None and len(lines) > options.max_results:
        total += f" (showing {options.max_results} of {len(lines)} files)"
        lines = lines[: options.max_results]
    lines.append(total)
    return ToolResult(output="\n".join(lines))
