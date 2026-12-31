"""Request tokens. Inbound tokens are built with PyJWT, not with the code under test."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from prometheus_client import REGISTRY

from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin, parse_handle
from cognis.core.federation.keys import FederationKeySet
from cognis.core.federation.local import LocalInstance
from cognis.core.federation.tokens import (
    FederationAuthError,
    InboundRequest,
    IssuerKey,
    KeyUnavailableError,
    RefusalReason,
    RequestSigner,
    RequestVerifier,
    VerifiedRequest,
)

SENDER = "https://a.example.org"
RECEIVER = "https://b.example.org"
OTHER = "https://c.example.org"
NOW = 1_800_000_000
PATH = "/federation/v1/documents/a%2Fb"
QUERY = "x=1&y=%20"
BODY = b'{"message": "hello"}'
# printf '{"message": "hello"}' | openssl dgst -sha256 -binary | basenc --base64url
BODY_HASH = "z49kS4DugQDbb5EPozUUvo4Kw9P1RUbekUs0wiBq1qk"
# SHA-256 of the empty string, from FIPS 180 test vectors.
EMPTY_HASH = "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"
TYPE = "cognis-federation+jwt"
HEADER = '{"typ": "cognis-federation+jwt", "alg": "ES256", "kid": "key-a"}'

SENDER_KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_KEY = ec.generate_private_key(ec.SECP256R1())


class Keys:
    """Key source with fixed keys per origin that records how it is used."""

    def __init__(self) -> None:
        self.known = {
            SENDER: {"key-a": SENDER_KEY.public_key()},
            OTHER: {"key-c": OTHER_KEY.public_key()},
        }
        self.lookups: list[tuple[str, str, str]] = []
        self.verified: list[str] = []

    async def resolve(self, origin: InstanceOrigin, kid: str, *, client_ip: str) -> IssuerKey:
        self.lookups.append((origin, kid, client_ip))
        key = self.known.get(origin, {}).get(kid)
        if key is None:
            raise KeyUnavailableError(RefusalReason.UNKNOWN_KEY)

        async def confirm() -> None:
            self.verified.append(f"{origin} {kid}")

        return IssuerKey(key, confirm)


class Body:
    """Request body in chunks that remembers how much was read."""

    def __init__(self, *chunks: bytes) -> None:
        self._chunks = chunks
        self.read = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            self.read += 1
            yield chunk


def claims(**overrides: Any) -> dict[str, Any]:
    return {
        "iss": SENDER,
        "aud": RECEIVER,
        "sub": "@alice@a.example.org",
        "iat": NOW,
        "exp": NOW + 60,
        "jti": "0123456789abcdef",
        "htm": "POST",
        "htu": f"{PATH}?{QUERY}",
        "bsh": BODY_HASH,
        **overrides,
    }


def without(name: str) -> dict[str, Any]:
    return {key: value for key, value in claims().items() if key != name}


def sign(
    members: dict[str, Any], *, key: ec.EllipticCurvePrivateKey = SENDER_KEY, kid: str = "key-a"
) -> str:
    return pyjwt.encode(members, key, algorithm="ES256", headers={"typ": TYPE, "kid": kid})


def b64(data: bytes | str) -> str:
    raw = data.encode() if isinstance(data, str) else data
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def raw_token(header: str, payload: str, *, algorithm: Any = None) -> str:
    """Sign arbitrary header and payload text with the sender's real key."""
    signing_input = f"{b64(header)}.{b64(payload)}"
    algorithm = algorithm or pyjwt.get_algorithm_by_name("ES256")
    return f"{signing_input}.{b64(algorithm.sign(signing_input.encode(), SENDER_KEY))}"


