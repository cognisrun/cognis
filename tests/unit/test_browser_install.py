"""Browser install, launch location and installation check of the executor.

The driver is faked at its process boundary: a shell script stands in for the
driver's Node and answers like its browser registry (``<root>/<name>/<name>``
for downloaded browsers, a fixed path for system Chrome). No browser is
downloaded. ``test_browser_driver_contract.py`` checks the real drivers.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from cognis.tools.executor.browser import install
from cognis.tools.executor.browser.install import (
    _INSTALLABLE_CHANNELS,
    _SYSTEM_BROWSER_CHANNELS,
    RUNTIME_PATCHRIGHT,
    RUNTIME_PLAYWRIGHT,
    _install_target,
    _is_sudo_failure,
    browsers_path_for_launch,
    check_browser_installed,
    ensure_browser_runtime,
    launch_browsers_path,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="fake driver is a POSIX shell script")


def _revision(runtime: str, name: str) -> str:
    """The revision the installed driver's own manifest names."""
    package = Path(__import__(runtime).__file__).parent / "driver" / "package"
    manifest = json.loads((package / "browsers.json").read_text())
    return next(entry["revision"] for entry in manifest["browsers"] if entry["name"] == name)


def _complete(root: Path, runtime: str, name: str) -> None:
    """A finished driver download of *name* under *root*."""
    directory = root / f"{name.replace('-', '_')}-{_revision(runtime, name)}"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "INSTALLATION_COMPLETE").write_text("")


def _put(path: Path, *, executable: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755 if executable else 0o644)


_FAKE_NODE = """#!/bin/sh
# Called as: node -e <script> <package> <names...>
env > "{dump}"
echo $$ > "{pidfile}"
mode="$(cat "{mode}")"
case "$mode" in
  sleep) sleep 60 & echo $! >> "{pidfile}"; wait; exit 0 ;;
  exit3) exit 3 ;;
  crash) echo "secret-looking stderr $HOME" >&2; exit 1 ;;
  garbage) echo "not json"; exit 0 ;;
esac
shift 3
case "$(uname)" in Darwin) cache="$HOME/Library/Caches" ;; *) cache="$HOME/.cache" ;; esac
root="${{PLAYWRIGHT_BROWSERS_PATH:-$cache/ms-playwright}}"
out="{{"; sep=""
for name in "$@"; do
  case "$name" in
    chrome) if [ -e "{chrome}" ]; then p='"{chrome}"'; else p=null; fi; b='"chromium"' ;;
    firefox|webkit) p="\\"$root/$name/$name\\""; b="\\"$name\\"" ;;
    ffmpeg) p="\\"$root/$name/$name\\""; b=null ;;
    *) p="\\"$root/$name/$name\\""; b='"chromium"' ;;
  esac
  out="$out$sep\\"$name\\": {{\\"path\\": $p, \\"browser\\": $b}}"; sep=","
done
printf '%s}}' "$out"
"""


class _Driver:
    """The fake driver process and what it saw."""

    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path / "driver"
        self.dir.mkdir()
        self.dump = self.dir / "env"
        self.pidfile = self.dir / "pids"
        self.mode_file = self.dir / "mode"
        self.chrome = tmp_path / "opt" / "google" / "chrome" / "chrome"
        self.node = self.dir / "node"
        self.node.write_text(
            _FAKE_NODE.format(
                dump=self.dump, pidfile=self.pidfile, mode=self.mode_file, chrome=self.chrome
            )
        )
        self.node.chmod(0o755)
        self.mode("paths")

    def mode(self, value: str) -> None:
        self.mode_file.write_text(value)

    def seen_env(self) -> dict[str, str]:
        lines = self.dump.read_text().splitlines()
        return dict(line.split("=", 1) for line in lines if "=" in line)

    def pids(self) -> list[int]:
        return [int(line) for line in self.pidfile.read_text().split()]


