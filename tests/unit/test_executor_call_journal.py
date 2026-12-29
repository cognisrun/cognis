from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cognis.executor import call_journal as call_journal_module
from cognis.executor.call_journal import CallJournal
from cognis.executor.runner import ExecutorRunner
from cognis.executor_transport import JSONMessageReceiver
from cognis.models.tool import ExecutorConfig, ToolCall
from cognis.tools.executor.definitions import BASH_TOOL


def _call() -> dict:
    return {
        "call_id": uuid4().hex,
        "tool_name": "bash",
        "arguments": {"command": "printf 'receipt'"},
        "execution_scope_id": uuid4().hex,
        "runtime_metadata": {"session_id": uuid4().hex, "turn_id": uuid4().hex},
    }


def _execute_params() -> dict:
    params = _call()
    if BASH_TOOL.descriptor is not None:
        params["runtime_metadata"]["tool_contract_hash"] = BASH_TOOL.descriptor.schema_hash
    return params


class _WireSocket:
    def __init__(self):
        self.messages = []

    async def send(self, message):
        self.messages.append(message)


class _DeadSocket:
    messages: list[str] = []

    async def send(self, _message):
        raise ConnectionResetError("controller connection lost")


def _runner(journal: CallJournal, command=None) -> ExecutorRunner:
    runner = ExecutorRunner(
        ExecutorConfig(executor_id=uuid4().hex, controller_token=uuid4().hex),
        call_journal=journal,
    )
    if command is not None:
        runner._configured = True
        runner._runtime_state = "active"
        runner._configured_tool_definitions = [BASH_TOOL]
        runner._tool_handlers["bash"] = command
    return runner


async def _serve(runner, socket, monkeypatch, *messages) -> dict[str, dict]:
    """Deliver frames one by one, letting started tool calls finish in between."""

    async def incoming(_socket, _receiver):
        for message in messages:
            yield json.dumps({"jsonrpc": "2.0", **message})
            await asyncio.gather(*runner._durable_tool_tasks.values())

    monkeypatch.setattr(runner, "_transport_messages", incoming)
    receiver = JSONMessageReceiver()
    try:
        await runner._receive_messages(socket, receiver)
    finally:
        await receiver.close()
    return {message["id"]: message for message in map(json.loads, socket.messages)}


def _stored_results(path: Path) -> int:
    with sqlite3.connect(path) as db:
        return db.execute("SELECT count(result) FROM calls").fetchone()[0]


@pytest.mark.asyncio
async def test_delivered_result_is_not_stored_and_its_call_stays_accepted(tmp_path, monkeypatch):
    async def command(_arguments, _ctx):
        return "delivered output"

    clock = [time.monotonic()]
    monkeypatch.setattr("cognis.executor.runner.monotonic", lambda: clock[0])
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    runner = _runner(journal, command)
    params, request, fetch = _execute_params(), uuid4().hex, uuid4().hex
    responses = await _serve(
        runner,
        _WireSocket(),
        monkeypatch,
        {"method": "tool.execute", "id": request, "params": params},
        {
            "method": "tool.result_fetch",
            "id": fetch,
            "params": {"call_id": params["call_id"], "scope": params["runtime_metadata"]},
        },
    )
    delivered = responses[request]["result"]
    assert delivered["output"] == "delivered output"
    assert _stored_results(journal.path) == 0
    # The accepting process still answers a reconnecting controller from memory.
    assert responses[fetch]["result"]["state"] == "terminal"
    assert responses[fetch]["result"]["result"] == delivered
    # Once memory no longer holds the result, the process still knows the call finished.
    clock[0] += 700
    later = await _serve(
        runner,
        _WireSocket(),
        monkeypatch,
        {
            "method": "tool.result_fetch",
            "id": fetch,
            "params": {"call_id": params["call_id"], "scope": params["runtime_metadata"]},
        },
    )
    assert later[fetch]["result"]["state"] == "terminal_result_unavailable"
    # A restarted executor knows the call ran, so the controller never replays it.
    replacement = _runner(CallJournal(journal.path))
    report = await replacement._call_journal.fetch(
        params["call_id"], replacement.executor_instance_id
    )
    assert report["state"] == "indeterminate"
    assert report["accepted_executor_instance_id"] == runner.executor_instance_id
    assert not await replacement._call_journal.accept(params, replacement.executor_instance_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["finished", "shutdown"])
