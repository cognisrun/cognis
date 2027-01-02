"""``executor.self_test``: a fixed, read-only proof that this executor can work.

It runs one fixed command in the workspace and reports whether the configured browser
is installed where a launch finds it (:meth:`BrowserManager.browser_installation_check`,
which asks the driver's browser registry and never installs), plus the driver package's
version from its metadata. No browser is started; the first browser tool call proves a
launch works. Nothing comes from the caller, nothing leaves the machine, and the result
holds only stable codes, timings and version numbers.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from cognis.models.tool import (
    SELF_TEST_VERSION_PATTERN,
    BrowserDriver,
    SelfTestCheck,
    SelfTestResult,
)
from cognis.tools.executor.browser.manager import BROWSER_MANAGER_KEY, BrowserManager

logger = logging.getLogger(__name__)

COMMAND_TIMEOUT_SECONDS = 15.0
_MARKER = "cognis-self-test"


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _workspace(runtime_metadata: dict[str, Any]) -> Path:
    raw = runtime_metadata.get("workspace_root") or runtime_metadata.get("working_directory")
    if isinstance(raw, str) and raw.strip():
        return Path(os.path.expanduser(raw))
    return Path.cwd()


async def _command_check(runtime_metadata: dict[str, Any]) -> SelfTestCheck:
    started = time.monotonic()
    workspace = _workspace(runtime_metadata)
    if not workspace.is_dir():
        return SelfTestCheck(status="failed", code="workspace_missing")
    shell = shutil.which("sh")
    if shell is None:
        return SelfTestCheck(status="failed", code="shell_missing")
    try:
        process = await asyncio.create_subprocess_exec(
            shell,
            "-c",
            f"echo {_MARKER}",
            cwd=workspace,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        logger.warning("executor self-test: command could not start", exc_info=True)
        return SelfTestCheck(status="failed", code="command_not_started")
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), COMMAND_TIMEOUT_SECONDS)
    except TimeoutError:
        process.kill()
        await process.wait()
        return SelfTestCheck(status="failed", code="command_timeout")
    if process.returncode != 0 or stdout.decode(errors="replace").strip() != _MARKER:
        return SelfTestCheck(status="failed", code="command_failed")
    return SelfTestCheck(status="passed", latency_ms=_elapsed_ms(started))


def _driver_version(driver: BrowserDriver) -> str | None:
    """The installed driver package's version, when it is a plain dotted number."""
    try:
        version = importlib.metadata.version(driver)
    except importlib.metadata.PackageNotFoundError:
        return None
    return version if re.fullmatch(SELF_TEST_VERSION_PATTERN, version) else None


async def _browser_check(runtime_metadata: dict[str, Any]) -> SelfTestCheck:
    manager = runtime_metadata.get(BROWSER_MANAGER_KEY)
    if not isinstance(manager, BrowserManager) or not manager.enabled:
        return SelfTestCheck(status="skipped", code="browser_disabled")
    started = time.monotonic()
    driver: BrowserDriver = "patchright" if manager.runtime == "patchright" else "playwright"
    found = SelfTestCheck(status="failed", driver=driver, driver_version=_driver_version(driver))
    try:
        check = await manager.browser_installation_check()
    except ValueError:
        logger.warning("executor self-test: browser settings not understood", exc_info=True)
        return found.model_copy(update={"code": "browser_check_failed"})
    if check.status == "check_failed":
        logger.warning("executor self-test: browser check failed: %s", check.reason)
        return found.model_copy(update={"code": "browser_check_failed"})
    if check.status == "not_installed":
        return found.model_copy(update={"code": "browser_not_installed"})
    return found.model_copy(
        update={"status": "passed", "code": "browser_ready", "latency_ms": _elapsed_ms(started)}
    )


async def run_self_test(runtime_metadata: dict[str, Any]) -> SelfTestResult:
    """Run the command and browser checks one after the other."""
    return SelfTestResult(
        command=await _command_check(runtime_metadata),
        browser=await _browser_check(runtime_metadata),
    )
