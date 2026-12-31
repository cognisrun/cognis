"""Entering stored values (credentials, one-time codes) only on the site they belong to.

The controller sends the sites of every stored value of a call (``CREDENTIAL_SITES_KEY``). The
page is judged here, by the address of the document that receives the value, at the moment of
writing. The page itself must have no say in that:

* Every script here runs in an isolated world: it sees the document, but none of the page's
  JavaScript, and the page cannot see it. The driver's own handles are no substitute. They run
  scripts through the page's ``eval``, so a hostile page can answer the check and take the value.
* An object of an isolated world belongs to one document. A navigation destroys it, so a later
  write fails instead of reaching whatever replaced the page.
* The value goes in with a script inside that document, never through the page's keyboard: real
  keys go to whichever document has the focus when they arrive.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import random
import re
import secrets
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from cognis.login_binding import (
    CREDENTIAL_SITES_KEY,
    admitting_binding,
    describe_sites,
    url_origin,
)
from cognis.models.tool import ToolResult
from cognis.tools.executor.browser import humanizer

# The caller has just found the field, so it is missing only when the page changed.
_FIELD_TIMEOUT_MS = 5000
_WORLD_NAME = "cognis-stored-values"
# Names the field for the moment between the driver's lookup and the isolated world's.
_FIELD_MARK = "data-cognis-field"
# The protocol log of the driver prints every script argument.
_PROTOCOL_NAMESPACE = "pw:protocol"
# Its Python side prints every message when this variable exists, whatever its value.
_TRANSPORT_LOG = "DEBUGP"


def protocol_logging_enabled(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether ``DEBUG`` or ``DEBUGP`` may turn on a log of the driver's messages.

    Any ``DEBUG`` pattern that matches ``pw:protocol`` (``*`` matches anything, as in the
    ``debug`` package) counts; exclusions (``-pattern``) are not trusted.
    """
    if _TRANSPORT_LOG in environ:
        return True
    for token in re.split(r"[,\s]+", environ.get("DEBUG", "")):
        if not token or token.startswith("-"):
            continue
        pattern = ".*".join(re.escape(part) for part in token.split("*"))
        if re.fullmatch(pattern, _PROTOCOL_NAMESPACE):
            return True
    return False


