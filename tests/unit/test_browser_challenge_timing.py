"""Think time and the last checks before the automatic Turnstile checkbox click."""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from cognis.tools.executor.browser.challenge import click_turnstile_checkbox, turnstile_widget
from cognis.tools.executor.browser.human_timing import HumanTiming

_FRAME_BOX = {"x": 100.0, "y": 200.0, "width": 300.0, "height": 65.0}
_CHECKBOX_BOX = {"x": 120.0, "y": 220.0, "width": 24.0, "height": 24.0}


class _Overlay:
    """An overlay that appears while the checks before the press run.

    ``layer`` is ``page`` (over the widget frame) or ``frame`` (inside it, over
    the checkbox). It appears ``on_resolve`` (while the checkbox is resolved),
    ``on_lookup`` (while the widget position is read after that) or
    ``on_dispose`` (while the checkbox handle is released).
    """

    def __init__(self, layer: str = "", appears: str = "") -> None:
        self.layer = layer
        self.appears = appears
        self.resolved = False
        self.shown = False

    def covers(self, layer: str) -> bool:
        return self.shown and self.layer == layer


class _Element:
    def __init__(self, overlay: _Overlay) -> None:
        self._overlay = overlay

    async def bounding_box(self) -> dict[str, float]:
        return dict(_FRAME_BOX)

    async def evaluate(self, *_: Any) -> bool:
        return not self._overlay.covers("page")  # whether the widget frame is topmost


class _CheckboxHandle:
    def __init__(self, overlay: _Overlay) -> None:
        self._overlay = overlay

    async def evaluate(self, *_: Any) -> bool:
        return not self._overlay.covers("frame")  # whether the checkbox is topmost

    async def bounding_box(self) -> dict[str, float]:
        return dict(_CHECKBOX_BOX)

    async def dispose(self) -> None:
        if self._overlay.appears == "on_dispose":
            self._overlay.shown = True


class _Checkbox:
    def __init__(self, overlay: _Overlay) -> None:
        self._overlay = overlay

    async def count(self) -> int:
        if self._overlay.resolved and self._overlay.appears == "on_lookup":
            self._overlay.shown = True
        return 1

    async def is_visible(self) -> bool:
        return True

    async def bounding_box(self) -> dict[str, float]:
        return dict(_CHECKBOX_BOX)

    async def element_handle(self, **_: Any) -> _CheckboxHandle:
        self._overlay.resolved = True
        if self._overlay.appears == "on_resolve":
            self._overlay.shown = True
        return _CheckboxHandle(self._overlay)


class _WidgetFrame:
    url = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/turnstile"

    def __init__(self, overlay: _Overlay) -> None:
        self._overlay = overlay

    async def frame_element(self) -> _Element:
        return _Element(self._overlay)

    def locator(self, selector: str) -> _Checkbox:
        return _Checkbox(self._overlay)


class _Mouse:
    def __init__(self, events: list[str], overlay: _Overlay) -> None:
        self._events = events
        self._overlay = overlay

    async def move(self, *_: Any, **__: Any) -> None:
        self._events.append("move")

    async def down(self, **_: Any) -> None:
        self._events.append("down on overlay" if self._overlay.shown else "down")

    async def up(self, **_: Any) -> None:
        self._events.append("up")


class _Page:
    def __init__(self, events: list[str], overlay: _Overlay) -> None:
        self.url = "https://shop.example.org/"
        self.frames = [object(), _WidgetFrame(overlay)]
        self.mouse = _Mouse(events, overlay)


class _Session:
    def __init__(self, events: list[str], overlay: _Overlay | None = None) -> None:
        self.page = _Page(events, overlay or _Overlay())
        self.document_response = object()
        self.pointer_position: tuple[float, float] | None = None
        self.input_lock = asyncio.Lock()


def _recording_timing(intensity: str, events: list[str]) -> HumanTiming:
    async def record(seconds: float) -> None:
        events.append("think")

    return HumanTiming(intensity, rng=random.Random(2), sleep=record)


async def test_turnstile_click_thinks_before_the_pointer_moves() -> None:
    events: list[str] = []
    session = _Session(events)
    widget = await turnstile_widget(session)
    assert widget is not None

    clicked = await click_turnstile_checkbox(
        session, widget, intensity="off", timing=_recording_timing("normal", events)
    )

    assert clicked
    assert events == ["think", "move", "down", "up"]


async def test_turnstile_click_without_timing_has_no_think_time_when_input_is_not_humanized() -> (
    None
):
    events: list[str] = []
    session = _Session(events)
    widget = await turnstile_widget(session)
    assert widget is not None

    clicked = await click_turnstile_checkbox(session, widget, intensity="off")

    assert clicked
    assert events == ["move", "down", "up"]


@pytest.mark.parametrize("layer", ["page", "frame"])
@pytest.mark.parametrize("appears", ["on_resolve", "on_lookup"])
async def test_turnstile_click_is_not_pressed_on_an_overlay_shown_during_the_checks(
    layer: str, appears: str
) -> None:
    events: list[str] = []
    session = _Session(events, _Overlay(layer, appears))
    widget = await turnstile_widget(session)
    assert widget is not None

    clicked = await click_turnstile_checkbox(session, widget, intensity="off")

    assert not clicked
    assert events == ["move"]


async def test_turnstile_click_presses_before_the_checkbox_handle_is_released() -> None:
    events: list[str] = []
    session = _Session(events, _Overlay("page", "on_dispose"))
    widget = await turnstile_widget(session)
    assert widget is not None

    clicked = await click_turnstile_checkbox(session, widget, intensity="off")

    assert clicked
    assert events == ["move", "down", "up"]
