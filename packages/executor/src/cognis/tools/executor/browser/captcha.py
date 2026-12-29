"""Detection and automatic solving of image captchas in executor browser sessions.

:func:`detect_captcha` is the one place that recognizes reCAPTCHA v2, hCaptcha
and text-captcha gates on a page (Cloudflare Turnstile belongs to the challenge
resolver in ``challenge.py``). :func:`solve_captcha` handles reCAPTCHA v2
(checkbox, image grids, dynamic tiles), hCaptcha (image grids and
click-the-object challenges) and text captchas. It clicks like a person, with
the same humanized pointer as ``browser_pointer``, and asks the controller's
vision model what to click or type through the tool call's solve callable
(``captcha.solve``). Screenshots go only to that callable; nothing here logs
or stores them.
"""

from __future__ import annotations

import asyncio
import base64
import math
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

from cognis.models.captcha import CAPTCHA_MAX_IMAGE_BYTES, CAPTCHA_MAX_INSTRUCTION_CHARS
from cognis.tools.executor.browser import humanizer
from cognis.tools.executor.browser.challenge import frame_url, session_frames

CaptchaSolverCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
CaptchaProvider = Literal["recaptcha", "hcaptcha", "text"]

# Key of the tool call's solve callable in web fetch and web search backend options.
CAPTCHA_SOLVER_OPTION = "_captcha_solver"

MAX_CHALLENGE_ROUNDS = 4
MAX_DYNAMIC_ROUNDS = 3
_MAX_TEXT_ROUNDS = 3
_CHALLENGE_WAIT_SECONDS = 8.0
_TILE_REPLACE_WAIT_SECONDS = 6.0
_POLL_SECONDS = 0.25
# A widget re-rendering leaves the page for a moment; one gone this long was passed.
_WIDGET_GONE_SECONDS = 1.0
_TEXT_MARK = "data-cognis-captcha"
_RECAPTCHA_HOSTS = frozenset({"google.com", "www.google.com", "recaptcha.net", "www.recaptcha.net"})
_RECAPTCHA_FRAME = re.compile(r"^/recaptcha/(?:api2|enterprise)/(anchor|bframe)(?:$|/)")
_HCAPTCHA_DOMAIN = "hcaptcha.com"
# Smaller frames are badges or helpers, not a widget a person must solve.
_CAPTCHA_MIN_WIDTH = 50.0
_CAPTCHA_MIN_HEIGHT = 30.0
# Answers that mean the controller cannot solve for this call at all.
_UNAVAILABLE_ERRORS = frozenset({"binding_invalid", "unavailable", "busy"})

# Finds a text captcha only when a form is a captcha gate: one visible captcha
# image and one visible captcha field as the form's only fillable control, and
# a GET submission, so solving it is a navigation and never a state change.
# Only the solving variant marks the image and field it will use; detection
# leaves the page untouched.
_TEXT_CAPTCHA_SCRIPT = """
() => {
  const mark = '__MARK__';
  const marking = __MARKING__;
  const words = /captcha|security[ _-]?code|verification[ _-]?code/i;
  const describe = (el) => [
    el.id, el.getAttribute('name'), el.getAttribute('class'), el.getAttribute('alt'),
    el.getAttribute('title'), el.getAttribute('src'), el.getAttribute('aria-label'),
    el.getAttribute('placeholder'),
  ].filter(Boolean).join(' ');
  const visible = (el) => {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return box.width > 8 && box.height > 8 && style.visibility !== 'hidden'
      && style.display !== 'none';
  };
  if (marking) {
    for (const old of document.querySelectorAll(`[${mark}]`)) old.removeAttribute(mark);
  }
  for (const image of document.querySelectorAll('img')) {
    if (!visible(image) || !words.test(describe(image))) continue;
    const form = image.closest('form');
    if (!form || form.method !== 'get') continue;
    const submitter = form.querySelector(
      'button:not([type]), button[type=submit], input[type=submit], input[type=image]');
    const submitMethod = submitter?.getAttribute('formmethod');
    if (submitMethod && submitMethod.toLowerCase() !== 'get') continue;
    const fields = [...form.querySelectorAll('input, textarea, select')].filter((el) => {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      return !['hidden', 'submit', 'button', 'image', 'reset'].includes(type) && visible(el);
    });
    if (fields.length !== 1 || fields[0].tagName !== 'INPUT') continue;
    if (!words.test(describe(fields[0]))) continue;
    if (marking) {
      image.setAttribute(mark, 'image');
      fields[0].setAttribute(mark, 'field');
    }
    return 'text';
  }
  return null;
}
""".replace("__MARK__", _TEXT_MARK)
_TEXT_CAPTCHA_DETECT = _TEXT_CAPTCHA_SCRIPT.replace("__MARKING__", "false")
_TEXT_CAPTCHA_MARK = _TEXT_CAPTCHA_SCRIPT.replace("__MARKING__", "true")


