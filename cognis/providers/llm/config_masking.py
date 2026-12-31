"""Credentials in a stored provider configuration, as API responses show them and updates keep them.

Header values and the user name, password and query of a URL can hold a credential, so nobody
gets them back, not even the provider's managers. A response shows them masked and lists them in
``masked_config``. An update that sends the masked value back keeps the stored one; a new value
replaces it.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MASK = "[REDACTED]"
# Inside a URL, where brackets would change its meaning.
_URL_MASK = "REDACTED"
_HEADER_KEYS = ("extra_headers",)


def mask_url(value: str) -> str:
    """``value`` with its user name, password and query values masked, unchanged without them.

    A URL that does not parse is masked whole.
    """
    if "://" not in value:
        return value
    try:
        parts = urlsplit(value.strip())
        username, password, port = parts.username, parts.password, parts.port
        query = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return MASK
    if not (username or password or parts.query):
        return value
    host = parts.hostname or ""
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    if username or password:
        userinfo = _URL_MASK if password is None else f"{_URL_MASK}:{_URL_MASK}"
        netloc = f"{userinfo}@{netloc}"
    masked_query = urlencode([(name, _URL_MASK) for name, _ in query], safe="")
    return urlunsplit((parts.scheme, netloc, parts.path, masked_query, parts.fragment))


def is_masked_url(value: str) -> bool:
    """Whether ``value`` is a URL whose credentials are all masked, as ``mask_url`` writes them."""
    return "://" in value and mask_url(value) == value and _URL_MASK in value


def mask_provider_config(config: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """``config`` with every credential masked, and the paths of the masked values."""
    shown = dict(config)
    masked: list[str] = []
    for key in _HEADER_KEYS:
        headers = shown.get(key)
        if isinstance(headers, dict):
            shown[key] = {name: MASK if value else value for name, value in headers.items()}
            masked += [f"{key}.{name}" for name, value in headers.items() if value]
    for key, value in config.items():
        if isinstance(value, str) and (hidden := mask_url(value)) != value:
            shown[key] = hidden
            masked.append(key)
    return shown, masked


def keep_masked_values(config: dict[str, Any], stored: dict[str, Any]) -> dict[str, Any]:
    """``config`` of an update, with every value it sent back masked replaced by the stored one.

    Raises ``ValueError`` for a masked value that has no stored value behind it.
    """
    kept = dict(config)
    for key in _HEADER_KEYS:
        headers = kept.get(key)
        if not isinstance(headers, dict):
            continue
        stored_headers = stored.get(key)
        old: dict[str, Any] = stored_headers if isinstance(stored_headers, dict) else {}
        restored = {}
        for name, value in headers.items():
            if value == MASK:
                if not old.get(name):
                    raise ValueError(f"The header {name} has no stored value to keep")
                value = old[name]
            restored[name] = value
        kept[key] = restored
    for key, value in config.items():
        if not isinstance(value, str) or (value != MASK and not is_masked_url(value)):
            continue
        # The same endpoint can be sent under another name (the form sends base_url and api_base).
        candidates = [stored.get(key), *stored.values()]
        old_value = next(
            (old for old in candidates if isinstance(old, str) and mask_url(old) == value), None
        )
        if old_value is None or old_value == value:
            raise ValueError(f"The setting {key} has no stored value to keep")
        kept[key] = old_value
    return kept
