"""Browser runtime detection and optional bootstrap for Playwright/Patchright.

Design notes on auto-install
------------------------------
Playwright/Patchright downloads browser binaries into a user-writable cache
directory (``PLAYWRIGHT_BROWSERS_PATH``).  For the bundled *chromium* engine
and a handful of Chromium-based headless shells this requires no elevated
privileges and is safe to run as a non-root daemon process.

When the user pins a *system-browser channel* (``chrome``, ``msedge``,
``chrome-beta``, ``chrome-dev``, ``chrome-canary``) Playwright's install
command tries to install the real browser via ``sudo apt-get`` (on Debian/
Ubuntu systems).  That requires an interactive terminal and root access, both
of which are unavailable inside a daemon process.  We therefore skip
auto-install for those channels entirely; the driver resolves them from their
fixed install paths at launch.

One browsers location
---------------------
Downloaded browsers live in ``PLAYWRIGHT_BROWSERS_PATH`` when the environment
sets it (the Docker image ships them in ``/ms-playwright``), otherwise in the
Cognis browser cache. Auto-install writes there, and the driver of a launch is
started with that location. Installs made before that rule may sit in the
driver's default location (``~/.cache/ms-playwright``); a launch whose browser
is complete only there uses that root. Nothing is moved.

Launches never ask the driver's registry anything: the driver resolves the
executable itself. The executor self-test asks the registry once, through
:func:`check_browser_installed`, to tell whether the browser is really there.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import logging
import os
import signal
import sys
import weakref
from collections.abc import AsyncIterator, Iterable, Sequence
from pathlib import Path
from typing import Any, Literal, NamedTuple

logger = logging.getLogger(__name__)

# Supported runtime identifiers.
RUNTIME_PLAYWRIGHT = "playwright"
RUNTIME_PATCHRIGHT = "patchright"


def default_browser_channel() -> str:
    """Return the packaged browser channel when configuration does not select one."""
    return (
        "chromium"
        if os.environ.get("COGNIS_EXECUTOR_DEFAULT_BROWSER_CHANNEL") == "chromium"
        else "chrome"
    )


# Engines accepted by Playwright/Patchright.
SUPPORTED_RUNTIMES: tuple[str, ...] = (RUNTIME_PLAYWRIGHT, RUNTIME_PATCHRIGHT)
SUPPORTED_ENGINES: tuple[str, ...] = ("chromium", "firefox", "webkit")

# Channels that can be auto-installed without root because they are bundled
# Chromium-based builds that download into a writable user-space cache.
_INSTALLABLE_CHANNELS: frozenset[str] = frozenset(
    {
        "chromium-headless-shell",
        "chromium-tip-of-tree",
    }
)

# Channels that require a system-level package manager (apt/rpm) and therefore
# cannot be auto-installed without sudo.
_SYSTEM_BROWSER_CHANNELS: frozenset[str] = frozenset(
    {
        "chrome",
        "chrome-beta",
        "chrome-dev",
        "chrome-canary",
        "msedge",
        "msedge-beta",
        "msedge-dev",
        "msedge-canary",
    }
)

# Channels the drivers launch as the bundled Chromium (registry.isChromiumAlias).
_CHROMIUM_ALIASES: frozenset[str] = frozenset({"chrome-for-testing"})

# Stderr patterns that indicate the install tried and failed to acquire sudo.
_SUDO_FAIL_FRAGMENTS: tuple[str, ...] = (
    "sudo: a terminal is required",
    "sudo: a password is required",
    "sudo: no tty present",
    "sudo: unable to open session",
)

BROWSERS_PATH_ENV = "PLAYWRIGHT_BROWSERS_PATH"
INSTALL_TIMEOUT_SECONDS = 900.0
PROBE_TIMEOUT_SECONDS = 20.0
_TERMINATE_GRACE_SECONDS = 5.0


def get_browser_cache_dir() -> Path:
    """The Cognis browser cache, where auto-install downloads browsers."""
    data_dir = os.environ.get("COGNIS_DATA_DIR", os.path.expanduser("~/.cognis"))
    return Path(data_dir) / "cache" / "browser"


# The operator's PLAYWRIGHT_BROWSERS_PATH while a launch has replaced it in
# os.environ (see browsers_path_for_launch).
_OPERATOR_BROWSERS_PATH: list[str | None] = []


def configured_browsers_path() -> str:
    """Where this executor installs downloaded browsers and launches look first."""
    operator = (
        _OPERATOR_BROWSERS_PATH[-1]
        if _OPERATOR_BROWSERS_PATH
        else os.environ.get(BROWSERS_PATH_ENV)
    )
    return operator or str(get_browser_cache_dir())


def driver_default_browsers_path() -> Path:
    """The driver's own browsers location when ``PLAYWRIGHT_BROWSERS_PATH`` is unset.

    Mirrors the drivers' registry (``cacheDirectory``); the driver contract test
    checks both pinned drivers agree.
    """
    if sys.platform == "darwin":
        cache = Path.home() / "Library" / "Caches"
    elif sys.platform == "win32":
        cache = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "ms-playwright"


def _normalize_runtime(runtime: str | None) -> str:
    if not runtime:
        return RUNTIME_PLAYWRIGHT
    value = runtime.strip().lower()
    if value not in SUPPORTED_RUNTIMES:
        raise ValueError(
            f"Unsupported browser runtime: {runtime!r}. "
            f"Expected one of {', '.join(SUPPORTED_RUNTIMES)}."
        )
    return value


def _normalize_engine(engine: str | None) -> str:
    if not engine:
        return "chromium"
    value = engine.strip().lower()
    if value not in SUPPORTED_ENGINES:
        raise ValueError(
            f"Unsupported browser engine: {engine!r}. "
            f"Expected one of {', '.join(SUPPORTED_ENGINES)}."
        )
    return value


def _normalize_channel(channel: str | None) -> str | None:
    return (channel or "").strip().lower() or None


def _install_target(*, engine: str, channel: str | None) -> str | None:
    """Return the install target for *non-system* channels, or None to skip.

    * No channel → install the engine (e.g. ``chromium``).
    * Installable channel (e.g. ``chromium-headless-shell``) → install by channel name.
    * System-browser channel (``chrome``, ``msedge``, …) → return ``None``; the
      binary must already be present on the system.
    """
    lowered = (channel or "").strip().lower()
    if not lowered:
        return engine
    if lowered in _SYSTEM_BROWSER_CHANNELS:
        return None  # skip auto-install; require pre-installed system browser
    if lowered in _INSTALLABLE_CHANNELS:
        return lowered
    # Unknown / future channel — try installing by channel name and let the
    # subprocess fail cleanly if it's not supported.
    return lowered


def _launch_browser_name(runtime: str, engine: str, channel: str | None, headless: bool) -> str:
    """Registry name of the browser a launch runs, as the drivers' ``getExecutableName``
    picks it: Chromium without a channel runs ``chromium-headless-shell`` headless
    and ``chromium`` headed; Playwright does the same for ``chromium-tip-of-tree``."""
    if channel in _CHROMIUM_ALIASES:
        return "chromium"
    if channel == "chromium-tip-of-tree" and runtime == RUNTIME_PLAYWRIGHT:
        return "chromium-tip-of-tree-headless-shell" if headless else channel
    if channel:
        return channel
    if engine == "chromium":
        return "chromium-headless-shell" if headless else "chromium"
    return engine


def _driver_package_dir(runtime: str) -> Path:
    driver = importlib.import_module(f"{runtime}._impl._driver")
    _node, cli = driver.compute_driver_executable()
    return Path(cli).parent


def _browser_directories(runtime: str, name: str) -> set[str]:
    """Directory names the driver may install *name* into, on any platform.

    As the registry's ``readDescriptors`` names them: ``<name>-<revision>``, or
    ``<name>_<platform>_special-<revision>`` for a platform revision override,
    with dashes in the prefix turned into underscores.
    """
    manifest = json.loads((_driver_package_dir(runtime) / "browsers.json").read_text())
    for entry in manifest["browsers"]:
        if entry["name"] == name:
            prefixes = {name: entry["revision"]} | {
                f"{name}_{platform}_special": revision
                for platform, revision in entry.get("revisionOverrides", {}).items()
            }
            return {
                f"{prefix.replace('-', '_')}-{revision}" for prefix, revision in prefixes.items()
            }
    return set()


def _installed_in(root: Path, runtime: str, name: str) -> bool:
    """Whether the driver finished installing *name* under *root*.

    The driver writes ``INSTALLATION_COMPLETE`` into the browser directory after
    a complete download.
    """
    return any(
        (root / directory / "INSTALLATION_COMPLETE").is_file()
        for directory in _browser_directories(runtime, name)
    )


def launch_browsers_path(*, runtime: str, engine: str, channel: str | None, headless: bool) -> str:
    """The ``PLAYWRIGHT_BROWSERS_PATH`` a launch's driver starts with.

    The configured location, unless the browser is complete only in the driver's
    default location, where installs made before the configured location existed
    live.
    """
    runtime_norm = _normalize_runtime(runtime)
    engine_norm = _normalize_engine(engine)
    channel_norm = _normalize_channel(channel)
    return _launch_root(
        runtime_norm, _launch_browser_name(runtime_norm, engine_norm, channel_norm, headless)
    )


def _launch_root(runtime: str, name: str) -> str:
    configured = configured_browsers_path()
    # "0" keeps browsers inside the driver package; system channels ignore the path.
    if configured == "0" or name in _SYSTEM_BROWSER_CHANNELS:
        return configured
    legacy = driver_default_browsers_path()
    if not _installed_in(Path(configured), runtime, name) and _installed_in(legacy, runtime, name):
        return str(legacy)
    return configured


# One driver start at a time per event loop: the browsers location is process-wide
# environment while a driver starts.
_DRIVER_START_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


@contextlib.asynccontextmanager
async def browsers_path_for_launch(
    *, runtime: str, engine: str, channel: str | None, headless: bool
) -> AsyncIterator[None]:
    """Give a driver started inside this block the launch's browsers location.

    The drivers copy ``os.environ`` when they start and take no environment of
    their own, so the variable is set for the start and restored afterwards.
    Starts are serialized so that no other start sees or restores this value.
    """
    loop = asyncio.get_running_loop()
    lock = _DRIVER_START_LOCKS.setdefault(loop, asyncio.Lock())
    async with lock:
        path = launch_browsers_path(
            runtime=runtime, engine=engine, channel=channel, headless=headless
        )
        original = os.environ.get(BROWSERS_PATH_ENV)
        _OPERATOR_BROWSERS_PATH.append(original)
        os.environ[BROWSERS_PATH_ENV] = path
        try:
            yield
        finally:
            _OPERATOR_BROWSERS_PATH.pop()
            if original is None:
                os.environ.pop(BROWSERS_PATH_ENV, None)
            else:
                os.environ[BROWSERS_PATH_ENV] = original


def _is_sudo_failure(stderr_text: str) -> bool:
    lowered = stderr_text.lower()
    return any(fragment in lowered for fragment in _SUDO_FAIL_FRAGMENTS)


def _import_module_for_runtime(runtime: str) -> None:
    """Import the appropriate ``async_api`` module to verify availability."""
    if runtime == RUNTIME_PATCHRIGHT:
        __import__("patchright.async_api")
    else:
        __import__("playwright.async_api")


def _signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    """Signal the subprocess's whole session, also after its leader exited.

    On Windows only the process itself is killed, as the shell tool does.
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if os.name == "posix":
            os.killpg(proc.pid, sig)
        elif proc.returncode is None:
            proc.kill()