async def test_undeliverable_result_survives_a_restart_until_acknowledged(
    tmp_path, monkeypatch, stop
):
    started = asyncio.Event()

    async def command(_arguments, _ctx):
        started.set()
        if stop == "shutdown":
            await asyncio.Event().wait()
        return "finished while disconnected"

    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    runner = _runner(journal, command)
    params = _execute_params()

    async def incoming(_socket, _receiver):
        yield json.dumps(
            {"jsonrpc": "2.0", "method": "tool.execute", "id": uuid4().hex, "params": params}
        )
        await started.wait()
        if stop == "shutdown":
            runner._durable_tool_tasks[params["call_id"]].cancel("executor_shutdown")
        await asyncio.gather(*runner._durable_tool_tasks.values())

    monkeypatch.setattr(runner, "_transport_messages", incoming)
    receiver = JSONMessageReceiver()
    try:
        await runner._receive_messages(_DeadSocket(), receiver)
    finally:
        await receiver.close()

    replacement = _runner(CallJournal(journal.path))
    fetch, ack = uuid4().hex, uuid4().hex
    scope = params["runtime_metadata"]
    responses = await _serve(
        replacement,
        _WireSocket(),
        monkeypatch,
        {
            "method": "tool.result_fetch",
            "id": fetch,
            "params": {"call_id": params["call_id"], "scope": scope},
        },
        {
            "method": "tool.result_ack",
            "id": ack,
            "params": {"call_id": params["call_id"], "scope": scope},
        },
    )
    report = responses[fetch]["result"]
    assert report["state"] == "terminal"
    assert report["durable_receipt"] is True
    assert report["accepted_executor_instance_id"] == runner.executor_instance_id
    if stop == "shutdown":
        assert report["result"]["metadata"]["code"] == "executor_shutdown"
        assert report["result"]["metadata"]["execution_interrupted"] is True
    else:
        assert report["result"]["output"] == "finished while disconnected"
    assert responses[ack]["result"] == {"acknowledged": True}
    assert _stored_results(journal.path) == 0
    settled = await replacement._call_journal.fetch(
        params["call_id"], replacement.executor_instance_id
    )
    assert settled["state"] == "terminal_result_unavailable"


@pytest.mark.asyncio
async def test_results_sent_just_before_a_connection_drop_are_kept(tmp_path, monkeypatch):
    # Larger than the in-memory reconnect cache keeps, smaller than the store's limit.
    outputs = iter(["sent earlier", "x" * (3 * 1024 * 1024)])

    async def command(_arguments, _ctx):
        return next(outputs)

    clock = [time.monotonic()]
    monkeypatch.setattr("cognis.executor.runner.monotonic", lambda: clock[0])
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    runner = _runner(journal, command)
    earlier, recent, rejected = _execute_params(), _execute_params(), _call()
    await _serve(
        runner, _WireSocket(), monkeypatch, {"method": "tool.execute", "id": "1", "params": earlier}
    )
    # Longer ago than a dead connection can stay unnoticed (ping interval plus timeout).
    clock[0] += 300
    sent = await _serve(
        runner, _WireSocket(), monkeypatch, {"method": "tool.execute", "id": "2", "params": recent}
    )
    instance = runner.executor_instance_id
    await journal.accept(rejected, instance)
    rejection = {"call_id": rejected["call_id"], "output": "not run", "is_error": True}
    await runner._send_tool_execution_result(_WireSocket(), "3", rejected, rejection)
    assert _stored_results(journal.path) == 0
    await runner._dead_letter_unconfirmed_results()
    assert (await journal.fetch(recent["call_id"], instance))["result"] == sent["2"]["result"]
    assert (await journal.fetch(rejected["call_id"], instance))["result"] == rejection
    assert (await journal.fetch(earlier["call_id"], instance))["state"] == "indeterminate"


@pytest.mark.asyncio
async def test_result_whose_send_is_cancelled_is_kept(tmp_path):
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    runner = _runner(journal)
    params, entered = _call(), asyncio.Event()

    class _StalledSocket:
        async def send(self, _message):
            entered.set()
            await asyncio.Event().wait()

    await journal.accept(params, runner.executor_instance_id)
    result = {"call_id": params["call_id"], "output": "stalled", "is_error": False}
    sending = asyncio.create_task(
        runner._send_tool_execution_result(_StalledSocket(), "1", params, result)
    )
    await asyncio.wait_for(entered.wait(), timeout=2)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending
    report = await journal.fetch(params["call_id"], runner.executor_instance_id)
    assert report["result"] == result


@pytest.mark.asyncio
async def test_results_awaiting_a_possible_drop_are_bounded_in_memory(tmp_path, monkeypatch):
    monkeypatch.setattr("cognis.executor.runner._MAX_UNCONFIRMED_RESULT_BYTES", 700)
    monkeypatch.setattr("cognis.executor.runner.MAX_STORED_RESULT_BYTES", 400)
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    runner = _runner(journal)
    calls = [_call() for _ in range(4)]
    # About 300-byte frames, then one the store could not keep anyway.
    for index, (params, length) in enumerate(zip(calls, (200, 200, 200, 500), strict=True)):
        await journal.accept(params, runner.executor_instance_id)
        result = {"call_id": params["call_id"], "output": str(index) * length}
        await runner._send_tool_execution_result(_WireSocket(), str(index), params, result)
    await runner._dead_letter_unconfirmed_results()
    states = [
        (await journal.fetch(params["call_id"], runner.executor_instance_id))["state"]
        for params in calls
    ]
    # Only the two newest storable results fit in 700 bytes; the oversized one evicts none.
    assert states == ["indeterminate", "terminal", "terminal", "indeterminate"]