@dataclass(frozen=True, slots=True)
class CaptchaInfo:
    """A captcha this module can solve and where its entry frame is on the page."""

    provider: CaptchaProvider
    frame_index: int
    box: dict[str, float] | None


@dataclass(frozen=True, slots=True)
class CaptchaSolveOutcome:
    """Result of one automatic solve attempt.

    ``rounds`` counts the challenges answered with the model. ``failure`` is
    one of ``solver_unavailable``, ``budget_exhausted``, ``model_failed``,
    ``still_challenged`` or ``unsupported`` when the captcha stays unsolved.
    """

    solved: bool
    rounds: int
    provider: str | None
    failure: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return the ``captcha`` entry of a tool result."""
        return {
            "provider": self.provider,
            "state": "solved" if self.solved else "unsolved",
            "rounds": self.rounds,
            "failure": self.failure,
        }


def captcha_frame_role(url: str) -> tuple[CaptchaProvider, str] | None:
    """Return ``(provider, "checkbox" | "challenge")`` for a captcha widget frame URL.

    Only the providers' own hosts count, so a site's frame with a similar
    path is never taken for a captcha.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    # Invisible widgets (also reCAPTCHA v3) show only a badge, never a checkbox.
    invisible = "invisible" in parse_qs(f"{parsed.query}&{parsed.fragment}").get("size", [])
    match = _RECAPTCHA_FRAME.match(parsed.path) if host in _RECAPTCHA_HOSTS else None
    if match is not None:
        if match.group(1) == "bframe":
            return "recaptcha", "challenge"
        return None if invisible else ("recaptcha", "checkbox")
    if host == _HCAPTCHA_DOMAIN or host.endswith(f".{_HCAPTCHA_DOMAIN}"):
        frame = parse_qs(parsed.fragment).get("frame", [""])[0]
        if frame == "challenge":
            return "hcaptcha", "challenge"
        if frame == "checkbox" and not invisible:
            return "hcaptcha", "checkbox"
    return None


async def _visible_box(element: Any) -> dict[str, float] | None:
    try:
        if not await element.is_visible():
            return None
        box = await element.bounding_box()
    except Exception as exc:
        if not _is_browser_error(exc):
            raise
        # Captcha frames detach and re-render while they load or close.
        return None
    if not box or box["width"] < 8 or box["height"] < 8:
        return None
    if box["x"] + box["width"] <= 0 or box["y"] + box["height"] <= 0:
        return None
    return {key: float(box[key]) for key in ("x", "y", "width", "height")}


async def _frame_box(frame: Any) -> dict[str, float] | None:
    try:
        element = await frame.frame_element()
    except Exception as exc:
        if not _is_browser_error(exc):
            raise
        # A detached frame has no element.
        return None
    return await _visible_box(element)


