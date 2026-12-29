"""Anti-bot challenge detection shared by the browser tools and browser web fetch.

Cloudflare challenges and Turnstile live here; reCAPTCHA, hCaptcha and text
captchas are detected and solved in ``captcha.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

from cognis.tools.executor.browser import humanizer
from cognis.tools.executor.browser.human_timing import HumanTiming

CLOUDFLARE_CHALLENGE_HOST = "challenges.cloudflare.com"
CHALLENGE_WAIT_SECONDS = 20.0
CHALLENGE_INTERACTIVE_AFTER_SECONDS = 3.0
# A real Turnstile checkbox takes 12-22 s from load to clearance.
RESOLVE_CHALLENGE_SECONDS = 40.0


def session_frames(session: Any) -> list[Any]:
    """Return the session page's frames, main frame first."""
    frames = getattr(session.page, "frames", None)
    if callable(frames):
        frames = frames()
    if isinstance(frames, list) and frames:
        return frames
    return [session.page]


def frame_url(frame: Any) -> str:
    """Return a frame's current URL, or an empty string."""
    return str(getattr(frame, "url", "") or "")


async def frame_box(frame: Any) -> dict[str, float] | None:
    """Return a child frame's visible box in viewport coordinates."""
    try:
        element = await frame.frame_element()
        box = await element.bounding_box()
    except Exception:
        # Detached or still-loading frames have no box.
        return None
    if not box or box["width"] <= 0 or box["height"] <= 0:
        return None
    return {key: round(float(box[key]), 1) for key in ("x", "y", "width", "height")}


async def turnstile_widget(session: Any) -> dict[str, Any] | None:
    """Locate a visible Cloudflare Turnstile widget and its checkbox."""
    for frame_index, frame in enumerate(session_frames(session)):
        if frame_index == 0 or urlparse(frame_url(frame)).hostname != CLOUDFLARE_CHALLENGE_HOST:
            continue
        box = await frame_box(frame)
        if box is None or box["width"] < 50:
            continue
        checkbox: dict[str, float] | None = None
        with contextlib.suppress(Exception):
            locator = frame.locator("input[type=checkbox]")
            if await locator.count() == 1 and await locator.is_visible():
                found = await locator.bounding_box()
                if found:
                    checkbox = {
                        "x": round(found["x"] + found["width"] / 2 - box["x"], 1),
                        "y": round(found["y"] + found["height"] / 2 - box["y"], 1),
                    }
        return {"frame_index": frame_index, "box": box, "checkbox": checkbox}
    return None


async def await_challenge(
    session: Any,
    *,
    timeout_seconds: float,
    interactive_after_seconds: float = CHALLENGE_INTERACTIVE_AFTER_SECONDS,
) -> dict[str, Any]:
    """Wait for a Cloudflare challenge page to clear on its own.

    Returns early with the widget location once the challenge asks for the
    checkbox, so the agent can click it with ``browser_pointer``.
    """
    started = time.monotonic()
    widget: dict[str, Any] | None = None
    while True:
        elapsed = time.monotonic() - started
        if not getattr(session, "document_challenge", False):
            return {"provider": "cloudflare", "state": "passed", "waited_seconds": round(elapsed)}
        widget = await turnstile_widget(session)
        if (
            widget is not None
            and widget["checkbox"] is not None
            and elapsed >= interactive_after_seconds
        ):
            break
        if elapsed >= timeout_seconds:
            break
        await asyncio.sleep(0.5)
    if widget is None:
        return {
            "provider": "cloudflare",
            "state": "pending",
            "hint": "The security check is still running; wait and inspect the page again.",
        }
    interactive = widget["checkbox"] is not None
    point = widget["checkbox"] or {"x": 28.0, "y": round(widget["box"]["height"] / 2, 1)}
    return {
        "provider": "cloudflare",
        "state": "interactive" if interactive else "verifying",
        "widget": widget,
        "click": {"action": "click", "frame_index": widget["frame_index"], **point},
        "hint": (
            "The site asks for the human-verification checkbox. Click it once with "
            "browser_pointer using the 'click' arguments, then check the result."
            if interactive
            else "The security check is running. Wait a few seconds; if a checkbox appears, "
            "click it once with browser_pointer using the 'click' arguments."
        ),
    }


ChallengeState = Literal["passed", "challenged", "interactive_failed"]


@dataclass(frozen=True, slots=True)
class ChallengeOutcome:
    """Result of waiting out an anti-bot challenge without agent help.

    ``challenged`` means the check never offered a checkbox and did not clear;
    ``interactive_failed`` means the checkbox was clicked and it still did not.
    """

    state: ChallengeState
    clicked: bool
    waited_seconds: float

    @property
    def passed(self) -> bool:
        """Whether the challenge cleared."""
        return self.state == "passed"


