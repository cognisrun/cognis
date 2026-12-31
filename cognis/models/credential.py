"""Domain models for agent-facing credentials."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field

from cognis.value_refs import is_canonical_credential_id as is_canonical_credential_id

CredentialKind = Literal[
    "text",
    "token",
    "username_password",
    "totp_seed",
    "recovery_codes",
    "browser_storage_state",
    "claude_code_profile",
    "bitwarden_account",
]

SUPPORTED_CREDENTIAL_KINDS = get_args(CredentialKind)

BITWARDEN_ACCOUNT_KIND = "bitwarden_account"
BITWARDEN_ACCOUNT_FIELDS = ("email", "client_id", "client_secret", "master_password")
# Kinds only the owner may create and use. Agents can neither request, be granted nor
# resolve them: they unlock the owner's whole vault.
USER_ONLY_CREDENTIAL_KINDS = frozenset({BITWARDEN_ACCOUNT_KIND})
AGENT_CREDENTIAL_KINDS = tuple(
    kind for kind in SUPPORTED_CREDENTIAL_KINDS if kind not in USER_ONLY_CREDENTIAL_KINDS
)


class CredentialGrantError(ValueError):
    """An owner-scoped credential assignment was denied."""


CredentialStatus = Literal["active", "expired", "revoked", "invalid"]


class CredentialRecord(BaseModel):
    """Structured credential record stored by Cognis."""

    credential_id: str
    user_email: str
    scope: str = "user"
    agent_id: str | None = None
    kind: CredentialKind
    label: str
    description: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    # "builtin" rows hold an encrypted payload; any other source resolves values externally.
    source: str = "builtin"
    # The vault connection of a linked credential (never the item); None when built in.
    connection_id: str | None = None
    field_names: list[str] = Field(default_factory=list)
    # The stored row: another one after a delete, also under the same credential ID.
    instance_id: str | None = Field(default=None, exclude=True, repr=False)
    version: int = 1
    status: CredentialStatus = "active"
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_verified_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class CredentialResolution(BaseModel):
    """Transient resolved credential field used for execution."""

    credential_id: str
    field: str | None = None
    value: Any = Field(repr=False)
    version: int = 1
    instance_id: str | None = None
    # Where a linked value was read, so its use can be reported later. A locator of a secret:
    # never dumped, printed or logged.
    linked_source: str | None = Field(default=None, exclude=True, repr=False)
    linked_ref: dict[str, str] | None = Field(default=None, exclude=True, repr=False)
    # The websites the vault item listed when this very value was read from it.
    linked_websites: tuple[str, ...] = Field(default=(), exclude=True, repr=False)


class SourceConfirmation:
    """A unit of work whose linked values their source must confirm after it began.

    A replica reads linked values from its own copy of the source, so a copy that was not checked
    lately can hold a value that another replica already replaced. Reads that pass the same
    instance share one check; a read fails when the source cannot confirm its values.
    """


class CredentialBinding(BaseModel):
    """An authorized reference without its value: which stored credential it names now."""

    credential_id: str
    source: str
    version: int
    instance_id: str


class CredentialAccessError(Exception):
    """Recoverable credential access failure that should surface as a tool error.

    ``reason`` is a typed code of why an external source could not answer (for example
    ``auth_failed`` or ``unreachable``), never a server message.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        credential_id: str | None = None,
        field: str | None = None,
        hint: str | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.credential_id = credential_id
        self.field = field
        self.hint = hint
        self.reason = reason


# ``metadata.purpose`` of an executor token that Cognis generated and stored for an agent.
EXECUTOR_TOKEN_PURPOSE = "executor_provisioning"
AUTH_CHALLENGE_CREDENTIAL_PREFIX = "challenge_"
# Metadata that marks the answer to an auth challenge. Only the challenge
# resolution writes it, so resolution can trust it.
AUTH_CHALLENGE_METADATA_KEYS = frozenset({"ephemeral", "notification_id"})


def is_auth_challenge_answer(credential_id: str, metadata: Mapping[str, Any] | None) -> bool:
    """Whether a stored row is the answer to a sign-in challenge, not a credential.

    It belongs to that challenge alone and expires within minutes, so nobody lists or manages
    it. The ID alone does not tell: before the prefix was reserved, a person could use it.
    """

    return credential_id.startswith(
        AUTH_CHALLENGE_CREDENTIAL_PREFIX
    ) and AUTH_CHALLENGE_METADATA_KEYS.issubset(metadata or {})


def reserved_credential_write_error(
    credential_id: str, metadata: Mapping[str, Any] | None
) -> str | None:
    """Why an ordinary credential write may not use these values, or ``None``.

    The auth-challenge namespace (``challenge_*`` IDs and their marking
    metadata) belongs to the challenge resolution path alone.
    """

    if credential_id.startswith(AUTH_CHALLENGE_CREDENTIAL_PREFIX):
        return (
            f"Credential IDs starting with '{AUTH_CHALLENGE_CREDENTIAL_PREFIX}' are reserved "
            "for authentication challenge responses."
        )
    reserved = sorted(AUTH_CHALLENGE_METADATA_KEYS.intersection(metadata or {}))
    if reserved:
        return (
            f"Credential metadata keys {', '.join(reserved)} are reserved for "
            "authentication challenge responses."
        )
    return None


def credential_use_error(
    credential: Any,
    *,
    credential_id: str,
    agent_id: str,
    allowed_credentials: Collection[str],
) -> CredentialAccessError | None:
    """Why an agent may not use a stored credential now, or ``None`` when it may.

    The single eligibility rule for resolution and for reporting usability:
    the agent's allowlist, agent scope, status and expiry. ``credential`` is a
    stored row or :class:`CredentialRecord`; the caller checks the allowlist
    before it reads the store.
    """

    if credential_id not in allowed_credentials:
        return CredentialAccessError(
            "credential_not_allowed",
            f"Credential not allowed for agent: {credential_id}",
            credential_id=credential_id,
        )
    if credential.kind in USER_ONLY_CREDENTIAL_KINDS:
        return CredentialAccessError(
            "credential_not_allowed",
            f"Credential not allowed for agent: {credential_id}",
            credential_id=credential_id,
        )
    if credential.scope == "agent" and credential.agent_id != agent_id:
        return CredentialAccessError(
            "credential_not_allowed",
            f"Credential not scoped to agent: {credential_id}",
            credential_id=credential_id,
        )
    return credential_state_error(credential, credential_id=credential_id)


def credential_state_error(credential: Any, *, credential_id: str) -> CredentialAccessError | None:
    """Why a stored credential is not usable now by anybody: its status or expiry."""

    if credential.status != "active":
        return CredentialAccessError(
            "credential_inactive",
            f"Credential is not active: {credential_id}",
            credential_id=credential_id,
        )
    expires_at = credential.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= datetime.now(UTC):
            return CredentialAccessError(
                "credential_expired",
                f"Credential expired: {credential_id}",
                credential_id=credential_id,
            )
    return None
