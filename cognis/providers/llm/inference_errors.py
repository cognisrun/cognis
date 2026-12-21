"""Content-free diagnostics for managed inference failures.

Never stringify exceptions, parse messages, or serialize provider payloads.
Only fixed class labels, validated status integers and known codes leave here.
"""

from __future__ import annotations

from cognis.providers.llm.usage_normalization import provider_error_code

_CLASSES = {
    "BadRequestError": "request",
    "AuthenticationError": "authentication",
    "PermissionDeniedError": "permission",
    "NotFoundError": "not_found",
    "UnprocessableEntityError": "request",
    "RateLimitError": "rate_limit",
    "InternalServerError": "upstream",
    "APIStatusError": "http",
    "HTTPStatusError": "http",
    "APITimeoutError": "timeout",
    "TimeoutError": "timeout",
    "ReadTimeout": "timeout",
    "ConnectTimeout": "timeout",
    "APIConnectionError": "connection",
    "ConnectError": "connection",
    "APIResponseValidationError": "response_validation",
    "JSONDecodeError": "response_validation",
    "SystemOneResponseError": "response_validation",
}


def safe_inference_error(exc: Exception) -> dict[str, str | int | None]:
    """Classify a bounded exception chain without copying content into logs."""
    result: dict[str, str | int | None] = {
        "exception_class": "OtherError",
        "error_category": "unknown",
        "upstream_status": None,
        "upstream_code": provider_error_code(exc),
    }
    current: BaseException | None = exc
    seen: set[int] = set()
    for _ in range(4):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        name = type(current).__name__
        if name in _CLASSES and result["exception_class"] == "OtherError":
            result["exception_class"] = name
            result["error_category"] = _CLASSES[name]
        attributes = vars(current)
        status = attributes.get("status_code")
        if status is None:
            response = attributes.get("response")
            status = getattr(response, "status_code", None)
        if type(status) is int and 400 <= status <= 599 and result["upstream_status"] is None:
            result["upstream_status"] = status
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return result