@pytest.mark.asyncio
async def test_stored_results_expire_after_a_day_and_acceptances_after_a_week(
    tmp_path, monkeypatch
):
    clock = SimpleNamespace(wall=1_000_000.0, mono=0.0)
    monkeypatch.setattr(
        call_journal_module,
        "time",
        SimpleNamespace(time=lambda: clock.wall, monotonic=lambda: clock.mono),
    )
    path, call, instance = tmp_path / "dead_letters.sqlite3", _call(), uuid4().hex
    journal = CallJournal(path)
    await journal.accept(call, instance)
    await journal.complete(call["call_id"], {"output": "kept"})
    clock.wall += 23 * 3600
    assert (await CallJournal(path).fetch(call["call_id"], instance))["result"] == {
        "output": "kept"
    }
    # A running executor sweeps at most hourly, without delaying the admission.
    clock.wall += 2 * 3600
    await journal.accept(_call(), instance)
    assert (await journal.fetch(call["call_id"], instance))["result"] == {"output": "kept"}
    clock.mono += 3601
    # Any journal access starts the due sweep, not only admissions.
    assert (await journal.fetch(call["call_id"], instance))["state"] == "indeterminate"
    assert not await journal.accept(call, instance)
    # The process that accepted a call keeps its marker while the call may still run.
    clock.wall += 7 * 24 * 3600
    clock.mono += 3601
    assert not await journal.accept(call, instance)
    # After a restart, acceptances older than a week are gone.
    assert await CallJournal(path).fetch(call["call_id"], instance) is None


@pytest.mark.asyncio
async def test_store_keeps_the_newest_results_within_its_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(call_journal_module, "MAX_STORED_RESULT_BYTES", 200_000)
    journal = CallJournal(tmp_path / "dead_letters.sqlite3", max_bytes=1024 * 1024)
    instance, calls = uuid4().hex, [_call() for _ in range(8)]
    for index, call in enumerate(calls):
        await journal.accept(call, instance)
        await journal.complete(call["call_id"], {"output": f"{index}" + "x" * 150_000})
    states = [(await journal.fetch(call["call_id"], instance))["state"] for call in calls]
    assert states[0] == "indeterminate"
    assert states[-2:] == ["terminal", "terminal"]
    assert states.count("terminal") * 150_000 <= 1024 * 1024
    oversized = _call()
    await journal.accept(oversized, instance)
    await journal.complete(oversized["call_id"], {"output": "y" * 300_000})
    assert (await journal.fetch(oversized["call_id"], instance))["state"] == "indeterminate"


def _legacy_journal(path: Path, *, stale_index_entry: bool = False) -> bytes:
    """Write a 0.19 to 0.22.2 journal holding one unacknowledged result."""
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("CREATE TABLE identity (id TEXT PRIMARY KEY)")
    db.execute("INSERT INTO identity VALUES (?)", (uuid4().hex,))
    db.execute(
        "CREATE TABLE receipts (call_id TEXT PRIMARY KEY, digest TEXT NOT NULL, "
        "instance_id TEXT NOT NULL, scope TEXT NOT NULL, result TEXT, "
        "acknowledged INTEGER NOT NULL DEFAULT 0, settled_at REAL)"
    )
    db.execute(
        "INSERT INTO receipts VALUES ('call-kept','digest',?,'{}',?,0,NULL)",
        (uuid4().hex, json.dumps({"output": "legacy result text"})),
    )
    db.close()
    if stale_index_entry:
        _add_stale_call_id_entry(path, "receipts")
    return path.read_bytes()


def _add_stale_call_id_entry(path: Path, table: str) -> None:
    """Damage a journal as two processes writing at once left it on a Mac.

    The call_id index gains an entry for a call the table does not hold: an
    index b-tree holding exactly those entries is swapped in.
    """
    index = f"sqlite_autoindex_{table}_1"
    db = sqlite3.connect(path, isolation_level=None)
    call_id, rowid = db.execute(f"SELECT call_id, rowid FROM {table} LIMIT 1").fetchone()
    db.execute(
        "CREATE TABLE stale (call_id TEXT, rid INTEGER, PRIMARY KEY (call_id, rid)) WITHOUT ROWID"
    )
    db.executemany("INSERT INTO stale VALUES (?, ?)", [("call-gone", rowid), (call_id, rowid)])
    roots = dict(db.execute("SELECT name, rootpage FROM sqlite_master"))
    db.execute("PRAGMA writable_schema=ON")
    db.execute("BEGIN")
    for name, other in ((index, "stale"), ("stale", index)):
        db.execute("UPDATE sqlite_master SET rootpage=? WHERE name=?", (roots[other], name))
    db.execute("COMMIT")
    db.close()
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("DROP TABLE stale")
    assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
    assert db.execute("PRAGMA integrity_check").fetchall() == [
        (f"wrong # of entries in index {index}",)
    ]
    db.close()


