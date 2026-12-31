"""Who may use the controller's own credentials for an LLM provider.

The controller's environment (API keys, cloud roles, every other variable) belongs to the
instance. Only a provider owned by the instance may use it. Every other provider brings its
own stored key, also when its owner is an administrator.

LiteLLM looks up vendor keys itself when a call has no key, when it guesses the vendor from the
model name or the base URL, and for vendors with ambient cloud credentials. It also takes the
endpoint of a vendor from the environment (``OPENAI_BASE_URL``, ``OPENROUTER_API_BASE`` and
more) when a call names none. A personal provider on the controller therefore always sends an
explicit key, an explicit route and an explicit endpoint. On an executor, the environment is
that of the executor host.

Known limit: the OpenAI SDK still adds ``OpenAI-Organization`` and ``OpenAI-Project`` headers
from ``OPENAI_ORGANIZATION``/``OPENAI_ORG_ID`` and ``OPENAI_PROJECT_ID`` of the controller, to
chat and to speech requests of a personal provider. They identify the instance's OpenAI account
but grant nothing; an instance that must not disclose them leaves them unset.

Known limit: the public Anthropic endpoint is the service root, to which LiteLLM appends the
Messages path. With ``LITELLM_ANTHROPIC_DISABLE_URL_SUFFIX`` set on the controller it does not,
and personal Anthropic providers on the LiteLLM protocol fail; they send nothing elsewhere.
"""

from __future__ import annotations

import os
from typing import Any

import litellm

from cognis.ownership import is_shared_owner_email
from cognis.providers.llm.codex import CODEX_RESPONSES_URL
from cognis.providers.llm.errors import LLMStreamProviderError, MidStreamErrorCategory
from cognis.providers.llm.harness_contracts import HarnessKind

PROVIDER_ENVIRONMENT_FORBIDDEN_CODE = "provider_environment_forbidden"
PROVIDER_CREDENTIAL_MISSING_CODE = "provider_credential_missing"
PROVIDER_ROUTE_UNSUPPORTED_CODE = "provider_route_unsupported"
PROVIDER_ENDPOINT_REQUIRED_CODE = "provider_endpoint_required"

ENVIRONMENT_FORBIDDEN_MESSAGE = (
    "A personal provider cannot use the environment of the Cognis controller. "
    "Store the key as a credential and select it in the provider instead."
)
BEDROCK_IDENTITY_FORBIDDEN_MESSAGE = (
    "A personal Amazon Bedrock provider cannot use the AWS identity of the Cognis controller. "
    "Run it on an executor that has its own AWS identity, or ask an administrator for a shared "
    "provider."
)
CREDENTIAL_MISSING_MESSAGE = (
    "This personal provider has no usable credential. Store the key as your own credential "
    "and select it in the provider."
)

SIGN_IN_ONLY_MESSAGE = (
    "The sign-in of this personal provider can only be used for chat through its own connection. "
    "Other requests need a provider with its own stored key."
)
ENDPOINT_REQUIRED_MESSAGE = (
    "This personal provider needs its own endpoint. Set its base URL; the endpoint settings of "
    "the Cognis controller are not used for personal providers."
)

ROUTE_UNSUPPORTED_MESSAGE = (
    "A personal provider cannot use this model vendor, because it could sign in with the identity "
    "of the Cognis controller. Use an OpenAI-compatible endpoint of the vendor, or ask an "
    "administrator for a shared provider."
)

# Sent instead of no key to endpoints that may work without one, so that LiteLLM does not
# replace the missing key with one of the instance.
KEYLESS_PLACEHOLDER = "not-needed"