def inbound(token: str | None = None, **overrides: Any) -> InboundRequest:
    values: dict[str, Any] = {
        "method": "POST",
        "raw_path": PATH.encode(),
        "query_string": QUERY.encode(),
        "headers": [
            (b"content-length", str(len(BODY)).encode()),
            (b"authorization", f"Bearer {token or sign(claims())}".encode()),
        ],
        "client_ip": "203.0.113.9",
        "body": Body(BODY),
        **overrides,
    }
    return InboundRequest(**values)


async def everyone(origin: InstanceOrigin) -> bool:
    return True


class Receiver:
    def __init__(self, policy: Callable[[InstanceOrigin], Any] = everyone) -> None:
        self.keys = Keys()
        self.now = float(NOW)
        self.verifier = RequestVerifier(
            origin=canonicalize_origin(RECEIVER),
            is_active_toward=policy,
            keys=self.keys,
            clock=lambda: self.now,
        )

    async def verify(self, request: InboundRequest, **options: Any) -> VerifiedRequest:
        return await self.verifier.verify(request, **{"max_body_bytes": 1024, **options})

    async def refuse(self, request: InboundRequest, **options: Any) -> str:
        """Require a refusal without any detail, and return the counted reason."""
        before = outcomes()
        with pytest.raises(FederationAuthError) as caught:
            await self.verify(request, **options)
        error = caught.value
        assert (type(error), str(error), vars(error)) == (FederationAuthError, "Unauthorized", {})
        assert error.__cause__ is None
        assert error.__context__ is None
        assert not self.keys.verified
        [reason] = [name for name, count in outcomes().items() if count != before.get(name, 0)]
        return reason


def outcomes() -> dict[str, float]:
    return {
        sample.labels["outcome"]: sample.value
        for metric in REGISTRY.collect()
        if metric.name == "cognis_federation_inbound_requests"
        for sample in metric.samples
        if sample.name.endswith("_total")
    }


@pytest.fixture
def receiver() -> Receiver:
    return Receiver()


async def test_valid_request_is_verified(receiver: Receiver) -> None:
    verified = await receiver.verify(inbound())
    assert verified.issuer == SENDER
    assert str(verified.subject) == "@alice@a.example.org"
    assert verified.token_id == "0123456789abcdef"
    assert verified.body == BODY
    assert receiver.keys.lookups == [(SENDER, "key-a", "203.0.113.9")]
    assert receiver.keys.verified == [f"{SENDER} key-a"]


async def test_empty_body_without_query_is_verified(receiver: Receiver) -> None:
    token = sign(claims(htm="GET", htu="/federation/v1/profiles/bob", bsh=EMPTY_HASH))
    verified = await receiver.verify(
        inbound(
            token,
            method="GET",
            raw_path=b"/federation/v1/profiles/bob",
            query_string=b"",
            headers=[(b"Authorization", f"bearer {token}".encode())],
            body=Body(),
        )
    )
    assert verified.body == b""


async def test_non_canonical_spellings_of_the_same_identity_are_accepted(
    receiver: Receiver,
) -> None:
    token = sign(
        claims(
            iss="https://A.example.org:443",
            aud="https://B.EXAMPLE.org",
            sub="@Alice@A.example.org:443",
        )
    )
    verified = await receiver.verify(inbound(token))
    assert (verified.issuer, str(verified.subject)) == (SENDER, "@alice@a.example.org")


async def test_unknown_claims_and_headers_are_ignored(receiver: Receiver) -> None:
    headers = {"typ": TYPE, "kid": "key-a", "x": 1}
    token = pyjwt.encode(claims(extra=1), SENDER_KEY, algorithm="ES256", headers=headers)
    await receiver.verify(inbound(token))


# --- Issuer and policy ---


@pytest.mark.parametrize(
    ("kid", "reason"), [("key-c", "unknown_key"), ("key-a", "invalid_signature")]
)
async def test_another_instances_key_cannot_sign_for_a_forged_issuer(
    receiver: Receiver, kid: str, reason: str
) -> None:
    forged = sign(claims(), key=OTHER_KEY, kid=kid)
    assert await receiver.refuse(inbound(forged)) == reason
    # The key was looked up only among the keys of the claimed issuer.
    assert receiver.keys.lookups == [(SENDER, kid, "203.0.113.9")]