def _damage_open_journal(path: Path) -> None:
    """Make the journal's schema unparseable; its open connection fails next with SQLITE_CORRUPT."""
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA writable_schema=ON")
    db.execute("UPDATE sqlite_master SET sql='CREATE TABLE calls (' WHERE name='calls'")
    version = db.execute("PRAGMA schema_version").fetchone()[0]
    db.execute(f"PRAGMA schema_version={version + 1}")
    db.close()


def _journal_before_retirement(path: Path, call: dict) -> None:
    """Write the dead-letter journal as 0.22.3 to 0.26 left it, with one stored result."""
    digest, scope = CallJournal._identity(call)
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute(
        "CREATE TABLE calls (call_id TEXT PRIMARY KEY, digest TEXT NOT NULL, "
        "instance_id TEXT NOT NULL, scope TEXT NOT NULL, created_at REAL NOT NULL, "
        "acknowledged INTEGER NOT NULL DEFAULT 0, result TEXT, stored_at REAL, "
        "legacy_imported INTEGER NOT NULL DEFAULT 0)"
    )
    db.execute("CREATE TABLE legacy_receipts_imported (id TEXT PRIMARY KEY, digest TEXT NOT NULL)")
    db.execute(
        "INSERT INTO calls VALUES (?,?,?,?,?,0,?,?,1)",
        (
            call["call_id"],
            digest,
            uuid4().hex,
            scope,
            time.time(),
            '{"output":"kept"}',
            time.time(),
        ),
    )
    db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", ["0.18", "0.22.2", "0.22.2-damaged", "0.26"])
async def test_upgraded_executor_runs_calls_whatever_receipts_it_finds(
    tmp_path, monkeypatch, caplog, installed
):
    async def command(_arguments, _ctx):
        return "ran after upgrade"

    legacy, path = tmp_path / "calls.sqlite3", tmp_path / "dead_letters.sqlite3"
    stored = _call()
    original = b""
    if installed.startswith("0.22.2"):
        # 0.22.2-damaged is the journal that kept an upgraded executor from running anything.
        original = _legacy_journal(legacy, stale_index_entry=installed == "0.22.2-damaged")
        # A crash can leave a rollback journal, which only means anything next to its database.
        legacy.with_name("calls.sqlite3-journal").write_bytes(b"rollback journal")
    elif installed == "0.26":
        _journal_before_retirement(path, stored)
    runner = _runner(CallJournal(path), command)
    params, request = _execute_params(), uuid4().hex
    responses: dict[str, dict] = {}

    async def serve_once():
        runner.stop()
        responses.update(
            await _serve(
                runner,
                _WireSocket(),
                monkeypatch,
                {"method": "tool.execute", "id": request, "params": params},
            )
        )

    monkeypatch.setattr(runner, "_connect_and_serve", serve_once)
    caplog.set_level(logging.WARNING, logger="cognis.executor.call_journal")
    await runner.run()

    assert responses[request]["result"]["output"] == "ran after upgrade"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("calls.")) == []
    retired = list(tmp_path.glob("calls-retired-*"))
    if installed.startswith("0.22.2"):
        (directory,) = retired
        assert sorted(p.name for p in directory.iterdir()) == [
            "calls.sqlite3",
            "calls.sqlite3-journal",
        ]
        assert (directory / "calls.sqlite3").read_bytes() == original
        assert (directory / "calls.sqlite3-journal").read_bytes() == b"rollback journal"
        assert "set aside a receipt journal" in caplog.text
        assert "reason=legacy_journal" in caplog.text
        assert "legacy result text" not in caplog.text
    else:
        assert retired == []
    if installed == "0.26":
        report = await runner._call_journal.fetch(stored["call_id"], runner.executor_instance_id)
        assert report["result"] == {"output": "kept"}


@pytest.mark.asyncio
async def test_previous_journal_that_cannot_be_moved_never_blocks_calls(
    tmp_path, monkeypatch, caplog
):
    legacy = tmp_path / "calls.sqlite3"
    original = _legacy_journal(legacy, stale_index_entry=True)

    def refuse(*_args):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(call_journal_module.os, "rename", refuse)
    caplog.set_level(logging.WARNING, logger="cognis.executor.call_journal")
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    await journal.start()
    for _ in range(3):
        assert await journal.accept(_call(), uuid4().hex)
    assert legacy.read_bytes() == original
    assert caplog.text.count("could not set aside a receipt journal") == 1


