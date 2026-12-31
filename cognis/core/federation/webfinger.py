"""WebFinger (RFC 7033): which person on which instance an address names (spec section 4.4).

The answer names one person on one instance. It is only half of a proof: that person's
profile has to name the address too.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from cognis.core.federation.identity import (
    FederatedHandle,
    InvalidIdentityError,
    canonicalize_origin,
    handle_origin,
    parse_handle,
)
from cognis.core.federation.transport import FederationHttpClient, FederationUnreachableError
from cognis.core.federation.wire import load_json_object

WEBFINGER_PATH = "/.well-known/webfinger"
WEBFINGER_MEDIA_TYPE = "application/jrd+json"
# Identifies the link to the person's instance. It is a name, and nobody fetches it.
INSTANCE_RELATION = "https://cognis.run/ns/federation"
MAX_WEBFINGER_BYTES = 16 * 1024
_TIMEOUT_SECONDS = 10.0


def parse_account(value: str) -> FederatedHandle:
    """Parse an ``acct:name@host`` address, or raise :class:`InvalidIdentityError`.

    A host keeps a port that is not the default one, as in handles.
    """
    scheme, _, account = value.partition(":")
    if scheme.lower() != "acct" or account.startswith("@"):
        raise InvalidIdentityError("An address looks like acct:name@host")
    return parse_handle(account)


def webfinger_target(handle: FederatedHandle) -> str:
    """Return the path and query that ask a handle's domain about it."""
    return f"{WEBFINGER_PATH}?resource={quote(_account(handle), safe='')}"


def webfinger_answer(person: FederatedHandle) -> dict[str, Any]:
    """Name a person and their instance, and nothing else about them."""
    return {
        "subject": _account(person),
        "links": [{"rel": INSTANCE_RELATION, "href": handle_origin(person)}],
    }


async def ask_domain(
    client: FederationHttpClient, handle: FederatedHandle
) -> FederatedHandle | None:
    """Return the person whom a handle's domain names for it, or None if it names nobody.

    Raises :class:`FederationUnreachableError` when the domain said nothing about it. The
    caller checked that federation is active toward the domain. Hold no database session.
    """
    answer = await client.request(
        handle_origin(handle),
        "GET",
        webfinger_target(handle),
        headers={"Accept": WEBFINGER_MEDIA_TYPE},
        max_response_bytes=MAX_WEBFINGER_BYTES,
        timeout=_TIMEOUT_SECONDS,
    )
    if answer.status == 429 or answer.status >= 500:
        raise FederationUnreachableError
    if answer.status != 200:
        return None
    try:
        return _named_person(load_json_object(answer.body))
    except ValueError:
        return None


def _account(handle: FederatedHandle) -> str:
    return f"acct:{handle.username}@{handle.host}"


def _named_person(answer: dict[str, Any]) -> FederatedHandle:
    """Read an answer, or raise ``ValueError``. Its one link must fit its subject."""
    subject, links = answer.get("subject"), answer.get("links")
    if not isinstance(subject, str) or not isinstance(links, list):
        raise ValueError("The answer has no subject or no links")
    person = parse_account(subject)
    [origin] = [
        link.get("href")
        for link in links
        if isinstance(link, dict) and link.get("rel") == INSTANCE_RELATION
    ]
    if not isinstance(origin, str) or canonicalize_origin(origin) != handle_origin(person):
        raise ValueError("The link leads to another instance than the subject")
    return person
