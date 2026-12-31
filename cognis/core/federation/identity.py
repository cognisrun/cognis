"""The one canonicalizer of federation origins and handles (spec section 4.2).

Parsing, comparison, storage, settings validation and the ``iss``/``aud`` claims
all go through this module, so two spellings of one instance never compare as
different, and two instances never compare as the same.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
from typing import NewType

import idna

# A canonical ``https://host[:port]`` string. Only this module creates one.
InstanceOrigin = NewType("InstanceOrigin", str)

_SCHEME = "https"
_DEFAULT_PORT = 443
_MAX_HOST_LENGTH = 253
# Longer than any valid input, short enough that IDNA mapping stays cheap.
_MAX_INPUT_LENGTH = 512

# The one definition of a username's format; ``cognis.store.usernames`` owns the rest.
USERNAME_FORMAT = re.compile(r"[a-z0-9](?:[a-z0-9._-]{0,30}[a-z0-9])?")
_PORT = re.compile(r"[1-9][0-9]{0,4}")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOSTNAME = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")
# URL parsers and resolvers read such names as IPv4 addresses (127.1, 0x7f.1).
_ENDS_IN_NUMBER = re.compile(r"(?:.*\.)?(?:[0-9]+|0x[0-9a-f]*)")
_MAX_ADDRESS_LENGTH = 2048
# A path and a query with nothing that an HTTP client would write differently.
_PATH_AND_QUERY = re.compile(
    r"(?:[A-Za-z0-9._~!$&'()*+,;=:@/\-]|%[0-9A-Fa-f]{2})*"
    r"(?:\?(?:[A-Za-z0-9._~!$&'()*+,;=:@/?\-]|%[0-9A-Fa-f]{2})+)?"
)
_DOT_SEGMENT = re.compile(r"(?:^|/)(?:\.|%2e){1,2}(?:/|$)", re.IGNORECASE)


class InvalidIdentityError(ValueError):
    """The value is not a valid federation host, origin or handle."""


def canonicalize_host(value: str) -> str:
    """Return the canonical host: an IDNA A-label name, or an IP literal.

    An IPv6 literal keeps its brackets.
    """
    if len(value) > _MAX_INPUT_LENGTH:
        raise InvalidIdentityError("The host is too long")
    if value.startswith("["):
        return _canonicalize_ipv6_literal(value)
    try:
        # Non-transitional UTS 46 mapping: case folding, width and dot variants.
        host = idna.encode(value, uts46=True, std3_rules=True, transitional=False).decode("ascii")
    except (idna.IDNAError, UnicodeError) as exc:
        raise InvalidIdentityError("The host is not a valid domain name") from exc
    # The mapping can produce a trailing dot, so check its result, not the input.
    if len(host) > _MAX_HOST_LENGTH or _HOSTNAME.fullmatch(host) is None:
        raise InvalidIdentityError("The host is not a valid domain name")
    if _ENDS_IN_NUMBER.fullmatch(host):
        try:
            return str(IPv4Address(host))
        except ValueError as exc:
            raise InvalidIdentityError("The host is not a valid IPv4 address") from exc
    return host


def _canonicalize_ipv6_literal(value: str) -> str:
    if not value.endswith("]") or "%" in value:
        raise InvalidIdentityError("The host is not a valid IPv6 literal")
    try:
        address = IPv6Address(value[1:-1])
    except ValueError as exc:
        raise InvalidIdentityError("The host is not a valid IPv6 literal") from exc
    if address.ipv4_mapped is not None:
        # A second spelling of an IPv4 literal, formatted differently by Python versions.
        raise InvalidIdentityError("Use the IPv4 address instead of its IPv6-mapped form")
    return f"[{address}]"


def _canonicalize_authority(value: str) -> str:
    if value.startswith("["):
        host, bracket, rest = value.partition("]")
        host += bracket
        separator, port = rest[:1], rest[1:]
        if separator not in ("", ":"):
            raise InvalidIdentityError("The host is not a valid IPv6 literal")
    else:
        host, separator, port = value.partition(":")
    canonical = canonicalize_host(host)
    if not separator:
        return canonical
    if _PORT.fullmatch(port) is None or int(port) > 65535:
        raise InvalidIdentityError("The port is not valid")
    return canonical if int(port) == _DEFAULT_PORT else f"{canonical}:{port}"


def canonicalize_origin(value: str) -> InstanceOrigin:
    """Return the canonical instance origin, or raise :class:`InvalidIdentityError`.

    Accepts only a bare ``https://host[:port]``. Userinfo, a path (also a single
    trailing slash), a query, a fragment and a trailing dot are refused.
    """
    if len(value) > _MAX_INPUT_LENGTH:
        raise InvalidIdentityError("The origin is too long")
    scheme, separator, authority = value.partition("://")
    if not separator or scheme.lower() != _SCHEME:
        raise InvalidIdentityError("The origin must start with https://")
    return InstanceOrigin(f"{_SCHEME}://{_canonicalize_authority(authority)}")


def parse_address(value: str) -> tuple[InstanceOrigin, str]:
    """Split ``https://host[:port][/path][?query]`` into its origin and the rest.

    The rest is empty or can be sent byte for byte. Raises :class:`InvalidIdentityError`, also
    for userinfo, a fragment, and a path that means another one.
    """
    if len(value) > _MAX_ADDRESS_LENGTH:
        raise InvalidIdentityError("The address is too long")
    scheme, separator, rest = value.partition("://")
    end = next((n for n, character in enumerate(rest) if character in "/?"), len(rest))
    origin = canonicalize_origin(f"{scheme}{separator}{rest[:end]}")
    target = rest[end:]
    path = target.partition("?")[0]
    if (
        (target and not path)
        or _PATH_AND_QUERY.fullmatch(target) is None
        or _DOT_SEGMENT.search(path) is not None
    ):
        raise InvalidIdentityError("The address has characters that cannot be sent")
    return origin, target


def origin_authority(origin: InstanceOrigin) -> str:
    """Return the origin's host plus a non-default port, as used in handles."""
    return origin.removeprefix(f"{_SCHEME}://")


