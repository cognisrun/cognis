"""What a published package's resources may name (docs/specs/apps-store.md, E1).

A published (instance or store) package names only the documents of its setup and
the documents the person picked; it never names anything else of the person's.

- Archive validation refuses a literal content ID anywhere in the release's manifest
  and resource assets (:func:`literal_id_paths`): the app's own documents are named
  through the planner's references (``res.<key>.id``) and picked ones through the
  setup's document fields (``x-cognis: artifact``).
- Planning and apply check what a resource writes, as rendered (:func:`foreign_paths`,
  :func:`document_paths`): every content ID must be in scope, and a Rich document's
  actions name content only through their own data sources
  (``{{ sources.<name> }}``), the files the person uploads to the action
  (``{{ inputs.<file input>[n].artifact_id }}``) or an in-scope ID, and run only the
  app's own workflows. Config values reach a template only through these checks, so
  neither a free-text setting nor a computed value can name another document.

Content IDs are found by :func:`cognis.core.content_references.literal_content_ids`,
the rule the in-use check and workflow saving apply to literal IDs, in every string and
key. Links are allowed, not decoded (:func:`_checked`): every link a Rich document
resolves (a URL key's value, a Markdown link, image or reference destination, a bare
URL Markdown links by itself) must be a fragment, a document by its ID (alone or as
``/d/<id>``, ``/library/artifact/<id>`` or ``/library/deliverable/<id>``, exactly), or
an absolute http(s) URL whose path, read as written and as a browser or the server
would read it, is not a route through a token or a storage key. Every other link, which
only the Cognis instance could resolve, is refused. An ID whose digits are all zeros
names nothing (content IDs come from version 4 or 5 UUIDs); templates use it to fill a
slot a patch replaces, such as a data source of the app's own document.

File labels (artifact purposes) are narrower: what a published package's Rich documents
grant viewers by label (``image_purpose``, ``document_purpose``) and what its tool calls
label files with (``purpose``) must be its own namespace (:func:`purpose_namespace`).
A tool call that writes a file without a label would use one shared with the person's
other files, so it counts as a foreign label.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator
from html import unescape
from typing import Any
from urllib.parse import unquote, urlsplit

from cognis.core.content_references import _EMBED_KEYS, _LINK_KEYS, literal_content_ids
from cognis.models.artifact import ARTIFACT_PURPOSE_PATTERN

_UNSET = re.compile(r"[a-z_]+_0+")
_SOURCE = re.compile(r"\{\{\s*sources\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_UPLOAD = re.compile(r"\{\{\s*inputs\.([A-Za-z_][A-Za-z0-9_]*)\[(\d+)\]\.artifact_id\s*\}\}")
# Keys whose string value a Rich document resolves as a URL, as the reference indexer
# knows them.
_URL_KEYS = _EMBED_KEYS | _LINK_KEYS
# Markdown inline link and image destinations start after ``](`` and whitespace (one line
# break included); a reference definition's may start on the next line, and it may sit
# in a block quote or a list item. Both are read generously: a longer candidate is only
# refused more often.
_MD_INLINE = re.compile(r"\]\(\s*")
_MD_DEFINITION = re.compile(
    r"^[ \t>*+\-\d.)]*\[(?:[^\]\\]|\\.)+\]:[ \t]*\n?[ \t>]*(<[^<>\n]*>|\S+)", re.MULTILINE
)
# URLs Markdown links by itself, up to where it could end them.
_BARE_URL = re.compile(r"(?:https?:[/\\]{2}|www\.)[^\s<]+", re.IGNORECASE)
# The documents a link may name: by ID, alone or in a document route.
_DOCUMENT_LINK = re.compile(r"(?:/d/|/library/(?:artifact|deliverable)/)?(?P<id>[a-z0-9_]+)")
# An absolute URL (``//host`` takes the page's scheme).
_ABSOLUTE = re.compile(r"(?:https?:)?[/\\]{2}", re.IGNORECASE)
# Routes no link may take on any host: through a token the server resolves (public
# ``/s/`` links, share views, link resolution, public feedback) or a storage key.
_LOOKUP_ROUTE = re.compile(
    r"/(?:s|api/v1/deliverables/share|api/v1/links|api/v1/artifacts/(?:content|view))/"
    r"|/api/v1/public/feedback(?:/|$)",
    re.IGNORECASE,
)
# Markdown backslash escapes, and what a browser drops from or reads as a slash in a URL.
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
_URL_NOISE = str.maketrans({"\t": None, "\n": None, "\r": None, "\\": "/"})
# Tool arguments that name content by ID, besides ``data_sql`` sources.
_CONTENT_ARGUMENTS = frozenset(
    {"source_artifact_id", "artifact_id", "content_ref", "lineage_id", "deliverable_id"}
)


# Where a Rich ``map`` block names a point column under a ``url`` key: the button of a popup
# declares the column that holds its address, not a link of its own.
_MAP_COLUMN_URL = ("popup", "actions", "url")


def _strings(
    value: Any,
    pointer: str = "",
    key: str | None = None,
    column_path: tuple[str, ...] | None = None,
) -> Iterator[tuple[str, str, str | None]]:
    """Every string in a JSON value, keys included, with its JSON pointer and the key it
    is the value of (list items take their list's key). A string that names a column is
    given no key, so it is not read as the link its key would otherwise make it;
    ``column_path`` is what remains of the path to such a string."""
    if isinstance(value, str):
        yield pointer, value, None if column_path == () else key
    elif isinstance(value, dict):
        is_map = value.get("type") == "map"
        for name, item in value.items():
            if column_path and name == column_path[0]:
                below: tuple[str, ...] | None = column_path[1:]
            elif is_map and name == _MAP_COLUMN_URL[0]:
                below = _MAP_COLUMN_URL[1:]
            else:
                below = None
            yield f"{pointer}/{name}", str(name), None
            yield from _strings(item, f"{pointer}/{name}", str(name), below)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, f"{pointer}/{index}", key, column_path)


def _inline_destination(text: str, start: int) -> str:
    """The destination of a Markdown inline link or image starting at ``start``: within
    ``<>``, or up to whitespace or the ``)`` that closes it (balanced parentheses and
    escaped characters included)."""
    if text.startswith("<", start):
        end = text.find(">", start)
        if end != -1 and "\n" not in text[start:end]:
            return text[start + 1 : end]
    index, depth = start, 0
    while index < len(text) and not text[index].isspace():
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == ")":
            if depth == 0:
                break
            depth -= 1
        elif text[index] == "(":
            depth += 1
        index += 1
    return text[start:index]


def _links(text: str, key: str | None) -> list[str]:
    """The links a Rich document resolves from a string: the whole value of a URL key,
    Markdown destinations and the bare URLs Markdown links. Markdown code is read too:
    its rules (which a link parsed first can override) are not reproduced here, so a
    link-shaped example in code counts as a link."""
    found = [text] if key in _URL_KEYS else []
    found += [_inline_destination(text, match.end()) for match in _MD_INLINE.finditer(text)]
    found += [match.removeprefix("<").removesuffix(">") for match in _MD_DEFINITION.findall(text)]
    found += [
        f"http://{url}" if url[:4].lower() == "www." else url for url in _BARE_URL.findall(text)
    ]
    return found


def _normalized(link: str) -> str:
    """``link`` as a browser or the server reads it: Markdown escapes and character
    references resolved, percent-encoding decoded (until nothing changes), tabs and line
    breaks dropped and backslashes read as slashes."""
    previous = None
    while link != previous:
        previous = link
        link = unquote(unescape(_ESCAPED.sub(r"\1", link)))
    return link.translate(_URL_NOISE)


def _route(url: str) -> str:
    """The path of an absolute URL with repeated slashes merged and dot segments
    resolved. Raises ``ValueError`` for a URL that does not parse."""
    segments: list[str] = []
    for segment in re.sub("/{2,}", "/", urlsplit(url).path).split("/")[1:]:
        if segment == "..":
            segments = segments[:-1]
        elif segment != ".":
            segments.append(segment)
    return "/" + "/".join(segments)


def _checked(link: str) -> bool:
    """Whether a published package may hold ``link`` (module docstring): a fragment, a
    document by its ID exactly, or an absolute http(s) URL whose path is not a route
    through a token or a storage key. Anything else only the instance could resolve."""
    link = link.strip("".join(map(chr, range(33))))
    if not link or link.startswith("#"):
        return True
    document = _DOCUMENT_LINK.fullmatch(link)
    if document and literal_content_ids(document["id"]) == {document["id"]}:
        return True
    if _ABSOLUTE.match(link):
        try:
            return not _LOOKUP_ROUTE.match(_route(link))
        except ValueError:
            # A URL that does not parse is no link anyone can check.
            return False
    return False


def _named(text: str, key: str | None = None) -> set[str] | None:
    """The content a string names by ID, or None when it holds a link a published
    package may not hold, as written or as a browser or the server would read it."""
    links = _links(text, key)
    if not all(_checked(link) and _checked(_normalized(link)) for link in links):
        return None
    named = literal_content_ids(text).union(
        *(literal_content_ids(_normalized(link)) for link in links)
    )
    return {found for found in named if not _UNSET.fullmatch(found)}


def literal_id_paths(value: Any, *, catalog: bool = False) -> list[str]:
    """JSON pointers of the strings in ``value`` (keys too) that name content or hold a
    link a published package may not hold. In a ``catalog`` (texts by message key) no
    key makes a text a URL."""
    return [
        pointer or "/"
        for pointer, text, key in _strings(value)
        if _named(text, None if catalog else key) != set()
    ]


def unchecked_link_paths(value: Any) -> list[str]:
    """JSON pointers of the strings in ``value`` holding a link a published package may
    not hold."""
    return [pointer or "/" for pointer, text, key in _strings(value) if _named(text, key) is None]


def foreign_paths(value: Any, allowed: Collection[str]) -> list[str]:
    """JSON pointers of the strings in ``value`` (keys too) naming content outside
    ``allowed`` or holding a link a published package may not hold."""
    found = []
    for pointer, text, key in _strings(value):
        named = _named(text, key)
        if named is None or not named <= set(allowed):
            found.append(pointer or "/")
    return found


def document_paths(
    document: dict[str, Any], allowed: Collection[str], own_workflow: Callable[[str], bool]
) -> list[str]:
    """JSON pointers where a rendered Rich document names something outside its setup."""
    found = foreign_paths(document, allowed)
    sources = document.get("data_sources")
    declared = set(sources) if isinstance(sources, dict) else set()
    actions = document.get("actions")
    for name, action in actions.items() if isinstance(actions, dict) else ():
        if not isinstance(action, dict):
            continue
        path = f"/actions/{name}/workflow"
        workflow = action.get("workflow")
        if isinstance(workflow, str):
            if not own_workflow(workflow):
                found.append(path)
            continue
        inputs = action.get("inputs")
        uploads = {
            input_name
            for input_name, spec in (inputs.items() if isinstance(inputs, dict) else ())
            if isinstance(spec, dict) and spec.get("type") == "file"
        }
        steps = workflow.get("steps") if isinstance(workflow, dict) else None
        for index, step in enumerate(steps if isinstance(steps, list) else ()):
            call = step.get("tool_call") if isinstance(step, dict) else None
            if not isinstance(call, dict) or not isinstance(call.get("args"), dict):
                continue
            for argument, value in _content_arguments(call.get("tool"), call["args"]):
                if not _names_own(value, allowed, declared, uploads):
                    found.append(f"{path}/steps/{index}/tool_call/args{argument}")
    return found


def purpose_namespace(package_id: str) -> str | None:
    """The file label (artifact purpose) of a package's own files, or None when its ID
    has none.

    Purposes are ``[a-z][a-z0-9_]{0,63}``, so the package ID is written with ``__`` for
    each dot and ``_`` for each hyphen: ``fpytloun.car-service-book`` is
    ``fpytloun__car_service_book``. That is reversible only for IDs without doubled,
    leading or trailing hyphens in a segment; other IDs have no label of their own.
    A package ID plus ``.<name>`` is never another package's ID, so no other package
    can own a ``<namespace>__<name>`` label.
    """
    if re.search(r"--|(?:^|\.)-|-(?:\.|$)", package_id):
        return None
    namespace = package_id.replace(".", "__").replace("-", "_")
    return namespace if ARTIFACT_PURPOSE_PATTERN.fullmatch(namespace) else None


def own_purpose(package_id: str, purpose: str) -> bool:
    """Whether ``purpose`` is a label of the package's own files: its namespace, or the
    namespace, ``__`` and a name."""
    namespace = purpose_namespace(package_id)
    return (
        namespace is not None
        and ARTIFACT_PURPOSE_PATTERN.fullmatch(purpose) is not None
        and (purpose == namespace or purpose.startswith(namespace + "__"))
        and purpose != namespace + "__"
    )


_PACKAGE_IMAGES_SUFFIX = "__package_images"


def image_purpose(package_id: str) -> str:
    """The file label of the images a package ships (``<namespace>__package_images``).

    Every setup of a package shares this label, so it never grants access: documents
    show the images by their exact file ID only (``is_package_image_purpose``). An ID
    without a namespace of its own falls back to a plain ``package_image`` label."""
    namespace = purpose_namespace(package_id)
    if namespace is None or len(namespace) > 64 - len(_PACKAGE_IMAGES_SUFFIX):
        return "package_image"
    return f"{namespace}{_PACKAGE_IMAGES_SUFFIX}"


def is_package_image_purpose(purpose: str) -> bool:
    """Whether ``purpose`` is a label ``image_purpose`` gives package images.

    Such a label is never a viewing grant (``image_purpose``/``document_purpose`` of a
    Rich document): one setup's document would otherwise show another setup's images.
    The suffix is reserved for this."""
    return purpose == "package_image" or purpose.endswith(_PACKAGE_IMAGES_SUFFIX)


# Keys whose value is a file label a Rich document grants its viewers (``image_purposes``,
# ``document_purposes`` in deliverable_media).
_GRANTED_PURPOSES = frozenset({"image_purpose", "document_purpose"})
# Tools that label the files they write with their ``purpose`` argument; without it the
# file gets a label Cognis shares with the person's other files (``artifact_publish``,
# ``artifact_write``).
_LABELLING_TOOLS = frozenset({"artifact_publish", "artifact_write", "artifact_copy"})


def purpose_values(value: Any, pointer: str = "", parent: str = "") -> Iterator[tuple[str, Any]]:
    """The file labels a JSON value uses, with their JSON pointers: what it grants
    viewers (``image_purpose``, ``document_purpose``) and what its tool calls label files
    with (a ``purpose`` argument, None when a labelling tool call has none)."""
    if isinstance(value, dict):
        tool, args = value.get("tool"), value.get("args")
        if (
            isinstance(tool, str)
            and tool in _LABELLING_TOOLS
            and isinstance(args, dict)
            and "purpose" not in args
        ):
            yield f"{pointer}/args/purpose", None
        for key, item in value.items():
            path = f"{pointer}/{key}"
            if key in _GRANTED_PURPOSES or (key == "purpose" and parent == "args"):
                yield path, item
            yield from purpose_values(item, path, str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from purpose_values(item, f"{pointer}/{index}", parent)


def foreign_purposes(value: Any, package_id: str) -> dict[str, str | None]:
    """The file labels ``value`` uses that are not the package's own, by JSON pointer;
    None for a file written without a label."""
    return {
        pointer: None if purpose is None else str(purpose)
        for pointer, purpose in purpose_values(value)
        if not (isinstance(purpose, str) and own_purpose(package_id, purpose))
    }


def literal_foreign_purposes(
    found: Iterator[tuple[str, Any]], package_id: str
) -> dict[str, str | None]:
    """Of ``found`` labels, the ones written literally that are not the package's own,
    None for a file written without a label; values computed at planning (expressions)
    are checked then."""
    return {
        pointer: purpose
        for pointer, purpose in found
        if purpose is None or isinstance(purpose, str) and not own_purpose(package_id, purpose)
    }


def patch_purposes(patches: Any) -> Iterator[tuple[str, Any]]:
    """The file labels a resource's patches write, at the paths they write them."""
    for index, patch in enumerate(patches if isinstance(patches, list) else ()):
        if not isinstance(patch, dict) or not isinstance(patch.get("path"), str):
            continue
        parts = patch["path"].split("/")
        key, parent = parts[-1], parts[-2] if len(parts) > 1 else ""
        value = patch.get("value")
        if key in _GRANTED_PURPOSES or (key == "purpose" and parent == "args"):
            yield f"/patches/{index}/value", value
        for pointer, purpose in purpose_values(value, "", key):
            yield f"/patches/{index}/value{pointer}", purpose


