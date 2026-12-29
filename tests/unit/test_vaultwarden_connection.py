"""Vaultwarden device identity, event reporter and the client's viewed-event report."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

import cognis.providers.credentials.vaultwarden as vaultwarden_module
from cognis.providers.credentials.vaultwarden import (
    VaultwardenAuthError,
    VaultwardenClient,
    VaultwardenError,
    VaultwardenLockedError,
    VaultwardenUnavailableError,
)
from cognis.providers.credentials.vaultwarden_connection import (
    ViewedEventReporter,
    device_identity,
    drop_reason,
)
from tests.unit.vaultwarden_fake import (
    FakeServer,
    make_vaultwarden_client,
)

OWNER = "alice@example.org"
CONNECTION = "vaultwarden"
PASSWORD = "lifecycle-password-6b2c"


def test_device_identity_is_stable_per_replica_and_has_no_account_data() -> None:
    first, name = device_identity("home", "cognis-0")
    again, _ = device_identity("home", "cognis-0")
    other, other_name = device_identity("home", "cognis-1")
    elsewhere, _ = device_identity("work", "cognis-0")

    assert first == again
    assert len({first, other, elsewhere}) == 3
    assert (name, other_name) == ("Cognis (cognis-0)", "Cognis (cognis-1)")
    assert "@" not in name


def _metric(outcome: str, reason: str) -> float:
    from cognis.providers.credentials.vaultwarden_connection import VIEW_EVENTS

    return float(VIEW_EVENTS.labels(outcome=outcome, reason=reason)._value.get())


async def test_the_queue_is_bounded_and_counts_overflow() -> None:
    reporter = ViewedEventReporter(max_queue=3)
    before = _metric("dropped", "overflow")

    for index in range(10):
        reporter.record(CONNECTION, f"item-{index}")

    assert reporter.depth == 3
    assert _metric("dropped", "overflow") - before == 7


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (VaultwardenUnavailableError("x"), "unavailable"),
        (VaultwardenLockedError("x"), "unavailable"),
        (VaultwardenAuthError("x"), "auth"),
        (vaultwarden_module.VaultwardenProtocolError("x"), "protocol"),
        (RuntimeError("x"), "other"),
    ],
)
async def test_a_dropped_batch_is_counted_under_a_bounded_reason(
    error: Exception, reason: str
) -> None:
    reporter = ViewedEventReporter()
    before = _metric("dropped", reason)

    async def send(connection_id: str, views: Sequence[tuple[str, datetime]]) -> None:
        raise error

    reporter.record(CONNECTION, "item")
    reporter.record(CONNECTION, "item-2")
    await reporter.flush(send)

    assert drop_reason(error) == reason
    assert _metric("dropped", reason) - before == 2


async def test_events_are_sent_in_batches_per_connection() -> None:
    reporter = ViewedEventReporter(batch_size=2)
    sent: list[tuple[str, list[str]]] = []

    async def send(connection_id: str, views: Sequence[tuple[str, datetime]]) -> None:
        sent.append((connection_id, [item_id for item_id, _ in views]))

    for item in ("a", "b", "c"):
        reporter.record("one", item)
    reporter.record("two", "d")
    await reporter.flush(send)

    assert sent == [("one", ["a", "b"]), ("one", ["c"]), ("two", ["d"])]
    assert reporter.depth == 0


async def test_a_failed_send_drops_the_batch_without_retry_and_logs_no_item_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    reporter = ViewedEventReporter()
    attempts = 0

    async def send(connection_id: str, views: Sequence[tuple[str, datetime]]) -> None:
        nonlocal attempts
        attempts += 1
        raise VaultwardenUnavailableError("POST /events/collect failed: ConnectError")

    reporter.record("connection-xyz", "secret-item-id")
    await reporter.flush(send)
    await reporter.flush(send)

    assert attempts == 1  # dropped, not requeued
    assert reporter.depth == 0
    failure = next(r for r in caplog.records if "reporting accesses failed" in r.getMessage())
    assert failure.extra_data["error_class"] == "VaultwardenUnavailableError"  # type: ignore[attr-defined]
    assert failure.extra_data == {  # type: ignore[attr-defined]
        "error_class": "VaultwardenUnavailableError",
        "dropped": 1,
    }
    assert "secret-item-id" not in caplog.text and "connection-xyz" not in caplog.text


async def test_the_client_posts_the_bitwarden_viewed_event_with_its_token() -> None:
    server = FakeServer()
    item_id = server.add(server.item_key_cipher(login={"password": PASSWORD}))
    client = make_vaultwarden_client(server)
    with pytest.raises(VaultwardenLockedError):
        await client.report_viewed([(item_id, datetime.now(UTC))])
    await client.unlock()

    await client.report_viewed([(item_id, datetime(2026, 12, 23, 1, 2, 3, 456000, tzinfo=UTC))])

    assert server.events == [
        {"type": 1107, "cipherId": item_id, "date": "2026-12-23T01:02:03.456000Z"}
    ]


async def test_viewed_report_errors_do_not_name_the_item() -> None:
    server = FakeServer()
    item_id = server.add(server.item_key_cipher(login={"password": PASSWORD}))
    client = make_vaultwarden_client(server)
    await client.unlock()
    server.events_status = 403

    with pytest.raises(VaultwardenError) as excinfo:
        await client.report_viewed([(item_id, datetime.now(UTC))])

    assert item_id not in str(excinfo.value)
    assert server.events == []


async def _unlocked_client(server: FakeServer) -> tuple[VaultwardenClient, str]:
    item_id = server.add(server.item_key_cipher(login={"password": PASSWORD}))
    client = make_vaultwarden_client(server)
    await client.unlock()
    return client, item_id


async def test_a_report_without_a_valid_token_makes_no_token_request_and_drops() -> None:
    server = FakeServer()
    client, item_id = await _unlocked_client(server)
    client._token_expires_monotonic = 0.0  # the token expired
    token_before = (client._access_token, client._token_expires_monotonic)
    calls = server.token_calls

    with pytest.raises(VaultwardenAuthError) as excinfo:
        await client.report_viewed([(item_id, datetime.now(UTC))])

    assert server.token_calls == calls
    assert (client._access_token, client._token_expires_monotonic) == token_before
    assert server.events == [] and item_id not in str(excinfo.value)


async def test_a_rejected_report_is_not_retried_with_a_new_token() -> None:
    server = FakeServer()
    client, item_id = await _unlocked_client(server)
    server.events_status = 401
    calls, token_before = server.token_calls, client._access_token

    with pytest.raises(VaultwardenAuthError):
        await client.report_viewed([(item_id, datetime.now(UTC))])

    assert server.token_calls == calls
    assert client._access_token == token_before


async def test_a_report_overlapping_a_token_renewal_leaves_renewal_to_the_resolve_path() -> None:
    server = FakeServer()
    client, item_id = await _unlocked_client(server)
    client._token_expires_monotonic = 0.0
    server.token_gate = asyncio.Event()
    server.token_gate_call = server.token_calls + 1
    calls = server.token_calls
    refresh = asyncio.ensure_future(client.ensure_fresh(timedelta(hours=1)))
    await asyncio.wait_for(server.token_entered.wait(), 10)  # the resolve path is renewing

    with pytest.raises(VaultwardenAuthError):
        await client.report_viewed([(item_id, datetime.now(UTC))])
    assert server.token_calls == calls  # the reporter did not ask for a token
    assert client._token_expires_monotonic == 0.0  # nor published anything

    server.token_gate.set()
    await refresh

    assert server.token_calls == calls + 1  # exactly one renewal: the refresh path's
    await client.report_viewed([(item_id, datetime.now(UTC))])  # now a valid token exists
    assert [event["cipherId"] for event in server.events] == [item_id]