async def test_inactive_policy_refuses_before_any_key_lookup() -> None:
    asked = []

    async def nobody(origin: InstanceOrigin) -> bool:
        asked.append(origin)
        return False

    receiver = Receiver(nobody)
    body = Body(BODY)
    token = sign(claims(iss="https://A.example.org:443"))
    assert await receiver.refuse(inbound(token, body=body)) == "issuer_not_allowed"
    assert asked == [SENDER]
    assert receiver.keys.lookups == []
    assert body.read == 0


async def test_own_origin_as_issuer_is_refused_before_any_key_lookup(receiver: Receiver) -> None:
    token = sign(claims(iss=RECEIVER, sub="@bob@b.example.org"))
    assert await receiver.refuse(inbound(token)) == "issuer_not_allowed"
    assert receiver.keys.lookups == []


@pytest.mark.parametrize(
    "issuer", ["", "a.example.org", "http://a.example.org", "https://a.example.org/x"]
)
async def test_invalid_issuer_is_refused(receiver: Receiver, issuer: str) -> None:
    assert await receiver.refuse(inbound(sign(claims(iss=issuer)))) == "invalid_issuer"
    assert receiver.keys.lookups == []


# --- Signature and token form ---


async def test_changed_claims_break_the_signature(receiver: Receiver) -> None:
    header, _, signature = sign(claims()).split(".")
    payload = b64(json.dumps(claims(sub="@bob@a.example.org")))
    assert await receiver.refuse(inbound(f"{header}.{payload}.{signature}")) == "invalid_signature"


async def test_algorithm_none_is_refused(receiver: Receiver) -> None:
    unsigned = pyjwt.encode(claims(), None, algorithm="none", headers={"typ": TYPE, "kid": "key-a"})
    assert unsigned.endswith(".")
    assert await receiver.refuse(inbound(unsigned)) == "unsupported_algorithm"


async def test_public_key_as_hmac_secret_is_refused(receiver: Receiver) -> None:
    secret = SENDER_KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    signatures = {}
    for algorithm in ("HS256", "ES256"):
        header = json.dumps({"typ": TYPE, "alg": algorithm, "kid": "key-a"})
        signing_input = f"{b64(header)}.{b64(json.dumps(claims()))}"
        mac = hmac.digest(secret, signing_input.encode(), hashlib.sha256)
        signatures[algorithm] = f"{signing_input}.{b64(mac)}"
    assert await receiver.refuse(inbound(signatures["HS256"])) == "unsupported_algorithm"
    assert await receiver.refuse(inbound(signatures["ES256"])) == "invalid_signature"


@pytest.mark.parametrize("algorithm", ["es256", "ES384", "ES256K", "RS256", "", None, ["ES256"]])
async def test_other_algorithm_names_are_refused(receiver: Receiver, algorithm: Any) -> None:
    header = json.dumps({"typ": TYPE, "alg": algorithm, "kid": "key-a"})
    token = raw_token(header, json.dumps(claims()))
    assert await receiver.refuse(inbound(token)) == "unsupported_algorithm"


@pytest.mark.parametrize(
    "header",
    [
        {"alg": "ES256"},
        {"alg": "ES256", "kid": 1},
        {"alg": "ES256", "kid": ""},
        {"alg": "ES256", "kid": "key a"},
        {"alg": "ES256", "kid": "key-a\n"},
        {"alg": "ES256", "kid": "k" * 65},
        {"alg": "ES256", "kid": "key-a", "crit": ["exp"]},
    ],
)
async def test_unusable_token_headers_are_refused(
    receiver: Receiver, header: dict[str, Any]
) -> None:
    token = raw_token(json.dumps({"typ": TYPE, **header}), json.dumps(claims()))
    assert await receiver.refuse(inbound(token)) == "malformed_token"
    assert receiver.keys.lookups == []


