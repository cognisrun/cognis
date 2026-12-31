from __future__ import annotations

import base64
import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from cognis.bootstrap import bootstrap_runtime, ensure_jwt_keypair, ensure_secrets_key
from cognis.config import CognisConfig, load_config
from cognis.core.federation.keys import FederationKeySet, InvalidKeySetError
from cognis.core.federation.local import FederationUnavailableError, load_local_instance
from cognis.security import create_password_hasher

# RFC 7517 appendix A.2: an example P-256 key pair.
RFC_KEY = {
    "kty": "EC",
    "crv": "P-256",
    "x": "MKBCTNIcKUSDii11ySs3526iDZ8AiTo7Tu6KPAqv7D4",
    "y": "4Etl6SRW2YiLUrN5vfvVHuhp7x8PxltmWWlbbM4IFyM",
    "d": "870MB6gfuTJ4HtUnUvYMyJpr5eUZNP4Bk43bVdj3eAE",
    "use": "sig",
    "alg": "ES256",
    "kid": "k1",
}


def key_file(**overrides: Any) -> dict[str, Any]:
    return {"active_kid": "k1", "keys": [RFC_KEY], **overrides}


def parse(content: Any) -> FederationKeySet:
    return FederationKeySet.from_json(json.dumps(content).encode())


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CognisConfig:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("COGNIS_PUBLIC_BASE_URL", "https://a.example.org")
    monkeypatch.delenv("COGNIS_REQUIRE_EXTERNAL_CRYPTO", raising=False)
    return load_config()


async def start(config: CognisConfig) -> None:
    _, engine, _, _ = await bootstrap_runtime(config, create_password_hasher())
    await engine.dispose()


def unavailable_reason(config: CognisConfig) -> str:
    with pytest.raises(FederationUnavailableError) as caught:
        load_local_instance(config)
    return caught.value.reason.value


async def test_startup_generates_a_private_key_set_once(config: CognisConfig) -> None:
    await start(config)
    path = config.data_dir / "keys" / "federation.json"
    content = path.read_bytes()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    names = {"private.pem", "public.pem", "federation.json"}
    assert {entry.name for entry in path.parent.iterdir()} == names

    local = load_local_instance(config)
    assert local.origin == "https://a.example.org"
    [published] = local.key_set.public_jwks()
    assert published.kid == local.key_set.active_kid
    assert published.kid.startswith("f1-")
    # A dedicated key: the user-auth JWT key must not be reused.
    jwt_key = config.jwt_public_key_path.read_text()
    assert base64.urlsafe_b64decode(published.x + "=") not in base64.b64decode(
        "".join(jwt_key.splitlines()[1:-1])
    )

    await start(config)
    assert path.read_bytes() == content


async def test_upgrade_with_external_crypto_and_no_key_leaves_federation_inactive(
    monkeypatch: pytest.MonkeyPatch, config: CognisConfig
) -> None:
    ensure_jwt_keypair(config)
    ensure_secrets_key(config)
    monkeypatch.setenv("COGNIS_REQUIRE_EXTERNAL_CRYPTO", "true")
    upgraded = load_config()

    await start(upgraded)

    assert not upgraded.federation_keys_path.exists()
    assert unavailable_reason(upgraded) == "federation_key_missing"


async def test_a_key_set_created_meanwhile_is_kept(
    monkeypatch: pytest.MonkeyPatch, config: CognisConfig
) -> None:
    path = config.federation_keys_path
    generate = FederationKeySet.generate
    first = generate()

    def another_controller_is_faster() -> FederationKeySet:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(first.to_json())
        return generate()

    monkeypatch.setattr(FederationKeySet, "generate", another_controller_is_faster)
    await start(config)
    assert load_local_instance(config).key_set.active_kid == first.active_kid
    assert [entry.name for entry in path.parent.iterdir() if "federation" in entry.name] == [
        "federation.json"
    ]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
async def test_read_only_key_directory_does_not_stop_startup(config: CognisConfig) -> None:
    ensure_jwt_keypair(config)
    ensure_secrets_key(config)
    key_directory = config.federation_keys_path.parent
    key_directory.chmod(0o500)
    try:
        await start(config)
        assert unavailable_reason(config) == "federation_key_missing"
    finally:
        key_directory.chmod(0o700)


async def test_malformed_key_file_is_reported_and_kept(
    config: CognisConfig, caplog: pytest.LogCaptureFixture
) -> None:
    path = config.federation_keys_path
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(key_file(active_kid="other")))
    content = path.read_bytes()

    await start(config)

    assert unavailable_reason(config) == "federation_key_invalid"
    assert path.read_bytes() == content
    [record] = [r for r in caplog.records if r.levelname == "ERROR" and "key set" in r.message]
    assert RFC_KEY["d"] not in repr(vars(record))


