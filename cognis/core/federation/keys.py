"""Federation signing keys: the ES256 key set and its JWK form (spec section 6.2).

The key set is separate from the user-auth JWT key. It is a JSON file::

    {"active_kid": "f1-...", "keys": [{"kty": "EC", "crv": "P-256", "kid": "f1-...",
      "use": "sig", "alg": "ES256", "x": "...", "y": "...", "d": "..."}]}

New keys go to the end of ``keys``. While Cognis rotates its key, the file also says
which keys are concerned and when the last step was::

    "rotation": {"old_kid": "f1-...", "new_kid": "f1-...", "step_at": 1800000000}
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal, Self

from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from cognis import json_codec as json
from cognis.core.federation.wire import decode_base64url, encode_base64url, load_json_object

# Receivers refuse a discovery document with more keys than this.
MAX_KEYS = 8

_COORDINATE_BYTES = 32

KEY_ID_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
KeyId = Annotated[str, Field(pattern=KEY_ID_PATTERN)]


class InvalidKeySetError(ValueError):
    """The key set file exists but cannot be used. The message holds no key material."""


class PublicJwk(BaseModel):
    """One ES256 public key as published in discovery."""

    model_config = ConfigDict(strict=True, frozen=True, extra="ignore", hide_input_in_errors=True)

    kty: Literal["EC"]
    crv: Literal["P-256"]
    x: str
    y: str
    kid: KeyId
    use: Literal["sig"]
    alg: Literal["ES256"]

    @model_validator(mode="after")
    def _is_on_curve(self) -> Self:
        self.public_key()
        return self

    @classmethod
    def from_public_key(cls, kid: str, key: ec.EllipticCurvePublicKey) -> Self:
        """Describe a P-256 public key."""
        numbers = key.public_numbers()
        return cls(
            kty="EC",
            crv="P-256",
            x=_encode_coordinate(numbers.x),
            y=_encode_coordinate(numbers.y),
            kid=kid,
            use="sig",
            alg="ES256",
        )

    def public_key(self) -> ec.EllipticCurvePublicKey:
        """Return the key, or raise ``ValueError`` when the point is not on the curve."""
        return ec.EllipticCurvePublicNumbers(
            _decode_coordinate(self.x), _decode_coordinate(self.y), ec.SECP256R1()
        ).public_key()


class _KeyFileEntry(PublicJwk):
    """One private key in the key set file."""

    model_config = ConfigDict(extra="forbid")

    d: str = Field(repr=False)

    @model_validator(mode="after")
    def _private_matches_public(self) -> Self:
        if self.private_key().public_key() != self.public_key():
            raise ValueError("the private and public parts do not belong together")
        return self

    def private_key(self) -> ec.EllipticCurvePrivateKey:
        return ec.derive_private_key(_decode_coordinate(self.d), ec.SECP256R1())


class KeyRotation(BaseModel):
    """A rotation that Cognis drives.

    The key set's ``active_kid`` tells the last step: it is ``old_kid`` after the new
    key was published, and ``new_kid`` once that key signs.
    """

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)

    old_kid: KeyId
    new_kid: KeyId
    # Unix time from which the wait for the next step counts. None right after a step: the
    # time is taken once the step can be seen, so nothing can make the wait too short.
    step_at: int | None = Field(default=None, ge=0, le=10**10)


class _KeyFile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    active_kid: KeyId
    keys: list[_KeyFileEntry] = Field(min_length=1, max_length=MAX_KEYS)
    rotation: KeyRotation | None = None

    def valid_rotation(self) -> KeyRotation | None:
        """Return the rotation if it fits the keys.

        It does not when somebody changed the keys by hand. Then it has ended: the keys
        are fine, and losing federation over their history would help nobody.
        """
        rotation = self.rotation
        if rotation is None or rotation.old_kid == rotation.new_kid:
            return None
        concerned = {rotation.old_kid, rotation.new_kid}
        fits = self.active_kid in concerned and concerned <= {entry.kid for entry in self.keys}
        return rotation if fits else None


class FederationKeySet:
    """This instance's signing keys. ``active_kid`` signs; every key is published."""

    def __init__(
        self,
        active_kid: str,
        private_keys: Mapping[str, ec.EllipticCurvePrivateKey],
        rotation: KeyRotation | None = None,
    ) -> None:
        if active_kid not in private_keys:
            raise InvalidKeySetError("active_kid does not name a key of the set")
        self.active_kid = active_kid
        self.rotation = rotation
        self._private_keys = dict(private_keys)

    def __repr__(self) -> str:
        return f"FederationKeySet(active_kid={self.active_kid!r}, kids={self.kids})"

    @property
    def kids(self) -> list[str]:
        """The ID of every key, in the order in which they were added."""
        return list(self._private_keys)

    @property
    def active_private_key(self) -> ec.EllipticCurvePrivateKey:
        """The key that signs outgoing requests."""
        return self._private_keys[self.active_kid]

    def public_jwks(self) -> list[PublicJwk]:
        """Every public key, for the discovery document."""
        return [
            PublicJwk.from_public_key(kid, key.public_key())
            for kid, key in self._private_keys.items()
        ]

    @classmethod
    def generate(cls) -> Self:
        """Create a key set with one new key, named after its fingerprint."""
        kid, key = _generate_key()
        return cls(kid, {kid: key})

    def publish_new_key(self) -> FederationKeySet:
        """Start a rotation: add a key. The current one still signs."""
        kid, key = _generate_key()
        rotation = KeyRotation(old_kid=self.active_kid, new_kid=kid)
        return FederationKeySet(self.active_kid, {**self._private_keys, kid: key}, rotation)

    def sign_with_new_key(self) -> FederationKeySet:
        """Continue the rotation: the new key signs. The old one stays published."""
        assert self.rotation is not None
        rotation = self.rotation.model_copy(update={"step_at": None})
        return FederationKeySet(rotation.new_kid, self._private_keys, rotation)

    def remove_old_key(self) -> FederationKeySet:
        """End the rotation."""
        assert self.rotation is not None
        keys = {kid: key for kid, key in self._private_keys.items() if kid != self.rotation.old_kid}
        return FederationKeySet(self.active_kid, keys)

    def start_wait(self, now: int) -> FederationKeySet:
        """Keep the rotation where it is, and count the wait for its next step from now."""
        assert self.rotation is not None
        rotation = self.rotation.model_copy(update={"step_at": now})
        return FederationKeySet(self.active_kid, self._private_keys, rotation)

    @classmethod
    def from_json(cls, data: bytes) -> Self:
        """Parse a key set file, or raise :class:`InvalidKeySetError`."""
        # Validation errors can quote their input, so none of them is chained.
        problem = None
        try:
            file = _KeyFile.model_validate(load_json_object(data))
        except ValidationError as exc:
            problem = "; ".join(
                _describe(error["type"], error["loc"], error["msg"])
                for error in exc.errors(include_input=False, include_url=False)
            )
        except ValueError:
            problem = "not a JSON object"
        if problem is not None:
            raise InvalidKeySetError(problem)
        private_keys = {entry.kid: entry.private_key() for entry in file.keys}
        if len(private_keys) != len(file.keys):
            raise InvalidKeySetError("two keys share a kid")
        return cls(file.active_kid, private_keys, file.valid_rotation())

    def to_json(self) -> bytes:
        """Serialize the private key set for its file."""
        keys = [
            {
                **jwk.model_dump(),
                "d": _encode_coordinate(
                    self._private_keys[jwk.kid].private_numbers().private_value
                ),
            }
            for jwk in self.public_jwks()
        ]
        rotation = {"rotation": self.rotation.model_dump()} if self.rotation else {}
        return json.encode({"active_kid": self.active_kid, "keys": keys, **rotation})