def written_fields(kind: str, payload: dict[str, Any]) -> Any:
    """What an operation writes besides its own target, which its applier checks itself."""
    if kind == "workflow":
        return payload.get("definition")
    if kind == "duckdb_rows":
        # The event SQL runs in the same write as the rows.
        return {name: payload.get(name) for name in ("rows", "event_sql")}
    if kind == "duckdb_artifact":
        return {name: payload.get(name) for name in ("create_sql", "create_params", "maintain")}
    return None


def written_schedule(payload: dict[str, Any]) -> dict[str, Any]:
    """The fields of a schedule operation that can name content (vars, texts, triggers);
    its workflow is checked as a workflow, its agent and project are not content."""
    return {
        name: value
        for name, value in payload.items()
        if name not in {"workflow_id", "agent_id", "project_id", "match"}
    }


def _content_arguments(tool: Any, args: dict[str, Any]) -> Iterator[tuple[str, Any]]:
    """The tool arguments of an action step that name content."""
    if tool == "data_sql":
        for field in ("sources", "open"):
            refs = args.get(field)
            if isinstance(refs, dict):
                for alias, value in refs.items():
                    yield f"/{field}/{alias}", value
            elif refs is not None:
                yield f"/{field}", refs
    for key, value in args.items():
        if key in _CONTENT_ARGUMENTS:
            yield f"/{key}", value


def _names_own(value: Any, allowed: Collection[str], sources: set[str], uploads: set[str]) -> bool:
    if not isinstance(value, str):
        return False
    if value in allowed:
        return True
    source = _SOURCE.fullmatch(value)
    if source is not None:
        return source[1] in sources
    upload = _UPLOAD.fullmatch(value)
    return upload is not None and upload[1] in uploads