def _checkbox_point(widget: dict[str, Any] | None) -> tuple[float, float] | None:
    if widget is None or widget["checkbox"] is None:
        return None
    box, checkbox = widget["box"], widget["checkbox"]
    return (box["x"] + checkbox["x"], box["y"] + checkbox["y"])


def _input_timing(intensity: str) -> HumanTiming:
    """Timing that follows the input humanizer: none when it is off."""
    return HumanTiming("off" if humanizer.normalize_intensity(intensity) == "off" else None)


async def click_turnstile_checkbox(
    session: Any,
    widget: dict[str, Any],
    *,
    intensity: str,
    timing: HumanTiming | None = None,
) -> bool:
    """Click a located Turnstile checkbox with the gesture ``browser_pointer`` uses.

    A person reads the check before reaching for it, so a ``think_before_action``
    pause comes first. Without ``timing`` the pause follows the input
    humanizer: none when ``intensity`` is off.

    Returns ``False`` without pressing when, by the time the button would go
    down, another document is shown, the checkbox moved, or something else
    covers it, so a press never lands on a control it was not meant for.
    """
    point = _checkbox_point(widget)
    if point is None:
        return False
    document = getattr(session, "document_response", None)
    await (timing or _input_timing(intensity)).pause("think_before_action")
    async with session.input_lock:
        await humanizer.humanize_move(
            session.page, session.pointer_position, point, intensity=intensity
        )
        session.pointer_position = point
        await humanizer.humanize_pause(intensity)
        # Resolving the checkbox is the only step that can wait, so it comes
        # before the checks; the handle is released only after the press.
        resolved = await _resolve_checkbox(session, point)
        if resolved is None:
            return False
        frame, checkbox = resolved
        try:
            if not await _aim_at_checkbox(session, point, frame, checkbox, document):
                return False
            async with humanizer.mouse_button_held(session.page):
                await humanizer.humanize_pause(intensity)
        finally:
            with contextlib.suppress(Exception):
                await checkbox.dispose()
    return True


async def _resolve_checkbox(session: Any, point: tuple[float, float]) -> tuple[Any, Any] | None:
    """The widget frame and an element handle of its checkbox, if still at ``point``."""
    widget = await _widget_at(session, point)
    if widget is None:
        return None
    try:
        frame = session_frames(session)[widget["frame_index"]]
        checkbox = await frame.locator("input[type=checkbox]").element_handle(
            timeout=_HIT_CHECK_TIMEOUT_MS
        )
    except Exception:
        # Gone, replaced by several, or the frame detached.
        return None
    return frame, checkbox


async def _aim_at_checkbox(
    session: Any, point: tuple[float, float], frame: Any, checkbox: Any, document: Any
) -> bool:
    """Put the pointer on the center of ``checkbox`` and check that a press reaches it.

    The pointer goes exactly to the checkbox center in page pixels, and the
    frame checks the checkbox at its own center: the frame's position and
    borders map one center onto the other, so no page to frame arithmetic is
    needed. Declines when the checkbox moved more than 2 px from ``point``,
    another document is shown, or something else is on top.
    """
    if getattr(session, "document_response", None) is not document:
        return False
    try:
        current = await _widget_at(session, point)
        if current is None or session_frames(session)[current["frame_index"]] is not frame:
            return False
        box = await checkbox.bounding_box()
        if not box:
            return False
        center = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        if abs(center[0] - point[0]) > 2 or abs(center[1] - point[1]) > 2:
            return False
        if center != session.pointer_position:
            await session.page.mouse.move(*center)
            session.pointer_position = center
        # The widget frame must be topmost under the pointer in the page, and
        # the checkbox (or its label) topmost at its center inside the frame.
        frame_element = await frame.frame_element()
        if not await frame_element.evaluate(_FRAME_AT_POINTER_SCRIPT, list(center)):
            return False
        if not await checkbox.evaluate(_CHECKBOX_AT_CENTER_SCRIPT):
            return False
    except Exception:
        # The frame or checkbox detached between the lookup and the check.
        return False
    return getattr(session, "document_response", None) is document


async def _widget_at(session: Any, point: tuple[float, float]) -> dict[str, Any] | None:
    """The Turnstile widget, while its checkbox is still within 2 px of ``point``."""
    widget = await turnstile_widget(session)
    current = _checkbox_point(widget)
    if current is None or abs(current[0] - point[0]) > 2 or abs(current[1] - point[1]) > 2:
        return None
    return widget


_HIT_CHECK_TIMEOUT_MS = 1000