_KEYLESS_PRESETS = frozenset({"ollama", "openai_compatible", "litellm_proxy"})
_VENDOR_PRESETS = frozenset(
    {
        "openai",
        "anthropic",
        "chatgpt",
        "gemini",
        "groq",
        "openrouter",
        "systemone",
        "elevenlabs",
        *HarnessKind,
    }
)
# The service root: LiteLLM appends the Messages path, Cognis's own clients the models path.
ANTHROPIC_PUBLIC_ENDPOINT = "https://api.anthropic.com"
# Public endpoints of presets whose base URL is optional and has no Cognis default yet.
_PUBLIC_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": ANTHROPIC_PUBLIC_ENDPOINT,
    "chatgpt": CODEX_RESPONSES_URL.removesuffix("/responses"),
}
# LiteLLM routes that authenticate only with the key of the call. Others, such as Vertex AI,
# SageMaker and Azure, can use a cloud identity or token of the controller, even next to a key.
_KEY_ONLY_ROUTES = frozenset(
    {
        "anthropic",
        "cohere",
        "cohere_chat",
        "deepseek",
        "elevenlabs",
        "fireworks_ai",
        "gemini",
        "groq",
        "litellm_proxy",
        "mistral",
        "ollama",
        "ollama_chat",
        "openai",
        "openrouter",
        "perplexity",
        "together_ai",
        "xai",
    }
)
_LITELLM_REFERENCE_PREFIX = "os.environ/"
# Presets that never use the OpenRouter route of LiteLLM.
_NOT_OPENROUTER_PRESETS = frozenset(
    {
        "openai",
        "anthropic",
        "gemini",
        "bedrock",
        "systemone",
        "elevenlabs",
        "ollama",
        *HarnessKind,
    }
)
# LiteLLM fills these OpenRouter headers from the environment when a request has none.
_OPENROUTER_HEADERS = {"HTTP-Referer": "https://cognis.run", "X-Title": "Cognis"}


class ProviderCredentialError(LLMStreamProviderError):
    """A provider cannot get a credential. The message never holds a value or a name."""

    def __init__(self, message: str, *, code: str, provider_id: str | None = None) -> None:
        self.code = code
        super().__init__(
            message,
            payload={
                "category": MidStreamErrorCategory.AUTHENTICATION.value,
                "code": code,
                "message": message,
                "provider_id": provider_id,
            },
        )


def uses_environment_credential(config: dict[str, Any] | None) -> bool:
    """Return whether a provider configuration names a controller environment variable."""

    auth = (config or {}).get("auth_config")
    return isinstance(auth, dict) and str(auth.get("mode") or "").strip().lower() == "env"


def environment_forbidden(provider_id: str | None = None) -> ProviderCredentialError:
    """Build the refusal of controller credentials for a personal provider."""

    return ProviderCredentialError(
        ENVIRONMENT_FORBIDDEN_MESSAGE,
        code=PROVIDER_ENVIRONMENT_FORBIDDEN_CODE,
        provider_id=provider_id,
    )


def require_environment_owner(
    owner_email: str | None, config: dict[str, Any] | None, *, provider_id: str | None = None
) -> None:
    """Refuse ``mode: env`` unless the instance owns the provider."""

    if uses_environment_credential(config) and not is_shared_owner_email(owner_email):
        raise environment_forbidden(provider_id)


def require_runtime_identity(
    preset: str,
    *,
    owner_email: str | None,
    location: str | None,
    provider_id: str | None = None,
) -> None:
    """Refuse the AWS identity of the controller to a Bedrock provider the instance does not own.

    Bedrock authenticates with the AWS credential chain of its host, never with a stored key.
    """

    if preset == "bedrock" and location != "executor" and not is_shared_owner_email(owner_email):
        raise ProviderCredentialError(
            BEDROCK_IDENTITY_FORBIDDEN_MESSAGE,
            code=PROVIDER_ENVIRONMENT_FORBIDDEN_CODE,
            provider_id=provider_id,
        )