@pytest.mark.parametrize("make_unusable", ["empty", "directory"])
def test_present_but_unusable_key_file_is_not_missing(
    config: CognisConfig, make_unusable: str
) -> None:
    path = config.federation_keys_path
    path.parent.mkdir(parents=True)
    if make_unusable == "empty":
        path.touch()
    else:
        path.mkdir()
    assert unavailable_reason(config) == "federation_key_invalid"


def test_missing_public_origin_is_reported(
    monkeypatch: pytest.MonkeyPatch, config: CognisConfig
) -> None:
    for value in ("http://a.example.org", "https://localhost:8443"):
        monkeypatch.setenv("COGNIS_PUBLIC_BASE_URL", value)
        assert unavailable_reason(load_config()) == "no_public_https_origin"


def test_key_set_reads_the_rfc_example_and_signs_with_the_active_key() -> None:
    second = json.loads(FederationKeySet.generate().to_json())["keys"][0] | {"kid": "k2"}
    key_set = parse(key_file(active_kid="k1", keys=[second, RFC_KEY]))

    assert [jwk.kid for jwk in key_set.public_jwks()] == ["k2", "k1"]
    x = int.from_bytes(base64.urlsafe_b64decode(RFC_KEY["x"] + "="))
    y = int.from_bytes(base64.urlsafe_b64decode(RFC_KEY["y"] + "="))
    public = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
    signature = key_set.active_private_key.sign(b"data", ec.ECDSA(hashes.SHA256()))
    public.verify(signature, b"data", ec.ECDSA(hashes.SHA256()))


def test_published_keys_hold_no_private_part() -> None:
    published = [jwk.model_dump() for jwk in parse(key_file()).public_jwks()]
    assert published == [{name: value for name, value in RFC_KEY.items() if name != "d"}]


def test_key_set_file_round_trip() -> None:
    generated = FederationKeySet.generate()
    restored = FederationKeySet.from_json(generated.to_json())
    assert restored.active_kid == generated.active_kid
    assert restored.public_jwks() == generated.public_jwks()


@pytest.mark.parametrize(
    "content",
    [
        [],
        {},
        {"active_kid": "k1"},
        {"keys": [RFC_KEY]},
        key_file(keys=[]),
        key_file(keys=[RFC_KEY, RFC_KEY]),
        key_file(keys=[{**RFC_KEY, "kid": f"k{number}"} for number in range(9)]),
        key_file(active_kid="k2"),
        key_file(comment="typo"),
        key_file(rotation="soon"),
        key_file(rotation={"old_kid": "k1", "step_at": 1}),
        key_file(rotation={"old_kid": "k1", "new_kid": "k2", "step_at": "1"}),
        key_file(rotation={"old_kid": "k1", "new_kid": "k2", "step_at": 1, RFC_KEY["d"]: 1}),
        key_file(**{RFC_KEY["d"]: 1}),
        key_file(keys=[{**RFC_KEY, RFC_KEY["d"]: 1}]),
        key_file(keys=[{**RFC_KEY, "kty": "RSA"}]),
        key_file(keys=[{**RFC_KEY, "crv": "P-384"}]),
        key_file(keys=[{**RFC_KEY, "alg": "HS256"}]),
        key_file(keys=[{**RFC_KEY, "use": "enc"}]),
        key_file(keys=[{**RFC_KEY, "kid": "a b"}]),
        key_file(keys=[{name: value for name, value in RFC_KEY.items() if name != "d"}]),
        # The private part of another key, and values that are no P-256 scalar.
        key_file(keys=[{**RFC_KEY, "d": "A" * 42 + "E"}]),
        key_file(keys=[{**RFC_KEY, "d": "A" * 43}]),
        key_file(keys=[{**RFC_KEY, "d": "_" * 42 + "8"}]),
        key_file(keys=[{**RFC_KEY, "d": RFC_KEY["d"] + "="}]),
        key_file(keys=[{**RFC_KEY, "y": RFC_KEY["x"]}]),
    ],
)
def test_malformed_key_sets_are_refused_without_quoting_key_material(content: Any) -> None:
    with pytest.raises(InvalidKeySetError) as caught:
        parse(content)
    assert RFC_KEY["d"] not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    "data",
    [b"", b"not json", b"\xff", b"[" * 100_000, b'{"active_kid": "k1", "active_kid": "k1"}'],
    ids=["empty", "not json", "not utf-8", "too deep", "repeated member"],
)
def test_files_that_are_not_one_json_object_are_refused(data: bytes) -> None:
    with pytest.raises(InvalidKeySetError):
        FederationKeySet.from_json(data)