@pytest.mark.parametrize("kind", [{}, {"typ": "JWT"}, {"typ": "at+jwt"}, {"typ": [TYPE]}])
async def test_other_tokens_of_the_same_key_are_not_request_tokens(
    receiver: Receiver, kind: dict[str, Any]
) -> None:
    token = raw_token(json.dumps({"alg": "ES256", "kid": "key-a", **kind}), json.dumps(claims()))
    assert await receiver.refuse(inbound(token)) == "wrong_token_type"
    assert receiver.keys.lookups == []


@pytest.mark.parametrize(
    ("header", "payload"),
    [
        ('{"alg": "ES256", ' + HEADER[1:], json.dumps(claims())),
        (
            HEADER,
            json.dumps(claims())[:-1] + ', "sub": "@bob@a.example.org"}',
        ),
        (HEADER, json.dumps([claims()])),
        (HEADER, '{"exp": Infinity}'),
        (HEADER, "[" * 5_000),
        ("[]", json.dumps(claims())),
    ],
)
async def test_ambiguous_token_json_is_refused(
    receiver: Receiver, header: str, payload: str
) -> None:
    assert await receiver.refuse(inbound(raw_token(header, payload))) == "malformed_token"


@pytest.mark.parametrize(
    "change",
    [
        lambda token: "",
        lambda token: "x",
        lambda token: token.rpartition(".")[0],
        lambda token: token + ".x",
        lambda token: token + "=",
        lambda token: token + " ",
        lambda token: " " + token,
        lambda token: token.replace(".", "=.", 1),
        lambda token: token.replace(".", "\n.", 1),
        # The same signature bytes in a second spelling (unused trailing bits set).
        lambda token: token[:-1] + chr(ord(token[-1]) + 1),
    ],
)
async def test_token_must_be_one_canonical_compact_jws(
    receiver: Receiver, change: Callable[[str], str]
) -> None:
    value = change(sign(claims()))
    headers = [(b"authorization", b"Bearer " + value.encode())]
    assert await receiver.refuse(inbound(headers=headers)) == "malformed_token"


# --- Claims ---


@pytest.mark.parametrize("name", list(claims()))
async def test_every_claim_is_required(receiver: Receiver, name: str) -> None:
    assert await receiver.refuse(inbound(sign(without(name)))) == "malformed_token"


@pytest.mark.parametrize(
    "changed",
    [
        {"aud": [RECEIVER]},
        {"sub": None},
        {"exp": str(NOW + 60)},
        {"exp": NOW + 60.0},
        {"iat": True},
        {"jti": ""},
        {"jti": "short"},
        {"jti": "0123456789abcdef\n"},
        {"jti": "a" * 65},
        {"htu": "/caf\u00e9"},
        {"bsh": None},
    ],
)
async def test_claims_of_another_type_are_refused(
    receiver: Receiver, changed: dict[str, Any]
) -> None:
    token = raw_token(HEADER, json.dumps(claims(**changed)))
    assert await receiver.refuse(inbound(token)) == "malformed_token"


@pytest.mark.parametrize("audience", [OTHER, SENDER, "https://b.example.org:8443", "b", "*", ""])
async def test_wrong_audience_is_refused(receiver: Receiver, audience: str) -> None:
    assert await receiver.refuse(inbound(sign(claims(aud=audience)))) == "wrong_audience"