@pytest.mark.asyncio
async def test_previous_journals_set_aside_in_the_same_second_stay_apart(tmp_path, monkeypatch):
    # A rollback to 0.22.2 and back can recreate the old journal within one second.
    monkeypatch.setattr(
        call_journal_module,
        "time",
        SimpleNamespace(time=lambda: 1_000_000.0, monotonic=time.monotonic),
    )
    legacy = tmp_path / "calls.sqlite3"
    first = _legacy_journal(legacy)
    legacy.with_name("calls.sqlite3-journal").write_bytes(b"rollback journal")
    await CallJournal(tmp_path / "dead_letters.sqlite3").start()
    second = _legacy_journal(legacy)
    await CallJournal(tmp_path / "dead_letters.sqlite3").start()
    retired = {
        (directory / "calls.sqlite3").read_bytes(): sorted(p.name for p in directory.iterdir())
        for directory in tmp_path.glob("calls-retired-*")
    }
    assert retired == {
        first: ["calls.sqlite3", "calls.sqlite3-journal"],
        second: ["calls.sqlite3"],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["not-a-database", "stale-index"])
async def test_damaged_journal_is_set_aside_at_start(tmp_path, monkeypatch, caplog, damage):
    async def command(_arguments, _ctx):
        return "ran on a fresh journal"

    path, earlier, private = tmp_path / "dead_letters.sqlite3", _call(), uuid4().hex
    if damage == "not-a-database":
        path.write_bytes(f"not a database {private}".encode())
    else:
        _journal_before_retirement(path, earlier)
        _add_stale_call_id_entry(path, "calls")
    original = path.read_bytes()
    runner = _runner(CallJournal(path), command)
    params, request, fetch = _execute_params(), uuid4().hex, uuid4().hex
    responses: dict[str, dict] = {}

    async def serve_once():
        runner.stop()
        responses.update(
            await _serve(
                runner,
                _WireSocket(),
                monkeypatch,
                {"method": "tool.execute", "id": request, "params": params},
                {
                    "method": "tool.result_fetch",
                    "id": fetch,
                    "params": {"call_id": earlier["call_id"], "scope": earlier["runtime_metadata"]},
                },
            )
        )

    monkeypatch.setattr(runner, "_connect_and_serve", serve_once)
    caplog.set_level(logging.WARNING, logger="cognis.executor.call_journal")
    await runner.run()

    assert responses[request]["result"]["output"] == "ran on a fresh journal"
    # A call the previous process accepted is unknown to this process, which
    # the controller never reads as proof that the call did not run.
    assert responses[fetch]["result"] == {
        "call_id": earlier["call_id"],
        "executor_instance_id": runner.executor_instance_id,
        "state": "unknown",
    }
    (retired,) = tmp_path.glob("dead_letters-retired-*")
    if damage == "not-a-database":
        assert (retired / "dead_letters.sqlite3").read_bytes() == original
    reason = "sqlite_notadb" if damage == "not-a-database" else "integrity_check_failed"
    assert f"reason={reason}" in caplog.text
    assert private not in caplog.text
    status = runner._call_journal.status()
    assert (status.state, status.set_aside_reason) == ("ok", reason)


@pytest.mark.asyncio
async def test_journal_damaged_while_running_never_drops_the_connection(
    tmp_path, monkeypatch, caplog
):
    runs: list[str] = []

    async def command(_arguments, _ctx):
        runs.append("run")
        return f"run {len(runs)}"

    path = tmp_path / "dead_letters.sqlite3"
    runner = _runner(CallJournal(path), command)
    ran, met_damage, after, refused = (_execute_params() for _ in range(4))

    async def serve(*messages):
        frames = [
            {"method": method, "id": uuid4().hex, "params": params} for method, params in messages
        ]
        # Returning at all means the message loop survived every answer.
        responses = await _serve(runner, _WireSocket(), monkeypatch, *frames)
        return [responses[frame["id"]] for frame in frames]

    caplog.set_level(logging.WARNING, logger="cognis.executor.call_journal")
    (first,) = await serve(("tool.execute", dict(ran)))
    assert first["result"]["output"] == "run 1"

    _damage_open_journal(path)
    failed, recovered = await serve(("tool.execute", met_damage), ("tool.execute", after))
    # The call that met the damage is refused unrun, and the journal is replaced.
    assert failed["result"]["metadata"]["reason"] == "sqlite"
    assert failed["result"]["metadata"]["storage_error_code"] == sqlite3.SQLITE_CORRUPT
    assert failed["result"]["metadata"]["delivery_state"] == "not_sent"
    assert recovered["result"]["output"] == "run 2"
    assert "reason=sqlite_corrupt" in caplog.text

    # The new journal does not know what this process accepted before: such a
    # call is neither run again nor answered with a result, whatever scope a
    # redelivery claims, and absence no longer means "never ran".
    other_scope = {"session_id": "other-session", "turn_id": "other-turn"}
    redelivered, reclaimed, wrong_scope, never_seen, malformed = await serve(
        ("tool.execute", dict(ran)),
        ("tool.execute", {**ran, "runtime_metadata": other_scope}),
        ("tool.result_fetch", {"call_id": ran["call_id"], "scope": other_scope}),
        ("tool.result_fetch", {"call_id": "never-seen", "scope": ran["runtime_metadata"]}),
        ("tool.result_fetch", {"call_id": ran["call_id"], "scope": "session"}),
    )
    for response in (redelivered, reclaimed):
        assert response["error"]["message"].startswith("Tool call already accepted")
    assert wrong_scope["result"]["state"] == "terminal_result_unavailable"
    assert "result" not in wrong_scope["result"]
    assert never_seen["result"]["state"] == "indeterminate"
    assert malformed["error"]["code"] == -32602
    assert runs == ["run", "run"]

    # Damaged again within the hour: every request is answered, and the damaged
    # journal stays out of use until it can be replaced.
    _damage_open_journal(path)
    fetch, ack, execute = await serve(
        ("tool.result_fetch", {"call_id": after["call_id"], "scope": after["runtime_metadata"]}),
        ("tool.result_ack", {"call_id": after["call_id"], "scope": after["runtime_metadata"]}),
        ("tool.execute", refused),
    )
    assert fetch["error"]["data"]["storage_error_code"] == sqlite3.SQLITE_CORRUPT
    for response in (fetch, ack):
        assert response["error"]["code"] == -32000
        assert response["error"]["data"]["code"] == "executor_receipt_journal_unavailable"
    assert execute["result"]["metadata"]["reason"] == "sqlite"
    assert runs == ["run", "run"]
    assert len(list(tmp_path.glob("dead_letters-retired-*"))) == 1
    assert runner._call_journal.status().state == "unavailable"


