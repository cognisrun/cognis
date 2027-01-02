"""Contract with the real bundled Patchright and Playwright drivers, without downloads.

The installation check asks the drivers' private browser registry modules, and the
launch relies on the drivers' directory layout and default location. A driver
version that changes either fails here instead of in production.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from cognis.tools.executor.browser import install
from cognis.tools.executor.browser.install import (
    RUNTIME_PATCHRIGHT,
    RUNTIME_PLAYWRIGHT,
    check_browser_installed,
    driver_default_browsers_path,
    launch_browsers_path,
)

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="layout fixtures are for Linux"
)

RUNTIMES = (RUNTIME_PATCHRIGHT, RUNTIME_PLAYWRIGHT)
NAMES = ("chromium", "chromium-headless-shell")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    return home


async def _registry(runtime: str, browsers_path: str | None) -> dict[str, str]:
    found = await install._probe_registry(runtime, NAMES, browsers_path)  # noqa: SLF001
    assert {entry.browser for entry in found.values()} == {"chromium"}
    paths = {name: entry.path for name, entry in found.items()}
    assert all(paths.values()), paths
    return {name: str(path) for name, path in paths.items()}


def _legacy_root() -> Path:
    """Playwright's documented default on Linux: $XDG_CACHE_HOME/ms-playwright."""
    return Path(os.environ["XDG_CACHE_HOME"]) / "ms-playwright"


def _install_like_the_driver(root: Path, executable: str) -> None:
    """What a finished download leaves: the executable and its directory's marker."""
    path = Path(executable)
    assert path.is_relative_to(root), (root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    browser_dir = root / path.relative_to(root).parts[0]
    (browser_dir / "INSTALLATION_COMPLETE").write_text("")


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_the_driver_default_location_is_the_legacy_cache(runtime: str, home: Path) -> None:
    paths = await _registry(runtime, None)

    assert driver_default_browsers_path() == _legacy_root()
    assert all(Path(path).is_relative_to(_legacy_root()) for path in paths.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_an_image_location_is_found_and_wins_over_the_legacy_cache(
    runtime: str, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    image = tmp_path / "image" / "ms-playwright"
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(image))
    for root, browsers_path in ((image, str(image)), (_legacy_root(), None)):
        for executable in (await _registry(runtime, browsers_path)).values():
            _install_like_the_driver(root, executable)

    check = await check_browser_installed(
        runtime=runtime, channel=None, headless_modes=(True, False)
    )

    assert check.status == "ready"
    for headless in (True, False):
        assert launch_browsers_path(
            runtime=runtime, engine="chromium", channel=None, headless=headless
        ) == str(image)


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_browsers_only_in_the_legacy_cache_are_found_and_launched_from_there(
    runtime: str, home: Path
) -> None:
    for executable in (await _registry(runtime, None)).values():
        _install_like_the_driver(_legacy_root(), executable)

    check = await check_browser_installed(
        runtime=runtime, channel=None, headless_modes=(True, False)
    )

    assert check.status == "ready"
    for headless in (True, False):
        assert launch_browsers_path(
            runtime=runtime, engine="chromium", channel=None, headless=headless
        ) == str(_legacy_root())


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_nothing_installed_is_reported_as_not_installed(runtime: str, home: Path) -> None:
    check = await check_browser_installed(runtime=runtime, channel=None)

    assert check.status == "not_installed"