async def _terminate_and_reap(proc: asyncio.subprocess.Process) -> None:
    """Stop a subprocess started in its own session, with its children, and reap it.

    Children may outlive the leader (the Python wrapper exits, its Node child
    keeps the pipes open), so the group is signalled whether or not the leader
    is still running, and killed after the grace period.
    """
    _signal_group(proc, signal.SIGTERM)
    try:
        if proc.returncode is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), _TERMINATE_GRACE_SECONDS)
    finally:
        _signal_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
    await proc.wait()


async def _run_bounded(
    argv: Sequence[str], *, env: dict[str, str], timeout: float
) -> tuple[int, bytes, bytes]:
    """Run *argv* with a hard timeout.

    On timeout (``TimeoutError``) or cancellation the process group is terminated
    and reaped before the exception propagates.
    """
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        start_new_session=os.name == "posix",
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:
        await _terminate_and_reap(proc)
        raise
    assert proc.returncode is not None
    return proc.returncode, stdout, stderr


async def ensure_browser_runtime(
    *,
    runtime: str = RUNTIME_PLAYWRIGHT,
    engine: str = "chromium",
    channel: str | None = None,
    auto_install: bool = False,
    headless: bool = True,
) -> tuple[bool, str]:
    """Prepare the browser runtime for a launch.

    Returns ``(ok, reason)``. ``ok=False`` means the runtime cannot be used
    (the Python package is missing or the install failed). Otherwise the driver
    resolves the executable at launch and reports a missing browser itself.

    Install behaviour
    -----------------
    * **No channel / installable channel**: with ``auto_install`` and a browser
      that is not complete in the launch's location, ``python -m <runtime>
      install <target>`` downloads it into :func:`configured_browsers_path`. No sudo.
    * **System-browser channel** (``chrome``, ``msedge``, …): never installed.
    """
    runtime_norm = _normalize_runtime(runtime)
    engine_norm = _normalize_engine(engine)
    channel_norm = _normalize_channel(channel)

    try:
        _import_module_for_runtime(runtime_norm)
    except Exception as exc:
        return (
            False,
            f"{runtime_norm.capitalize()} Python package unavailable: {type(exc).__name__}",
        )

    install_target = _install_target(engine=engine_norm, channel=channel_norm)
    if install_target is None or not auto_install:
        return True, "available"
    name = _launch_browser_name(runtime_norm, engine_norm, channel_norm, headless)
    launch_root = launch_browsers_path(
        runtime=runtime_norm, engine=engine_norm, channel=channel_norm, headless=headless
    )
    if _installed_in(Path(launch_root), runtime_norm, name):
        return True, "available"

    install_root = configured_browsers_path()
    env = dict(os.environ)
    env[BROWSERS_PATH_ENV] = install_root
    # Prevent Playwright's own host-requirements validation step from calling
    # sudo dpkg-query or similar tools and hanging on a password prompt.
    env.setdefault("PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS", "1")
    # Ensure any accidental sudo invocation fails fast rather than hanging.
    env.setdefault("SUDO_ASKPASS", "/bin/false")
    env.setdefault("DEBIAN_FRONTEND", "noninteractive")

    try:
        returncode, _, stderr_bytes = await _run_bounded(
            [sys.executable, "-m", runtime_norm, "install", install_target],
            env=env,
            timeout=INSTALL_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        return (
            False,
            f"{runtime_norm} install of '{install_target}' did not finish within "
            f"{int(INSTALL_TIMEOUT_SECONDS)} seconds",
        )
    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()

    if returncode != 0:
        if _is_sudo_failure(stderr_text):
            return (
                False,
                (
                    f"Auto-install of '{install_target}' requires root/sudo privileges "
                    "which are not available in headless/daemon mode. "
                    "Either install the browser binary manually "
                    f"(run 'python -m {runtime_norm} install {install_target}' as root or with sudo), "
                    "or disable auto-install in executor settings."
                ),
            )
        message = stderr_text[:400] or f"{runtime_norm} install failed"
        return False, message

    if install_root != "0" and not _installed_in(Path(install_root), runtime_norm, name):
        return (
            False,
            f"{runtime_norm} install of '{install_target}' finished, but '{name}' is not "
            f"complete in {install_root}",
        )
    return True, "installed"


async def ensure_playwright_browser(
    *, auto_install: bool, engine: str = "chromium", headless: bool = True
) -> tuple[bool, str]:
    """Backwards-compatible wrapper around :func:`ensure_browser_runtime`.

    Retained so older call sites and tests that monkeypatch this symbol keep
    working. New code should prefer :func:`ensure_browser_runtime`.
    """
    return await ensure_browser_runtime(
        runtime=RUNTIME_PLAYWRIGHT,
        engine=engine,
        channel=None,
        auto_install=auto_install,
        headless=headless,
    )


# ---------------------------------------------------------------------------
# Installation check (executor self-test): asks the driver's browser registry
# ---------------------------------------------------------------------------


class BrowserCheck(NamedTuple):
    """Result of :func:`check_browser_installed`."""

    status: Literal["ready", "not_installed", "check_failed"]
    reason: str
    """A sentence for people when not installed; a stable category when the check failed."""


class _ProbeFailed(Exception):
    def __init__(self, category: str) -> None:
        super().__init__(category)
        self.category = category


# Asks the driver's browser registry (the code its launch resolves executables
# with) where each named browser lives. The registry is exported from
# lib/coreBundle in Patchright 1.64 and from lib/server/registry/index in
# Playwright 1.58, the two pinned runtimes; exit 3 means neither exists.
_REGISTRY_PROBE_JS = """
const [pkg, ...names] = process.argv.slice(1);
const candidates = [
  ["/lib/coreBundle", (m) => m.registry && m.registry.registry],
  ["/lib/server/registry/index", (m) => m.registry],
];
let registry = null;
for (const [path, pick] of candidates) {
  let mod;
  try {
    mod = require(pkg + path);
  } catch (error) {
    if (error && error.code === "MODULE_NOT_FOUND") continue;
    throw error;
  }
  const found = pick(mod);
  if (found && typeof found.findExecutable === "function") { registry = found; break; }
}
if (!registry) process.exit(3);
const result = {};
for (const name of names) {
  const executable = registry.findExecutable(name);
  result[name] = executable
    ? { path: executable.executablePath("python") || null, browser: executable.browserName || null }
    : { path: null, browser: null };
}
process.stdout.write(JSON.stringify(result));
"""

# Environment the probe may see: how the registry finds the home, cache and
# system-browser directories, and nothing else (no tokens or other secrets).
_PROBE_ENV_KEYS: frozenset[str] = frozenset(
    {
        "HOME",
        "USERPROFILE",
        "XDG_CACHE_HOME",
        "LOCALAPPDATA",
        "SYSTEMROOT",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PLAYWRIGHT_HOST_PLATFORM_OVERRIDE",
    }
)


def _probe_env(browsers_path: str | None) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key.upper() in _PROBE_ENV_KEYS}
    if browsers_path is not None:
        env[BROWSERS_PATH_ENV] = browsers_path
    return env


