"""Which site a stored value may be sent to.

A credential's metadata binds it to a site: ``domain`` (the host or any
subdomain of it, HTTPS only) or ``origin`` (exact scheme, host and port). A bound
value is entered only on a page either of them admits. The controller decides
the bindings; the executor checks every page it writes into against the same
bindings at the moment of writing, so neither a redirect nor a foreign frame nor
the address an agent names can carry the value elsewhere.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, TypedDict
from urllib.parse import urlsplit

__all__ = [
    "CREDENTIAL_SITES_KEY",
    "CREDENTIAL_SITE_BINDING_PROTOCOL",
    "CredentialSites",
    "LoginBinding",
    "UnreadableSiteError",
    "admitting_binding",
    "binding_allows",
    "carries_site_rule",
    "describe_sites",
    "login_bindings",
    "same_origin",
    "url_origin",
    "website_metadata",
]

# One site a value may be sent to: exactly one of the keys ``domain`` and ``origin``.
LoginBinding = dict[str, str]

# Executors that check the page against ``CREDENTIAL_SITES_KEY`` before a browser tool
# enters a stored value advertise this at executor.ready.
CREDENTIAL_SITE_BINDING_PROTOCOL = "credential-site-binding-v1"
# Runtime metadata of a browser call that enters stored values: a list of
# ``CredentialSites``, one for each credential the call uses.
CREDENTIAL_SITES_KEY = "credential_sites"


class CredentialSites(TypedDict):
    """The sites of one credential in a browser call; no binding means it names no site."""

    credential_id: str
    bindings: list[LoginBinding]


def carries_site_rule(runtime_metadata: Mapping[str, Any]) -> bool:
    """Whether a browser call needs an executor that checks the page it writes into."""

    entries = runtime_metadata.get(CREDENTIAL_SITES_KEY)
    return isinstance(entries, list) and any(entry["bindings"] for entry in entries)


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


def _is_host(value: str) -> bool:
    """Whether a browser could open ``value`` as a host: names, IPv4 and IPv6 addresses."""

    if ":" in value:  # ``urlsplit`` accepts only an IPv6 address in brackets.
        return True
    return bool(value.strip(".")) and all(char.isalnum() or char in "-_." for char in value)


def url_origin(url: str) -> str:
    """``scheme://host[:port]`` as the browser's ``location.origin`` spells it, or ``""``."""

    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return ""
    host = parts.hostname or ""
    if parts.scheme not in {"http", "https"} or not _is_host(host):
        return ""
    if ":" in host:
        host = f"[{host}]"
    suffix = "" if port is None or port == _default_port(parts.scheme) else f":{port}"
    return f"{parts.scheme}://{host}{suffix}"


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
    """Whether a value bound by ``binding`` (from ``login_bindings``) may be sent to ``url``.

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


class UnreadableSiteError(ValueError):
    """A credential names a site, but none a page could be compared with."""


def login_bindings(metadata: Mapping[str, Any], websites: Iterable[str] = ()) -> list[LoginBinding]:
    """Every site a credential names, ``domain`` first; empty only when it names none.

    ``websites`` are those the vault item of a linked credential lists. They count instead of
    ``metadata``, which keeps only the first one of the time it was linked. Raises
    ``UnreadableSiteError`` when nothing it names is readable: a credential without bindings
    goes to any page, and one that names a site must never end up there.
    """

    listed = list(websites)
    bindings = _website_bindings(listed) if listed else _metadata_bindings(metadata)
    if not bindings and (listed or _names_site(metadata)):
        raise UnreadableSiteError
    return bindings


def _metadata_bindings(metadata: Mapping[str, Any]) -> list[LoginBinding]:
    bindings: list[LoginBinding] = []
    domain = _bound_domain(metadata.get("domain"))
    if domain is not None:
        bindings.append({"domain": domain})
    origin = metadata.get("origin")
    if isinstance(origin, str) and url_origin(origin.strip()):
        bindings.append({"origin": origin.strip()})
    return bindings


def _names_site(metadata: Mapping[str, Any]) -> bool:
    return any(str(metadata.get(key) or "").strip() for key in ("domain", "origin"))


def admitting_binding(bindings: Iterable[LoginBinding], url: str) -> LoginBinding | None:
    """The first of ``bindings`` that admits ``url``, or ``None``."""

    return next((binding for binding in bindings if binding_allows(binding, url)), None)


def website_metadata(website: str) -> dict[str, str]:
    """The credential metadata of a website as a vault item lists it.

    ``website`` is ``scheme://host[:port]`` or, for a stored bare host, ``host[:port]``:
    a scheme gives ``origin`` and ``domain``, a bare host only ``domain`` (no scheme is
    invented).
    """

    has_scheme = "://" in website
    host = _host(website if has_scheme else f"//{website}")
    if not host:
        return {}
    return {"origin": website, "domain": host} if has_scheme else {"domain": host}


def _website_bindings(websites: Iterable[str]) -> list[LoginBinding]:
    # A vault item can also list an app (androidapp://com.example.app); that is no site.
    bindings: list[LoginBinding] = []
    for website in websites:
        if "://" in website and not website.startswith(("https://", "http://")):
            continue
        bindings += [
            binding
            for binding in _metadata_bindings(website_metadata(website))
            if binding not in bindings
        ]
    return bindings


def describe_sites(bindings: Iterable[LoginBinding]) -> str:
    """The sites of ``bindings`` for a message, without an origin its domain already covers."""

    known = list(bindings)
    domains = [binding for binding in known if "domain" in binding]
    names = [
        binding.get("domain") or binding.get("origin") or ""
        for binding in known
        if "domain" in binding or not admitting_binding(domains, binding.get("origin", ""))
    ]
    return ", ".join(dict.fromkeys(name for name in names if name))
