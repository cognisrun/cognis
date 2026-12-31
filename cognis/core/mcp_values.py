"""Values of MCP server configurations: whose they are, how they reach the MCP process, and why not.

The authority is the MCP server's owner, because one process serves every agent that may use the
server. ``$credential:`` values therefore exist only on private servers, whose owner is also the
owner of the executor; a server shared by an administrator must not be able to read a credential
of whoever runs it.

The controller resolves everything. An executor gets ``$secret:<generated name>`` in the
configuration and the final value under that name in its ``secrets`` map, which every executor
version understands. A server with a value that cannot be resolved is never started.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from cognis.core.value_references import (
    ResolvedValue,
    ValueReferenceError,
    ValueReferenceResolver,
    parse_reference,
)
from cognis.models.credential import CredentialResolution
from cognis.models.tool import MCPAuthConfig, MCPServerConfig, effective_mcp_auth_config
from cognis.ownership import is_shared_owner_email
from cognis.value_refs import (
    SECRET_REF_PREFIX,
    ValueReference,
    new_stored_value_name,
)

# Keys of an executor's ``runtime_metadata``. The state is written only by the replica that owns
# the executor's connection, under that executor's reconcile lock.
MCP_REVISIONS_KEY = "mcp_credential_revisions"
MCP_VALUE_WARNINGS_KEY = "mcp_value_warnings"
# IDs of servers the executor was asked to change and whose outcome is not stored yet.
MCP_UNSETTLED_KEY = "mcp_unsettled_servers"

VALUE_RESOLUTION_PHASE = "value_resolution"
# A server without a token of its own still has a revision: the fingerprint of its values.
_VALUES_TOKEN_ID = "values"
_FINGERPRINT_SEPARATOR = "#"

MCPRevision = dict[str, str | int]

_SECRET_WORDS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL", "AUTHORIZATION")

SHARED_SERVER_MESSAGE = (
    "A shared MCP server cannot use a personal credential. Use a private server instead."
)


@dataclass(frozen=True)
class MCPValueIssue:
    """Why one configured value is not usable, or a warning about it. Never holds the value."""

    field: str
    code: str
    message: str
    severity: Literal["error", "warning"] = "error"
    transient: bool = False

    def as_dict(self) -> dict[str, str]:
        return {
            "field": self.field,
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
        }

    @classmethod
    def from_error(cls, field_name: str, error: ValueReferenceError) -> MCPValueIssue:
        return cls(
            field=field_name, code=error.code, message=error.message, transient=error.transient
        )


@dataclass(frozen=True)
class MCPServerValues:
    """The resolved ``env`` and headers of one server, ready for an executor of any version."""

    env: dict[str, str]
    headers: dict[str, str]
    secrets: dict[str, str] = field(repr=False)
    issues: tuple[MCPValueIssue, ...]
    owner_email: str
    # ``(field, final value)`` of every reference, for the fingerprint and the delivery record.
    references: tuple[tuple[str, ResolvedValue], ...] = field(repr=False)

    @property
    def transient(self) -> bool:
        """Whether every issue can pass by itself, so a running process keeps its values."""

        return bool(self.issues) and all(issue.transient for issue in self.issues)


@dataclass
class ExecutorMCPRuntime:
    """What one executor gets for its MCP servers, and why some of them are left out."""

    owner_email: str = ""
    servers: list[MCPServerConfig] = field(default_factory=list)
    secrets: dict[str, str] = field(default_factory=dict, repr=False)
    # Statuses of servers left out, warnings and credential revisions; free of values.
    metadata: dict[str, Any] = field(default_factory=dict)
    # Issues per server that is left out because of its values.
    issues: dict[str, list[MCPValueIssue]] = field(default_factory=dict)
    uses: dict[str, list[ResolvedValue]] = field(default_factory=dict, repr=False)

    def record_uses(self, providers: Any, server_ids: Iterable[str] | None = None) -> None:
        """Report the vault items an executor got values of: once per item, server and delivery."""

        for server_id in list(self.uses) if server_ids is None else list(server_ids):
            items: dict[str, CredentialResolution] = {}
            for value in self.uses.pop(server_id, []):
                if value.resolution is not None:
                    items[value.resolution.credential_id] = value.resolution
            for resolution in items.values():
                providers.credentials.record_use(resolution, user_email=self.owner_email)


def mcp_value_references(server: Any) -> list[tuple[str, str]]:
    """``(field, raw value)`` of every configured value that is, or looks like, a reference."""

    found: list[tuple[str, str]] = []
    for section, values in (("env", server.env), ("headers", server.headers)):
        for key, value in (values or {}).items():
            if isinstance(value, str) and is_reference_like(value):
                found.append((f"{section}.{key}", value))
    return found


def visible_config_values(values: Mapping[str, str] | None) -> dict[str, str]:
    """``values`` as people and agents may see them.

    A reference is shown, because it names a value and does not hold one. A literal is masked
    when its name suggests a secret.
    """

    return {
        key: "***" if not _is_valid_reference(value) and _names_a_secret(key) else value
        for key, value in (values or {}).items()
    }


def preserve_masked_values(
    values: Mapping[str, str], stored: Mapping[str, str] | None
) -> dict[str, str]:
    """``values`` of an edited form, with every ``***`` replaced by the literal it stands for."""

    return {
        key: str((stored or {}).get(key, "")) if value == "***" else value
        for key, value in values.items()
    }


def visible_auth_config(auth: MCPAuthConfig) -> dict[str, Any]:
    """``auth`` as people and agents may see it; see ``visible_config_values``."""

    payload = auth.model_dump(mode="json")
    if auth.client_secret_ref and not _is_valid_reference(auth.client_secret_ref):
        payload["client_secret_ref"] = "***"
    payload["authorization_params"] = visible_config_values(auth.authorization_params)
    return payload


def preserve_masked_auth(auth: Mapping[str, Any], stored: MCPAuthConfig) -> dict[str, Any]:
    """``auth`` of an edited form, with every ``***`` replaced by what it stands for."""

    result = dict(auth)
    if result.get("client_secret_ref") == "***":
        result["client_secret_ref"] = stored.client_secret_ref
    if isinstance(result.get("authorization_params"), Mapping):
        result["authorization_params"] = preserve_masked_values(
            result["authorization_params"], stored.authorization_params
        )
    return result


def _names_a_secret(key: str) -> bool:
    return any(word in key.upper() for word in _SECRET_WORDS)


def _is_valid_reference(value: str) -> bool:
    try:
        return parse_reference(value) is not None
    except ValueReferenceError:
        return False


def is_reference_like(value: str) -> bool:
    """Whether ``value`` is a reference or a malformed one, which is never a literal."""

    try:
        return parse_reference(value) is not None
    except ValueReferenceError:
        return True


def _header_problem(value: str) -> str | None:
    if not value.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return "contains characters that an HTTP header cannot carry"
    return None


def _env_problem(value: str) -> str | None:
    return "contains a zero byte" if "\x00" in value else None


async def resolve_server_reference(
    raw: str,
    *,
    server_owner_email: str,
    executor_owner_email: str,
    resolver: ValueReferenceResolver,
    controller_sends: bool = False,
) -> tuple[ValueReference, ResolvedValue]:
    """Resolve one reference of a server under its owner's authority.

    Only a shared server, which the instance owns, may name a system secret, and the value goes
    only to a process the instance owns: the controller itself (``controller_sends``) or an
    executor of the instance. On a personal executor a shared server reads only the executor
    owner's own secret of that name, because the owner can read everything sent there.
    """

    reference = parse_reference(raw)
    if reference is None:
        raise ValueReferenceError("value_reference_invalid", "This value must be a reference.")
    shared = is_shared_owner_email(server_owner_email)
    if reference.kind == "credential" and (server_owner_email != executor_owner_email or shared):
        raise ValueReferenceError("mcp_reference_shared_server", SHARED_SERVER_MESSAGE)
    instance_recipient = controller_sends or is_shared_owner_email(executor_owner_email)
    try:
        value = await resolver.resolve(
            reference,
            owner_email=executor_owner_email,
            instance_config=shared and instance_recipient,
        )
    except ValueReferenceError as exc:
        if not (shared and exc.code == "value_system_secret"):
            raise
        failure = ValueReferenceError(
            "mcp_system_secret_personal_executor",
            f"The secret {reference.name} is a system secret, which only executors of the "
            f"instance receive. Store your own secret named {reference.name}, or run this "
            "server on a shared executor.",
        )
    else:
        return reference, value
    raise failure


async def resolve_mcp_server_values(
    server: Any,
    *,
    executor_owner_email: str,
    resolver: ValueReferenceResolver,
    controller_sends: bool = False,
) -> MCPServerValues:
    """Resolve the ``env`` and headers of ``server`` for an executor of ``executor_owner_email``.

    ``controller_sends``: the controller itself sends the values to the server, on behalf of
    ``executor_owner_email``. Literals stay as they are. No database session may be open around
    this call.
    """

    sections: dict[str, dict[str, str]] = {
        "env": dict(server.env or {}),
        "headers": dict(server.headers or {}),
    }
    secrets: dict[str, str] = {}
    issues: list[MCPValueIssue] = []
    references: list[tuple[str, ResolvedValue]] = []
    for name, raw in mcp_value_references(server):
        section, key = name.split(".", 1)
        try:
            reference, value = await resolve_server_reference(
                raw,
                server_owner_email=server.owner_email,
                executor_owner_email=executor_owner_email,
                resolver=resolver,
                controller_sends=controller_sends,
            )
            problem = (_header_problem if section == "headers" else _env_problem)(value.text)
            if problem is not None:
                raise ValueReferenceError(
                    "value_invalid", f"The value of {reference.description} {problem}."
                )
        except ValueReferenceError as exc:
            issues.append(MCPValueIssue.from_error(name, exc))
            continue
        # A stored secret keeps its own name, as it always had.
        secret_name = reference.name if reference.kind == "secret" else new_stored_value_name()
        secrets[secret_name] = value.text
        sections[section][key] = f"{SECRET_REF_PREFIX}{secret_name}"
        references.append((name, value))
    return MCPServerValues(
        env=sections["env"],
        headers=sections["headers"],
        secrets={} if issues else secrets,
        issues=tuple(issues),
        owner_email=executor_owner_email,
        references=() if issues else tuple(references),
    )


def values_fingerprint(
    credentials: Any, server_id: str, values: Iterable[tuple[str, str]]
) -> str | None:
    """A keyed digest of the final values of one server; ``None`` when it has no reference."""

    parts = [part for name, text in sorted(values) for part in (name, text)]
    if not parts:
        return None
    return str(credentials.fingerprint(f"mcp:{server_id}", parts))


def server_revision(base: Mapping[str, Any] | None, fingerprint: str | None) -> MCPRevision | None:
    """What exactly one server runs with: its token, its other referenced values, or both.

    The controller compares it with what the executor reports to see whether a value changed. An
    executor of any version only compares revisions for equality.
    """

    if fingerprint is None:
        return dict(base) if base is not None else None
    token_id = str(base["token_id"]) if base is not None else _VALUES_TOKEN_ID
    version = int(base["token_version"]) if base is not None else 1
    return {
        "token_id": f"{token_id}{_FINGERPRINT_SEPARATOR}{fingerprint}",
        "token_version": version,
    }


def revision_fingerprint(revision: Mapping[str, Any] | None) -> str | None:
    """The fingerprint of the referenced values in ``revision``, if it has one."""

    if revision is None:
        return None
    _, separator, fingerprint = str(revision.get("token_id") or "").partition(
        _FINGERPRINT_SEPARATOR
    )
    return fingerprint if separator else None


def revision_has_token(revision: Mapping[str, Any] | None, base: Mapping[str, Any]) -> bool:
    """Whether ``revision`` carries the token ``base``, whatever the other values are."""

    if revision is None:
        return False
    token_id = str(revision.get("token_id") or "").partition(_FINGERPRINT_SEPARATOR)[0]
    return token_id == base.get("token_id") and revision.get("token_version") == base.get(
        "token_version"
    )


def applied_revision(metadata: Any, server_id: str) -> Mapping[str, Any] | None:
    """The revision an executor runs ``server_id`` with, from its stored runtime state."""

    revisions = metadata.get(MCP_REVISIONS_KEY) if isinstance(metadata, Mapping) else None
    revision = revisions.get(server_id) if isinstance(revisions, Mapping) else None
    return revision if isinstance(revision, Mapping) else None


def unsettled_servers(metadata: Any) -> list[str]:
    """Servers whose last change has no stored outcome yet, from an executor's state."""

    servers = metadata.get(MCP_UNSETTLED_KEY) if isinstance(metadata, Mapping) else None
    return [str(item) for item in servers] if isinstance(servers, list) else []


