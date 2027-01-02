"""The executor self-test reports the browser as the installation check sees it."""

from __future__ import annotations

import importlib.metadata
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from cognis.executor.self_test import run_self_test
from cognis.models.tool import SelfTestResult
from cognis.tools.executor.browser.install import BrowserCheck
from cognis.tools.executor.browser.manager import BROWSER_MANAGER_KEY, BrowserManager


class _Readiness:
    """The install module's installation check, answering what the test says."""

    def __init__(self, answer: BrowserCheck | Exception) -> None:
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> BrowserCheck:
        self.calls.append({**kwargs, "headless_modes": tuple(kwargs["headless_modes"])})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def readiness(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Fake the installation check where the manager calls it; launches must not run."""

    async def no_launch_preparation(**_kwargs: Any) -> tuple[bool, str]:
        raise AssertionError("the self-test must not prepare a launch")

    def install(answer: BrowserCheck | Exception) -> _Readiness:
        fake = _Readiness(answer)
        monkeypatch.setattr("cognis.tools.executor.browser.manager.check_browser_installed", fake)
        for name in ("ensure_browser_runtime", "ensure_playwright_browser"):
            monkeypatch.setattr(
                f"cognis.tools.executor.browser.manager.{name}", no_launch_preparation
            )
        return fake

    return install


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Every process the self-test starts; asyncio starts its own through Popen too."""
    started: list[tuple[Any, ...]] = []

    class Recorded(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, args: Any, *rest: Any, **kwargs: Any) -> None:
            started.append(tuple(args) if isinstance(args, list | tuple) else (args,))
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    return started


def _manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **options: Any) -> BrowserManager:
    manager = BrowserManager(profile_base_dir=str(tmp_path / "profiles"), **options)

    def no_driver() -> Any:
        raise AssertionError("the self-test must not start a browser driver")

    monkeypatch.setattr(manager, "_resolve_async_playwright", no_driver)
    return manager


async def _browser(manager: BrowserManager, tmp_path: Path) -> Any:
    result = await run_self_test({BROWSER_MANAGER_KEY: manager, "workspace_root": str(tmp_path)})
    # What the controller accepts: the strict contract, after the JSON round trip.
    SelfTestResult.model_validate(json.loads(result.model_dump_json()))
    return result.browser


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "asked"),
    [
        (
            {"runtime": "patchright", "channel": "chrome", "auto_install": True},
            {
                "runtime": "patchright",
                "engine": "chromium",
                "channel": "chrome",
                "headless_modes": (True,),
            },
        ),
        # Headed launches allowed: their browser must be there too.
        (
            {"runtime": "playwright", "channel": None, "headed_allowed": True},
            {
                "runtime": "playwright",
                "engine": "chromium",
                "channel": None,
                "headless_modes": (True, False),
            },
        ),
    ],
)
@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        (BrowserCheck("ready", "available"), "passed", "browser_ready"),
        (
            BrowserCheck("not_installed", "Channel 'chrome' requires a system browser"),
            "failed",
            "browser_not_installed",
        ),
        (BrowserCheck("check_failed", "driver_timeout"), "failed", "browser_check_failed"),
    ],
)
async def test_the_browser_check_reports_what_the_installation_check_says(
    readiness: Any,
    processes: list[tuple[Any, ...]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    options: dict[str, Any],
    asked: dict[str, Any],
    answer: BrowserCheck,
    status: str,
    code: str,
) -> None:
    fake = readiness(answer)
    manager = _manager(monkeypatch, tmp_path, **options)

    check = await _browser(manager, tmp_path)

    assert (check.status, check.code) == (status, code)
    driver = options["runtime"]
    assert (check.driver, check.driver_version) == (driver, importlib.metadata.version(driver))
    assert fake.calls == [asked]
    # The only process is the command check's own.
    assert [args[:2] for args in processes] == [(processes[0][0], "-c")]
    assert Path(processes[0][0]).name == "sh"


@pytest.mark.asyncio
async def test_a_disabled_browser_is_skipped_without_asking(
    readiness: Any,
    processes: list[tuple[Any, ...]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = readiness(BrowserCheck("ready", "available"))
    check = await _browser(_manager(monkeypatch, tmp_path, enabled=False), tmp_path)
    assert (check.status, check.code, check.driver) == ("skipped", "browser_disabled", None)
    assert fake.calls == []


@pytest.mark.asyncio
async def test_settings_the_readiness_check_rejects_fail_the_check(
    readiness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readiness(ValueError("Unsupported browser engine"))
    check = await _browser(_manager(monkeypatch, tmp_path, runtime="patchright"), tmp_path)
    assert (check.status, check.code) == ("failed", "browser_check_failed")


@pytest.mark.asyncio
async def test_a_driver_without_package_metadata_reports_no_version(
    readiness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readiness(
        BrowserCheck("not_installed", "Patchright Python package unavailable: ModuleNotFoundError")
    )

    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    check = await _browser(_manager(monkeypatch, tmp_path, runtime="patchright"), tmp_path)
    assert (check.code, check.driver, check.driver_version) == (
        "browser_not_installed",
        "patchright",
        None,
    )
