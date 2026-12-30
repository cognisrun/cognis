from __future__ import annotations

from types import SimpleNamespace

import pytest

from cognis.api.proxy import trusted_client_ip, trusted_request_scheme


def _connection(*, peer: str, forwarded: str, trusted_cidrs: tuple[str, ...]) -> object:
    return SimpleNamespace(
        url=SimpleNamespace(scheme="http"),
        client=SimpleNamespace(host=peer),
        headers={"x-forwarded-proto": forwarded},
        app=SimpleNamespace(
            state=SimpleNamespace(config=SimpleNamespace(trusted_proxy_cidrs=trusted_cidrs))
        ),
    )


def test_untrusted_peer_cannot_override_request_scheme() -> None:
    connection = _connection(
        peer="203.0.113.20",
        forwarded="https",
        trusted_cidrs=("10.0.0.0/8",),
    )
    assert trusted_request_scheme(connection) == "http"


def test_trusted_peer_can_supply_sanitized_request_scheme() -> None:
    connection = _connection(
        peer="10.1.2.3",
        forwarded="https",
        trusted_cidrs=("10.0.0.0/8",),
    )
    assert trusted_request_scheme(connection) == "https"


def _client_connection(
    *, peer: str | None, forwarded_for: str | None, trusted_cidrs: tuple[str, ...]
) -> object:
    return SimpleNamespace(
        client=SimpleNamespace(host=peer) if peer is not None else None,
        headers={"x-forwarded-for": forwarded_for} if forwarded_for is not None else {},
        app=SimpleNamespace(
            state=SimpleNamespace(config=SimpleNamespace(trusted_proxy_cidrs=trusted_cidrs))
        ),
    )


@pytest.mark.parametrize(
    ("peer", "forwarded_for", "expected"),
    [
        # An untrusted peer names itself, whatever it claims.
        ("198.51.100.10", "192.0.2.1", "198.51.100.10"),
        ("198.51.100.10", None, "198.51.100.10"),
        # Behind a trusted proxy the right-most untrusted address is the client.
        ("10.0.0.2", "203.0.113.9, 198.51.100.1, 10.1.1.1", "198.51.100.1"),
        ("10.0.0.2", "192.0.2.99, 198.51.100.1", "198.51.100.1"),
        # Only proxies in the chain: the first one stands for the client.
        ("10.0.0.2", "10.9.9.9, 10.1.1.1", "10.9.9.9"),
        ("10.0.0.2", None, "10.0.0.2"),
        ("10.0.0.2", "not-an-address", "10.0.0.2"),
        (None, None, "unknown"),
        ("testclient", "192.0.2.1", "testclient"),
    ],
)
def test_client_address_is_read_only_from_trusted_proxies(
    peer: str | None, forwarded_for: str | None, expected: str
) -> None:
    connection = _client_connection(
        peer=peer, forwarded_for=forwarded_for, trusted_cidrs=("10.0.0.0/8",)
    )
    assert trusted_client_ip(connection) == expected
