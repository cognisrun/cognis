"""Pinned installation of a harness into the executor data directory.

Nothing is downloaded before :meth:`HarnessInstaller.prepare`. A download is streamed
to a private directory, verified against the pinned SHA-256, unpacked and published by
rename. Every live session holds a shared lock on its version, so an old version stays
until its last session closes, also when another executor process uses it.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import uuid
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

from cognis.executor.harness.tasks import in_thread
from cognis.logging import get_logger
from cognis.providers.llm.harness_contracts import (
    HarnessErrorCode,
    HarnessKind,
    HarnessRuntimeState,
)

logger = get_logger(__name__)

_DOWNLOAD_TIMEOUT = httpx.Timeout(60.0)
_VERSION_TIMEOUT = 10.0


class HarnessError(RuntimeError):
    """A failure the controller acts on before any provider request was sent."""

    def __init__(self, code: HarnessErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class _InstallError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Wheel:
    """One pinned download."""

    url: str
    sha256: str
    # Executable in this archive, where its name depends on the platform.
    binary: str | None = None


@dataclass(frozen=True, slots=True)
class HarnessRelease:
    """The harness version this executor release supports."""

    kind: HarnessKind
    # Version of the harness itself; transcripts are tagged with it.
    version: str
    # Executable below the unpacked archive.
    binary: str
    wheels: Mapping[str, Wheel]
    # File that names the version, below the unpacked archive. Without one, the
    # executable itself is asked.
    version_file: str | None = None


# claude-agent-sdk 0.2.205 contains its Python code (MIT) and the matching Claude Code
# binary (proprietary). Neither may be part of a Cognis package or image.
_CLAUDE_FILES = "https://files.pythonhosted.org/packages"
CLAUDE_CODE_RELEASE = HarnessRelease(
    kind=HarnessKind.CLAUDE_CODE,
    version="2.1.358",
    binary="claude_agent_sdk/_bundled/claude",
    version_file="claude_agent_sdk/_cli_version.py",
    wheels={
        "linux-x86_64": Wheel(
            f"{_CLAUDE_FILES}/2f/9a/d850ff6fa0a7bea49192bec8320ba8eae0c3d2404c1a44dcff28380104ee/"
            "claude_agent_sdk-0.2.205-py3-none-manylinux_2_17_x86_64.whl",
            "54c62ab2fca0ba1ecb5c6b90949e2bd67a0de24390534252a5170a984974ffa8",
        ),
        "linux-aarch64": Wheel(
            f"{_CLAUDE_FILES}/89/c6/e9eab4941bb51267313f0577715f2aabbe4caf01ce68b89675c98dd2159f/"
            "claude_agent_sdk-0.2.205-py3-none-manylinux_2_17_aarch64.whl",
            "c6e9fb6d6eac3a9b5486aac2e7f34ee13807b5022f869f77199752b62e2f1ade",
        ),
        "darwin-arm64": Wheel(
            f"{_CLAUDE_FILES}/30/d1/955ffaec8f75758d9e6805322be947bc506524ad7af3b16fb3bff854220c/"
            "claude_agent_sdk-0.2.205-py3-none-macosx_11_0_arm64.whl",
            "d444f2eb02c3af346aed5b34b4631778f4dca2527e5d670125b43efc876391da",
        ),
        "darwin-x86_64": Wheel(
            f"{_CLAUDE_FILES}/53/36/a7d4a1e2f2f4e4da38748db0a3e5050433f0c5288214e8831e1fa3709df3/"
            "claude_agent_sdk-0.2.205-py3-none-macosx_11_0_x86_64.whl",
            "fb5b4c846c4eed689276bf4971dacd98370640384d4079b747a36ddb6c471bc1",
        ),
    },
)

# The app-server alone (Apache-2.0), as OpenAI publishes it beside the complete CLI.
_CODEX_FILES = "https://github.com/openai/codex/releases/download/rust-v0.180.0"


def _codex_archive(target: str, sha256: str) -> Wheel:
    name = f"codex-app-server-{target}"
    return Wheel(f"{_CODEX_FILES}/{name}.tar.gz", sha256, binary=name)


CODEX_RELEASE = HarnessRelease(
    kind=HarnessKind.CODEX,
    version="0.180.0",
    binary="codex-app-server",
    wheels={
        "linux-x86_64": _codex_archive(
            "x86_64-unknown-linux-musl",
            "b753c409f23441075a02d01a30903f6f81297e85af0a2e53c6caed366800ce2b",
        ),
        "linux-aarch64": _codex_archive(
            "aarch64-unknown-linux-musl",
            "4656fb9d58c4d1c575bca6562511eb20dbe752424a740b11a524fd2de6f90f38",
        ),
        "darwin-arm64": _codex_archive(
            "aarch64-apple-darwin",
            "a3e24bf28f46ec8f3db82a2a3aa64d1325da4134091a47f7b1c09fe12be28e5e",
        ),
        "darwin-x86_64": _codex_archive(
            "x86_64-apple-darwin",
            "3feef37932dac756babee8fd44d63cbf497d3d79de472a18e2c4d6b722c74f99",
        ),
    },
)


_PARTIAL = "partial-"


@dataclass(frozen=True, slots=True)
class Installation:
    """An installed version: the unpacked archive and the executable in it."""

    root: Path
    binary: Path
    version: str


def platform_key() -> str | None:
    """Return the wheel key of this host, or ``None`` where no wheel can run."""

    if sys.platform == "linux" and platform.libc_ver()[0] != "glibc":
        return None
    return f"{sys.platform}-{platform.machine()}"


@contextlib.contextmanager
def hold_lock(path: Path, *, shared: bool) -> Iterator[bool]:
    """Hold an advisory lock without waiting; yields whether it was acquired.

    The kernel drops it with the process, so a crash never leaves a stale owner.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as handle:
        try:
            fcntl.flock(handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


@contextlib.contextmanager
def _removed_afterwards(directory: Path) -> Iterator[None]:
    directory.mkdir()
    try:
        yield
    finally:
        shutil.rmtree(directory, ignore_errors=True)
        directory.with_name(f"{directory.name}.lock").unlink(missing_ok=True)


class HarnessInstaller:
    """Owns the installation of one harness and its reported state."""

    def __init__(
        self,
        release: HarnessRelease,
        data_dir: Path,
        *,
        on_change: Callable[[], None] = lambda: None,
    ) -> None:
        self.release = release
        self.state = HarnessRuntimeState.ABSENT
        self.error_code: str | None = None
        self._directory = data_dir / "harness" / release.kind.value
        self._auto_install = True
        self._configured_path: Path | None = None
        # Executable that reported the pinned version, with its modification time.
        self._checked: tuple[Path, int] | None = None
        self._on_change = on_change
        self._task: asyncio.Task[None] | None = None

    async def configure(self, *, auto_install: bool, path: str | None) -> None:
        """Apply the executor setting and look for an existing installation."""

        self._auto_install = auto_install
        self._configured_path = Path(path).expanduser() if path else None
        if self._task is None or self._configured_path is not None or not auto_install:
            await self._cancel()
            await self._detect()

    async def _detect(self) -> None:
        installed = await asyncio.to_thread(self._find)
        if installed is not None:
            self._set(HarnessRuntimeState.READY)
        else:
            self._set_missing()

    def _set_missing(self) -> None:
        if self._configured_path is not None:
            self._set(HarnessRuntimeState.FAILED, "configured_path_unusable")
        else:
            self._set(
                HarnessRuntimeState.ABSENT if self._auto_install else HarnessRuntimeState.DISABLED
            )

    def _find(self) -> Installation | None:
        self.remove_old_versions()
        return self._installation()

    def prepare(self) -> None:
        """Start the installation unless it is present, running or switched off."""

        if self.state in {HarnessRuntimeState.ABSENT, HarnessRuntimeState.FAILED} and (
            self._configured_path is None and self._auto_install
        ):
            self._set(HarnessRuntimeState.INSTALLING)
            self._task = asyncio.create_task(self._install(), name="harness-install")

    async def wait(self) -> None:
        """Wait until a running installation has settled."""

        if self._task is not None:
            await asyncio.wait({self._task})

    async def close(self) -> None:
        """Stop a running installation; it leaves nothing behind."""

        await self._cancel()

    @contextlib.contextmanager
    def lease(self) -> Iterator[Installation]:
        """Keep the current installation on disk while a session uses it."""

        if self.state is HarnessRuntimeState.INSTALLING:
            raise HarnessError(HarnessErrorCode.INSTALLING, "The harness is being installed")
        if self.state is not HarnessRuntimeState.READY:
            raise HarnessError(HarnessErrorCode.NOT_INSTALLED, "The harness is not installed")
        version = self._leased_version()
        lock = hold_lock(self._lock_path(version), shared=True) if version else None
        with lock or contextlib.nullcontext(True) as held:
            # Checked under the lock: another process may have removed the version.
            installation = self._installation() if held else None
            if installation is None:
                self._set_missing()
                raise HarnessError(HarnessErrorCode.NOT_INSTALLED, "The harness is gone")
            yield installation

    def _leased_version(self) -> str | None:
        """Return the entry of the cache that is used; a path elsewhere belongs to the user."""

        if self._configured_path is None:
            return self.release.version
        path, cache = self._configured_path.resolve(), self._directory.resolve()
        return path.relative_to(cache).parts[0] if cache in path.parents else None

    def _installation(self) -> Installation | None:
        root = self._configured_path or self._directory / self.release.version
        binary = root / self._binary
        if not binary.is_file() or not os.access(binary, os.X_OK):
            return None
        if self._configured_path is not None and not self._version_matches(root, binary):
            return None
        return Installation(root, binary, self.release.version)

    @property
    def _binary(self) -> str:
        wheel = self.release.wheels.get(platform_key() or "")
        return (wheel.binary if wheel else None) or self.release.binary

    def _version_matches(self, root: Path, binary: Path) -> bool:
        # Another version speaks another protocol and writes another transcript.
        if self.release.version_file is not None:
            marker = root / self.release.version_file
            return marker.is_file() and f'"{self.release.version}"' in marker.read_text("utf-8")
        checked = (binary, binary.stat().st_mtime_ns)
        if self._checked != checked:
            try:
                output = subprocess.run(
                    [binary, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=_VERSION_TIMEOUT,
                    env={},
                    cwd="/",
                    check=False,
                ).stdout
            except (OSError, subprocess.TimeoutExpired):
                return False
            if output.split()[-1:] != [self.release.version]:
                return False
            self._checked = checked
        return True

    async def _install(self) -> None:
        try:
            wheel = self.release.wheels.get(platform_key() or "")
            if wheel is None:
                raise _InstallError("unsupported_platform")
            await self._download(wheel)
            await asyncio.to_thread(self.remove_old_versions)
        except _InstallError as exc:
            logger.warning("Harness %s not installed: %s", self.release.kind, exc.code)
            self._set(HarnessRuntimeState.FAILED, exc.code)
        except httpx.HTTPError as exc:
            logger.warning("Harness %s download failed: %s", self.release.kind, type(exc).__name__)
            self._set(HarnessRuntimeState.FAILED, "download_failed")
        except OSError as exc:
            logger.warning("Harness %s not installed: errno %s", self.release.kind, exc.errno)
            self._set(HarnessRuntimeState.FAILED, "storage_failed")
        else:
            logger.info("Harness %s %s installed", self.release.kind, self.release.version)
            self._set(HarnessRuntimeState.READY)

    async def _download(self, wheel: Wheel) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        partial = self._directory / f"{_PARTIAL}{uuid.uuid4().hex}"
        # Locked like a version in use, so a crash leaves only what the next start removes.
        with (
            hold_lock(self._lock_path(partial.name), shared=True),
            _removed_afterwards(partial),
        ):
            archive = partial / "download"
            digest = hashlib.sha256()
            async with (
                httpx.AsyncClient(timeout=_DOWNLOAD_TIMEOUT, follow_redirects=True) as client,
                client.stream("GET", wheel.url) as response,
            ):
                response.raise_for_status()
                with archive.open("wb") as output:
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        digest.update(chunk)
                        output.write(chunk)
            if digest.hexdigest() != wheel.sha256:
                raise _InstallError("checksum_mismatch")
            await in_thread(self._publish, archive, partial / "unpacked")

    def _publish(self, archive: Path, unpacked: Path) -> None:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as wheel:
                wheel.extractall(unpacked)
        else:
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked, filter="data")
        (unpacked / self._binary).chmod(0o755)
        try:
            unpacked.rename(self._directory / self.release.version)
        except OSError:
            # Another executor process published the same verified version first.
            if self._installation() is None:
                raise

    def remove_old_versions(self) -> None:
        """Delete versions and partial downloads that no executor process uses."""

        if not self._directory.is_dir():
            return
        for path in self._directory.iterdir():
            if not path.is_dir() or path.name == self.release.version:
                continue
            lock = self._lock_path(path.name)
            with hold_lock(lock, shared=False) as unused:
                if unused:
                    shutil.rmtree(path, ignore_errors=True)
                    if path.name.startswith(_PARTIAL):
                        # The lock of a version stays: another process may have opened it.
                        lock.unlink(missing_ok=True)

    def _lock_path(self, name: str) -> Path:
        return self._directory / f"{name}.lock"

    async def _cancel(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait({task})

    def _set(self, state: HarnessRuntimeState, error_code: str | None = None) -> None:
        if (state, error_code) != (self.state, self.error_code):
            self.state, self.error_code = state, error_code
            self._on_change()