def with_unsettled(metadata: Any, server_id: str, unsettled: bool) -> dict[str, Any]:
    """An executor's state with ``server_id`` added to or removed from its unsettled servers."""

    others = [item for item in unsettled_servers(metadata) if item != server_id]
    return {**(metadata or {}), MCP_UNSETTLED_KEY: [*others, server_id] if unsettled else others}


def server_uses_references(server: Any) -> bool:
    """Whether a stored value of somebody's can change under this server while it runs."""

    if mcp_value_references(server):
        return True
    auth = effective_mcp_auth_config(server.auth_config, server.headers)
    return auth.type == "credential_bearer"


def value_failure_status(server: Any, issues: Sequence[MCPValueIssue]) -> dict[str, Any]:
    """Runtime status of a server that was not started because of its values."""

    first = issues[0]
    return {
        "server_id": server.server_id,
        "name": server.name,
        "status": "failed",
        "phase": VALUE_RESOLUTION_PHASE,
        "error_class": first.code,
        "message": first.message,
        "retryable": all(issue.transient for issue in issues),
        "value_issues": [issue.as_dict() for issue in issues],
    }


def value_failure_warning(server: Any, issues: Sequence[MCPValueIssue]) -> str:
    return f"MCP server {server.name} is not running: {issues[0].message}"


def runtime_value_issues(
    metadata: Mapping[str, Any] | None, server_id: str
) -> list[dict[str, str]]:
    """The issues one executor's stored runtime state holds for ``server_id``."""

    if not isinstance(metadata, Mapping):
        return []
    raw: list[Any] = []
    for status in metadata.get("mcp_servers") or []:
        if isinstance(status, Mapping) and status.get("server_id") == server_id:
            raw.extend(status.get("value_issues") or [])
    warnings = metadata.get(MCP_VALUE_WARNINGS_KEY)
    if isinstance(warnings, Mapping):
        raw.extend(warnings.get(server_id) or [])
    return [
        {key: str(item.get(key) or "") for key in ("field", "code", "message", "severity")}
        for item in raw
        if isinstance(item, Mapping)
    ]