@pytest.mark.parametrize(
    ("issued", "expires", "outcome"),
    [
        # 30 seconds of clock skew either way; 60 seconds between iat and exp.
        (30, 90, None),
        (31, 91, "not_yet_valid"),
        (3600, 3660, "not_yet_valid"),
        (-89, -29, None),
        (-90, -30, "expired"),
        (-3600, -3540, "expired"),
        (0, 60, None),
        (0, 61, "invalid_lifetime"),
        (0, 3600, "invalid_lifetime"),
        (-3600, 60, "invalid_lifetime"),
        (0, 0, "invalid_lifetime"),
        (10, 0, "invalid_lifetime"),
    ],
)
async def test_validity_window(
    receiver: Receiver, issued: int, expires: int, outcome: str | None
) -> None:
    request = inbound(sign(claims(iat=NOW + issued, exp=NOW + expires)))
    if outcome is None:
        await receiver.verify(request)
    else:
        assert await receiver.refuse(request) == outcome


async def test_the_same_token_expires_as_the_clock_advances(receiver: Receiver) -> None:
    token = sign(claims())
    receiver.now = NOW + 89.9
    await receiver.verify(inbound(token))
    receiver.now = NOW + 90
    receiver.keys.verified.clear()
    assert await receiver.refuse(inbound(token)) == "expired"


# --- Request binding ---


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "post"])
async def test_altered_method_is_refused(receiver: Receiver, method: str) -> None:
    assert await receiver.refuse(inbound(method=method)) == "method_mismatch"


@pytest.mark.parametrize(
    "raw_path",
    [
        b"/federation/v1/documents/a/b",
        b"/federation/v1/documents/a%2fb",
        b"/federation/v1/documents/A%2Fb",
        b"/federation/v1/documents/%61%2Fb",
        b"/federation/v1/documents/a%252Fb",
        b"/federation/v1/documents/a%2Fb/",
        b"/federation/v1//documents/a%2Fb",
        b"/federation/v1/x/../documents/a%2Fb",
        b"/federation/v1/documents/a%2Fb%3Fx=1&y=%20",
        b"/a2a/v1/documents/a%2Fb",
        b"/federation/v1/documents/a%2Fb\xff",
        b"",
    ],
)
async def test_altered_path_is_refused(receiver: Receiver, raw_path: bytes) -> None:
    assert await receiver.refuse(inbound(raw_path=raw_path)) == "target_mismatch"


@pytest.mark.parametrize(
    "query", [b"", b"x=1", b"x=2&y=%20", b"y=%20&x=1", b"x=1&y=+", b"x=1&y=%20&", b"x=1&y=%20&z"]
)
async def test_altered_query_is_refused(receiver: Receiver, query: bytes) -> None:
    assert await receiver.refuse(inbound(query_string=query)) == "target_mismatch"


@pytest.mark.parametrize("body", [b"", BODY + b" ", BODY[:-1], b'{"message": "hullo"}'])
async def test_altered_body_is_refused(receiver: Receiver, body: bytes) -> None:
    headers = [(b"authorization", f"Bearer {sign(claims())}".encode())]
    request = inbound(body=Body(body), headers=headers)
    assert await receiver.refuse(request) == "body_mismatch"


async def test_body_is_joined_from_chunks_up_to_the_cap(receiver: Receiver) -> None:
    headers = [(b"authorization", f"Bearer {sign(claims())}".encode())]
    request = inbound(body=Body(BODY[:5], b"", BODY[5:]), headers=headers)
    verified = await receiver.verify(request, max_body_bytes=len(BODY))
    assert verified.body == BODY


async def test_declared_body_over_the_cap_is_refused_first() -> None:
    async def unexpected(origin: InstanceOrigin) -> bool:
        raise AssertionError("policy was asked")

    receiver = Receiver(unexpected)
    body = Body(BODY)
    request = inbound(body=body)
    assert await receiver.refuse(request, max_body_bytes=len(BODY) - 1) == "body_too_large"
    assert body.read == 0


async def test_undeclared_body_stops_being_read_at_the_cap(receiver: Receiver) -> None:
    headers = [(b"authorization", f"Bearer {sign(claims())}".encode())]
    body = Body(*[b"x" * 400] * 100)
    assert await receiver.refuse(inbound(body=body, headers=headers)) == "body_too_large"
    assert body.read == 3


