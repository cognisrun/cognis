from __future__ import annotations

import json
from typing import Any

import pytest

from cognis.core.federation.discovery import (
    InvalidDiscoveryDocumentError,
    build_discovery_document,
    parse_discovery_document,
)
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.federation.keys import FederationKeySet

ORIGIN = canonicalize_origin("https://a.example.org")
# The public half of the P-256 example key in RFC 7517 appendix A.2.
JWK = {
    "kty": "EC",
    "crv": "P-256",
    "x": "MKBCTNIcKUSDii11ySs3526iDZ8AiTo7Tu6KPAqv7D4",
    "y": "4Etl6SRW2YiLUrN5vfvVHuhp7x8PxltmWWlbbM4IFyM",
    "kid": "f1-one",
    "use": "sig",
    "alg": "ES256",
}


def document(**overrides: Any) -> dict[str, Any]:
    return {
        "origin": "https://a.example.org",
        "software": {"name": "cognis", "version": "2026.12.4"},
        "federation_api_versions": [1],
        "a2a_protocol_versions": ["1.0"],
        "keys": [JWK],
        "endpoints": {"federation": "/federation/v1", "a2a": "/a2a/v1"},
        **overrides,
    }


def parse(content: Any) -> Any:
    return parse_discovery_document(json.dumps(content).encode(), fetched_from=ORIGIN)


def test_built_document_has_the_specified_members_and_all_keys() -> None:
    key_set = FederationKeySet.from_json(
        json.dumps(
            {
                "active_kid": "f1-one",
                "keys": [{**JWK, "d": "870MB6gfuTJ4HtUnUvYMyJpr5eUZNP4Bk43bVdj3eAE"}],
            }
        ).encode()
    )
    built = build_discovery_document(origin=ORIGIN, key_set=key_set, software_version="2026.12.4")
    assert json.loads(built.model_dump_json()) == document()
    assert parse(document()) == built


def test_a_newer_instance_may_add_members_versions_and_key_types() -> None:
    parsed = parse(
        document(
            federation_api_versions=[2, 3],
            extra={"new": True},
            endpoints={"federation": "/federation/v2", "a2a": "/a2a/v1", "new": 1},
            keys=[{"kty": "OKP", "crv": "Ed25519", "x": "AA", "kid": "f2-new"}, JWK],
        )
    )
    assert parsed.federation_api_versions == [2, 3]
    assert parsed.verification_key("f1-one") is not None
    assert parsed.verification_key("f2-new") is None


def test_origin_is_compared_in_canonical_form() -> None:
    assert parse(document(origin="https://A.example.org:443")).origin == "https://a.example.org"


@pytest.mark.parametrize(
    "content",
    [
        [],
        {},
        document(origin="https://b.example.org"),
        document(origin="https://a.example.org:8443"),
        document(origin="http://a.example.org"),
        document(origin="https://a.example.org/"),
        document(origin=None),
        document(origin=["https://a.example.org"]),
        document(software="cognis"),
        document(software={"name": "cognis", "version": "1" * 65}),
        document(federation_api_versions=[]),
        document(federation_api_versions=["1"]),
        document(federation_api_versions=[True]),
        document(federation_api_versions=[0]),
        document(federation_api_versions=list(range(1, 18))),
        document(a2a_protocol_versions="1.0"),
        document(endpoints={"federation": "https://b.example.org/x", "a2a": "/a2a/v1"}),
        document(endpoints={"federation": "//b.example.org", "a2a": "/a2a/v1"}),
        document(endpoints={"federation": "/a/../b", "a2a": "/a2a/v1"}),
        document(endpoints={"federation": "/federation/v1"}),
        document(keys=[]),
        document(keys={}),
        document(keys=["f1-one"]),
        document(keys=[JWK, JWK]),
        document(keys=[{**JWK, "kid": f"f1-{number}"} for number in range(9)]),
        document(keys=[{"kty": "OKP", "crv": "Ed25519", "x": "AA", "kid": "f1-one"}]),
        document(keys=[{**JWK, "crv": "P-384"}]),
        document(keys=[{**JWK, "use": "enc"}]),
        document(keys=[{name: value for name, value in JWK.items() if name != "crv"}]),
        document(keys=[{**JWK, "kid": "f1 one"}]),
        document(keys=[{**JWK, "kid": 1}]),
        # Not on the curve, not 32 bytes, padded, and a published private key.
        document(keys=[{**JWK, "y": JWK["x"]}]),
        document(keys=[{**JWK, "x": "AA"}]),
        document(keys=[{**JWK, "x": JWK["x"] + "="}]),
        # The same 32 bytes in a second spelling (unused trailing bits set).
        document(keys=[{**JWK, "x": JWK["x"][:-1] + "5"}]),
        document(keys=[{**JWK, "d": "870MB6gfuTJ4HtUnUvYMyJpr5eUZNP4Bk43bVdj3eAE"}]),
    ],
)
def test_malformed_or_foreign_documents_are_refused(content: Any) -> None:
    with pytest.raises(InvalidDiscoveryDocumentError):
        parse(content)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"<html>",
        b"\xff\xfe",
        json.dumps(document()).encode("utf-16"),
        b'{"origin": "https://b.example.org", ' + json.dumps(document()).encode()[1:],
        json.dumps(document()).encode() + b" " * 65536,
        b'{"a":' + b"[" * 60_000,
    ],
    ids=["empty", "html", "not utf-8", "utf-16", "repeated member", "too large", "too deep"],
)
def test_ambiguous_or_hostile_json_is_refused(data: bytes) -> None:
    with pytest.raises(InvalidDiscoveryDocumentError):
        parse_discovery_document(data, fetched_from=ORIGIN)