def origin_host(origin: InstanceOrigin) -> str:
    """Return the origin's host without a port. An IPv6 literal keeps its brackets."""
    authority = origin_authority(origin)
    if authority.startswith("["):
        return authority.partition("]")[0] + "]"
    return authority.partition(":")[0]


@dataclass(frozen=True, slots=True)
class FederatedHandle:
    """A person on an instance. Both parts are canonical, or construction fails."""

    username: str
    host: str

    def __post_init__(self) -> None:
        """Refuse parts that did not go through the canonicalizer."""
        if USERNAME_FORMAT.fullmatch(self.username) is None:
            raise InvalidIdentityError("The username is not valid")
        if _canonicalize_authority(self.host) != self.host:
            raise InvalidIdentityError("The handle's host is not canonical")

    def __str__(self) -> str:
        return f"@{self.username}@{self.host}"


def handle_origin(handle: FederatedHandle) -> InstanceOrigin:
    """Return the instance that a handle belongs to, or the origin of a short handle's domain."""
    return InstanceOrigin(f"{_SCHEME}://{handle.host}")


def parse_handle(value: str) -> FederatedHandle:
    """Parse ``@username@host`` or ``username@host``, case-insensitively."""
    if len(value) > _MAX_INPUT_LENGTH:
        raise InvalidIdentityError("The handle is too long")
    username, separator, authority = value.removeprefix("@").partition("@")
    # Without the ASCII check, lowercasing would map U+212A (Kelvin sign) to "k".
    if not separator or not username.isascii():
        raise InvalidIdentityError("A handle looks like @username@host")
    return FederatedHandle(username.lower(), _canonicalize_authority(authority))
