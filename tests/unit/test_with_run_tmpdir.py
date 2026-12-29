"""Subprocess coverage for the per-run test TMPDIR wrapper used by `make test`."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "with_run_tmpdir.py"

# Leaves a directory behind in TMPDIR, as a test that never closes its service does,
# and reports where TMPDIR pointed.
_LEAKER = textwrap.dedent(
    """
    import os, sys, tempfile
    leaked = tempfile.mkdtemp(prefix="leaked-")
    print(os.environ["TMPDIR"])
    print(leaked)
    sys.exit(int(sys.argv[1]))
    """
)


def _run(
    parent: Path, *extra: str, exit_code: int = 0
) -> tuple[subprocess.CompletedProcess, list[str]]:
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--parent",
            str(parent),
            *extra,
            "--",
            sys.executable,
            "-c",
            _LEAKER,
            str(exit_code),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return result, result.stdout.split()


def test_run_directory_is_inside_parent_and_removed_with_leftovers() -> None:
    with tempfile.TemporaryDirectory() as directory:
        parent = Path(directory) / "cognis-pytest"

        result, (run_dir, leaked) = _run(parent, "--min-free-bytes", "0")

        assert result.returncode == 0
        assert Path(run_dir).parent == parent
        assert Path(leaked).parent == Path(run_dir)
        assert not Path(run_dir).exists()
        assert list(parent.iterdir()) == []


def test_command_exit_code_is_preserved() -> None:
    with tempfile.TemporaryDirectory() as directory:
        result, (run_dir, _leaked) = _run(Path(directory), "--min-free-bytes", "0", exit_code=3)

        assert result.returncode == 3
        assert not Path(run_dir).exists()


def test_unusable_parent_falls_back_to_another_directory() -> None:
    with tempfile.TemporaryDirectory() as directory:
        not_a_directory = Path(directory) / "file"
        not_a_directory.write_text("")

        result, (run_dir, _leaked) = _run(not_a_directory, "--min-free-bytes", "0")

        assert result.returncode == 0
        assert not Path(run_dir).is_relative_to(not_a_directory)
        assert "unusable or low on space" in result.stderr
        assert not Path(run_dir).exists()


def test_unwritable_parent_with_free_space_falls_back() -> None:
    if os.geteuid() == 0:
        pytest.skip("root can write to read-only directories")
    with tempfile.TemporaryDirectory() as directory:
        read_only = Path(directory) / "read-only"
        read_only.mkdir()
        read_only.chmod(0o500)
        try:
            result, (run_dir, _leaked) = _run(read_only, "--min-free-bytes", "0")
        finally:
            read_only.chmod(0o700)

        assert result.returncode == 0
        assert Path(run_dir).parent != read_only
        assert not Path(run_dir).exists()


def test_command_is_not_started_without_enough_free_space_anywhere() -> None:
    with tempfile.TemporaryDirectory() as directory:
        result, output = _run(Path(directory), "--min-free-bytes", str(2**62))

        assert result.returncode == 1
        assert output == []


def test_termination_stops_the_command_before_its_files_are_removed() -> None:
    with tempfile.TemporaryDirectory() as directory:
        parent = Path(directory) / "cognis-pytest"
        ready = Path(directory) / "ready"
        child = (
            "import os, pathlib, signal, sys, time, tempfile\n"
            "def stop(*_):\n"
            "    tempfile.mkdtemp(prefix='written-on-stop-')\n"
            "    sys.exit(143)\n"
            "signal.signal(signal.SIGTERM, stop)\n"
            f"pathlib.Path({str(ready)!r}).write_text(os.environ['TMPDIR'])\n"
            "time.sleep(30)\n"
        )
        wrapper = subprocess.Popen(
            [
                sys.executable,
                str(SCRIPT),
                "--parent",
                str(parent),
                "--min-free-bytes",
                "0",
                "--",
                sys.executable,
                "-c",
                child,
            ]
        )
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        run_dir = Path(ready.read_text())

        wrapper.send_signal(signal.SIGTERM)

        assert wrapper.wait(timeout=10) == 143
        assert not run_dir.exists()
        assert list(parent.iterdir()) == []
