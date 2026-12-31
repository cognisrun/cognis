from __future__ import annotations

from ipaddress import ip_network

import pytest

from cognis.core.federation.destinations import usable_federation_origin
from cognis.core.federation.identity import (
    FederatedHandle,
    InvalidIdentityError,
    canonicalize_origin,
    parse_address,
    parse_handle,
)


@pytest.mark.parametrize(
    ("value", "canonical"),
    [
        ("https://a.example.org", "https://a.example.org"),
        ("HTTPS://A.Example.ORG", "https://a.example.org"),
        ("https://a.example.org:443", "https://a.example.org"),
        ("https://a.example.org:8443", "https://a.example.org:8443"),
        # Punycode of "bücher" and "faß" from RFC 5891-era test vectors.
        ("https://b\u00fccher.example.org", "https://xn--bcher-kva.example.org"),
        ("https://XN--BCHER-KVA.example.org", "https://xn--bcher-kva.example.org"),
        ("https://fa\u00df.example.org", "https://xn--fa-hia.example.org"),
        # UTS 46 mapping: decomposed accent, full-width letters, ideographic full stop.
        ("https://bu\u0308cher.example.org", "https://xn--bcher-kva.example.org"),
        ("https://\uff41.example\u3002org", "https://a.example.org"),
        ("https://203.0.113.7:443", "https://203.0.113.7"),
        ("https://\uff12\uff10\uff13.0.113.7", "https://203.0.113.7"),
        ("https://[2001:DB8:0:0::1]", "https://[2001:db8::1]"),
        ("https://[2001:db8::1]:443", "https://[2001:db8::1]"),
        ("https://[2001:db8::1]:8443", "https://[2001:db8::1]:8443"),
    ],
)
def test_origin_has_one_canonical_form(value: str, canonical: str) -> None:
    assert canonicalize_origin(value) == canonical
    assert canonicalize_origin(canonical) == canonical


@pytest.mark.parametrize(
    "value",
    [
        "",
        "a.example.org",
        "https://",
        "http://a.example.org",
        "https:/a.example.org",
        "https:a.example.org",
        " https://a.example.org",
        "https://a.example.org ",
        "https://a.example.org\n",
        "https://a.example.org/",
        "https://a.example.org/path",
        "https://a.example.org?query",
        "https://a.example.org#fragment",
        "https://a.example.org\\@b.example.org",
        "https://user@a.example.org",
        "https://user:secret@a.example.org",
        "https://@a.example.org",
        "https://a.example.org.",
        "https://a.example.org\u3002",
        "https://a..example.org",
        "https://.a.example.org",
        "https://a.example.org:",
        "https://a.example.org:0",
        "https://a.example.org:0443",
        "https://a.example.org:65536",
        "https://a.example.org:+443",
        "https://a.example.org:443:443",
        "https://a.example.org:\u0664\u0664\u0663",
        "https://a_b.example.org",
        "https://-a.example.org",
        "https://a%2eexample.org",
        "https://*.example.org",
        # Characters that UTS 46 maps to URL delimiters.
        "https://a.example.org\uff0fb",
        "https://a\uff20b.example.org",
        "https://\u2100.example.org",
        # Names that resolvers read as IPv4 addresses.
        "https://127.1",
        "https://2130706433",
        "https://0x7f.0.0.1",
        "https://0177.0.0.1",
        "https://203.0.113.07",
        "https://203.0.113.256",
        "https://a.example.0x1",
        "https://2001:db8::1",
        "https://[2001:db8::1",
        "https://[2001:db8::1]x",
        "https://[2001:db8::1%25eth0]",
        "https://[2001:db8::1%eth0]",
        "https://[::ffff:203.0.113.7]",
        "https://[203.0.113.7]",
        "https://" + "a" * 64 + ".example.org",
        "https://" + "a." * 127 + "org",
        pytest.param("https://" + "a" * 100_000, id="overlong"),
        "https://\ud800.example.org",
    ],
)
def test_invalid_origins_are_refused(value: str) -> None:
    with pytest.raises(InvalidIdentityError):
        canonicalize_origin(value)


@pytest.mark.parametrize(
    ("address", "origin", "target"),
    [
        ("https://Agent.example.net", "https://agent.example.net", ""),
        ("https://agent.example.net:443/", "https://agent.example.net", "/"),
        ("https://agent.example.net/a/%2Fb?c=/d?e", "https://agent.example.net", "/a/%2Fb?c=/d?e"),
        ("https://[2001:DB8::1]:8443/x", "https://[2001:db8::1]:8443", "/x"),
    ],
)
def test_an_address_is_an_origin_and_a_target(address: str, origin: str, target: str) -> None:
    assert parse_address(address) == (origin, target)


