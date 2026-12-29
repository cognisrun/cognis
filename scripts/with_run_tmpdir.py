#!/usr/bin/env python3
"""Run a command with a private TMPDIR that is removed when the command ends."""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

# Below this much free space a directory is not used for the run: a full /dev/shm
# breaks every multiprocessing semaphore on the host, not only tests.
MIN_FREE_BYTES = 2 * 1024**3
FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


def _make_run_dir(preferred: Path, min_free: int) -> str | None:
    """Create the run directory in the first usable candidate with enough space."""
    candidates = [preferred, Path(tempfile.gettempdir()), Path("/var/tmp"), Path("/tmp")]
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(candidate).free < min_free:
                continue
            run_dir = tempfile.mkdtemp(prefix="run-", dir=candidate)
        except OSError:
            continue
        if candidate != preferred:
            sys.stderr.write(
                f"Test TMPDIR parent {preferred} is unusable or low on space; using {candidate}.\n"
            )
        return run_dir
    sys.stderr.write(f"No writable temporary directory has {min_free // 1024**2} MiB free.\n")
    return None


def main() -> int:
    """Create the run directory, run the command, then delete the directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--min-free-bytes", type=int, default=MIN_FREE_BYTES)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required after --")

    # Forward termination to the command and wait for it, so its files are removed
    # only after it has stopped writing them. A signal that arrives before the
    # command starts is delivered right after it starts. Handlers are installed
    # first so no window lets the wrapper die with the directory left behind.
    process: subprocess.Popen[bytes] | None = None
    pending: list[int] = []

    def forward(signum: int, _frame: object) -> None:
        if process is None:
            pending.append(signum)
        else:
            process.send_signal(signum)

    def interrupt(signum: int, _frame: object) -> None:
        # Once the command runs, Ctrl-C reaches it through the terminal's process
        # group; before that, it cancels the run.
        if process is None:
            pending.append(signum)

    for signum in FORWARDED_SIGNALS:
        signal.signal(signum, forward)
    # A Python handler (not SIG_IGN) is reset by exec, so the command keeps the
    # default SIGINT behavior.
    signal.signal(signal.SIGINT, interrupt)

    run_dir = _make_run_dir(args.parent, args.min_free_bytes)
    if run_dir is None:
        return 1
    try:
        if pending:
            return 128 + pending[0]
        try:
            # close_fds=False keeps inheritable descriptors, such as the validation
            # lock, attached to the command rather than only to this wrapper.
            process = subprocess.Popen(
                command, env={**os.environ, "TMPDIR": run_dir}, close_fds=False
            )
        except OSError as exc:
            sys.stderr.write(f"Command failed to start: {exc}\n")
            return 127
        # Deliver signals that raced with the start. A SIGINT may then reach the
        # command twice; either way the run is cancelled.
        for signum in pending:
            process.send_signal(signum)
        returncode = process.wait()
        return 128 - returncode if returncode < 0 else returncode
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