def personal_request_kwargs(
    request_kwargs: dict[str, Any],
    *,
    preset: str,
    location: str | None,
    keyless: bool = False,
    provider_id: str | None = None,
) -> dict[str, Any]:
    """Complete the request of a personal provider so that nothing falls back to the instance."""

    # LiteLLM expands such a value to a controller variable.
    if any(
        isinstance(value, str) and value.strip().startswith(_LITELLM_REFERENCE_PREFIX)
        for value in request_kwargs.values()
    ):
        raise environment_forbidden(provider_id)
    if preset not in _NOT_OPENROUTER_PRESETS:
        # LiteLLM merges by exact name, so a header of the owner must use the same spelling.
        canonical = {name.lower(): name for name in _OPENROUTER_HEADERS}
        own = {
            canonical.get(name.lower(), name): value
            for name, value in (request_kwargs.get("extra_headers") or {}).items()
        }
        request_kwargs = {**request_kwargs, "extra_headers": {**_OPENROUTER_HEADERS, **own}}
    on_executor = location == "executor"
    endpoint = request_kwargs.get("api_base") or request_kwargs.get("base_url")
    if not endpoint and not on_executor and preset != "bedrock":
        request_kwargs = {**request_kwargs, "api_base": public_endpoint(preset, provider_id)}
        endpoint = request_kwargs["api_base"]
    if request_kwargs.get("api_key") or preset == "bedrock":
        return request_kwargs
    # ``keyless``: the owner chose "no key" for an endpoint of their own.
    if (
        (keyless and endpoint)
        or preset in _KEYLESS_PRESETS
        or (preset not in _VENDOR_PRESETS and (endpoint or on_executor))
    ):
        return {**request_kwargs, "api_key": KEYLESS_PLACEHOLDER}
    raise ProviderCredentialError(
        CREDENTIAL_MISSING_MESSAGE,
        code=PROVIDER_CREDENTIAL_MISSING_CODE,
        provider_id=provider_id,
    )


def public_endpoint(preset: str, provider_id: str | None = None) -> str:
    """Return the public endpoint of a personal provider that names none."""

    endpoint = _PUBLIC_ENDPOINTS.get(preset)
    if endpoint is None:
        raise ProviderCredentialError(
            ENDPOINT_REQUIRED_MESSAGE, code=PROVIDER_ENDPOINT_REQUIRED_CODE, provider_id=provider_id
        )
    return endpoint


def sign_in_request_kwargs(
    request_kwargs: dict[str, Any], *, preset: str, provider_id: str | None = None
) -> dict[str, Any]:
    """Complete a personal sign-in request on its own transport with an explicit endpoint."""

    if request_kwargs.get("api_base") or request_kwargs.get("base_url") or preset != "chatgpt":
        return request_kwargs
    return {**request_kwargs, "api_base": public_endpoint(preset, provider_id)}


def sign_in_only(provider_id: str | None = None) -> ProviderCredentialError:
    """Refuse a personal sign-in outside the transport that carries it."""

    return ProviderCredentialError(
        SIGN_IN_ONLY_MESSAGE, code=PROVIDER_CREDENTIAL_MISSING_CODE, provider_id=provider_id
    )


def expand_instance_references(request_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Resolve ``os.environ/NAME`` in the configuration of a provider the instance owns."""

    return {
        key: os.environ.get(value.strip().removeprefix(_LITELLM_REFERENCE_PREFIX))
        if isinstance(value, str) and value.strip().startswith(_LITELLM_REFERENCE_PREFIX)
        else value
        for key, value in request_kwargs.items()
    }


def personal_wire_model(
    model: str, preset: str, *, has_endpoint: bool, provider_id: str | None = None
) -> str:
    """Name the LiteLLM route, so that LiteLLM does not derive it from the base URL.

    A vendor that may use credentials of the controller is refused, never sent elsewhere.
    """

    if preset in {"openai", "anthropic", "elevenlabs", "chatgpt"}:
        return model if model.startswith(f"{preset}/") else f"{preset}/{model}"
    prefix, separator, _ = model.partition("/")
    if separator and prefix in _KEY_ONLY_ROUTES:
        return model
    route = prefix if separator and prefix in litellm.provider_list else None
    if route is None:
        try:
            route = str(litellm.get_llm_provider(model)[1])
        except litellm.exceptions.BadRequestError:
            route = "openai" if has_endpoint else None
    if route in _KEY_ONLY_ROUTES:
        return f"{route}/{model}"
    raise ProviderCredentialError(
        ROUTE_UNSUPPORTED_MESSAGE, code=PROVIDER_ROUTE_UNSUPPORTED_CODE, provider_id=provider_id
    )