async def detect_captcha(session: Any) -> CaptchaInfo | None:
    """Find a visible reCAPTCHA, hCaptcha or text captcha gate on the session's page.

    A widget's checkbox frame wins over an open challenge frame. Detection
    never changes the page.
    """
    challenge: CaptchaInfo | None = None
    for index, frame in enumerate(session_frames(session)):
        if index == 0:
            continue
        role = captcha_frame_role(frame_url(frame))
        if role is None:
            continue
        box = await _frame_box(frame)
        if box is None or box["width"] < _CAPTCHA_MIN_WIDTH or box["height"] < _CAPTCHA_MIN_HEIGHT:
            continue
        if role[1] == "checkbox":
            return CaptchaInfo(provider=role[0], frame_index=index, box=box)
        if challenge is None:
            challenge = CaptchaInfo(provider=role[0], frame_index=index, box=box)
    if challenge is not None:
        return challenge
    try:
        text_captcha = await session.page.evaluate(_TEXT_CAPTCHA_DETECT)
    except Exception as exc:
        if not _is_browser_error(exc):
            raise
        # The page is navigating; there is nothing stable to solve yet.
        return None
    if text_captcha == "text":
        return CaptchaInfo(provider="text", frame_index=0, box=None)
    return None


# A page with a visible captcha and less text than this is the captcha itself.
_CAPTCHA_PAGE_MAX_TEXT_CHARS = 2000

_MAIN_TEXT_LENGTH_SCRIPT = """() => {
  const chrome = 'nav, header, footer, aside, [role=navigation], [role=menu], '
    + '[role=menubar], [role=dialog], [aria-modal=true], [role=banner], [role=contentinfo]';
  const length = (el) => ((el && el.innerText) || '').replace(/\\s+/g, ' ').trim().length;
  // Hidden chrome is already missing from the body text; innerText of a
  // hidden element falls back to its full text, so skip it.
  const rendered = (el) => (el.checkVisibility ? el.checkVisibility() : el.getClientRects().length > 0);
  const outer = [...document.querySelectorAll(chrome)].filter(
    (el) => !(el.parentElement && el.parentElement.closest(chrome)) && rendered(el)
  );
  return Math.max(0, length(document.body) - outer.reduce((sum, el) => sum + length(el), 0));
}"""


async def captcha_is_main_content(page: Any) -> bool:
    """Whether a page with a visible captcha offers nothing else to read.

    Sign-up and comment forms embed captchas into real pages; only a page
    whose rendered text is a short notice around the widget is the captcha
    itself. The rendered text excludes markup, scripts and hidden templates,
    whatever output format the fetch asked for, and site chrome around it.
    """
    characters = await page.evaluate(_MAIN_TEXT_LENGTH_SCRIPT)
    return int(characters) < _CAPTCHA_PAGE_MAX_TEXT_CHARS


class _Stop(Exception):
    def __init__(self, failure: str) -> None:
        super().__init__(failure)
        self.failure = failure


def _instruction(text: str) -> str:
    return " ".join(text.split())[:CAPTCHA_MAX_INSTRUCTION_CHARS]


def _is_browser_error(exc: Exception) -> bool:
    """Whether ``exc`` comes from the browser driver (detached frame, element timeout)."""
    return type(exc).__module__.split(".")[0] in {"playwright", "patchright"}


async def _checked(locator: Any) -> bool:
    try:
        return bool(await locator.get_attribute("aria-checked", timeout=1000) == "true")
    except Exception as exc:
        if not _is_browser_error(exc):
            raise
        # The widget frame detaches when the page moves on after a success.
        return False


