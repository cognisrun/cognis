"""Executor dead-letter store for tool outcomes the controller may have missed.

A call costs one small acceptance marker, committed without fsync (WAL with
synchronous=NORMAL), so a reconnecting or restarted executor never reports an
accepted call as unknown, which the controller would treat as never run and
replay. Results are stored only when their delivery may have failed. An
acknowledgement deletes a stored result, stored results expire after a day and
markers after a week. This is not a second tool audit store.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cognis.models.executor_resources import ReceiptJournalSnapshot

logger = logging.getLogger(__name__)
_RESULT_TTL_SECONDS = 24 * 3600
_MARKER_TTL_SECONDS = 7 * 24 * 3600
_SWEEP_INTERVAL_SECONDS = 3600.0
MAX_STORED_RESULT_BYTES = 16 * 1024 * 1024
# The 0.19 to 0.22.2 journal, which stored every result until acknowledged.
_LEGACY_JOURNAL_NAME = "calls.sqlite3"
# SQLite finds a database's rollback journal and WAL files by these names. The
# database comes first: SQLite discards a journal or WAL file it finds next to an
# empty database, but a database moved without its journal can be inconsistent.
_SQLITE_FILE_SUFFIXES = ("", "-journal", "-wal", "-shm")
# Errors that mean the file itself is damaged, not busy, full or unreadable.
_DAMAGED_FILE_ERRORS = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
# A journal damaged again soon after being replaced points at the disk, so each
# further replacement waits twice as long.
_SET_ASIDE_BACKOFF_SECONDS = 3600.0
_SET_ASIDE_MAX_BACKOFF_SECONDS = 24 * 3600.0
# Admissions remembered across a journal replacement, as many as the runner's
# ledger of accepted calls.
_MAX_REMEMBERED_ADMISSIONS = 8192


def receipt_journal_path(data_dir: Path, controller_url: str | None, executor_id: str) -> Path:
    """Return the journal of one executor identity on one controller."""
    namespace = hashlib.sha256(f"{controller_url}\0{executor_id}".encode()).hexdigest()
    return data_dir / "receipts" / namespace / "dead_letters.sqlite3"


def journal_damage(path: Path) -> str | None:
    """Check an existing journal without writing to it; return why it is damaged."""
    try:
        with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            verdict = db.execute("PRAGMA integrity_check(1)").fetchone()[0]
    except sqlite3.Error as exc:
        if (exc.sqlite_errorcode or 0) & 0xFF in _DAMAGED_FILE_ERRORS:
            return str(exc.sqlite_errorname).lower()
        raise
    return None if verdict == "ok" else "integrity_check_failed"


class CallJournal:
    """Acceptance markers plus a bounded dead-letter store for undelivered results.

    All SQLite work runs on one journal thread over one connection, so journal
    operations never contend with each other or occupy the shared thread pool.
    """

    def __init__(self, path: Path, *, max_bytes: int = 256 * 1024 * 1024) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="call-journal")
        # Used only on the journal thread.
        self._db: sqlite3.Connection | None = None
        self._sweep_due = 0.0
        # The process accepting calls; its unacknowledged markers never expire.
        self._instance_id = ""
        # Whether the last admission could use the journal, and when and why
        # this process last replaced it.
        self._available: bool | None = None
        self._set_aside: tuple[float, str] | None = None
        # Journal thread only: why the journal in place is known to be damaged.
        self._damaged: str | None = None
        self._set_aside_not_before = 0.0
        self._set_aside_backoff = _SET_ASIDE_BACKOFF_SECONDS
        self._evidence_lost = False
        # Journal thread only: how many journals this process replaced, and
        # which of them recent admissions went into.
        self._generation = 0
        self._admitted: OrderedDict[str, int] = OrderedDict()

    @classmethod
    def from_environment(cls, path: Path) -> CallJournal:
        """Build the journal at its default size cap."""
        return cls(path)

    async def start(self) -> None:
        """Set aside the previous and any damaged journal before calls arrive.

        A journal holds acceptance markers and undelivered results only. The
        controller trusts "never ran" only from the process that accepted a
        call, so a replaced journal drops results on purpose and never turns a
        call into one that did not run.
        """
        await asyncio.get_running_loop().run_in_executor(self._executor, self._start)

    def _start(self) -> None:
        legacy = self.path.with_name(_LEGACY_JOURNAL_NAME)
        if legacy != self.path:
            self._move_aside(legacy, "legacy_journal")
        if self.path.is_file() and not self.path.is_symlink():
            try:
                damage = journal_damage(self.path)
            except sqlite3.Error:
                # Not damage, such as a permission error: opening it reports that.
                damage = None
            if damage is not None:
                self._replace_damaged_journal(damage)
        try:
            # Opening the journal also runs its first sweep.
            self._call(lambda _db: None)
        except (OSError, sqlite3.Error) as exc:
            # Each admission is refused, and retries, until the journal opens.
            self._available = False
            logger.warning(
                "Executor receipt journal unavailable error_type=%s storage_error_code=%s",
                type(exc).__name__,
                getattr(exc, "sqlite_errorcode", None) or getattr(exc, "errno", None),
            )
            return
        self._available = True

    @property
    def evidence_lost(self) -> bool:
        """Whether this process replaced its journal after admitting calls.

        The new journal lacks those calls, so not finding a call no longer
        shows that it never reached this process.
        """
        return self._evidence_lost

    def status(self) -> ReceiptJournalSnapshot | None:
        """Report journal health without content, or nothing before its first use."""
        if self._available is None:
            return None
        set_aside_at, set_aside_reason = self._set_aside or (None, None)
        return ReceiptJournalSnapshot(
            state="ok" if self._available else "unavailable",
            set_aside_at=(
                datetime.fromtimestamp(set_aside_at, UTC) if set_aside_at is not None else None
            ),
            set_aside_reason=set_aside_reason,
        )

    def _replace_damaged_journal(self, reason: str) -> None:
        # Until it is set aside, the damaged journal is never opened again.
        self._damaged = reason
        self._available = False
        now = time.monotonic()
        if now < self._set_aside_not_before:
            return
        self._set_aside_not_before = now + self._set_aside_backoff
        self._set_aside_backoff = min(self._set_aside_backoff * 2, _SET_ASIDE_MAX_BACKOFF_SECONDS)
        if not self._move_aside(self.path, reason):
            return
        self._damaged = None
        self._set_aside = (time.time(), reason)
        self._generation += 1
        if self._instance_id:
            self._evidence_lost = True

    @staticmethod
    def _move_aside(path: Path, reason: str) -> bool:
        """Move a journal and its SQLite files unread into a new private directory.

        Return whether nothing is left at the path.
        """
        files = [path.with_name(path.name + suffix) for suffix in _SQLITE_FILE_SUFFIXES]
        present = [file for file in files if os.path.lexists(file)]
        if not present:
            return True
        stamp = datetime.fromtimestamp(time.time(), UTC).strftime("%Y%m%dT%H%M%SZ")
        retired: Path | None = None
        try:
            size = sum(file.lstat().st_size for file in present)
            # Nothing is overwritten, and the files keep the names SQLite pairs them by.
            retired = Path(
                tempfile.mkdtemp(prefix=f"{path.stem}-retired-{stamp}-", dir=path.parent)
            )
            for file in present:
                os.rename(file, retired / file.name)
        except OSError as exc:
            if retired is not None:
                # Only an empty directory goes; a partly moved set stays together.
                with contextlib.suppress(OSError):
                    retired.rmdir()
            logger.warning(
                "Executor could not set aside a receipt journal path=%s reason=%s "
                "error_type=%s errno=%s",
                path,
                reason,
                type(exc).__name__,
                exc.errno,
            )
            return False
        logger.warning(
            "Executor set aside a receipt journal path=%s bytes=%d reason=%s; "
            "its acceptance markers and undelivered results were dropped",
            retired,
            size,
            reason,
        )
        return True

    async def _run[T](self, operation: Callable[..., T], *args: Any) -> T:
        if time.monotonic() >= self._sweep_due:
            # Queued ahead of this operation on the journal thread, not awaited.
            self._sweep_due = time.monotonic() + _SWEEP_INTERVAL_SECONDS
            self._executor.submit(self._sweep_in_background, self._instance_id)
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, functools.partial(self._call, operation, *args)
        )

    def _call[T](self, operation: Callable[..., T], *args: Any) -> T:
        if self._damaged is not None:
            self._replace_damaged_journal(self._damaged)
            if self._damaged is not None:
                raise sqlite3.DatabaseError(
                    "Executor receipt journal is damaged and still in place"
                )
        try:
            return operation(self._connection(), *args)
        except sqlite3.Error as exc:
            # A broken connection is reopened by the next operation, on a new
            # journal if this one is damaged. This operation still fails.
            self._close()
            if (exc.sqlite_errorcode or 0) & 0xFF in _DAMAGED_FILE_ERRORS:
                self._replace_damaged_journal(exc.sqlite_errorname.lower())
            raise

    def _close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def _connection(self) -> sqlite3.Connection:
        if self._db is not None:
            return self._db
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.is_symlink():
            raise OSError("Executor receipt journal must not be a symlink")
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        if os.name == "posix":
            self.path.chmod(0o600)
        db = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
        try:
            db.row_factory = sqlite3.Row
            # auto_vacuum only takes effect before the first table is created.
            db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            with db:
                # Journals from 0.22.3 to 0.26 also have an unused legacy_imported
                # column (default 0) and legacy_receipts_imported table.
                db.execute(
                    "CREATE TABLE IF NOT EXISTS calls (call_id TEXT PRIMARY KEY, "
                    "digest TEXT NOT NULL, instance_id TEXT NOT NULL, scope TEXT NOT NULL, "
                    "created_at REAL NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0, "
                    "result TEXT, stored_at REAL)"
                )
                db.execute("CREATE INDEX IF NOT EXISTS calls_created ON calls(created_at)")
                db.execute(
                    "CREATE INDEX IF NOT EXISTS calls_stored ON calls(stored_at) "
                    "WHERE stored_at IS NOT NULL"
                )
            self._sweep(db, self._instance_id)
        except BaseException:
            db.close()
            raise
        self._db = db
        return db

    def _sweep(self, db: sqlite3.Connection, instance_id: str) -> None:
        now = time.time()
        with db:
            # A call this process accepted may still be running, so its marker
            # stays until it is acknowledged or the process is gone.
            db.execute(
                "DELETE FROM calls WHERE created_at < ? AND (instance_id != ? OR acknowledged)",
                (now - _MARKER_TTL_SECONDS, instance_id),
            )
            db.execute(
                "UPDATE calls SET result=NULL,stored_at=NULL WHERE stored_at < ?",
                (now - _RESULT_TTL_SECONDS,),
            )
        # Each result row of the pragma frees one page.
        db.execute("PRAGMA incremental_vacuum").fetchall()
        self._sweep_due = time.monotonic() + _SWEEP_INTERVAL_SECONDS

    def _sweep_in_background(self, instance_id: str) -> None:
        try:
            self._call(self._sweep, instance_id)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Executor receipt sweep failed error_type=%s", type(exc).__name__)

    @staticmethod
    def _identity(params: dict[str, Any]) -> tuple[str, str]:
        metadata = params.get("runtime_metadata") or {}
        scope = json.dumps(
            {
                "execution_scope_id": params.get("execution_scope_id"),
                "session_id": metadata.get("session_id"),
                "turn_id": metadata.get("turn_id"),
            },
            sort_keys=True,
        )
        execution = {
            "scope": scope,
            "tool_name": params.get("tool_name"),
            "arguments": params.get("arguments"),
        }
        digest = hashlib.sha256(
            json.dumps(execution, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return digest, scope

    async def accept(self, params: dict[str, Any], instance_id: str) -> bool:
        """Return true only for the first admission of this call identity."""
        self._instance_id = instance_id
        try:
            admitted = await self._run(self._accept, params, instance_id)
        except (OSError, sqlite3.Error):
            self._available = False
            raise
        self._available = True
        return admitted

    def _accept(self, db: sqlite3.Connection, params: dict[str, Any], instance_id: str) -> bool:
        call_id = params["call_id"]
        admitted_into = self._admitted.get(call_id)
        if admitted_into is not None and admitted_into != self._generation:
            # Its receipt went with a journal this process replaced: never run
            # it again, and keep it out of this one whatever identity it claims.
            return False
        digest, scope = self._identity(params)
        with db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO calls(call_id,digest,instance_id,scope,created_at) "
                "VALUES (?,?,?,?,?)",
                (call_id, digest, instance_id, scope, time.time()),
            ).rowcount
        if inserted:
            self._admitted[call_id] = self._generation
            if len(self._admitted) > _MAX_REMEMBERED_ADMISSIONS:
                self._admitted.popitem(last=False)
            return True
        prior = db.execute(
            "SELECT digest FROM calls WHERE call_id=?", (params["call_id"],)
        ).fetchone()
        if prior["digest"] != digest:
            raise ValueError("Conflicting executor call identity")
        return False

    async def complete(
        self,
        call_id: str,
        result: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        instance_id: str | None = None,
    ) -> None:
        """Store a result whose delivery may have failed, until acknowledged."""
        try:
            await self._run(self._complete, call_id, result, params, instance_id)
        except (OSError, ValueError, sqlite3.Error) as exc:
            logger.error(
                "Executor receipt failed call_id=%s operation=complete error_type=%s",
                call_id,
                type(exc).__name__,
            )
            raise

    def _complete(
        self,
        db: sqlite3.Connection,
        call_id: str,
        result: dict[str, Any],
        params: dict[str, Any] | None,
        instance_id: str | None,
    ) -> None:
        encoded = json.dumps(result, separators=(",", ":"))
        size = len(encoded.encode())
        with db:
            prior = db.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if prior is None:
                raise ValueError("Executor result has no committed acceptance")
            if (instance_id is not None and prior["instance_id"] != instance_id) or (
                params is not None and prior["digest"] != self._identity(params)[0]
            ):
                raise ValueError("Terminal receipt does not belong to the accepting execution")
            if prior["acknowledged"]:
                return
            if prior["result"] is not None:
                if prior["result"] != encoded:
                    raise ValueError("Conflicting terminal executor receipt")
                return
            if size > MAX_STORED_RESULT_BYTES or not self._make_room(db, size):
                logger.warning(
                    "Executor result too large to keep call_id=%s bytes=%d", call_id, size
                )
                return
            db.execute(
                "UPDATE calls SET result=?,stored_at=? WHERE call_id=?",
                (encoded, time.time(), call_id),
            )

    def _make_room(self, db: sqlite3.Connection, size: int) -> bool:
        """Evict the oldest stored results until the file fits within its cap."""
        while True:
            pages, free, page_size = (
                db.execute(f"PRAGMA {name}").fetchone()[0]
                for name in ("page_count", "freelist_count", "page_size")
            )
            if (pages - free) * page_size + size <= self.max_bytes:
                return True
            evicted = db.execute(
                "UPDATE calls SET result=NULL,stored_at=NULL WHERE call_id IN ("
                "SELECT call_id FROM calls WHERE stored_at IS NOT NULL "
                "ORDER BY stored_at LIMIT 1)"
            ).rowcount
            if not evicted:
                return False

    async def fetch(
        self,
        call_id: str,
        instance_id: str,
        *,
        scope: dict[str, Any] | None = None,
        require_scope: bool = False,
    ) -> dict[str, Any] | None:
        """Report a call's journal evidence; ``None`` when it was never accepted here."""
        try:
            return await self._run(self._fetch, call_id, instance_id, scope, require_scope)
        except (OSError, ValueError, sqlite3.Error) as exc:
            logger.error(
                "Executor receipt failed call_id=%s operation=fetch error_type=%s",
                call_id,
                type(exc).__name__,
            )
            raise

    def _fetch(
        self,
        db: sqlite3.Connection,
        call_id: str,
        instance_id: str,
        scope: dict[str, Any] | None,
        require_scope: bool,
    ) -> dict[str, Any] | None:
        row = db.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
        if row is None:
            return None
        if require_scope and not self._matches_scope(row["scope"], scope):
            return {
                "call_id": call_id,
                "executor_instance_id": instance_id,
                "state": "indeterminate",
            }
        report: dict[str, Any] = {
            "call_id": call_id,
            "executor_instance_id": instance_id,
            "accepted_executor_instance_id": row["instance_id"],
            "durable_receipt": True,
            "state": (
                "terminal"
                if row["result"] is not None
                else "terminal_result_unavailable"
                if row["acknowledged"]
                else "indeterminate"
            ),
        }
        if row["result"] is not None:
            report["result"] = json.loads(row["result"])
        return report

    @staticmethod
    def _matches_scope(stored: str, scope: dict[str, Any] | None) -> bool:
        if not scope:
            return False
        expected = json.loads(stored)
        return all(
            isinstance(scope.get(key), str) and bool(scope[key]) and scope[key] == expected.get(key)
            for key in ("session_id", "turn_id")
        )

    async def acknowledge(
        self,
        call_id: str,
        *,
        scope: dict[str, Any] | None = None,
        require_scope: bool = False,
    ) -> bool:
        """Record canonical settlement and delete the call's stored result."""
        try:
            return await self._run(self._acknowledge, call_id, scope, require_scope)
        except (OSError, ValueError, sqlite3.Error) as exc:
            logger.error(
                "Executor receipt failed call_id=%s operation=ack error_type=%s",
                call_id,
                type(exc).__name__,
            )
            raise

    def _acknowledge(
        self,
        db: sqlite3.Connection,
        call_id: str,
        scope: dict[str, Any] | None,
        require_scope: bool,
    ) -> bool:
        row = db.execute("SELECT scope FROM calls WHERE call_id=?", (call_id,)).fetchone()
        if row is None or (require_scope and not self._matches_scope(row["scope"], scope)):
            return False
        with db:
            db.execute(
                "UPDATE calls SET acknowledged=1,result=NULL,stored_at=NULL WHERE call_id=?",
                (call_id,),
            )
        return True
