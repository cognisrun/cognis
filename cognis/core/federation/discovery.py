"""The discovery document an instance publishes at its origin (spec section 6.1)."""

from __future__ import annotations

from typing import Annotated, Any, Self

from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import BaseModel, ConfigDict, Field, model_validator

from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin
from cognis.core.federation.keys import MAX_KEYS, FederationKeySet, PublicJwk
from cognis.core.federation.wire import load_json_object

DISCOVERY_PATH = "/.well-known/cognis-federation"
MAX_DISCOVERY_BYTES = 64 * 1024
# How long other instances may use a copy of the document (spec sections 6.1 and 6.2).
DISCOVERY_LIFETIME_SECONDS = 3600

FEDERATION_API_VERSIONS = (1,)
A2A_PROTOCOL_VERSIONS = ("1.0",)

_ShortText = Annotated[str, Field(min_length=1, max_length=64)]
_LocalPath = Annotated[str, Field(max_length=128, pattern=r"^(?:/[A-Za-z0-9][A-Za-z0-9._-]*)+$")]


class InvalidDiscoveryDocumentError(ValueError):
    """Another instance returned a discovery document that must not be used."""


class _DiscoveryPart(BaseModel):
    # Unknown members are ignored, so a newer instance can add some.
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore", hide_input_in_errors=True)


class DiscoverySoftware(_DiscoveryPart):
    """What the instance runs, for display."""

    name: _ShortText
    version: _ShortText


class DiscoveryEndpoints(_DiscoveryPart):
    """API roots below the instance origin. Callers use their own fixed paths."""

    federation: _LocalPath
    a2a: _LocalPath


class DiscoveryDocument(_DiscoveryPart):
    """A validated discovery document. ``origin`` is canonical."""

    origin: InstanceOrigin
    software: DiscoverySoftware
    federation_api_versions: list[Annotated[int, Field(ge=1)]] = Field(min_length=1, max_length=16)
    a2a_protocol_versions: list[_ShortText] = Field(max_length=16)
    keys: list[PublicJwk] = Field(min_length=1, max_length=MAX_KEYS)
    endpoints: DiscoveryEndpoints

    @model_validator(mode="after")
    def _key_ids_are_unique(self) -> Self:
        if len({key.kid for key in self.keys}) != len(self.keys):
            raise ValueError("two keys share a kid")
        return self

    def verification_key(self, kid: str) -> ec.EllipticCurvePublicKey | None:
        """Return the instance's key with this ID."""
        return next((key.public_key() for key in self.keys if key.kid == kid), None)


def build_discovery_document(
    *, origin: InstanceOrigin, key_set: FederationKeySet, software_version: str
) -> DiscoveryDocument:
    """Describe this instance, with every key of its key set."""
    return DiscoveryDocument(
        origin=origin,
        software=DiscoverySoftware(name="cognis", version=software_version),
        federation_api_versions=list(FEDERATION_API_VERSIONS),
        a2a_protocol_versions=list(A2A_PROTOCOL_VERSIONS),
        keys=key_set.public_jwks(),
        endpoints=DiscoveryEndpoints(federation="/federation/v1", a2a="/a2a/v1"),
    )


def parse_discovery_document(data: bytes, *, fetched_from: InstanceOrigin) -> DiscoveryDocument:
    """Parse a document fetched from an origin, which must be the origin it names.

    Raises :class:`InvalidDiscoveryDocumentError`.
    """
    if len(data) > MAX_DISCOVERY_BYTES:
        raise InvalidDiscoveryDocumentError("The document is too large")
    try:
        members = load_json_object(data)
        origin = members.get("origin")
        if not isinstance(origin, str) or canonicalize_origin(origin) != fetched_from:
            raise InvalidDiscoveryDocumentError("The document belongs to another origin")
        members["origin"] = fetched_from
        members["keys"] = _supported_keys(members.get("keys"))
        return DiscoveryDocument.model_validate(members)
    except InvalidDiscoveryDocumentError:
        raise
    except ValueError as exc:
        raise InvalidDiscoveryDocumentError("The document is not valid") from exc


def _supported_keys(keys: Any) -> list[Any]:
    """Drop keys of other types, as RFC 7517 section 5 asks; keep broken ES256 keys.

    A kept broken key then fails validation of the whole document.
    """
    if not isinstance(keys, list) or not all(isinstance(key, dict) for key in keys):
        raise ValueError("keys is not a list of objects")
    if any("d" in key for key in keys):
        raise ValueError("a private key is published")
    return [key for key in keys if key.get("kty") == "EC" and key.get("alg") == "ES256"]