def _alive(pid: int) -> bool:
    """Running, not a zombie waiting for whichever process adopted it to reap it."""
    stat = Path(f"/proc/{pid}/stat")
    if stat.parent.parent.is_dir() and Path("/proc/self").exists():
        try:
            return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except FileNotFoundError:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    return home


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home: Path) -> _Driver:
    fake = _Driver(tmp_path)
    for runtime in (RUNTIME_PATCHRIGHT, RUNTIME_PLAYWRIGHT):
        # Import the real transport first: it binds compute_driver_executable by
        # name at import and must keep the real driver for later tests.
        __import__(f"{runtime}.async_api")
        module = __import__(f"{runtime}._impl._driver", fromlist=["x"])
        real_cli = module.compute_driver_executable()[1]
        monkeypatch.setattr(
            module, "compute_driver_executable", lambda cli=real_cli: (str(fake.node), cli)
        )
    return fake


def _cache(tmp_path: Path) -> Path:
    return tmp_path / "data" / "cache" / "browser"


def _legacy(home: Path) -> Path:
    cache = home / "Library" / "Caches" if sys.platform == "darwin" else home / ".cache"
    return cache / "ms-playwright"


def _at(root: Path, name: str) -> Path:
    """Where the fake driver says *name* lives under *root*."""
    return root / name / name