@pytest.mark.asyncio
async def test_call_redelivered_as_its_journal_is_replaced_is_not_run_again(tmp_path, monkeypatch):
    runs: list[str] = []

    async def command(_arguments, _ctx):
        runs.append("run")
        return "ran"

    path = tmp_path / "dead_letters.sqlite3"
    runner = _runner(CallJournal(path), command)
    call = _execute_params()

    async def execute() -> dict:
        request = uuid4().hex
        responses = await _serve(
            runner,
            _WireSocket(),
            monkeypatch,
            {"method": "tool.execute", "id": request, "params": dict(call)},
        )
        return responses[request]

    assert (await execute())["result"]["output"] == "ran"
    # The redelivery's admission queues behind a due sweep, which meets the
    # damage and replaces the journal just before the call is checked.
    _damage_open_journal(path)
    runner._call_journal._sweep_due = 0.0
    redelivered = await execute()
    assert redelivered["error"]["message"].startswith("Tool call already accepted")
    assert runs == ["run"]
    assert len(list(tmp_path.glob("dead_letters-retired-*"))) == 1


@pytest.mark.asyncio
async def test_damaged_journal_that_cannot_be_moved_stays_out_of_use(tmp_path, monkeypatch):
    clock = SimpleNamespace(mono=0.0)
    monkeypatch.setattr(
        call_journal_module,
        "time",
        SimpleNamespace(time=time.time, monotonic=lambda: clock.mono),
    )
    path = tmp_path / "dead_letters.sqlite3"
    _journal_before_retirement(path, _call())
    _add_stale_call_id_entry(path, "calls")
    original = path.read_bytes()
    rename = os.rename

    def refuse(*_args):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(call_journal_module.os, "rename", refuse)
    journal = CallJournal(path)
    await journal.start()

    for _ in range(2):
        with pytest.raises(sqlite3.DatabaseError):
            await journal.accept(_call(), "instance")
    assert path.read_bytes() == original
    assert journal.status().state == "unavailable"

    monkeypatch.setattr(call_journal_module.os, "rename", rename)
    clock.mono += 3601
    assert await journal.accept(_call(), "instance")
    (retired,) = tmp_path.glob("dead_letters-retired-*")
    assert (retired / "dead_letters.sqlite3").read_bytes() == original
    assert journal.status().state == "ok"


@pytest.mark.asyncio
async def test_journal_damaged_again_is_replaced_only_after_a_growing_wait(tmp_path, monkeypatch):
    clock = SimpleNamespace(mono=0.0)
    monkeypatch.setattr(
        call_journal_module,
        "time",
        SimpleNamespace(time=time.time, monotonic=lambda: clock.mono),
    )
    path = tmp_path / "dead_letters.sqlite3"
    journal = CallJournal(path)

    async def admitted() -> bool:
        try:
            return await journal.accept(_call(), "instance")
        except sqlite3.DatabaseError:
            return False

    def replaced() -> int:
        return len(list(tmp_path.glob("dead_letters-retired-*")))

    assert await admitted()
    _damage_open_journal(path)
    assert not await admitted()
    assert await admitted()
    assert replaced() == 1
    for count, wait in ((1, 3600), (2, 7200)):
        _damage_open_journal(path)
        clock.mono += wait - 1
        assert not await admitted()
        assert not await admitted()
        assert replaced() == count
        clock.mono += 2
        await admitted()  # This call or a due sweep meets the damage and replaces the journal.
        assert await admitted()
        assert replaced() == count + 1


