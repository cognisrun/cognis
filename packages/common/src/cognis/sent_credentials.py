"""Credentials this process sends to providers, to keep them out of error text and logs.

A service that rejects a credential can echo it in its error text, in any format, so such text is
redacted by value. Every credential is remembered where the request carrying it is built: the
API key, a sign-in access token, the values of custom headers and the credentials in a URL.

Two lists hold them. The task (or thread) that sends a request keeps its own credentials in a
context variable, which the tasks and threads it starts afterwards inherit, so its errors are
always redacted. A short process-wide list of the most recent ones covers text written by
somebody else, such as a log handler or a stream read in a task started before the request; a
credential that dropped out of it can no longer be recognised there.

Values shorter than eight characters are never remembered: they would match ordinary words and
numbers, and no credential format is that short.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Mapping
from contextvars import ContextVar
from urllib.parse import parse_qsl, urlsplit

REDACTED = "[redacted]"
_MIN_LENGTH = 8
# Distinct credentials in use at once: provider keys, sign-in tokens and header values. A stream
# body that runs in a task per chunk (stream liveness) depends on this list alone.
_MAX_RECENT = 128
_MAX_PER_TASK = 16

_lock = threading.Lock()
_recent: OrderedDict[str, None] = OrderedDict()
# Longest first, so a credential that contains another is replaced whole. Replaced, never changed.
_recent_by_length: tuple[str, ...] = ()
_task_sent: ContextVar[tuple[str, ...]] = ContextVar("cognis_sent_credentials", default=())

# Request options whose string values may carry a URL with credentials.
_URL_OPTIONS = ("api_base", "base_url", "url")
_HEADER_OPTIONS = ("extra_headers", "headers", "default_headers")
_CREDENTIAL_QUERY_MARKERS = ("key", "token", "secret", "password", "auth", "sig")
# ``cognis.providers.llm.litellm_environment.ENVIRONMENT_REFERENCE_PREFIX``, which imports this.
_ENVIRONMENT_REFERENCE_PREFIX = "os.environ/"


def remember_sent_credential(value: object) -> None:
    """Record a credential that this task sends to a provider."""

    global _recent_by_length
    if not isinstance(value, str) or len(value) < _MIN_LENGTH:
        return
    if value.strip().startswith(_ENVIRONMENT_REFERENCE_PREFIX):
        # Names a variable that the executor resolves; the value is remembered there.
        return
    own = _task_sent.get()
    if value not in own:
        _task_sent.set((*own, value)[-_MAX_PER_TASK:])
    with _lock:
        known = value in _recent
        _recent[value] = None
        _recent.move_to_end(value)
        if known:
            return
        while len(_recent) > _MAX_RECENT:
            _recent.popitem(last=False)
        _recent_by_length = tuple(sorted(_recent, key=len, reverse=True))


def remember_request_credentials(request_kwargs: Mapping[str, object]) -> None:
    """Record every credential in the options of one provider request.

    The API key, every custom header value (headers are configured for credentials; an ordinary
    value is only redacted needlessly), and the credentials in its URLs. Call it where the
    options are final, after references were resolved.
    """

    remember_sent_credential(request_kwargs.get("api_key"))
    for option in _HEADER_OPTIONS:
        headers = request_kwargs.get(option)
        if isinstance(headers, Mapping):
            for value in headers.values():
                remember_sent_credential(value)
                if isinstance(value, str) and " " in value:
                    # ``Bearer <token>``: the token alone can be echoed too.
                    remember_sent_credential(value.split(" ", 1)[1].strip())
    for option in _URL_OPTIONS:
        url = request_kwargs.get(option)
        if isinstance(url, str):
            remember_url_credentials(url)


def remember_url_credentials(url: str) -> None:
    """Record the user name, password and credential query values of ``url``.

    Other query values, such as ``api-version=2024-02-01``, are ordinary text.
    """

    try:
        parts = urlsplit(url)
        username, password = parts.username, parts.password
    except ValueError:
        return
    remember_sent_credential(username)
    remember_sent_credential(password)
    for name, value in parse_qsl(parts.query, keep_blank_values=False):
        if any(marker in name.lower() for marker in _CREDENTIAL_QUERY_MARKERS):
            remember_sent_credential(value)


def redact_sent_credentials(text: str) -> str:
    """Replace every credential this task or, recently, this process sent with a marker."""

    own = _task_sent.get()
    candidates = sorted({*own, *_recent_by_length}, key=len, reverse=True) if own else None
    for value in candidates if candidates is not None else _recent_by_length:
        if value in text:
            text = text.replace(value, REDACTED)
    return text
