"""Resolve the references of a user's own configuration to values.

One resolver for every configuration that names a stored value instead of holding it: an old
``$secret:NAME`` (the secrets store) and ``$credential:<id>.<field>`` (an internal credential or
a linked vault item). It answers for an owner, never for an agent: whether an agent may put a
reference into a configuration is decided when the configuration is written.

A ``$secret:`` reference reads the owner's own secrets. System secrets belong to the instance:
only configuration the instance owns (``instance_config``) may name one, because a user's
configuration sends its values where the user chooses.

Every failure is a ``ValueReferenceError`` with a stable code and a readable message that names
the reference and never a value or a provider message. Callers must not go on with an empty or a
literal value instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from cognis.logging import get_logger
from cognis.models.credential import (
    CredentialAccessError,
    CredentialResolution,
    SourceConfirmation,
)
from cognis.providers.secrets.protocol import SystemSecretNotAvailable
from cognis.value_refs import (
    InvalidValueReferenceError,
    ValueReference,
    parse_value_reference,
)

_logger = get_logger(__name__)

# A vault that refused the stored sign-in needs its owner; anything else can pass by itself.
_VAULT_SIGN_IN_REASONS = frozenset(
    {"auth_failed", "account_missing", "account_invalid", "unsupported_kdf"}
)


class ValueReferenceError(Exception):
    """A reference has no usable value now.

    ``transient`` means the value may still be valid and only cannot be read at the moment, so a
    process that already runs with it must be left alone.
    """

    def __init__(self, code: str, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.transient = transient


@dataclass(frozen=True)
class ResolvedValue:
    """A final value, literal prefix included. Its secret part is never printed."""

    text: str = field(repr=False)
    # Set when a credential was read; reports the use to a linked item's vault.
    resolution: CredentialResolution | None = field(default=None, repr=False)


def parse_reference(value: str) -> ValueReference | None:
    """``parse_value_reference`` with this module's error type."""

    failure: str | None = None
    try:
        return parse_value_reference(value)
    except InvalidValueReferenceError as exc:
        failure = str(exc)
    raise ValueReferenceError("value_reference_invalid", failure)


def credential_reference_error(error: CredentialAccessError, *, what: str) -> ValueReferenceError:
    """The reason of a refused or failed credential read of ``what``, in the owner's words."""

    name = f"Credential {error.credential_id}" if error.credential_id else "The credential"
    if error.code in {"credential_source_unavailable", "credential_source_stale"}:
        if error.reason in _VAULT_SIGN_IN_REASONS:
            return ValueReferenceError(
                "value_vault_login_failed",
                f"The vault refused the stored sign-in, so {what} cannot be read. "
                "Check the vault connection in Settings.",
                transient=True,
            )
        if error.reason == "connection_missing":
            return ValueReferenceError(
                "value_vault_disconnected",
                f"The vault connection of {what} is disabled or was removed.",
            )
        return ValueReferenceError(
            "value_vault_unavailable",
            f"The vault is not reachable, so {what} cannot be read. Cognis keeps trying.",
            transient=True,
        )
    messages = {
        "credential_not_found": ("value_not_found", f"{name} does not exist."),
        "credential_inactive": ("value_inactive", f"{name} was revoked or is not active."),
        "credential_expired": ("value_expired", f"{name} has expired."),
        "credential_source_item_missing": (
            "value_item_missing",
            f"The vault item of {what} no longer exists or is not shared with this account.",
        ),
        "credential_field_not_found": (
            "value_field_missing",
            f"The item of {what} has no such field.",
        ),
        "credential_field_not_allowed": (
            "value_field_hidden",
            f"The vault does not let this account read {what}.",
        ),
        "credential_agent_scoped": (
            "value_agent_scoped",
            f"{name} belongs to one agent and cannot be used in a shared configuration.",
        ),
    }
    code, message = messages.get(error.code, ("value_not_allowed", f"{name} cannot be used here."))
    return ValueReferenceError(code, message)


class ValueReferenceResolver:
    """Resolves references for one unit of work and reads every stored value only once.

    The cache lives as long as the instance, so create one per configure, reload or check; never
    keep one, or a changed value would not be seen. No database session may be open around
    ``resolve``: a linked item can wait on the network.

    With ``confirm`` a vault must confirm its values after the resolver was created; see
    ``SourceConfirmation``.
    """

    def __init__(self, *, secrets: Any, credentials: Any, confirm: bool = False) -> None:
        self._secrets = secrets
        self._credentials = credentials
        self.confirmation = SourceConfirmation() if confirm else None
        self._cache: dict[tuple[str, str, bool], ResolvedValue | ValueReferenceError] = {}

    async def resolve(
        self, reference: ValueReference, *, owner_email: str, instance_config: bool = False
    ) -> ResolvedValue:
        """The value of ``reference`` in ``owner_email``'s stores, or ``ValueReferenceError``.

        ``instance_config``: the configuration that names it belongs to the instance, so a system
        secret of that name may be used when ``owner_email`` has none.
        """

        key = (owner_email, reference.label, instance_config)
        found = self._cache.get(key)
        if found is None:
            try:
                found = await self._read(reference, owner_email, instance_config)
            except ValueReferenceError as exc:
                found = exc
            self._cache[key] = found
        if isinstance(found, ValueReferenceError):
            raise ValueReferenceError(found.code, found.message, transient=found.transient)
        if not reference.prefix:
            return found
        return ResolvedValue(text=reference.prefix + found.text, resolution=found.resolution)

    def record_use(self, value: ResolvedValue, *, owner_email: str) -> None:
        """Report that ``value`` was handed over to the program that uses it."""

        if value.resolution is not None:
            self._credentials.record_use(value.resolution, user_email=owner_email)

    async def _read(
        self, reference: ValueReference, owner_email: str, instance_config: bool
    ) -> ResolvedValue:
        resolution: CredentialResolution | None = None
        failure: ValueReferenceError | None = None
        text: Any = None
        try:
            if reference.kind == "secret":
                text = await self._secrets.get_secret(
                    reference.name, owner_email, include_system=instance_config
                )
            else:
                resolution = await self._credentials.resolve_owner_value(
                    reference.name,
                    reference.field,
                    user_email=owner_email,
                    confirm=self.confirmation,
                )
                text = resolution.value
        except SystemSecretNotAvailable as exc:
            failure = ValueReferenceError("value_system_secret", exc.message)
        except KeyError:
            failure = ValueReferenceError(
                "value_not_found",
                f"The stored secret {reference.name} does not exist or was revoked.",
            )
        except CredentialAccessError as exc:
            failure = credential_reference_error(exc, what=reference.description)
        except Exception as exc:
            # The provider's message can hold secret-bearing data: class only.
            _logger.warning(
                "value reference: read failed",
                extra={
                    "extra_data": {
                        "reference": reference.label,
                        "user_email": owner_email,
                        "error_class": type(exc).__name__,
                    }
                },
            )
            failure = ValueReferenceError(
                "value_unavailable",
                f"The value of {reference.description} cannot be read right now. Cognis keeps trying.",
                transient=True,
            )
        # Raised outside the handlers, so the chain holds no provider exception.
        if failure is not None:
            raise failure
        if not isinstance(text, str):
            raise ValueReferenceError(
                "value_invalid", f"The value of {reference.description} is not a text."
            )
        if not text:
            raise ValueReferenceError(
                "value_empty", f"The value of {reference.description} is empty."
            )
        return ResolvedValue(text=text, resolution=resolution)
