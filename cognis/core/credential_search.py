"""Finding stored credentials by site, and finding the ones that look like a new one.

Both work on labels and metadata only. Finding a credential says nothing about where it may be
used; ``cognis.login_binding`` decides that.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

# Metadata that names one exact site, unlike ``domain``, which also covers its subdomains.
_SITE_KEYS = ("origin", "login_url")


@dataclass(frozen=True)
class SimilarValue:
    """An existing credential or secret that may already be what a caller wants to create."""

    record: Any
    reason: str


def site_host(value: Any) -> str | None:
    """The lower-case host of a URL or a bare host, without a leading ``www.``; else ``None``."""

    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        host = urlsplit(text if "://" in text else f"//{text}").hostname
    except ValueError:
        return None
    host = (host or "").rstrip(".").removeprefix("www.")
    return host or None


def _is_subdomain(host: str, parent: str) -> bool:
    return host.endswith(f".{parent}")


def credential_matches_site(metadata: Mapping[str, Any] | None, site: str) -> bool:
    """Whether a credential with ``metadata`` belongs to ``site`` or one of its subdomains.

    ``site`` is a host or a URL. A stored ``domain`` covers its subdomains, so a credential for
    ``example.com`` is also found by ``login.example.com``. A stored ``origin`` or ``login_url``
    is one site and is found only by itself or by a parent domain.
    """

    wanted = site_host(site)
    if wanted is None:
        return False
    domain = site_host((metadata or {}).get("domain"))
    if domain is not None and "." in domain and _is_subdomain(wanted, domain):
        return True
    return any(host == wanted or _is_subdomain(host, wanted) for host in _hosts(metadata))


def _hosts(metadata: Mapping[str, Any] | None) -> set[str]:
    values = (site_host((metadata or {}).get(key)) for key in ("domain", *_SITE_KEYS))
    return {host for host in values if host is not None}


def _normalized_name(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold())


def _same_site(first: set[str], second: set[str]) -> bool:
    return any(
        one == other or _is_subdomain(one, other) or _is_subdomain(other, one)
        for one in first
        for other in second
    )


def similar_credentials(
    records: Iterable[Any],
    *,
    credential_id: str,
    kind: str,
    label: str,
    metadata: Mapping[str, Any] | None,
) -> list[SimilarValue]:
    """The ``records`` that look like the credential described, except the one with its ID.

    Alike means the same label or the same ID written differently, or the same kind for the same
    site.
    """

    found: list[SimilarValue] = []
    name = _normalized_name(credential_id)
    wanted_label = _normalized_name(label)
    hosts = _hosts(metadata)
    for record in records:
        if record.credential_id == credential_id:
            continue
        if wanted_label and _normalized_name(record.label) == wanted_label:
            found.append(SimilarValue(record, "same label"))
        elif name and _normalized_name(record.credential_id) == name:
            found.append(SimilarValue(record, "almost the same ID"))
        elif record.kind == kind and _same_site(hosts, _hosts(record.metadata)):
            found.append(SimilarValue(record, "same kind for the same site"))
    return found


def similar_secrets(
    records: Iterable[Mapping[str, Any]], *, name: str, scope: str, agent_id: str | None
) -> list[SimilarValue]:
    """The secrets with the same name, however it is written, except the one described."""

    wanted = _normalized_name(name)
    return [
        SimilarValue(record, "same name")
        for record in records
        if _normalized_name(str(record["name"])) == wanted
        and (record["name"], record["scope"], record["agent_id"]) != (name, scope, agent_id)
    ]