def _generate_key() -> tuple[str, ec.EllipticCurvePrivateKey]:
    """Return a new key and its ID."""
    key = ec.generate_private_key(ec.SECP256R1())
    jwk = PublicJwk.from_public_key("new", key.public_key())
    # RFC 7638 thumbprint: the required members in lexical order.
    members = {"crv": jwk.crv, "kty": jwk.kty, "x": jwk.x, "y": jwk.y}
    digest = hashlib.sha256(json.encode(members, sort_keys=True)).digest()
    return f"f1-{encode_base64url(digest)[:16]}", key


def load_key_set(path: Path) -> FederationKeySet | None:
    """Read the key set file. Return None only when there is no file.

    Any other problem, including an unreadable or empty file, raises
    :class:`InvalidKeySetError`: the operator provided a key that does not work,
    which must not look like a key that was never provided.
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise InvalidKeySetError(f"cannot be read ({type(exc).__name__})") from exc
    return FederationKeySet.from_json(data)


def _describe(kind: str, location: tuple[int | str, ...], message: str) -> str:
    """Describe a validation error without quoting anything from the file."""
    if kind == "extra_forbidden":
        location, message = location[:-1], "unexpected member"
    return f"{'.'.join(map(str, location)) or 'key set'}: {message}"


def _encode_coordinate(value: int) -> str:
    return encode_base64url(value.to_bytes(_COORDINATE_BYTES, "big"))


def _decode_coordinate(value: str) -> int:
    data = decode_base64url(value)
    if len(data) != _COORDINATE_BYTES:
        raise ValueError("Not a P-256 coordinate")
    return int.from_bytes(data, "big")
