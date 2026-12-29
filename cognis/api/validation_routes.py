"""Route class that keeps request bodies out of validation errors."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any, get_args, get_origin

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel


def _schema_safe_loc(model: Any, loc: tuple[int | str, ...]) -> list[int | str]:
    """Keep only the parts of a validation location the request schema defines.

    A mapping key or an unknown field name is client input, and approval bodies
    carry credential values in both places, so it becomes ``"*"``. Indexes and
    field names of the declared models stay.
    """

    if not loc:
        return []
    location_kind, *rest = loc
    safe: list[int | str] = [location_kind if location_kind in _LOCATION_KINDS else "*"]
    if location_kind != "body":
        return safe + ["*" for _ in rest]
    current: Any = model
    for part in rest:
        if isinstance(part, int):
            safe.append(part)
            current = _element_type(current)
            continue
        fields = _model_fields(current)
        if part in fields:
            safe.append(part)
            current = fields[part].annotation
        else:
            safe.append("*")
            current = _element_type(current)
    return safe


_LOCATION_KINDS = frozenset({"body", "query", "path", "header", "cookie"})


def _model_fields(annotation: Any) -> dict[str, Any]:
    for candidate in (annotation, *get_args(annotation)):
        if isinstance(candidate, type) and issubclass(candidate, BaseModel):
            return dict(candidate.model_fields)
    return {}


def _element_type(annotation: Any) -> Any:
    """The item or value type of a container annotation (looking through unions)."""

    for candidate in (annotation, *get_args(annotation)):
        args = get_args(candidate)
        if get_origin(candidate) in {list, tuple, set, frozenset} and args:
            return args[0]
        if get_origin(candidate) is dict and len(args) == 2:
            return args[1]
    return None


class SanitizedValidationRoute(APIRoute):
    """Route whose validation errors never echo the submitted body.

    The default 422 body repeats each failing ``input`` and ``ctx``, and names
    mapping keys in ``loc``. Bodies that carry credential values (approvals, credential
    writes) use this route class, so only a schema-normalized ``loc``, ``type`` and ``msg``
    leave.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        body_model = self.body_field.field_info.annotation if self.body_field else None

        async def sanitized_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise RequestValidationError(
                    [
                        {
                            "loc": _schema_safe_loc(body_model, tuple(error["loc"])),
                            "type": error["type"],
                            "msg": error["msg"],
                        }
                        for error in exc.errors()
                    ]
                ) from None

        return sanitized_handler