# Whether ``target`` receives a press at (x, y). Cloudflare puts the widget frame
# and the checkbox inside closed shadow roots, where ``document.elementFromPoint``
# only sees the shadow host and ``host.shadowRoot`` is null. So the hit test
# starts at the target's own root and walks out: every enclosing host must be
# topmost in its root at the same point. With ``isCheckbox`` the target must
# still be a checkbox, and the hit may also be inside a label whose control is
# the target, unless a link or button between the innermost element under the
# point and the label takes the click itself.
# Open shadow roots inside the label are followed. A closed one cannot be, so an
# innermost element that may host one is refused (the elements allowed to host
# shadow roots: custom elements and the HTML list below). Turnstile's own
# checkbox is topmost itself and never needs the label.
_TOPMOST_SCRIPT = """(target, [x, y, isCheckbox]) => {
  if (isCheckbox && !target.matches('input[type=checkbox]')) return false;
  let root = target.getRootNode();
  const hit = root.elementFromPoint(x, y);
  if (hit !== target) {
    if (!isCheckbox || !hit) return false;
    const label = hit.closest('label');
    if (!label || label.control !== target) return false;
    let inner = hit;
    while (inner.shadowRoot) {
      const next = inner.shadowRoot.elementFromPoint(x, y);
      if (!next || next === inner) break;
      inner = next;
    }
    const name = inner.localName;
    const mayHostShadow = name.includes('-')
      || /^(article|aside|blockquote|body|div|footer|h[1-6]|header|main|nav|p|section|span)$/.test(name);
    if (mayHostShadow && !inner.shadowRoot) return false;
    let node = inner;
    while (node && node !== label) {
      if (node.matches('a, button, select, textarea, input, [role=button], [role=link]')) {
        return false;
      }
      node = node.parentElement || node.getRootNode().host;
    }
    if (!node) return false;
  }
  while (root instanceof ShadowRoot) {
    const host = root.host;
    root = host.getRootNode();
    if (root.elementFromPoint(x, y) !== host) return false;
  }
  return root === target.ownerDocument;
}"""

# Whether the widget frame receives a press at (x, y) page pixels. A frame not
# in the top document is refused (page pixels are not its parent's pixels), and
# so is one that it or an ancestor (followed through open slots) shows scaled,
# rotated, skewed, mirrored, zoomed or in 3D: the checkbox center in the page
# and in the frame are one point under a flat transform but not in perspective,
# and refusing them all is simpler than telling them apart.
_FRAME_AT_POINTER_SCRIPT = f"""(frame, [x, y]) => {{
  if (window.top !== window) return false;
  for (
    let node = frame;
    node;
    node = node.assignedSlot || node.parentElement || node.getRootNode().host
  ) {{
    const style = getComputedStyle(node);
    if (style.scale !== 'none' || style.rotate !== 'none') return false;
    if (!['', '1', 'normal'].includes(style.zoom)) return false;
    if (style.transform !== 'none') {{
      const m = new DOMMatrixReadOnly(style.transform);
      if (!m.is2D || m.a !== 1 || m.b !== 0 || m.c !== 0 || m.d !== 1) return false;
    }}
  }}
  const topmost = {_TOPMOST_SCRIPT};
  return topmost(frame, [x, y, false]);
}}"""

# Whether a press at the checkbox's center reaches the checkbox.
_CHECKBOX_AT_CENTER_SCRIPT = f"""(target) => {{
  const r = target.getBoundingClientRect();
  const topmost = {_TOPMOST_SCRIPT};
  return topmost(target, [r.left + r.width / 2, r.top + r.height / 2, true]);
}}"""


async def resolve_challenge(
    session: Any,
    *,
    intensity: str,
    timeout_seconds: float = RESOLVE_CHALLENGE_SECONDS,
    interstitial: Callable[[], Awaitable[bool]] | None = None,
    interactive_after_seconds: float = CHALLENGE_INTERACTIVE_AFTER_SECONDS,
    timing: HumanTiming | None = None,
) -> ChallengeOutcome:
    """Wait until the page is no longer a challenge, clicking the Turnstile checkbox once.

    The page is challenged while its main-frame document carries Cloudflare's
    challenge header or ``interstitial`` reports a challenge page. The page is
    never reloaded: navigating again would restart a verification in progress.
    ``timeout_seconds`` bounds every probe and the click, not only the polling.
    """
    loop = asyncio.get_running_loop()
    started = loop.time()
    clicked = False
    try:
        async with asyncio.timeout(timeout_seconds):
            while True:
                challenged = bool(getattr(session, "document_challenge", False))
                if not challenged and interstitial is not None:
                    challenged = await interstitial()
                if not challenged:
                    return ChallengeOutcome("passed", clicked, round(loop.time() - started, 1))
                if not clicked and loop.time() - started >= interactive_after_seconds:
                    widget = await turnstile_widget(session)
                    if widget is not None and widget["checkbox"] is not None:
                        clicked = await click_turnstile_checkbox(
                            session, widget, intensity=intensity, timing=timing
                        )
                await asyncio.sleep(0.5)
    except TimeoutError:
        state: ChallengeState = "interactive_failed" if clicked else "challenged"
        return ChallengeOutcome(state, clicked, round(loop.time() - started, 1))
