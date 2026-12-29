"""Grammar of references to stored values: ``$secret:NAME`` and ``$credential:<id>.<field>``.

The only parser of these references. It decides what a configuration value means; looking the
value up belongs to the controller, so an executor never needs more than ``$secret:``.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Literal

SECRET_REF_PREFIX = "$secret:"
CREDENTIAL_REF_PREFIX = "$credential:"
# A one-time code is only valid for seconds, so nothing long-lived may be configured with it.
ONE_TIME_FIELD = "otp"
_STORED_VALUE_NAME_PREFIX = "cognis.mcp."


class InvalidValueReferenceError(ValueError):
    """A value looks like a reference but is not a usable one. The message has no value in it."""


@dataclass(frozen=True)
class ValueReference:
    """One parsed reference.

    ``prefix`` is literal text in front of a ``$credential:`` reference (``Bearer ``); it is not
    part of the credential. A ``$secret:`` reference is always the whole value.
    """

    kind: Literal["secret", "credential"]
    name: str
    field: str | None = None
    prefix: str = ""

    @property
    def label(self) -> str:
        """The reference without its literal prefix, safe to show and to log."""

        if self.kind == "secret":
            return f"{SECRET_REF_PREFIX}{self.name}"
        return f"{CREDENTIAL_REF_PREFIX}{self.name}.{self.field}"

    @property
    def description(self) -> str:
        """The reference in words, for messages.

        ``label`` reads like an assignment of a secret, so every redaction withholds the text
        around it, and an agent would not learn why a value is unusable.
        """

        if self.kind == "secret":
            return f"secret {self.name}"
        return f"credential {self.name} ({self.field})"


def is_canonical_credential_id(value: object) -> bool:
    """Whether ``value`` is usable as one ID for insert, grant and reference.

    Grants and ``$credential:`` refs normalize whitespace, so an ID with leading or trailing
    whitespace or a control character would be stored under one name and granted under another.
    A ``.`` separates the ID from the field in a ``$credential:<id>.<field>`` reference, so an
    ID containing one could be stored and granted but never referenced.
    """

    return (
        isinstance(value, str)
        and bool(value)
        and value == value.strip()
        and "." not in value
        and all(char.isprintable() for char in value)
    )


def new_stored_value_name() -> str:
    """A name under which one resolved credential travels to an executor, once.

    An executor keeps the values of all its servers and skills in one map. The name is random, so
    neither another server nor a skill can ask for the value.
    """

    return f"{_STORED_VALUE_NAME_PREFIX}{secrets.token_hex(16)}"


def is_stored_value_name(name: str) -> bool:
    """Whether ``name`` has the form of ``new_stored_value_name``."""

    return name.startswith(_STORED_VALUE_NAME_PREFIX)


def parse_value_reference(value: str) -> ValueReference | None:
    """The reference in ``value``, or ``None`` for a literal.

    Raises ``InvalidValueReferenceError`` for a malformed ``$credential:`` reference, so it is
    never passed on as if it were a literal. Everything after the first dot is the field, because
    a vault's custom fields are ``fields.<any name>``.
    """

    if value.startswith(SECRET_REF_PREFIX):
        return ValueReference(kind="secret", name=value[len(SECRET_REF_PREFIX) :])
    prefix, marker, rest = value.partition(CREDENTIAL_REF_PREFIX)
    if not marker:
        return None
    if CREDENTIAL_REF_PREFIX in rest:
        raise InvalidValueReferenceError("A value can hold only one credential reference.")
    credential_id, dot, field = rest.partition(".")
    if not is_canonical_credential_id(credential_id):
        raise InvalidValueReferenceError("The credential reference has no valid credential ID.")
    if not dot or not field.strip():
        raise InvalidValueReferenceError(
            f"The reference to credential {credential_id} must name a field."
        )
    if field == ONE_TIME_FIELD:
        raise InvalidValueReferenceError(
            f"The one-time code of credential {credential_id} cannot be used in a saved "
            "configuration."
        )
    return ValueReference(kind="credential", name=credential_id, field=field, prefix=prefix)