class StoredValueRefusedError(Exception):
    """A stored value was not entered; ``result`` says why, without the value."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code

    def result(self) -> ToolResult:
        """The tool result of the refusal."""

        return ToolResult(output=str(self), is_error=True, metadata={"code": self.code})


@dataclass(frozen=True)
class StoredValueSites:
    """Where the stored values of one call may be entered."""

    # Credential ID and its sites, only for credentials that name a site.
    bound: tuple[tuple[str, tuple[dict[str, str], ...]], ...] = ()
    # Credentials of the call that name none.
    unbound: tuple[str, ...] = ()

    @classmethod
    def of_call(cls, runtime_metadata: dict[str, Any]) -> StoredValueSites:
        """The rule the controller sent; an older controller sends none."""

        entries = runtime_metadata.get(CREDENTIAL_SITES_KEY) or []
        if entries and protocol_logging_enabled():
            raise StoredValueRefusedError(
                "credential_protocol_logging",
                "The executor logs browser protocol traffic (DEBUG includes pw:protocol, or "
                "DEBUGP is set), which would record the stored value, so it was not entered. "
                "Remove it and restart the executor.",
            )
        return cls(
            bound=tuple(
                (entry["credential_id"], tuple(entry["bindings"]))
                for entry in entries
                if entry["bindings"]
            ),
            unbound=tuple(entry["credential_id"] for entry in entries if not entry["bindings"]),
        )

    def require(self, url: str) -> None:
        """Refuse a document at ``url`` unless every credential of the call belongs there."""

        for credential_id, bindings in self.bound:
            if admitting_binding(bindings, url) is None:
                raise StoredValueRefusedError(
                    "credential_origin_mismatch",
                    f"Credential '{credential_id}' belongs to {describe_sites(bindings)}. It was "
                    f"not entered on {url_origin(url) or 'a page without a web address'}.",
                )

    def note(self) -> dict[str, str]:
        """What the result says about credentials nothing could be checked for."""

        if not self.unbound:
            return {}
        names = ", ".join(f"'{name}'" for name in self.unbound)
        return {
            "credential_note": f"Credential {names} names no site, so the page was not checked."
        }


def _page_changed() -> StoredValueRefusedError:
    return StoredValueRefusedError(
        "browser_page_changed",
        "The page changed while the stored value was being entered. Nothing was entered on the "
        "new page. Inspect the page and try again.",
    )


class _ScriptError(Exception):
    """A script threw. Carries only the kind of error: its text can quote a value or a part of it."""


_ERROR_KINDS = frozenset(
    {"DOMException", "Error", "RangeError", "ReferenceError", "SyntaxError", "TypeError"}
)


@dataclass(frozen=True)
class _Node:
    """A document or element as an isolated world of its document sees it.

    The object ID is unique across renderer processes, unlike the number of an execution
    context, which a page in a new process can get again.
    """

    session: Any
    object_id: str

    async def call(self, script: str, *arguments: Any) -> Any:
        """Run ``function(...arguments)`` with this node as ``this`` and return its JSON value."""

        return (await self._call(script, arguments, by_value=True)).get("value")

    async def find(self, script: str, *arguments: Any) -> _Node | None:
        """Like ``call`` for a script that returns a node or ``null``."""

        result = await self._call(script, arguments, by_value=False)
        object_id = result.get("objectId")
        return _Node(self.session, object_id) if object_id else None

    async def _call(
        self, script: str, arguments: tuple[Any, ...], *, by_value: bool
    ) -> dict[str, Any]:
        outcome = await self.session.send(
            "Runtime.callFunctionOn",
            {
                "objectId": self.object_id,
                "functionDeclaration": script,
                "arguments": [{"value": argument} for argument in arguments],
                "returnByValue": by_value,
                "awaitPromise": True,
            },
        )
        return _script_result(outcome)


def _script_result(outcome: dict[str, Any]) -> dict[str, Any]:
    details = outcome.get("exceptionDetails")
    if details:
        kind = (details.get("exception") or {}).get("className")
        raise _ScriptError(kind if kind in _ERROR_KINDS else "Error")
    return dict(outcome["result"])


def _frames_of(tree: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield tree["frame"]
    for child in tree.get("childFrames", []):
        yield from _frames_of(child)


class _Frames:
    """The documents of a page's frames in isolated worlds, while the context is open."""

    def __init__(self, page: Any) -> None:
        self._page = page
        self._sessions: list[Any] = []
        # The CDP session that serves each frame, by frame ID.
        self._by_frame: dict[str, Any] = {}
        self._main = ""

    async def __aenter__(self) -> _Frames:
        try:
            for frame in self._page.frames:
                if frame is self._page.main_frame:
                    session = await self._page.context.new_cdp_session(self._page)
                else:
                    try:
                        session = await self._page.context.new_cdp_session(frame)
                    except Exception:  # The session of its parent serves it.
                        continue
                self._sessions.append(session)
                tree = (await session.send("Page.getFrameTree"))["frameTree"]
                served = [item["id"] for item in _frames_of(tree)]
                self._by_frame.update(dict.fromkeys(served, session))
                self._main = self._main or served[0]
        except BaseException:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *_exc: object) -> None:
        for session in self._sessions:
            with contextlib.suppress(Exception):  # It ends with its page anyway.
                await session.detach()

    async def main(self) -> _Node:
        """The document of the page itself."""

        return await self.document(self._main)

    async def documents(self) -> list[_Node]:
        """The document of every frame; a frame that goes away meanwhile is left out."""

        found = []
        for frame_id in self._by_frame:
            with contextlib.suppress(Exception):
                found.append(await self.document(frame_id))
        return found

    async def document(self, frame_id: str) -> _Node:
        """The document that frame ``frame_id`` shows now."""

        session = self._by_frame.get(frame_id)
        if session is None:
            raise _page_changed()
        shown = await self._shown_document(session, frame_id)
        world = await session.send(
            "Page.createIsolatedWorld", {"frameId": frame_id, "worldName": _WORLD_NAME}
        )
        outcome = await session.send(
            "Runtime.callFunctionOn",
            {
                "executionContextId": world["executionContextId"],
                "functionDeclaration": "function() { return document; }",
            },
        )
        # A move to another process starts to number contexts again, so the number could name the
        # world of a new page by now. The same document before and after rules that out.
        if await self._shown_document(session, frame_id) != shown:
            raise _page_changed()
        return _Node(session, _script_result(outcome)["objectId"])

    @staticmethod
    async def _shown_document(session: Any, frame_id: str) -> str:
        tree = (await session.send("Page.getFrameTree"))["frameTree"]
        for frame in _frames_of(tree):
            if frame["id"] == frame_id:
                return str(frame["loaderId"])
        raise _page_changed()


@contextlib.contextmanager
def _navigation_is_a_refusal() -> Iterator[None]:
    """Report a driver error, which here means that the document is gone, as a refusal."""

    try:
        yield
    except (StoredValueRefusedError, ValueError):
        raise
    except _ScriptError as exc:
        raise ValueError("The page did not accept the stored value") from exc
    except Exception as exc:
        raise _page_changed() from exc


