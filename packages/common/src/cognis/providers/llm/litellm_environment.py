"""Keep request content out of LiteLLM's environment lookup."""

from __future__ import annotations

import os
from typing import Any

from cognis.sent_credentials import remember_request_credentials

ENVIRONMENT_REFERENCE_PREFIX = "os.environ/"
# Request options whose ``os.environ/NAME`` values the executor resolves from its own
# environment. Only the controller sets it, and only for a provider the instance owns.
ENVIRONMENT_REFERENCES_KEY = "cognis_environment_references"
# Executors that resolve ``ENVIRONMENT_REFERENCES_KEY`` advertise this at executor.ready. An
# older executor gets requests without the key; its LiteLLM resolves the references itself.
ENVIRONMENT_REFERENCES_PROTOCOL = "environment-references-v1"


def install_literal_litellm_values() -> None:
    """Stop LiteLLM from replacing ``os.environ/NAME`` in call arguments with that variable.

    The LiteLLM client decorator expands every such string argument, including the text to
    speak and system instructions, which come from users. Cognis resolves credentials itself.

    This guards request arguments only; it is not a boundary around the environment. It does not
    cover ``get_secret_str``, which LiteLLM uses for vendor keys and endpoints, and it also
    applies to LiteLLM's S3 and SQS callback loaders, which Cognis does not configure.
    """
    import litellm

    original: Any = litellm.get_secret
    if getattr(original, "_cognis_literal_values", False):
        return

    def get_secret(secret_name: str, default_value: Any = None) -> Any:
        if secret_name.startswith(ENVIRONMENT_REFERENCE_PREFIX):
            return secret_name
        return original(secret_name, default_value)

    get_secret._cognis_literal_values = True  # type: ignore[attr-defined]
    litellm.get_secret = get_secret


def is_environment_reference(value: object) -> bool:
    """Whether ``value`` names an environment variable as ``os.environ/NAME``."""

    return isinstance(value, str) and value.strip().startswith(ENVIRONMENT_REFERENCE_PREFIX)


def mark_environment_references(request_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Leave an instance provider's references for the executor that runs the request."""

    names = sorted(key for key, value in request_kwargs.items() if is_environment_reference(value))
    return {**request_kwargs, ENVIRONMENT_REFERENCES_KEY: names} if names else request_kwargs


def resolve_environment_references(request_kwargs: dict[str, Any]) -> dict[str, Any]:
    """On the executor: replace the marked references with variables of this host."""

    if ENVIRONMENT_REFERENCES_KEY not in request_kwargs:
        return request_kwargs
    resolved = dict(request_kwargs)
    for key in resolved.pop(ENVIRONMENT_REFERENCES_KEY) or []:
        value = resolved.get(key)
        if is_environment_reference(value):
            resolved[key] = os.environ.get(
                str(value).strip().removeprefix(ENVIRONMENT_REFERENCE_PREFIX)
            )
    return resolved


def host_request_kwargs(request_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Prepare request options an executor received: resolve its references, hide its key.

    Every executor entry point that hands options to a provider client calls this first.
    """

    resolved = resolve_environment_references(dict(request_kwargs))
    remember_request_credentials(resolved)
    return resolved
