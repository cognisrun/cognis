"""Harness installation against a local HTTP server."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import io
import tarfile
import zipfile
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import pytest
from aiohttp import web

from cognis.executor.harness.install import (
    CLAUDE_CODE_RELEASE,
    CODEX_RELEASE,
    HarnessError,
    HarnessInstaller,
    HarnessRelease,
    Wheel,
    platform_key,
)
from cognis.providers.llm.harness_contracts import HarnessKind


@functools.cache  # The archive contains the time, so building it twice changes its hash.
def _wheel(version: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("fake/run", f"binary {version}")
        archive.writestr("fake/_cli_version.py", f'__cli_version__ = "{version}"\n')
    return buffer.getvalue()


@functools.cache
def _tar(version: str) -> bytes:
    """One executable whose name contains the platform, as in a Codex release."""

    buffer = io.BytesIO()
    script = f"#!/bin/sh\necho fake-server {version}\n".encode()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        member = tarfile.TarInfo("fake-server-target")
        member.size = len(script)
        archive.addfile(member, io.BytesIO(script))
    return buffer.getvalue()


class Server:
    """Serves wheels and counts requests."""

    def __init__(self) -> None:
        self.url = ""
        self.requests = 0
        self.truncate = False
        self.gate: asyncio.Event | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.requests += 1
        version = request.match_info["version"]
        body = _tar(version.removesuffix(".tar.gz")) if ".tar" in version else _wheel(version)
        response = web.StreamResponse(headers={"content-length": str(len(body))})
        await response.prepare(request)
        await response.write(body[:20])
        if self.gate is not None:
            await self.gate.wait()
        if self.truncate:
            assert request.transport is not None
            request.transport.close()
            return response
        await response.write(body[20:])
        return response

    def release(self, version: str = "2.4.0", sha256: str | None = None) -> HarnessRelease:
        digest = sha256 or hashlib.sha256(_wheel(version)).hexdigest()
        return HarnessRelease(
            kind=HarnessKind.CLAUDE_CODE,
            version=version,
            binary="fake/run",
            version_file="fake/_cli_version.py",
            wheels={platform_key() or "": Wheel(f"{self.url}/{version}", digest)},
        )

    def tar_release(self, version: str = "0.4.0") -> HarnessRelease:
        wheel = Wheel(
            f"{self.url}/{version}.tar.gz",
            hashlib.sha256(_tar(version)).hexdigest(),
            binary="fake-server-target",
        )
        return HarnessRelease(
            kind=HarnessKind.CODEX,
            version=version,
            binary="fake-server",
            wheels={platform_key() or "": wheel},
        )


@pytest.fixture
async def server() -> AsyncIterator[Server]:
    server = Server()
    app = web.Application()
    app.router.add_get("/{version}", server.handle)
    runner = web.AppRunner(app, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    server.url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    yield server
    await runner.cleanup()


async def _installer(
    release: HarnessRelease, data_dir: Path, *, auto_install: bool = True, path: str | None = None
) -> HarnessInstaller:
    installer = HarnessInstaller(release, data_dir)
    await installer.configure(auto_install=auto_install, path=path)
    return installer


async def _install(release: HarnessRelease, data_dir: Path) -> HarnessInstaller:
    installer = await _installer(release, data_dir)
    installer.prepare()
    await installer.wait()
    return installer


def _content(data_dir: Path) -> set[str]:
    directory = data_dir / "harness/claude_code"
    return {p.name for p in directory.iterdir() if p.is_dir()} if directory.exists() else set()


async def test_nothing_is_downloaded_before_prepare(server: Server, tmp_path: Path) -> None:
    installer = await _installer(server.release(), tmp_path)
    assert installer.state == "absent"
    with pytest.raises(HarnessError) as error, installer.lease():
        pass
    assert error.value.code == "harness_not_installed"
    assert server.requests == 0

    server.gate = asyncio.Event()
    installer.prepare()
    installer.prepare()
    with pytest.raises(HarnessError) as error, installer.lease():
        pass
    assert error.value.code == "harness_installing"
    server.gate.set()
    await installer.wait()
    assert (installer.state, server.requests) == ("ready", 1)
    with installer.lease() as installation:
        assert installation.binary.read_text() == "binary 2.4.0"
        assert installation.binary.stat().st_mode & 0o111

    # A restarted executor finds the installation.
    assert (await _installer(server.release(), tmp_path)).state == "ready"


async def test_checksum_mismatch(server: Server, tmp_path: Path) -> None:
    installer = await _install(server.release(sha256="0" * 64), tmp_path)
    assert (installer.state, installer.error_code) == ("failed", "checksum_mismatch")
    assert _content(tmp_path) == set()


async def test_interrupted_download_can_be_repeated(server: Server, tmp_path: Path) -> None:
    server.truncate = True
    installer = await _install(server.release(), tmp_path)
    assert (installer.state, installer.error_code) == ("failed", "download_failed")
    assert _content(tmp_path) == set()
    server.truncate = False
    installer.prepare()
    await installer.wait()
    assert installer.state == "ready"


async def test_shutdown_during_a_download_leaves_nothing(server: Server, tmp_path: Path) -> None:
    server.gate = asyncio.Event()
    installer = await _installer(server.release(), tmp_path)
    installer.prepare()
    async with asyncio.timeout(5):
        while not server.requests:
            await asyncio.sleep(0.01)
    await installer.close()
    server.gate.set()
    assert _content(tmp_path) == set()


async def test_two_executors_install_at_once(server: Server, tmp_path: Path) -> None:
    first, second = await asyncio.gather(
        _install(server.release(), tmp_path), _install(server.release(), tmp_path)
    )
    assert (first.state, second.state) == ("ready", "ready")
    assert _content(tmp_path) == {"2.4.0"}


async def test_switched_off(server: Server, tmp_path: Path) -> None:
    installer = await _installer(server.release(), tmp_path, auto_install=False)
    installer.prepare()
    await installer.wait()
    assert installer.state == "disabled"
    assert server.requests == 0


async def test_configured_path(server: Server, tmp_path: Path) -> None:
    unpacked = tmp_path / "offline"
    with zipfile.ZipFile(io.BytesIO(_wheel("2.4.0"))) as archive:
        archive.extractall(unpacked)
    (unpacked / "fake/run").chmod(0o755)
    data_dir = tmp_path / "data"
    installer = await _installer(server.release(), data_dir, auto_install=False, path=str(unpacked))
    with installer.lease() as installation:
        assert installation.root == unpacked

    other = await _installer(server.release("2.5.0"), data_dir, path=str(unpacked))
    other.prepare()
    assert (other.state, other.error_code) == ("failed", "configured_path_unusable")
    assert server.requests == 0


async def test_tar_with_one_executable(server: Server, tmp_path: Path) -> None:
    installer = await _installer(server.tar_release(), tmp_path / "data")
    assert (installer.state, server.requests) == ("absent", 0)
    installer.prepare()
    await installer.wait()
    assert installer.state == "ready"
    with installer.lease() as installation:
        assert installation.binary.name == "fake-server-target"
        assert installation.binary.stat().st_mode & 0o111
        root = str(installation.root)

    # An unpacked archive names no version, so the executable is asked.
    offline = tmp_path / "offline"
    configured = await _installer(server.tar_release(), offline, path=root)
    assert configured.state == "ready"
    other = await _installer(server.tar_release("0.5.0"), offline, path=root)
    assert (other.state, other.error_code) == ("failed", "configured_path_unusable")
    assert server.requests == 1


async def test_old_version_stays_until_its_last_session_closes(
    server: Server, tmp_path: Path
) -> None:
    old = await _install(server.release("2.4.0"), tmp_path)
    with old.lease() as installation:
        new = await _install(server.release("2.5.0"), tmp_path)
        assert new.state == "ready"
        assert installation.binary.is_file()
    await _installer(server.release("2.5.0"), tmp_path)
    assert _content(tmp_path) == {"2.5.0"}


@pytest.mark.parametrize("linked", [False, True])
async def test_configured_path_inside_the_cache_stays_while_it_is_used(
    server: Server, tmp_path: Path, linked: bool
) -> None:
    await _install(server.release("2.4.0"), tmp_path / "data")
    path = tmp_path / "data/harness/claude_code/2.4.0"
    if linked:
        (tmp_path / "link").symlink_to(path)
        path = tmp_path / "link"
    configured = await _installer(server.release("2.4.0"), tmp_path / "data", path=str(path))
    with configured.lease() as installation:
        await _install(server.release("2.5.0"), tmp_path / "data")
        assert installation.binary.is_file()
    await _installer(server.release("2.5.0"), tmp_path / "data")
    with pytest.raises(HarnessError), configured.lease():
        pass
    assert configured.error_code == "configured_path_unusable"


async def test_version_removed_by_another_executor_can_be_installed_again(
    server: Server, tmp_path: Path
) -> None:
    installer = await _install(server.release("2.4.0"), tmp_path)
    await _install(server.release("2.5.0"), tmp_path)
    with pytest.raises(HarnessError) as error, installer.lease():
        pass
    assert error.value.code == "harness_not_installed"
    assert installer.state == "absent"
    installer.prepare()
    await installer.wait()
    assert installer.state == "ready"


async def test_unsupported_platform(server: Server, tmp_path: Path) -> None:
    installer = await _install(replace(server.release(), wheels={}), tmp_path)
    assert (installer.state, installer.error_code) == ("failed", "unsupported_platform")


@pytest.mark.parametrize("release", [CLAUDE_CODE_RELEASE, CODEX_RELEASE])
def test_the_pinned_release_covers_the_supported_platforms(release: HarnessRelease) -> None:
    assert set(release.wheels) == {
        "linux-x86_64",
        "linux-aarch64",
        "darwin-arm64",
        "darwin-x86_64",
    }