# Which element has the focus in the document, also inside open shadow roots.
_FOCUS_HELPERS = """
  const focusedElement = () => {
    let element = document.activeElement;
    while (element && element.shadowRoot && element.shadowRoot.activeElement) {
      element = element.shadowRoot.activeElement;
    }
    return element;
  };
  const hasFocus = (element) =>
    element.isConnected && element.getRootNode().activeElement === element;
  const holdsFocus = (element) => {
    for (let node = focusedElement(); node; node = node.parentNode || node.host) {
      if (node === element) return true;
    }
    return false;
  };
"""

_FOCUSED = "function() {" + _FOCUS_HELPERS + "return focusedElement(); }"

_MARKED = """function(name, value) {
  const found = [];
  const search = (root) => {
    for (const element of root.querySelectorAll('*')) {
      if (element.getAttribute(name) === value) found.push(element);
      if (element.shadowRoot) search(element.shadowRoot);
    }
  };
  search(this);
  for (const element of found) element.removeAttribute(name);
  return found.length === 1 ? found[0] : null;
}"""

_FOCUS_AND_CLEAR = (
    "function() {"
    + _FOCUS_HELPERS
    + """
  if (!hasFocus(this)) this.focus();
  if (!hasFocus(this)) return 'unfocused';
  if (typeof this.select === 'function') this.select();
  else getSelection().selectAllChildren(this);
  document.execCommand('delete');
  return 'ok';
}"""
)

# The field can be a wrapper whose inner input takes the focus.
_FOCUS = (
    "function() {"
    + _FOCUS_HELPERS
    + """
  if (!holdsFocus(this)) this.focus();
  return holdsFocus(this) ? 'ok' : 'unfocused';
}"""
)

# Inserts text as an edit of the user would: the page gets trusted input events, and a change
# event when the field loses the focus. A single character also gets its key events, for pages
# that filter or react to keys.
_INSERT = (
    "function(text, followFocus) {"
    + _FOCUS_HELPERS
    + """
  if (!followFocus && !hasFocus(this)) return 'unfocused';
  const target = followFocus ? focusedElement() : this;
  if (!target || target.disabled || target.readOnly
      || !(/^(INPUT|TEXTAREA)$/.test(target.tagName) || target.isContentEditable)) {
    return 'unfocused';
  }
  const single = [...text].length === 1;
  const code = text.codePointAt(0);
  const key = (type, keyCode, charCode) => new KeyboardEvent(type, {
    key: text, keyCode, charCode, bubbles: true, cancelable: true, composed: true,
  });
  const upper = /^[a-z0-9]$/i.test(text) ? text.toUpperCase().charCodeAt(0) : 0;
  // A page that cancels a key has handled it, as with a real keyboard.
  const typed = single
    && !(target.dispatchEvent(key('keydown', upper, 0))
      && target.dispatchEvent(key('keypress', code, code)));
  const entered = typed || document.execCommand('insertText', false, text);
  if (single) target.dispatchEvent(key('keyup', upper, 0));
  return entered ? 'ok' : 'rejected';
}"""
)

_EVALUATE = """async function(script, args) {
  const fn = (0, eval)(script);
  if (typeof fn !== 'function') return {callable: false};
  return {callable: true, value: await fn(...args)};
}"""


async def _address(node: _Node) -> tuple[str, bool]:
    """The URL of the document of ``node`` and whether it acts for that site.

    A sandboxed document has the URL of the site but not its origin. The answer holds as long as
    the node does: a document never changes its origin.
    """

    url, origin = await node.call("function() { return [location.href, self.origin]; }")
    return url, origin == url_origin(url)


async def acting_url(page: Any) -> str:
    """The URL of the document ``page`` shows, or ``""`` when it does not act for its site.

    The page has no say in the answer. Raises ``StoredValueRefusedError`` when it navigates away.
    """

    with _navigation_is_a_refusal():
        async with _Frames(page) as frames:
            url, acts = await _address(await frames.main())
            return url if acts else ""


async def _require_site(node: _Node, sites: StoredValueSites) -> None:
    """Refuse the document of ``node`` unless every credential of the call belongs there."""

    url, acts = await _address(node)
    sites.require(url)
    if not acts:
        raise StoredValueRefusedError(
            "credential_origin_mismatch",
            f"The page on {url_origin(url)} is sandboxed and does not act for its site, so the "
            "stored value was not entered.",
        )


async def _edit(node: _Node, script: str, *arguments: Any, tool: str) -> None:
    outcome = await node.call(script, *arguments)
    if outcome == "unfocused":
        raise ValueError(f"{tool} target is not an editable field with the focus")
    if outcome == "rejected":
        raise ValueError(f"{tool} target did not accept the text")