async def test_body_of_an_unproven_sender_is_not_read(receiver: Receiver) -> None:
    body = Body(BODY)
    token = sign(claims(), key=OTHER_KEY)
    assert await receiver.refuse(inbound(token, body=body)) == "invalid_signature"
    assert body.read == 0


# --- HTTP headers ---


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [(b"authorization", b"")],
        [(b"authorization", b"Basic dXNlcjpwYXNz")],
        [(b"authorization", b"Bearer")] * 2,
        [(b"authorization", b"Bearer \xff")],
        [(b"authorization", b"Bearer " + b"a" * 8186)],
        [(b"content-length", b"-1")],
        [(b"content-length", b"1_0")],
        [(b"content-length", b"9" * 5000)],
        [(b"content-length", b"20"), (b"content-length", b"20")],
    ],
)
async def test_missing_duplicate_or_oversized_headers_are_refused(
    receiver: Receiver, headers: list[tuple[bytes, bytes]]
) -> None:
    if headers and headers[0][0] == b"content-length":
        headers = [*headers, (b"authorization", f"Bearer {sign(claims())}".encode())]
    assert await receiver.refuse(inbound(headers=headers)) == "malformed_request"
    assert receiver.keys.lookups == []


async def test_a_second_authorization_header_is_refused_even_when_one_is_valid(
    receiver: Receiver,
) -> None:
    valid = f"Bearer {sign(claims())}".encode()
    for second in (valid, b"Bearer x", b"Basic x"):
        headers = [(b"authorization", valid), (b"Authorization", second)]
        assert await receiver.refuse(inbound(headers=headers)) == "malformed_request"


# --- Subject ---


@pytest.mark.parametrize(
    ("subject", "reason"),
    [
        ("@alice@c.example.org", "foreign_subject"),
        ("@alice@b.example.org", "foreign_subject"),
        ("@alice@example.org", "foreign_subject"),
        ("@alice@x.a.example.org", "foreign_subject"),
        ("@alice@a.example.org:8443", "foreign_subject"),
        ("alice@a.example.org", "invalid_subject"),
        ("@alice", "invalid_subject"),
        ("@alice@a.example.org@c.example.org", "invalid_subject"),
        ("@.@a.example.org", "invalid_subject"),
        ("", "invalid_subject"),
        ("Instance", "invalid_subject"),
        ("instance", "instance_subject_not_allowed"),
    ],
)
async def test_subject_must_be_a_person_of_the_issuer(
    receiver: Receiver, subject: str, reason: str
) -> None:
    assert await receiver.refuse(inbound(sign(claims(sub=subject)))) == reason


async def test_instance_subject_is_accepted_only_where_allowed(receiver: Receiver) -> None:
    request = inbound(sign(claims(sub="instance")))
    verified = await receiver.verify(request, allow_instance_subject=True)
    assert verified.subject == "instance"


async def test_subject_on_an_issuer_with_a_port_needs_the_port(receiver: Receiver) -> None:
    issuer = "https://a.example.org:8443"
    receiver.keys.known[issuer] = {"key-a": SENDER_KEY.public_key()}
    without_port = sign(claims(iss=issuer))
    assert await receiver.refuse(inbound(without_port)) == "foreign_subject"
    with_port = sign(claims(iss=issuer, sub="@alice@a.example.org:8443"))
    assert (await receiver.verify(inbound(with_port))).issuer == issuer


# --- Infrastructure failures are not refusals ---


async def test_policy_failure_is_visible_and_grants_nothing() -> None:
    async def broken(origin: InstanceOrigin) -> bool:
        raise ConnectionError("settings are unavailable")

    receiver = Receiver(broken)
    with pytest.raises(ConnectionError):
        await receiver.verify(inbound())
    assert receiver.keys.lookups == []


# --- Signer ---