class _Attempt:
    """State of one ``solve_captcha`` call."""

    def __init__(
        self,
        session: Any,
        solver: CaptchaSolverCallable,
        deadline: float,
        intensity: str,
        rng: random.Random,
    ) -> None:
        self.session = session
        self.page = session.page
        self.solver = solver
        self.deadline = deadline
        self.intensity = intensity
        self.rng = rng
        self.rounds = 0
        # Whether this attempt clicked anything in the widget yet.
        self.interacted = False
        self.gone_since: float | None = None

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def check_deadline(self) -> None:
        if self.remaining() <= 0:
            raise _Stop("still_challenged")

    async def sleep(self, seconds: float) -> None:
        self.check_deadline()
        await asyncio.sleep(min(seconds, max(self.remaining(), 0.0)))

    async def pace(self) -> None:
        """Wait between clicks the way a person moves on to the next tile."""
        if self.intensity != "off":
            await self.sleep(self.rng.uniform(0.25, 0.7))

    async def ask(self, request: dict[str, Any]) -> dict[str, Any]:
        self.check_deadline()
        try:
            async with asyncio.timeout(self.remaining()):
                response = await self.solver(request)
        except TimeoutError as exc:
            raise _Stop("still_challenged") from exc
        except Exception as exc:
            # The callable is the transport to the controller: a closed
            # connection or a controller without captcha.solve ends up here.
            raise _Stop("solver_unavailable") from exc
        if not isinstance(response, dict):
            raise _Stop("solver_unavailable")
        if response.get("ok") is True:
            return response
        error = response.get("error")
        if error == "budget_exhausted":
            raise _Stop("budget_exhausted")
        if error in _UNAVAILABLE_ERRORS:
            raise _Stop("solver_unavailable")
        raise _Stop("model_failed")

    async def capture(self, locator: Any) -> tuple[str, str]:
        """Screenshot one element in CSS pixels, so answers map to page coordinates."""
        await locator.scroll_into_view_if_needed(timeout=5000)
        image = await locator.screenshot(type="png", scale="css", timeout=10_000)
        mime = "image/png"
        if len(image) > CAPTCHA_MAX_IMAGE_BYTES:
            image = await locator.screenshot(type="jpeg", quality=80, scale="css", timeout=10_000)
            mime = "image/jpeg"
        if len(image) > CAPTCHA_MAX_IMAGE_BYTES:
            raise _Stop("unsupported")
        return base64.b64encode(image).decode("ascii"), mime

    async def click_point(self, point: tuple[float, float]) -> None:
        self.interacted = True
        async with self.session.input_lock:
            await humanizer.humanize_move(
                self.page, self.session.pointer_position, point, intensity=self.intensity
            )
            self.session.pointer_position = point
            await humanizer.humanize_press(self.page, self.intensity)

    async def click(self, locator: Any) -> None:
        await locator.scroll_into_view_if_needed(timeout=5000)
        box = await locator.bounding_box(timeout=5000)
        if not box:
            raise _Stop("still_challenged")
        # People rarely hit the exact centre of a target.
        await self.click_point(
            (
                box["x"] + box["width"] * self.rng.uniform(0.35, 0.65),
                box["y"] + box["height"] * self.rng.uniform(0.35, 0.65),
            )
        )

    async def frame(self, provider: str, role: str) -> tuple[Any, dict[str, float]] | None:
        for index, frame in enumerate(session_frames(self.session)):
            if index == 0 or captcha_frame_role(frame_url(frame)) != (provider, role):
                continue
            box = await _frame_box(frame)
            if box is not None:
                return frame, box
        return None

    async def select_tiles(
        self, tiles: Any, count: int, answer: dict[str, Any], *, selected: Callable[[Any], Any]
    ) -> list[int]:
        picked = [
            tile for tile in answer.get("tiles") or [] if type(tile) is int and 0 <= tile < count
        ]
        for tile in picked:
            cell = tiles.nth(tile)
            if await selected(cell):
                continue
            await self.click(cell)
            await self.pace()
        return picked

    async def passed(self, provider: str, checkbox: Any | None, token_field: str) -> bool:
        """Whether the widget is checked, put its token on the page, or is gone.

        A gate that submits once solved loads another page without the widget.
        That counts only after this attempt clicked in the widget and once the
        widget stayed away for ``_WIDGET_GONE_SECONDS``.
        """
        if checkbox is not None and await _checked(checkbox):
            return True
        try:
            token = await self.page.evaluate(
                "(name) => document.querySelector(`[name=\"${name}\"]`)?.value || ''",
                token_field,
            )
        except Exception as exc:
            if not _is_browser_error(exc):
                raise
            # The page is navigating away from the gate.
            token = ""
        if token:
            return True
        gone = (
            self.interacted
            and await self.frame(provider, "checkbox") is None
            and await self.frame(provider, "challenge") is None
        )
        if not gone:
            self.gone_since = None
            return False
        now = time.monotonic()
        if self.gone_since is None:
            self.gone_since = now
        return now - self.gone_since >= _WIDGET_GONE_SECONDS

    # reCAPTCHA v2 -------------------------------------------------------

    async def recaptcha(self) -> bool:
        anchor = await self.frame("recaptcha", "checkbox")
        checkbox = anchor[0].locator("#recaptcha-anchor") if anchor is not None else None
        if await self.passed("recaptcha", checkbox, "g-recaptcha-response"):
            return True
        if checkbox is not None:
            await self.click(checkbox)
        for _ in range(MAX_CHALLENGE_ROUNDS):
            challenge = await self.recaptcha_challenge(checkbox)
            if challenge is None:
                return True
            self.rounds += 1
            await self.answer_recaptcha(challenge)
        return await self.recaptcha_challenge(checkbox) is None

    async def recaptcha_challenge(self, checkbox: Any | None) -> Any | None:
        """Wait until reCAPTCHA passes (``None``) or shows an image challenge."""
        waited = 0.0
        while True:
            if await self.passed("recaptcha", checkbox, "g-recaptcha-response"):
                return None
            found = await self.frame("recaptcha", "challenge")
            if found is not None:
                frame = found[0]
                table = frame.locator("table[class*='rc-imageselect-table']")
                if await table.count() and await table.first.is_visible():
                    loading = frame.locator("td.rc-imageselect-dynamic-selected")
                    if not await loading.count():
                        return frame
            if waited >= _CHALLENGE_WAIT_SECONDS:
                # A visible challenge without an image grid is audio or a new type.
                raise _Stop("unsupported" if found is not None else "still_challenged")
            await self.sleep(_POLL_SECONDS)
            waited += _POLL_SECONDS

    async def answer_recaptcha(self, frame: Any) -> None:
        table = frame.locator("table[class*='rc-imageselect-table']").first
        tiles = table.locator("td")
        rows = await table.locator("tr").count()
        count = await tiles.count()
        if rows < 1 or count < rows or count % rows:
            raise _Stop("unsupported")
        instruction = _instruction(
            await frame.locator(".rc-imageselect-instructions").first.inner_text(timeout=5000)
        )
        dynamic = "none left" in instruction.lower()

        async def selected(cell: Any) -> bool:
            return "rc-imageselect-tileselected" in (await cell.get_attribute("class") or "")

        for _ in range(MAX_DYNAMIC_ROUNDS):
            image, mime = await self.capture(table)
            answer = await self.ask(
                {
                    "kind": "grid",
                    "image_b64": image,
                    "mime": mime,
                    "instruction": instruction,
                    "grid": {"rows": rows, "cols": count // rows},
                    "provider": "recaptcha",
                }
            )
            picked = await self.select_tiles(tiles, count, answer, selected=selected)
            replaced = frame.locator("td.rc-imageselect-dynamic-selected")
            dynamic = dynamic or bool(await replaced.count())
            if not dynamic or not picked:
                break
            await self.wait_replaced(replaced)
        await self.click(frame.locator("#recaptcha-verify-button"))
        # Let the widget take the answer before the next state check.
        await self.sleep(1.0)

    async def wait_replaced(self, replacing: Any) -> None:
        waited = 0.0
        while await replacing.count() and waited < _TILE_REPLACE_WAIT_SECONDS:
            await self.sleep(_POLL_SECONDS)
            waited += _POLL_SECONDS
        # New tiles fade in after their placeholder goes.
        await self.sleep(0.5)

    # hCaptcha -----------------------------------------------------------

    async def hcaptcha(self) -> bool:
        anchor = await self.frame("hcaptcha", "checkbox")
        checkbox = anchor[0].locator("#checkbox") if anchor is not None else None
        if await self.passed("hcaptcha", checkbox, "h-captcha-response"):
            return True
        if checkbox is not None:
            await self.click(checkbox)
        for _ in range(MAX_CHALLENGE_ROUNDS):
            challenge = await self.hcaptcha_challenge(checkbox)
            if challenge is None:
                return True
            self.rounds += 1
            await self.answer_hcaptcha(*challenge)
        return await self.hcaptcha_challenge(checkbox) is None

    async def hcaptcha_challenge(self, checkbox: Any | None) -> tuple[Any, dict[str, float]] | None:
        waited = 0.0
        while True:
            if await self.passed("hcaptcha", checkbox, "h-captcha-response"):
                return None
            found = await self.frame("hcaptcha", "challenge")
            if found is not None and await found[0].locator(".button-submit").count():
                return found
            if waited >= _CHALLENGE_WAIT_SECONDS:
                raise _Stop("still_challenged")
            await self.sleep(_POLL_SECONDS)
            waited += _POLL_SECONDS

    async def answer_hcaptcha(self, frame: Any, box: dict[str, float]) -> None:
        prompt = frame.locator(".prompt-text")
        instruction = _instruction(
            await prompt.first.inner_text(timeout=5000) if await prompt.count() else ""
        )
        tiles = frame.locator(".task-grid .task-image")
        count = await tiles.count()
        if count >= 4:
            columns = {
                round(float(found["x"]) / 8)
                for index in range(count)
                if (found := await tiles.nth(index).bounding_box()) is not None
            }
            cols = max(len(columns), 1)

            async def selected(cell: Any) -> bool:
                return bool(await cell.get_attribute("aria-pressed") == "true")

            image, mime = await self.capture(frame.locator(".task-grid").first)
            answer = await self.ask(
                {
                    "kind": "grid",
                    "image_b64": image,
                    "mime": mime,
                    "instruction": instruction,
                    "grid": {"rows": math.ceil(count / cols), "cols": cols},
                    "provider": "hcaptcha",
                }
            )
            await self.select_tiles(tiles, count, answer, selected=selected)
        else:
            shot = await self.page.screenshot(type="png", scale="css", clip=box, timeout=10_000)
            if len(shot) > CAPTCHA_MAX_IMAGE_BYTES:
                raise _Stop("unsupported")
            answer = await self.ask(
                {
                    "kind": "points",
                    "image_b64": base64.b64encode(shot).decode("ascii"),
                    "mime": "image/png",
                    "instruction": instruction,
                    "grid": None,
                    "provider": "hcaptcha",
                }
            )
            for point in answer.get("points") or []:
                if not (
                    isinstance(point, list)
                    and len(point) == 2
                    and all(isinstance(value, int | float) for value in point)
                ):
                    raise _Stop("model_failed")
                x, y = float(point[0]), float(point[1])
                # Points are CSS pixels of the frame screenshot.
                await self.click_point(
                    (
                        box["x"] + min(max(x, 0.0), box["width"] - 1),
                        box["y"] + min(max(y, 0.0), box["height"] - 1),
                    )
                )
                await self.pace()
        await self.click(frame.locator(".button-submit").first)
        await self.sleep(1.0)

    # Text captcha ----------------------------------------------------------

    async def text(self) -> bool:
        for _ in range(_MAX_TEXT_ROUNDS):
            if not await self.text_captcha_present():
                return True
            image = self.page.locator(f"img[{_TEXT_MARK}='image']").first
            field = self.page.locator(f"input[{_TEXT_MARK}='field']").first
            hint = " ".join(
                value
                for value in (
                    await field.get_attribute("aria-label"),
                    await field.get_attribute("placeholder"),
                )
                if value
            )
            encoded, mime = await self.capture(image)
            self.rounds += 1
            answer = await self.ask(
                {
                    "kind": "text",
                    "image_b64": encoded,
                    "mime": mime,
                    "instruction": _instruction(hint),
                    "grid": None,
                    "provider": "other",
                }
            )
            text = answer.get("text")
            if not isinstance(text, str) or not text:
                raise _Stop("model_failed")
            async with self.session.input_lock:
                await humanizer.humanize_fill(self.page, field, text, intensity=self.intensity)
                await field.press("Enter")
            # The gate usually navigates; give it time to replace the page.
            await self.sleep(1.5)
            await self.page.wait_for_load_state(
                "domcontentloaded", timeout=max(self.remaining(), 0.1) * 1000
            )
        return not await self.text_captcha_present()

    async def text_captcha_present(self) -> bool:
        """Find and mark the gate's image and field; runs only with a solver."""
        try:
            return bool(await self.page.evaluate(_TEXT_CAPTCHA_MARK) == "text")
        except Exception as exc:
            if not _is_browser_error(exc):
                raise
            # The page is still navigating away from the submitted form.
            await self.sleep(0.5)
            return bool(await self.page.evaluate(_TEXT_CAPTCHA_MARK) == "text")


async def solve_captcha(
    session: Any,
    *,
    solver: CaptchaSolverCallable | None,
    deadline: float,
    intensity: str = "low",
    info: CaptchaInfo | None = None,
    rng: random.Random | None = None,
) -> CaptchaSolveOutcome:
    """Solve the captcha on ``session``'s page before ``deadline`` (``time.monotonic``).

    ``solver`` is the tool context's ``_captcha_solve_rpc``; without it nothing
    on the page is touched. ``info`` skips detection when the caller already
    has it. Without a captcha the outcome has ``provider=None`` and failure
    ``unsupported``.
    """
    try:
        # Every browser wait (detection, locators, screenshots, the input lock)
        # ends at the deadline too.
        async with asyncio.timeout(max(deadline - time.monotonic(), 0.0)):
            found = info or await detect_captcha(session)
    except TimeoutError:
        return CaptchaSolveOutcome(
            solved=False, rounds=0, provider=None, failure="still_challenged"
        )
    if found is None:
        return CaptchaSolveOutcome(solved=False, rounds=0, provider=None, failure="unsupported")
    if solver is None:
        return CaptchaSolveOutcome(
            solved=False, rounds=0, provider=found.provider, failure="solver_unavailable"
        )
    attempt = _Attempt(session, solver, deadline, intensity, rng or random.Random())
    try:
        async with asyncio.timeout(max(deadline - time.monotonic(), 0.0)):
            if found.provider == "recaptcha":
                solved = await attempt.recaptcha()
            elif found.provider == "hcaptcha":
                solved = await attempt.hcaptcha()
            else:
                solved = await attempt.text()
    except TimeoutError:
        return CaptchaSolveOutcome(
            solved=False, rounds=attempt.rounds, provider=found.provider, failure="still_challenged"
        )
    except _Stop as stop:
        return CaptchaSolveOutcome(
            solved=False, rounds=attempt.rounds, provider=found.provider, failure=stop.failure
        )
    except Exception as exc:
        if not _is_browser_error(exc):
            raise
        # The widget changed under the solver (re-rendered, detached, closed).
        return CaptchaSolveOutcome(
            solved=False, rounds=attempt.rounds, provider=found.provider, failure="still_challenged"
        )
    return CaptchaSolveOutcome(
        solved=solved,
        rounds=attempt.rounds,
        provider=found.provider,
        failure=None if solved else "still_challenged",
    )