async def _admitted_field(
    page: Any, frames: _Frames, locator: Any, *, sites: StoredValueSites, intensity: str
) -> _Node:
    """The field ``locator`` names, on a page every credential belongs to, clicked if human.

    The driver's lookup only says which element is meant. The document that holds it decides.
    """

    mark = secrets.token_hex(8)
    await locator.evaluate(
        "(element, [name, value]) => element.setAttribute(name, value)",
        [_FIELD_MARK, mark],
        timeout=_FIELD_TIMEOUT_MS,
    )
    found = [
        field
        for document in await frames.documents()
        if (field := await document.find(_MARKED, _FIELD_MARK, mark)) is not None
    ]
    if len(found) != 1:
        raise _page_changed()
    field = found[0]
    await _require_site(field, sites)
    if humanizer.PROFILES[humanizer.normalize_intensity(intensity)].waypoints > 0:
        # An overlay can take the click; the field is focused by script then.
        with contextlib.suppress(Exception):
            await humanizer.humanize_click(page, locator, intensity=intensity)
    return field


async def _insert(
    field: _Node,
    text: str,
    *,
    follow_focus: bool,
    intensity: str,
    delay_ms: float = 0,
    tool: str,
) -> None:
    """Insert ``text`` character by character with the pauses of ``intensity``."""

    profile = humanizer.PROFILES[humanizer.normalize_intensity(intensity)]
    rng = random.Random()
    for char in text:
        await _edit(field, _INSERT, char, follow_focus, tool=tool)
        pause_ms = delay_ms
        if profile.inter_key_ms > 0:
            pause_ms = max(0.0, rng.gauss(profile.inter_key_ms, profile.inter_key_ms / 4))
        if pause_ms > 0:
            await asyncio.sleep(pause_ms / 1000)


async def fill(
    page: Any, locator: Any, value: str, *, sites: StoredValueSites, intensity: str
) -> None:
    """Replace the content of the field ``locator`` names with a stored value."""

    with _navigation_is_a_refusal():
        async with _Frames(page) as frames:
            field = await _admitted_field(page, frames, locator, sites=sites, intensity=intensity)
            await _edit(field, _FOCUS_AND_CLEAR, tool="browser_fill")
            if humanizer.normalize_intensity(intensity) == "off":
                if value:
                    await _edit(field, _INSERT, value, False, tool="browser_fill")
                return
            await _insert(
                field, value, follow_focus=False, intensity=intensity, tool="browser_fill"
            )


async def type_into(
    page: Any,
    locator: Any,
    text: str,
    *,
    sites: StoredValueSites,
    intensity: str,
    delay_ms: float,
) -> None:
    """Type a stored value starting in the field ``locator`` names.

    Later characters follow the focus inside that document, as real keys do: one-time code
    forms move from box to box.
    """

    with _navigation_is_a_refusal():
        async with _Frames(page) as frames:
            field = await _admitted_field(page, frames, locator, sites=sites, intensity=intensity)
            await _edit(field, _FOCUS, tool="browser_type")
            await _insert(
                field,
                text,
                follow_focus=True,
                intensity=intensity,
                delay_ms=delay_ms,
                tool="browser_type",
            )


async def type_focused(
    page: Any, text: str, *, sites: StoredValueSites, intensity: str, delay_ms: float
) -> None:
    """Type a stored value into the field that has the focus, in whichever frame it is."""

    with _navigation_is_a_refusal():
        async with _Frames(page) as frames:
            field = await _focused_field(frames)
            await _require_site(field, sites)
            await _insert(
                field,
                text,
                follow_focus=True,
                intensity=intensity,
                delay_ms=delay_ms,
                tool="browser_press",
            )


async def _focused_field(frames: _Frames) -> _Node:
    document = await frames.main()
    while True:
        element = await document.find(_FOCUSED)
        if element is None:
            raise ValueError("browser_press needs a focused field to type into")
        described = await element.session.send("DOM.describeNode", {"objectId": element.object_id})
        if described["node"]["nodeName"].upper() not in {"IFRAME", "FRAME"}:
            return element
        document = await frames.document(described["node"]["frameId"])


async def evaluate(page: Any, script: str, args: list[Any], *, sites: StoredValueSites) -> Any:
    """Run ``script`` with stored values among ``args`` on the page's main document.

    The script shares the DOM with the page, not its JavaScript. Its errors are reported without
    their text, which can quote a stored value.
    """

    async with _Frames(page) as frames:
        with _navigation_is_a_refusal():
            document = await frames.main()
            await _require_site(document, sites)
        try:
            outcome = await document.call(_EVALUATE, script, args)
        except _ScriptError as exc:
            raise ValueError(
                f"browser_eval script threw {exc}. The text of the error is left out, because it "
                "can quote the stored value."
            ) from None
        except Exception:
            raise ValueError(
                "browser_eval script did not finish, or its result is not JSON. The page may have "
                "navigated away."
            ) from None
        if not outcome["callable"]:
            raise ValueError("browser_eval script must evaluate to a function")
        return outcome.get("value")