def test_doctor_reports_damaged_and_set_aside_journals(tmp_path):
    from cognis.executor.diagnostics import check_receipt_journal

    path = tmp_path / "dead_letters.sqlite3"
    assert [(r.name, r.status) for r in check_receipt_journal(path)] == [
        ("receipt-journal", "info")
    ]
    path.write_bytes(b"not a database")
    assert [(r.name, r.status) for r in check_receipt_journal(path)] == [
        ("receipt-journal", "fail")
    ]
    path.unlink()
    _journal_before_retirement(path, _call())
    (tmp_path / "dead_letters-retired-20261223T120000Z-x1").mkdir()
    healthy, retired = check_receipt_journal(path)
    assert (healthy.name, healthy.status) == ("receipt-journal", "pass")
    assert (retired.name, retired.status) == ("receipt-journal-set-aside", "info")
    assert "dead_letters-retired-20261223T120000Z-x1" in retired.message


@pytest.mark.asyncio
async def test_settling_replayed_call_deletes_both_stored_results(tmp_path):
    from cognis.core.task_tool_recovery import acknowledge_task_receipts

    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    original = _call()
    retry = {
        **original,
        "call_id": ToolCall(
            call_id=original["call_id"],
            name="bash",
            runtime_metadata={"executor_retry_attempt": 1},
        ).executor_call_id,
    }
    instance = uuid4().hex
    for call in (original, retry):
        await journal.accept(call, instance)
        await journal.complete(call["call_id"], {"output": "terminal", "is_error": False})

    async def rpc(method, params, **_kwargs):
        assert method == "tool.result_ack"
        return await journal.acknowledge(
            params["call_id"], scope=params["scope"], require_scope=True
        )

    connection = SimpleNamespace(
        capabilities=SimpleNamespace(durable_tool_receipts=True), rpc_call=rpc
    )
    await acknowledge_task_receipts(
        SimpleNamespace(_resolve_target_connection=lambda **_: connection),
        [
            {
                "call_id": original["call_id"],
                "executor_id": uuid4().hex,
                "executor_retry_attempt": 1,
                **original["runtime_metadata"],
            }
        ],
    )
    assert _stored_results(journal.path) == 0
    for call in (original, retry):
        report = await journal.fetch(call["call_id"], instance)
        assert report["state"] == "terminal_result_unavailable"


@pytest.mark.asyncio
async def test_conflicting_duplicate_cannot_store_a_result_for_the_original(tmp_path):
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    runner = _runner(journal)
    original = _call()
    instance = runner.executor_instance_id
    await journal.accept(original, instance)
    conflict = {**original, "arguments": {"command": "printf 'conflict'"}}
    with pytest.raises(ValueError, match="Conflicting"):
        await journal.accept(conflict, instance)
    wrong = {"call_id": original["call_id"], "output": "wrong result", "is_error": False}
    with pytest.raises(ConnectionResetError):
        await runner._send_tool_execution_result(_DeadSocket(), uuid4().hex, conflict, wrong)
    assert (await journal.fetch(original["call_id"], instance))["state"] == "indeterminate"
    real = {"call_id": original["call_id"], "output": "real effect", "is_error": False}
    with pytest.raises(ConnectionResetError):
        await runner._send_tool_execution_result(_DeadSocket(), uuid4().hex, original, real)
    assert (await journal.fetch(original["call_id"], instance))["result"] == real


@pytest.mark.asyncio
async def test_stored_result_survives_restart_and_is_private(tmp_path: Path) -> None:
    path = tmp_path / "private" / "dead_letters.sqlite3"
    call = _call()
    origin, replacement = uuid4().hex, uuid4().hex
    journal = CallJournal(path)
    assert await journal.accept(call, origin)
    result = {"output": "completed", "is_error": False, "attachments": []}
    await journal.complete(call["call_id"], result)
    restarted = CallJournal(path)
    report = await restarted.fetch(call["call_id"], replacement)
    assert report["accepted_executor_instance_id"] == origin
    assert report["executor_instance_id"] == replacement
    assert report["durable_receipt"]
    assert report["result"] == result
    assert not await restarted.accept(call, replacement)
    assert await restarted.acknowledge(call["call_id"])
    assert await restarted.acknowledge(call["call_id"])
    assert (await restarted.fetch(call["call_id"], replacement))["state"] == (
        "terminal_result_unavailable"
    )
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.asyncio
async def test_concurrent_identical_admissions_have_one_owner(tmp_path: Path) -> None:
    call = _call()
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    instance = uuid4().hex
    results = await asyncio.gather(*(journal.accept(call, instance) for _ in range(4)))
    assert results.count(True) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["arguments", "execution_scope_id", "runtime_metadata"])