class _RegistryEntry(NamedTuple):
    path: str | None
    browser: str | None


async def _probe_registry(
    runtime: str, names: Sequence[str], browsers_path: str | None
) -> dict[str, _RegistryEntry]:
    """Executables the runtime's driver would launch for *names*, whether or not they exist.

    Raises :class:`_ProbeFailed` with a stable category; cancellation propagates
    after the probe process is reaped.
    """
    try:
        driver = importlib.import_module(f"{runtime}._impl._driver")
        node, cli = driver.compute_driver_executable()
    except Exception:
        logger.warning("browser check: %s driver unavailable", runtime, exc_info=True)
        raise _ProbeFailed("driver_unavailable") from None
    argv = [str(node), "-e", _REGISTRY_PROBE_JS, str(Path(cli).parent), *names]
    try:
        returncode, stdout, _ = await _run_bounded(
            argv, env=_probe_env(browsers_path), timeout=PROBE_TIMEOUT_SECONDS
        )
    except TimeoutError:
        raise _ProbeFailed("driver_timeout") from None
    except OSError:
        logger.warning("browser check: %s driver did not start", runtime, exc_info=True)
        raise _ProbeFailed("driver_unavailable") from None
    if returncode == 3:
        raise _ProbeFailed("driver_registry_missing")
    if returncode != 0:
        logger.warning("browser check: %s driver exited with %s", runtime, returncode)
        raise _ProbeFailed("driver_error")
    try:
        raw: Any = json.loads(stdout)
        return {
            name: _RegistryEntry(path=raw[name]["path"], browser=raw[name]["browser"])
            for name in names
        }
    except (ValueError, KeyError, TypeError):
        raise _ProbeFailed("driver_output_invalid") from None