@pytest.mark.parametrize(
    "address",
    [
        "http://agent.example.net/card",
        "https:/agent.example.net/card",
        "https://user:secret@agent.example.net/card",
        "https://agent.example.net/card#part",
        "https://agent.example.net?card",
        "https://agent.example.net/card?",
        "https://agent.example.net/a/../b",
        "https://agent.example.net/a/%2E%2e/b",
        "https://agent.example.net/a/.",
        "https://agent.example.net/a b",
        "https://agent.example.net/a%2",
        "https://agent.example.net/\u00e9",
        "https://agent.example.net/a\r\nX: y",
        "https://agent.example.net\\@evil.example.net/",
        pytest.param("https://agent.example.net/" + "a" * 3000, id="overlong"),
    ],
)
def test_addresses_that_could_mean_something_else_are_refused(address: str) -> None:
    with pytest.raises(InvalidIdentityError):
        parse_address(address)


@pytest.mark.parametrize(
    ("public_base_url", "origin"),
    [
        ("https://Cognis.example.org", "https://cognis.example.org"),
        ("https://192.31.196.10", "https://192.31.196.10"),
        ("https://cognis.example.org/app", None),
        ("http://localhost:8080", None),
        ("https://localhost", None),
        ("https://cognis.localhost:8443", None),
        ("https://127.0.0.1", None),
        ("https://10.0.0.5:8443", None),
        ("https://169.254.169.254", None),
        ("https://[::1]:8443", None),
        ("https://[fd12::5]", None),
        ("https://[::ffff:10.0.0.5]", None),
        ("", None),
    ],
)
def test_public_base_url_decides_whether_federation_is_possible(
    public_base_url: str, origin: str | None
) -> None:
    assert usable_federation_origin(public_base_url, {}) == origin


@pytest.mark.parametrize(
    ("public_base_url", "listed", "usable"),
    [
        ("https://localhost:8443", "localhost", True),
        ("https://10.0.0.5:8443", "10.0.0.5", True),
        ("https://[fd12::5]:8443", "[fd12::5]", True),
        ("https://10.0.0.6", "10.0.0.5", False),
        ("https://a.localhost", "localhost", False),
        ("http://localhost:8443", "localhost", False),
    ],
)
def test_a_local_origin_qualifies_only_when_the_operator_lists_its_host(
    public_base_url: str, listed: str, usable: bool
) -> None:
    listed_destinations = {listed: (ip_network("10.0.0.0/8"),)}
    origin = usable_federation_origin(public_base_url, listed_destinations)
    assert origin == (public_base_url if usable else None)


@pytest.mark.parametrize(
    ("value", "canonical"),
    [
        ("@alice@a.example.org", "@alice@a.example.org"),
        ("alice@a.example.org", "@alice@a.example.org"),
        ("@Alice@A.EXAMPLE.org:443", "@alice@a.example.org"),
        ("@a@a.example.org:8443", "@a@a.example.org:8443"),
        ("@a.b_c-1@b\u00fccher.example.org", "@a.b_c-1@xn--bcher-kva.example.org"),
        ("@alice@[2001:DB8::1]:8443", "@alice@[2001:db8::1]:8443"),
        ("@" + "a" * 32 + "@a.example.org", "@" + "a" * 32 + "@a.example.org"),
    ],
)
def test_handle_has_one_canonical_form(value: str, canonical: str) -> None:
    assert str(parse_handle(value)) == canonical


@pytest.mark.parametrize(
    "value",
    [
        "",
        "@",
        "alice",
        "@alice",
        "@@a.example.org",
        "@@alice@a.example.org",
        "@alice@",
        "@alice@bob@a.example.org",
        "@alice@a.example.org/x",
        "@alice@a.example.org.",
        "@.alice@a.example.org",
        "@alice.@a.example.org",
        "@al ice@a.example.org",
        "@" + "a" * 33 + "@a.example.org",
        # Lowercases to ASCII "karel" although it is another character.
        "@\u212aarel@a.example.org",
        pytest.param("@" + "a" * 100_000, id="overlong"),
    ],
)
def test_invalid_handles_are_refused(value: str) -> None:
    with pytest.raises(InvalidIdentityError):
        parse_handle(value)


@pytest.mark.parametrize(
    ("username", "host"),
    [("Alice", "a.example.org"), ("alice", "A.example.org"), ("alice", "a.example.org:443")],
)
def test_a_handle_cannot_hold_parts_that_would_compare_as_different(
    username: str, host: str
) -> None:
    with pytest.raises(InvalidIdentityError):
        FederatedHandle(username, host)