@pytest.fixture
def local() -> LocalInstance:
    return LocalInstance(canonicalize_origin(SENDER), FederationKeySet.generate())


def test_signer_writes_the_specified_token(local: LocalInstance) -> None:
    signer = RequestSigner(local, clock=lambda: NOW + 0.9)
    tokens = [
        signer.sign(
            audience=canonicalize_origin(RECEIVER),
            subject=parse_handle("@alice@a.example.org"),
            method="POST",
            target=f"{PATH}?{QUERY}",
            body=BODY,
        )
        for _ in range(2)
    ]
    decoded = [
        pyjwt.decode_complete(
            token,
            local.key_set.active_private_key.public_key(),
            algorithms=["ES256"],
            audience=RECEIVER,
            options={"verify_exp": False, "verify_iat": False},
        )
        for token in tokens
    ]
    header = decoded[0]["header"]
    assert header == {"typ": TYPE, "alg": "ES256", "kid": local.key_set.active_kid}
    first, second = (token["payload"] for token in decoded)
    token_ids = {first.pop("jti"), second.pop("jti")}
    assert len(token_ids) == 2
    assert first == second == without("jti")


async def test_signed_requests_verify(local: LocalInstance, receiver: Receiver) -> None:
    key_set = local.key_set
    receiver.keys.known[SENDER] = {key_set.active_kid: key_set.active_private_key.public_key()}
    signer = RequestSigner(local, clock=lambda: NOW)
    for subject in (parse_handle("@alice@a.example.org"), "instance"):
        token = signer.sign(
            audience=canonicalize_origin(RECEIVER),
            subject=subject,
            method="POST",
            target=f"{PATH}?{QUERY}",
            body=BODY,
        )
        verified = await receiver.verify(inbound(token), allow_instance_subject=True)
        assert verified.subject == subject


@pytest.mark.parametrize(
    "changed",
    [
        {"subject": parse_handle("@alice@c.example.org")},
        {"audience": canonicalize_origin(SENDER)},
        {"target": "federation/v1"},
        {"target": "/a b"},
        {"target": "/a#b"},
        {"target": '/a"b'},
        {"target": "/a\\b"},
        {"target": "/caf\u00e9"},
        {"target": "/a\r\nX: y"},
        # An ASGI receiver sees "/a" here and could not verify the token.
        {"target": "/a?"},
        {"target": "/" + "a" * 4096},
    ],
)
def test_signer_refuses_requests_no_receiver_can_verify(
    local: LocalInstance, changed: dict[str, Any]
) -> None:
    values: dict[str, Any] = {
        "audience": canonicalize_origin(RECEIVER),
        "subject": "instance",
        "method": "GET",
        "target": "/a",
        "body": b"",
        **changed,
    }
    with pytest.raises(ValueError):
        RequestSigner(local).sign(**values)


async def test_the_longest_signable_request_fits_the_authorization_limit(
    local: LocalInstance, receiver: Receiver
) -> None:
    label = "a" * 61
    host = f"{label}.{label}.{label}.{'a' * 55}.example.org"
    assert len(host) == 253
    sender = LocalInstance(canonicalize_origin(f"https://{host}:65535"), local.key_set)
    key_set = local.key_set
    public_key = key_set.active_private_key.public_key()
    receiver.keys.known[sender.origin] = {key_set.active_kid: public_key}
    target = "/" + "~" * 4095
    token = RequestSigner(sender, clock=lambda: NOW).sign(
        audience=canonicalize_origin(RECEIVER),
        subject=parse_handle(f"@{'a' * 32}@{host}:65535"),
        method="GET",
        target=target,
        body=b"",
    )
    request = inbound(
        method="GET",
        raw_path=target.encode(),
        query_string=b"",
        headers=[(b"authorization", f"Bearer {token}".encode())],
        body=Body(),
    )
    assert (await receiver.verify(request)).issuer == sender.origin