def _is_executable(path: str | None) -> bool:
    if not path or not Path(path).is_file():
        return False
    return os.name != "posix" or os.access(path, os.X_OK)


async def check_browser_installed(
    *,
    runtime: str,
    engine: str = "chromium",
    channel: str | None = None,
    headless_modes: Iterable[bool] = (True,),
) -> BrowserCheck:
    """Whether the browser each launch mode in *headless_modes* runs is installed.

    Asks the runtime's own driver registry where a launch would find each
    executable, in the configured browsers location and then in the driver's
    default one, and requires an executable file there. Never installs. A check
    that cannot ask the driver is ``check_failed``, never ``not_installed``.
    """
    runtime_norm = _normalize_runtime(runtime)
    engine_norm = _normalize_engine(engine)
    channel_norm = _normalize_channel(channel)
    try:
        _import_module_for_runtime(runtime_norm)
    except Exception as exc:
        return BrowserCheck(
            "not_installed",
            f"{runtime_norm.capitalize()} Python package unavailable: {type(exc).__name__}",
        )
    names = list(
        dict.fromkeys(
            _launch_browser_name(runtime_norm, engine_norm, channel_norm, headless)
            for headless in headless_modes
        )
    )
    # Each launch mode's browser is looked up in the location its launch uses.
    by_root: dict[str | None, list[str]] = {}
    try:
        for name in names:
            root = None if name in _SYSTEM_BROWSER_CHANNELS else _launch_root(runtime_norm, name)
            by_root.setdefault(root, []).append(name)
    except (OSError, ValueError, KeyError, AttributeError):
        logger.warning("browser check: %s driver manifest unreadable", runtime_norm, exc_info=True)
        return BrowserCheck("check_failed", "driver_unavailable")

    found: dict[str, _RegistryEntry] = {}
    for root, root_names in by_root.items():
        try:
            found |= await _probe_registry(runtime_norm, root_names, root)
        except _ProbeFailed as exc:
            return BrowserCheck("check_failed", exc.category)
    if {entry.browser for entry in found.values()} != {engine_norm}:
        return BrowserCheck(
            "not_installed",
            f"Browser channel '{channel_norm}' is not a {engine_norm} browser "
            f"that {runtime_norm} can launch.",
        )
    if all(_is_executable(entry.path) for entry in found.values()):
        return BrowserCheck("ready", "available")
    expected = {name: entry.path for name, entry in found.items()}

    if channel_norm in _SYSTEM_BROWSER_CHANNELS:
        path = expected.get(channel_norm)
        where = f"looks for it at {path}" if path else "found it in none of its install locations"
        return BrowserCheck(
            "not_installed",
            f"Channel '{channel_norm}' requires a system browser installed outside of "
            f"Cognis; {runtime_norm} {where}. Install it with your OS package manager or "
            f"as root with 'python -m {runtime_norm} install --with-deps {channel_norm}', "
            "or change the channel setting to 'chromium' to use the bundled Chromium.",
        )
    command = f"cognis-executor browser-install --runtime {runtime_norm}"
    if engine_norm != "chromium":
        command += f" --engine {engine_norm}"
    if channel_norm:
        command += f" --channel {channel_norm}"
    paths = ", ".join(path or name for name, path in expected.items())
    return BrowserCheck(
        "not_installed",
        f"Browser '{channel_norm or engine_norm}' for {runtime_norm} is not installed "
        f"(expected {paths}). Run '{command}' or enable browser auto-install.",
    )