async def test_conflicting_execution_identity_is_rejected(tmp_path: Path, field: str) -> None:
    call = _call()
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    assert await journal.accept(call, uuid4().hex)
    replacement = _call()
    conflict = {**call, field: replacement[field]}
    if field == "arguments":
        conflict[field] = {"command": "printf 'different'"}
    with pytest.raises(ValueError, match="Conflicting"):
        await journal.accept(conflict, uuid4().hex)


@pytest.mark.asyncio
async def test_stored_result_is_immutable_and_cannot_exist_without_acceptance(
    tmp_path: Path,
) -> None:
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    call = _call()
    with pytest.raises(ValueError, match="acceptance"):
        await journal.complete(call["call_id"], {"output": "unaccepted"})
    await journal.accept(call, uuid4().hex)
    await journal.complete(call["call_id"], {"output": "first"})
    await journal.complete(call["call_id"], {"output": "first"})
    with pytest.raises(ValueError, match="Conflicting"):
        await journal.complete(call["call_id"], {"output": "second"})


@pytest.mark.asyncio
async def test_journal_does_not_store_arguments(tmp_path: Path) -> None:
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    call = _call()
    call["arguments"]["sensitive"] = uuid4().hex
    await journal.accept(call, uuid4().hex)
    for stored in journal.path.parent.iterdir():
        assert call["arguments"]["sensitive"].encode() not in stored.read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize("scope_kind", ["missing", "other_session", "other_turn"])
async def test_remote_lookup_and_ack_are_bound_to_session_and_turn(
    tmp_path: Path, scope_kind
) -> None:
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    call = _call()
    instance = uuid4().hex
    await journal.accept(call, instance)
    await journal.complete(call["call_id"], {"output": "private outcome"})
    scope = dict(call["runtime_metadata"])
    if scope_kind == "missing":
        scope = None
    else:
        scope["session_id" if scope_kind == "other_session" else "turn_id"] = uuid4().hex
    report = await journal.fetch(call["call_id"], instance, scope=scope, require_scope=True)
    assert report["state"] == "indeterminate"
    assert "result" not in report
    assert not await journal.acknowledge(call["call_id"], scope=scope, require_scope=True)
    assert (
        await journal.fetch(
            call["call_id"], instance, scope=call["runtime_metadata"], require_scope=True
        )
    )["result"]["output"] == "private outcome"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["sqlite", "filesystem", "identity_conflict"])
async def test_admission_failure_is_actionable_logged_and_never_executes(
    tmp_path, monkeypatch, caplog, failure
):
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    runner = _runner(journal)
    secret = uuid4().hex

    async def reject(*args):
        if failure == "sqlite":
            raise sqlite3.OperationalError(secret)
        if failure == "filesystem":
            raise OSError(28, secret)
        raise ValueError(secret)

    monkeypatch.setattr(journal, "accept", reject)
    call, request = _call(), uuid4().hex
    call["arguments"]["private"] = secret
    responses = await _serve(
        runner,
        _WireSocket(),
        monkeypatch,
        {"method": "tool.execute", "id": request, "params": call},
    )
    result = responses[request]["result"]
    assert result["is_error"]
    assert result["metadata"]["reason"] == failure
    assert result["metadata"]["delivery_state"] == "not_sent"
    assert result["metadata"]["code"] == "executor_receipt_admission_failed"
    assert not runner._durable_tool_tasks
    assert await journal.fetch(call["call_id"], runner.executor_instance_id) is None
    assert f"reason={failure}" in caplog.text
    assert secret not in caplog.text
    assert secret not in json.dumps(result)
    if failure == "filesystem":
        assert result["metadata"]["storage_error_code"] == 28


@pytest.mark.asyncio
async def test_acknowledged_call_is_never_executed_again(tmp_path, monkeypatch):
    journal = CallJournal(tmp_path / "dead_letters.sqlite3")
    runner = _runner(journal)
    original = _call()
    request_ids = [uuid4().hex for _ in range(3)]
    responses = await _serve(
        runner,
        _WireSocket(),
        monkeypatch,
        {"method": "tool.execute", "id": request_ids[0], "params": original},
        {
            "method": "tool.result_ack",
            "id": request_ids[1],
            "params": {"call_id": original["call_id"], "scope": original["runtime_metadata"]},
        },
        {"method": "tool.execute", "id": request_ids[2], "params": original},
    )
    assert "not configured" in responses[request_ids[0]]["result"]["output"]
    assert responses[request_ids[1]]["result"]["acknowledged"]
    assert responses[request_ids[2]]["error"]["code"] == -32000
    replacement = _runner(CallJournal(journal.path))
    report = await replacement._call_journal.fetch(
        original["call_id"],
        replacement.executor_instance_id,
        scope=original["runtime_metadata"],
        require_scope=True,
    )
    assert report["state"] == "terminal_result_unavailable"
    assert not await replacement._call_journal.accept(original, replacement.executor_instance_id)
