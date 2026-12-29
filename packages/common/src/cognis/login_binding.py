"""Which site a stored login may be sent to.

A ``username_password`` credential reaches a page only when its metadata binds
it to that page's host: ``domain`` (the host or any subdomain of it, HTTPS only)
or ``origin`` (exact scheme, host and port). The controller decides the binding
before it resolves a value; the executor checks every page it types into
against the same binding, so a redirect cannot carry the password elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

__all__ = [
    "LoginBinding",
    "binding_allows",
    "has_login_binding",
    "login_binding_for",
    "same_origin",
]

# The binding the executor receives with ``login``: exactly one of the keys.
LoginBinding = dict[str, str]


def _default_port(scheme: str) -> int | None:
    return {"https": 443, "http": 80}.get(scheme)


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def same_origin(origin: str, url: str) -> bool:
    """Whether ``url`` has exactly ``origin``'s scheme, host and port."""

    try:
        origin_parts = urlsplit(origin)
        target_parts = urlsplit(url)
        origin_port = origin_parts.port
        target_port = target_parts.port
    except ValueError:
        return False
    if origin_port is None:
        origin_port = _default_port(origin_parts.scheme)
    if target_port is None:
        target_port = _default_port(target_parts.scheme)
    # Hosts compare exactly: "example.com." is another browser origin.
    origin_host = origin_parts.hostname or ""
    return (
        bool(origin_host)
        and origin_parts.scheme == target_parts.scheme
        and origin_host == (target_parts.hostname or "")
        and origin_port == target_port
    )


def _bound_domain(value: Any) -> str | None:
    """The domain a ``domain`` metadata value binds to, or ``None`` when it binds nothing.

    A leading ``www.`` label is dropped (``www.example.com`` binds ``example.com``,
    the form vault links store). Anything that is not a dotted host name binds
    nothing, so a bare label such as ``com`` can never cover every site.
    """

    if not isinstance(value, str):
        return None
    domain = value.strip().lower().rstrip(".")
    if domain.startswith("www."):
        domain = domain[4:]
    return domain if _is_domain_name(domain) else None


def _is_domain_name(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    labels = value.split(".")
    return len(labels) >= 2 and all(
        label and all(char.isalnum() or char == "-" for char in label) for label in labels
    )


def binding_allows(binding: Mapping[str, str], url: str) -> bool:
    """Whether a login bound by ``binding`` (from ``login_binding_for``) may be sent to ``url``.

    The binding is already normalized and is compared as given.
    """

    domain = binding.get("domain")
    if domain is not None:
        if not _is_domain_name(domain):
            return False
        try:
            scheme = urlsplit(url).scheme
        except ValueError:
            return False
        host = _host(url)
        return scheme == "https" and (host == domain or host.endswith(f".{domain}"))
    origin = binding.get("origin")
    return isinstance(origin, str) and bool(origin) and same_origin(origin, url)


def login_binding_for(metadata: Mapping[str, Any], url: str) -> LoginBinding | None:
    """The binding of a credential with ``metadata`` that admits ``url``, or ``None``.

    ``domain`` is tried before ``origin``. Callers distinguish a credential that
    binds nothing (``has_login_binding``) from one bound to another site.
    """

    domain = _bound_domain(metadata.get("domain"))
    if domain is not None and binding_allows({"domain": domain}, url):
        return {"domain": domain}
    origin = metadata.get("origin")
    if isinstance(origin, str) and origin.strip() and same_origin(origin.strip(), url):
        return {"origin": origin.strip()}
    return None


def has_login_binding(metadata: Mapping[str, Any]) -> bool:
    """Whether ``metadata`` binds a login to any site at all."""

    origin = metadata.get("origin")
    return _bound_domain(metadata.get("domain")) is not None or (
        isinstance(origin, str) and bool(_host(origin.strip()))
    )