@pytest.fixture
def no_install(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Fail any install; record attempts."""
    runs: list[tuple[Any, ...]] = []

    real = install._run_bounded  # noqa: SLF001

    async def _record(argv: Any, **kwargs: Any) -> Any:
        if _is_probe(argv):
            return await real(argv, **kwargs)
        runs.append(tuple(argv))
        raise AssertionError("no install may run")

    monkeypatch.setattr(install, "_run_bounded", _record)
    return runs


def _is_probe(argv: Any) -> bool:
    """A registry probe (``node -e ...``), which the fake driver answers."""
    return list(argv[1:2]) == ["-e"]


# ---------------------------------------------------------------------------
# Installation check (self-test): the driver's registry, never an install
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_check_reports_a_missing_browser_and_installs_nothing(
    driver: _Driver, tmp_path: Path
) -> None:
    check = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel=None)

    assert check.status == "not_installed"
    assert str(_at(_cache(tmp_path), "chromium-headless-shell")) in check.reason
    assert "browser-install --runtime patchright" in check.reason


@pytest.mark.asyncio
async def test_check_looks_in_the_image_location_for_the_default_chromium_channel(
    driver: _Driver, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    image = tmp_path / "ms-playwright"
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(image))
    monkeypatch.setenv("COGNIS_EXECUTOR_DEFAULT_BROWSER_CHANNEL", "chromium")

    missing = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel="chromium")
    _put(_at(image, "chromium"))
    shipped = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel="chromium")

    assert missing.status == "not_installed"
    assert shipped.status == "ready"
    assert driver.seen_env()["PLAYWRIGHT_BROWSERS_PATH"] == str(image)


def _download(root: Path, runtime: str, name: str, *, executable: bool = True) -> None:
    """A finished download: the marker, and the executable where the driver says."""
    _complete(root, runtime, name)
    if executable:
        _put(_at(root, name))


@pytest.mark.asyncio
async def test_check_finds_browsers_in_the_legacy_location(driver: _Driver, home: Path) -> None:
    _download(_legacy(home), RUNTIME_PATCHRIGHT, "chromium-headless-shell")

    check = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel=None)

    assert check.status == "ready"


@pytest.mark.asyncio
async def test_check_looks_for_each_mode_where_its_launch_looks(
    driver: _Driver, home: Path, tmp_path: Path
) -> None:
    """Headless shell complete in the Cognis cache, full Chromium only in the legacy one."""
    _download(_cache(tmp_path), RUNTIME_PATCHRIGHT, "chromium-headless-shell")
    _download(_legacy(home), RUNTIME_PATCHRIGHT, "chromium")

    check = await check_browser_installed(
        runtime=RUNTIME_PATCHRIGHT, channel=None, headless_modes=(True, False)
    )

    assert check.status == "ready"


@pytest.mark.asyncio
async def test_check_agrees_with_a_launch_that_a_marked_but_missing_binary_shadows(
    driver: _Driver, home: Path, tmp_path: Path
) -> None:
    _download(_cache(tmp_path), RUNTIME_PATCHRIGHT, "chromium-headless-shell", executable=False)
    _download(_legacy(home), RUNTIME_PATCHRIGHT, "chromium-headless-shell")

    check = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel=None)

    # The launch uses the configured location, where the binary is missing.
    assert launch_browsers_path(
        runtime=RUNTIME_PATCHRIGHT, engine="chromium", channel=None, headless=True
    ) == str(_cache(tmp_path))
    assert check.status == "not_installed"


@pytest.mark.asyncio
async def test_check_needs_only_the_executable_of_the_allowed_launch_modes(
    driver: _Driver, tmp_path: Path
) -> None:
    _put(_at(_cache(tmp_path), "chromium-headless-shell"))

    headless_only = await check_browser_installed(
        runtime=RUNTIME_PATCHRIGHT, channel=None, headless_modes=(True,)
    )
    with_headed = await check_browser_installed(
        runtime=RUNTIME_PATCHRIGHT, channel=None, headless_modes=(True, False)
    )

    assert headless_only.status == "ready"
    assert with_headed.status == "not_installed"
    assert str(_at(_cache(tmp_path), "chromium")) in with_headed.reason


@pytest.mark.asyncio
async def test_check_requires_the_executable_bit(driver: _Driver, tmp_path: Path) -> None:
    _put(_at(_cache(tmp_path), "chromium-headless-shell"), executable=False)

    check = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel=None)

    assert check.status == "not_installed"


@pytest.mark.asyncio
async def test_check_finds_system_chrome_at_the_driver_path_not_on_path(
    driver: _Driver, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _put(tmp_path / "bin" / "google-chrome-stable")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")

    on_path_only = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel="chrome")
    _put(driver.chrome)
    installed = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel="chrome")

    assert on_path_only.status == "not_installed"
    assert "found it in none of its install locations" in on_path_only.reason
    assert installed.status == "ready"


@pytest.mark.asyncio
async def test_check_rejects_a_channel_of_another_engine(driver: _Driver, tmp_path: Path) -> None:
    check = await check_browser_installed(
        runtime=RUNTIME_PLAYWRIGHT, engine="chromium", channel="ffmpeg"
    )

    assert check.status == "not_installed"
    assert "is not a chromium browser" in check.reason


@pytest.mark.asyncio
async def test_probe_sees_only_platform_and_browsers_path_inputs(
    driver: _Driver, monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path
) -> None:
    monkeypatch.setenv("COGNIS_EXECUTOR_TOKEN", "token-value")
    monkeypatch.setenv("OPENAI_API_KEY", "key-value")

    await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel=None)

    seen = driver.seen_env()
    assert "COGNIS_EXECUTOR_TOKEN" not in seen
    assert "OPENAI_API_KEY" not in seen
    assert seen["HOME"] == str(home)
    assert seen["PLAYWRIGHT_BROWSERS_PATH"] in {str(_cache(tmp_path)), str(_legacy(home))}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "category"),
    [
        ("exit3", "driver_registry_missing"),
        ("crash", "driver_error"),
        ("garbage", "driver_output_invalid"),
    ],
)
async def test_a_probe_failure_is_a_check_failure_with_a_category(
    driver: _Driver, mode: str, category: str
) -> None:
    driver.mode(mode)

    check = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel=None)

    assert (check.status, check.reason) == ("check_failed", category)


@pytest.mark.asyncio
async def test_a_probe_that_hangs_times_out_and_is_reaped(
    driver: _Driver, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver.mode("sleep")
    monkeypatch.setattr(install, "PROBE_TIMEOUT_SECONDS", 0.5)

    check = await check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel=None)

    assert (check.status, check.reason) == ("check_failed", "driver_timeout")
    assert not any(_alive(pid) for pid in driver.pids())


@pytest.mark.asyncio
async def test_a_cancelled_probe_is_reaped_and_the_cancellation_propagates(
    driver: _Driver,
) -> None:
    driver.mode("sleep")
    task = asyncio.ensure_future(check_browser_installed(runtime=RUNTIME_PATCHRIGHT, channel=None))
    deadline = time.monotonic() + 10
    while not (driver.pidfile.exists() and len(driver.pids()) == 2):
        assert time.monotonic() < deadline
        await asyncio.sleep(0.05)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not any(_alive(pid) for pid in driver.pids())


# ---------------------------------------------------------------------------
# Launch: one browsers location, no registry probe
# ---------------------------------------------------------------------------


def test_launch_uses_the_configured_location_of_the_image(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    image = tmp_path / "ms-playwright"
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(image))
    _complete(image, RUNTIME_PATCHRIGHT, "chromium-headless-shell")
    _complete(_legacy(home), RUNTIME_PATCHRIGHT, "chromium-headless-shell")

    path = launch_browsers_path(
        runtime=RUNTIME_PATCHRIGHT, engine="chromium", channel=None, headless=True
    )

    assert path == str(image)


def test_launch_uses_the_legacy_location_when_only_it_has_the_browser(
    home: Path, tmp_path: Path
) -> None:
    _complete(_legacy(home), RUNTIME_PATCHRIGHT, "chromium-headless-shell")

    headless = launch_browsers_path(
        runtime=RUNTIME_PATCHRIGHT, engine="chromium", channel=None, headless=True
    )
    headed = launch_browsers_path(
        runtime=RUNTIME_PATCHRIGHT, engine="chromium", channel=None, headless=False
    )

    assert headless == str(_legacy(home))
    assert headed == str(_cache(tmp_path))  # nothing for headed anywhere: install target


@pytest.mark.asyncio
async def test_the_driver_starts_with_the_launch_location_and_the_environment_is_restored(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "/configured")
    _complete(_legacy(home), RUNTIME_PLAYWRIGHT, "firefox")

    async with browsers_path_for_launch(
        runtime=RUNTIME_PLAYWRIGHT, engine="firefox", channel=None, headless=True
    ):
        during = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
        install_target = install.configured_browsers_path()

    assert during == str(_legacy(home))
    assert install_target == "/configured"
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == "/configured"


@pytest.mark.asyncio
async def test_overlapping_driver_starts_each_see_their_own_location(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A legacy-root start that ends first must not leak into a configured-root start."""
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "/configured")
    _complete(_legacy(home), RUNTIME_PLAYWRIGHT, "firefox")
    seen: dict[str, list[str]] = {"legacy": [], "configured": []}
    legacy_entered = asyncio.Event()
    legacy_done = asyncio.Event()

    async def _legacy_start() -> None:
        async with browsers_path_for_launch(
            runtime=RUNTIME_PLAYWRIGHT, engine="firefox", channel=None, headless=True
        ):
            seen["legacy"].append(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
            legacy_entered.set()
            await asyncio.sleep(0.05)  # the other start begins meanwhile
            seen["legacy"].append(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
        legacy_done.set()

    async def _configured_start() -> None:
        async with browsers_path_for_launch(
            runtime=RUNTIME_PLAYWRIGHT, engine="webkit", channel=None, headless=True
        ):
            seen["configured"].append(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
            await legacy_done.wait()  # still starting when the first one ends
            seen["configured"].append(os.environ["PLAYWRIGHT_BROWSERS_PATH"])

    legacy = asyncio.ensure_future(_legacy_start())
    await legacy_entered.wait()
    await asyncio.wait_for(asyncio.gather(legacy, _configured_start()), 5)

    assert seen == {
        "legacy": [str(_legacy(home))] * 2,
        "configured": ["/configured"] * 2,
    }
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == "/configured"


def test_a_platform_special_download_counts_as_complete(home: Path) -> None:
    """Revision overrides install into <name>_<platform>_special-<revision>."""
    package = Path(__import__("playwright").__file__).parent / "driver" / "package"
    manifest = json.loads((package / "browsers.json").read_text())
    webkit = next(entry for entry in manifest["browsers"] if entry["name"] == "webkit")
    platform, revision = next(iter(webkit["revisionOverrides"].items()))
    directory = _legacy(home) / f"webkit_{platform.replace('-', '_')}_special-{revision}"
    directory.mkdir(parents=True)
    (directory / "INSTALLATION_COMPLETE").write_text("")

    path = launch_browsers_path(
        runtime=RUNTIME_PLAYWRIGHT, engine="webkit", channel=None, headless=True
    )

    assert path == str(_legacy(home))


@pytest.mark.asyncio
async def test_browser_start_gets_the_location_and_no_executable_override(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_install: list[tuple[Any, ...]]
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from cognis.tools.executor.browser.manager import BrowserManager, BrowserSession

    _complete(_legacy(home), RUNTIME_PATCHRIGHT, "chromium-headless-shell")
    manager = BrowserManager(runtime="patchright", channel=None, auto_install=True)
    started_with: list[str | None] = []
    launches: list[dict[str, Any]] = []

    class _Context:
        pages: list[object] = []

        async def new_page(self) -> SimpleNamespace:
            return SimpleNamespace()

    async def _launch(user_data_dir: str, **kwargs: Any) -> _Context:
        launches.append(kwargs)
        return _Context()

    class _Starter:
        async def start(self) -> SimpleNamespace:
            started_with.append(os.environ.get("PLAYWRIGHT_BROWSERS_PATH"))
            return SimpleNamespace(
                chromium=SimpleNamespace(launch_persistent_context=_launch, executable_path=""),
                stop=AsyncMock(),
            )

    async def _none(*_args: object, **_kwargs: object) -> None:
        return None

    async def _no_probe(**_kwargs: Any) -> Any:
        raise AssertionError("a launch must not ask the driver registry")

    monkeypatch.setattr(install, "check_browser_installed", _no_probe)
    monkeypatch.setattr(install, "_probe_registry", _no_probe)
    monkeypatch.setattr(manager, "_resolve_async_playwright", lambda: _Starter)
    monkeypatch.setattr(manager, "_probe_browser_user_agent", _none)
    monkeypatch.setattr(manager, "_apply_context_defaults", _none)

    await manager._open_persistent_context(  # noqa: SLF001
        session=BrowserSession(session_id="browser", context=None, page=None),
        url="https://example.com",
        headless=True,
        auth_state=None,
        profile_id="example",
    )

    assert started_with == [str(_legacy(home))]
    assert "executable_path" not in launches[0]
    assert "PLAYWRIGHT_BROWSERS_PATH" not in os.environ
    assert no_install == []


# ---------------------------------------------------------------------------
# Launch preparation: auto-install into the shared location
# ---------------------------------------------------------------------------


def _fake_install_process(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returncode: int = 0,
    stderr: bytes = b"",
    creates: tuple[str, ...] = ("chromium", "chromium-headless-shell"),
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _run(argv: Any, *, env: dict[str, str], timeout: float) -> tuple[int, bytes, bytes]:
        calls.append({"argv": tuple(argv[1:]), "root": env["PLAYWRIGHT_BROWSERS_PATH"]})
        if returncode == 0:
            for name in creates:
                _complete(Path(env["PLAYWRIGHT_BROWSERS_PATH"]), argv[2], name)
        return returncode, b"", stderr

    monkeypatch.setattr(install, "_run_bounded", _run)
    return calls


@pytest.mark.asyncio
async def test_auto_install_writes_where_the_launch_looks(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _fake_install_process(monkeypatch)

    first = await ensure_browser_runtime(
        runtime=RUNTIME_PATCHRIGHT, channel=None, auto_install=True, headless=True
    )
    second = await ensure_browser_runtime(
        runtime=RUNTIME_PATCHRIGHT, channel=None, auto_install=True, headless=True
    )

    assert (first, second) == ((True, "installed"), (True, "available"))
    assert calls == [
        {"argv": ("-m", "patchright", "install", "chromium"), "root": str(_cache(tmp_path))}
    ]
    assert launch_browsers_path(
        runtime=RUNTIME_PATCHRIGHT, engine="chromium", channel=None, headless=True
    ) == str(_cache(tmp_path))


@pytest.mark.asyncio
async def test_auto_install_skips_a_browser_complete_in_the_legacy_location(
    home: Path, no_install: list[tuple[Any, ...]]
) -> None:
    _complete(_legacy(home), RUNTIME_PATCHRIGHT, "chromium-headless-shell")

    ok = await ensure_browser_runtime(
        runtime=RUNTIME_PATCHRIGHT, channel=None, auto_install=True, headless=True
    )

    assert ok == (True, "available")
    assert no_install == []


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", [None, "chrome"])
async def test_launch_without_auto_install_leaves_the_decision_to_the_driver(
    home: Path, no_install: list[tuple[Any, ...]], channel: str | None
) -> None:
    ok = await ensure_browser_runtime(
        runtime=RUNTIME_PATCHRIGHT, channel=channel, auto_install=False
    )

    assert ok == (True, "available")
    assert no_install == []


def _browser_install_command(channel: str | None) -> int:
    import argparse

    from cognis.executor.__main__ import _run_browser_install

    return _run_browser_install(
        argparse.Namespace(
            log_level="warning",
            all_defaults=False,
            runtime="patchright",
            engine="chromium",
            channel=channel,
        )
    )


def test_browser_install_command_fails_for_a_missing_system_browser(
    driver: _Driver, no_install: list[tuple[Any, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    failures = _browser_install_command("chrome")

    assert failures == 1
    assert "FAILED" in capsys.readouterr().err
    assert no_install == []


def test_browser_install_command_installs_both_launch_modes(
    driver: _Driver, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[dict[str, Any]] = []
    real = install._run_bounded  # noqa: SLF001

    async def _run(argv: Any, *, env: dict[str, str], timeout: float) -> tuple[int, bytes, bytes]:
        if _is_probe(argv):
            return await real(argv, env=env, timeout=timeout)
        root = Path(env["PLAYWRIGHT_BROWSERS_PATH"])
        calls.append({"argv": tuple(argv[1:]), "root": str(root)})
        for name in ("chromium", "chromium-headless-shell"):
            _download(root, RUNTIME_PATCHRIGHT, name)
        return 0, b"", b""

    monkeypatch.setattr(install, "_run_bounded", _run)

    assert _browser_install_command(None) == 0
    assert calls == [
        {"argv": ("-m", "patchright", "install", "chromium"), "root": str(_cache(tmp_path))}
    ]


@pytest.mark.asyncio
async def test_system_channel_is_never_installed(
    home: Path, no_install: list[tuple[Any, ...]]
) -> None:
    ok = await ensure_browser_runtime(
        runtime=RUNTIME_PATCHRIGHT, channel="chrome", auto_install=True
    )

    assert ok == (True, "available")
    assert no_install == []


@pytest.mark.asyncio
async def test_install_sudo_failure_returns_actionable_message(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install_process(
        monkeypatch,
        returncode=1,
        stderr=b"sudo: a terminal is required to read the password\nsudo: a password is required",
    )

    ok, reason = await ensure_browser_runtime(
        runtime=RUNTIME_PLAYWRIGHT, channel=None, auto_install=True
    )

    assert ok is False
    assert "root/sudo" in reason
    assert "daemon" in reason


@pytest.mark.asyncio
async def test_install_failure_returns_stderr(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_install_process(
        monkeypatch, returncode=1, stderr=b"Error: Could not download Chromium: network error"
    )

    ok, reason = await ensure_browser_runtime(
        runtime=RUNTIME_PLAYWRIGHT, channel=None, auto_install=True
    )

    assert ok is False
    assert "network error" in reason


_SLOW_INSTALLER = """#!/bin/sh
echo $$ > "{pidfile}"
sleep 60 &
echo $! >> "{pidfile}"
wait
"""


@pytest.fixture
def slow_installer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An installer that starts a child and never finishes."""
    pidfile = tmp_path / "installer-pids"
    script = tmp_path / "python"
    script.write_text(_SLOW_INSTALLER.format(pidfile=pidfile))
    script.chmod(0o755)
    monkeypatch.setattr(install.sys, "executable", str(script))
    return pidfile


def _pids(pidfile: Path) -> list[int]:
    return [int(line) for line in pidfile.read_text().split()]


@pytest.mark.asyncio
async def test_a_hanging_install_times_out_and_its_process_group_is_reaped(
    home: Path, monkeypatch: pytest.MonkeyPatch, slow_installer: Path
) -> None:
    monkeypatch.setattr(install, "INSTALL_TIMEOUT_SECONDS", 0.5)

    ok, reason = await ensure_browser_runtime(
        runtime=RUNTIME_PATCHRIGHT, channel=None, auto_install=True
    )

    assert ok is False
    assert "did not finish" in reason
    assert not any(_alive(pid) for pid in _pids(slow_installer))


@pytest.mark.asyncio
async def test_an_install_child_that_outlives_its_wrapper_is_stopped_on_timeout(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The wrapper exits at once; its child keeps the output pipes open."""
    pidfile = tmp_path / "installer-pids"
    script = tmp_path / "python"
    script.write_text(f'#!/bin/sh\nsleep 60 &\necho $! > "{pidfile}"\nexit 0\n')
    script.chmod(0o755)
    monkeypatch.setattr(install.sys, "executable", str(script))
    monkeypatch.setattr(install, "INSTALL_TIMEOUT_SECONDS", 0.5)

    ok, reason = await ensure_browser_runtime(
        runtime=RUNTIME_PATCHRIGHT, channel=None, auto_install=True
    )

    assert ok is False
    assert "did not finish" in reason
    deadline = time.monotonic() + 5
    while _alive(_pids(pidfile)[0]):
        assert time.monotonic() < deadline, "the orphaned install child is still running"
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_a_cancelled_install_is_reaped_and_the_cancellation_propagates(
    home: Path, slow_installer: Path
) -> None:
    task = asyncio.ensure_future(
        ensure_browser_runtime(runtime=RUNTIME_PATCHRIGHT, channel=None, auto_install=True)
    )
    deadline = time.monotonic() + 10
    while not (slow_installer.exists() and len(_pids(slow_installer)) == 2):
        assert time.monotonic() < deadline
        await asyncio.sleep(0.05)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not any(_alive(pid) for pid in _pids(slow_installer))


# ---------------------------------------------------------------------------
# _install_target / _is_sudo_failure
# ---------------------------------------------------------------------------


def test_install_target_no_channel_returns_engine() -> None:
    assert _install_target(engine="chromium", channel=None) == "chromium"
    assert _install_target(engine="firefox", channel="") == "firefox"


@pytest.mark.parametrize("ch", sorted(_INSTALLABLE_CHANNELS))
def test_install_target_installable_channel_returns_channel(ch: str) -> None:
    assert _install_target(engine="chromium", channel=ch) == ch


@pytest.mark.parametrize("ch", sorted(_SYSTEM_BROWSER_CHANNELS))
def test_install_target_system_browser_channels_return_none(ch: str) -> None:
    assert _install_target(engine="chromium", channel=ch) is None


def test_is_sudo_failure() -> None:
    assert _is_sudo_failure("sudo: a terminal is required to read the password")
    assert _is_sudo_failure("sudo: a password is required")
    assert _is_sudo_failure("sudo: no tty present and no askpass program specified")
    assert not _is_sudo_failure("Error: network timeout")


# ---------------------------------------------------------------------------
# BrowserManager does not auto-pin channel=chrome for Patchright
# ---------------------------------------------------------------------------


def test_manager_keeps_the_channel_it_is_given() -> None:
    from cognis.tools.executor.browser.manager import BrowserManager

    assert BrowserManager(runtime="patchright", engine="chromium", channel=None).channel is None
    assert (
        BrowserManager(runtime="patchright", engine="chromium", channel="chrome-beta").channel
        == "chrome-beta"
    )
    assert (
        BrowserManager(runtime="playwright", engine="chromium", channel="chrome").channel
        == "chrome"
    )
