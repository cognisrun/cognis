"""Agent tools that manage stored credentials and secrets, never their values.

``change_credential`` is for the credentials an agent is granted. ``manage_credentials`` is a
management tool like the others: off by default, for the owner's main chat, and for everything.
"""

from __future__ import annotations

from typing import Any

from cognis import json_codec as json
from cognis.core.credential_grants import (
    CREDENTIAL_OWNER_MUST_PROVIDE,
    CREDENTIAL_OWNER_UNAVAILABLE,
)
from cognis.core.credential_management import (
    CredentialManagement,
    CredentialManagementError,
    ManagedStore,
)
from cognis.models.agent import AgentDefinition
from cognis.models.tool import (
    NativeToolOperation,
    ToolCapability,
    ToolDefinition,
    ToolMutationKind,
    ToolResult,
    ToolSource,
    ToolValueSemantics,
)

CHANGE_CREDENTIAL = "change_credential"
MANAGE_CREDENTIALS = "manage_credentials"

_ID = {"type": "string", "minLength": 1}
_CONFIRM = {
    "confirmation": {
        "type": "string",
        "description": "Always needed. From get or from the refusal: confirms exactly the value "
        "and the uses shown there. When something uses the value, pass it only after the user "
        "agreed to what stops working.",
    }
}
_CONFIRMED = {"confirmation": "<confirmation from get>"}
_CREDENTIAL = {"credential_id": {**_ID, "description": "Exact ID; never a value."}}
_SECRET: dict[str, Any] = {
    "name": {**_ID, "description": "Exact secret name; never a value."},
    "scope": {
        "type": "string",
        "enum": ["user", "agent", "global", "system"],
        "description": "Needed only when several secrets share the name.",
    },
    "agent_id": {**_ID, "description": "The agent of an agent-scoped secret."},
}
_DESCRIPTION = {"type": ["string", "null"], "description": "null clears it."}
_SEMANTICS = ToolValueSemantics(
    omitted="Omitted fields and metadata keys stay as they are.",
    null="Clears the description, or removes that metadata key.",
    arrays="A metadata array replaces the stored one.",
    concurrency="confirmation stops matching when the uses or the value change; read again then.",
)


def _operation(
    action: str,
    kind: ToolMutationKind,
    summary: str,
    fields: dict[str, Any],
    required: tuple[str, ...],
    example: dict[str, Any],
) -> NativeToolOperation:
    return NativeToolOperation(
        operation=action,
        summary=summary,
        mutation_kind=kind,
        input_schema={
            "type": "object",
            "properties": {"action": {"type": "string", "const": action}, **fields},
            "required": ["action", *required],
            "additionalProperties": False,
        },
        semantics=_SEMANTICS,
        examples=[{"action": action, **example}],
        side_effects=[]
        if kind is ToolMutationKind.READ
        else ["Whatever uses the value loses it as soon as it reads it again."]
        if kind is ToolMutationKind.DELETE
        else ["Changes the stored details only."],
    )


def _credential_operations(prefix: str = "") -> list[NativeToolOperation]:
    example = {"credential_id": "travel-account"}
    confirmed = {**example, **_CONFIRMED}
    return [
        _operation(
            f"{prefix}get",
            ToolMutationKind.READ,
            "Details of a credential and every saved place that uses it: agents, MCP servers, "
            "skills, workflows, schedules and project sources. Scripts and notes are not searched.",
            _CREDENTIAL,
            ("credential_id",),
            example,
        ),
        _operation(
            f"{prefix}update",
            ToolMutationKind.UPDATE,
            "Change the label, the description or single metadata keys. The site a credential is "
            "bound to (domain, origin) changes only together with its value.",
            {
                **_CREDENTIAL,
                "label": {**_ID, "maxLength": 200},
                "description": _DESCRIPTION,
                "metadata": {"type": "object", "description": "Non-secret keys to set."},
            },
            ("credential_id",),
            {**example, "label": "Travel account"},
        ),
        _operation(
            f"{prefix}revoke",
            ToolMutationKind.DELETE,
            "Make a credential unusable for everybody but keep its record. To take it from one "
            "agent only, use manage_agents credentials_revoke.",
            {**_CREDENTIAL, **_CONFIRM},
            ("credential_id",),
            confirmed,
        ),
        _operation(
            f"{prefix}delete",
            ToolMutationKind.DELETE,
            "Delete a credential and its grants. A linked credential loses only the link; the "
            "vault item stays.",
            {**_CREDENTIAL, **_CONFIRM},
            ("credential_id",),
            confirmed,
        ),
        _operation(
            f"{prefix}trash_vault_item",
            ToolMutationKind.DELETE,
            "Move the item behind a linked credential to the trash of the user's vault, never "
            "delete it for good. The link stays, so restoring the item in the vault brings the "
            "credential back. Without a confirmation it changes nothing and returns one with "
            "every use; get does not return this one. Only when the user asked to remove the "
            "item itself, and only on a vault connection its owner opened for changes.",
            {**_CREDENTIAL, **_CONFIRM},
            ("credential_id",),
            {**example, "confirmation": "<confirmation from the first call>"},
        ),
    ]


CHANGE_CREDENTIAL_TOOL = ToolDefinition(
    name=CHANGE_CREDENTIAL,
    description=(
        "Inspect, relabel, revoke or delete a stored credential this agent may use; get shows "
        "what uses it. Find credentials with list_credentials. Values are never shown or "
        "accepted: request_credential with the same credential_id asks the user for a new one. "
        "Revoke and delete need the confirmation from get; without it they change nothing and "
        "return the uses with one. When something else uses the credential, tell the user what "
        "will stop working and pass the confirmation only after their consent."
    ),
    parameters={},
    native_operations=_credential_operations(),
    source=ToolSource(type="builtin"),
    category="system",
    profile_group="system",
    read_only=False,
    capabilities=[ToolCapability.WRITE],
    non_bypassable=True,
    timeout_seconds=120,
    max_result_size=100_000,
)

MANAGE_CREDENTIALS_TOOL = ToolDefinition(
    name=MANAGE_CREDENTIALS,
    description=(
        "Manage every stored credential and secret of the user: list them with what uses each "
        "and which look like duplicates, edit, revoke and delete. Values are never shown or "
        "accepted: request_credential asks the user for one (store='secrets' for a secret). "
        "Revoke and delete need the confirmation from get; without it they change nothing and "
        "return the uses with one. When something uses the value, pass it only after the user's "
        "consent. System values and tokens Cognis generated are read-only. Root owner primary "
        "chats only; explicit agent opt-in required. Call describe_tool for the exact action "
        "schema before mutation."
    ),
    parameters={},
    native_operations=[
        _operation(
            "credentials_list",
            ToolMutationKind.READ,
            "List credentials with used_by and similar_to. An empty used_by means nothing saved "
            "uses it.",
            {
                "domain": {
                    "type": "string",
                    "description": "Site or URL; also finds its subdomains.",
                },
                "query": {"type": "string", "description": "Part of the ID or the label."},
                "kind": {"type": "string"},
            },
            (),
            {},
        ),
        *_credential_operations("credentials_"),
        _operation(
            "secrets_list",
            ToolMutationKind.READ,
            "List secrets with used_by and similar_to.",
            {},
            (),
            {},
        ),
        _operation(
            "secrets_get",
            ToolMutationKind.READ,
            "Details of a secret and every agent, MCP server, channel, LLM provider and web "
            "search that uses it.",
            _SECRET,
            ("name",),
            {"name": "example_api_key"},
        ),
        _operation(
            "secrets_update",
            ToolMutationKind.UPDATE,
            "Change the description of a secret.",
            {**_SECRET, "description": _DESCRIPTION},
            ("name", "description"),
            {"name": "example_api_key", "description": "API key of the example service"},
        ),
        _operation(
            "secrets_revoke",
            ToolMutationKind.DELETE,
            "Remove the value of a secret but keep its record, for a new value later. Agents "
            "that listed the secret need it assigned again then.",
            {**_SECRET, **_CONFIRM},
            ("name",),
            {"name": "example_api_key", **_CONFIRMED},
        ),
        _operation(
            "secrets_delete",
            ToolMutationKind.DELETE,
            "Delete a secret.",
            {**_SECRET, **_CONFIRM},
            ("name",),
            {"name": "example_api_key", **_CONFIRMED},
        ),
    ],
    source=ToolSource(type="builtin"),
    category="system_management",
    profile_group="system",
    read_only=False,
    capabilities=[ToolCapability.PRIVILEGED, ToolCapability.WRITE],
    non_bypassable=True,
    timeout_seconds=120,
    max_result_size=100_000,
)


def credential_tools() -> list[ToolDefinition]:
    """Return the tool every agent has for its own credentials."""

    return [CHANGE_CREDENTIAL_TOOL]


async def run_credential_action(
    service: CredentialManagement, store: ManagedStore, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Run one validated action of either tool."""

    action = str(arguments["action"])
    if action.startswith("secrets_"):
        if store.granted is not None:
            raise ValueError("Secrets are managed only for the whole store")
        return await _run_secret_action(service, store, action, arguments)
    operation = action.removeprefix("credentials_")
    if operation == "list":
        filters = {key: arguments.get(key) for key in ("domain", "query", "kind")}
        return {"credentials": await service.list_credentials(store, **filters)}
    credential_id = str(arguments["credential_id"])
    if operation == "get":
        return {"credential": await service.get_credential(store, credential_id)}
    if operation == "update":
        changes = {
            key: arguments[key] for key in ("label", "description", "metadata") if key in arguments
        }
        return {"credential": await service.update_credential(store, credential_id, changes)}
    removals = {
        "revoke": service.revoke_credential,
        "delete": service.delete_credential,
        "trash_vault_item": service.trash_vault_item,
    }
    if remove := removals.get(operation):
        return await remove(store, credential_id, confirmation=arguments.get("confirmation"))
    raise ValueError("Unknown credential operation")


async def _run_secret_action(
    service: CredentialManagement, store: ManagedStore, action: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    if action == "secrets_list":
        return {"secrets": await service.list_secrets(store)}
    name = str(arguments["name"])
    which = {"scope": arguments.get("scope"), "agent_id": arguments.get("agent_id")}
    if action == "secrets_get":
        return {"secret": await service.get_secret(store, name, **which)}
    if action == "secrets_update":
        return {
            "secret": await service.update_secret(
                store, name, description=arguments["description"], **which
            )
        }
    if action in {"secrets_revoke", "secrets_delete"}:
        remove = service.revoke_secret if action == "secrets_revoke" else service.delete_secret
        return await remove(store, name, confirmation=arguments.get("confirmation"), **which)
    raise ValueError("Unknown secret operation")


def credential_error_result(error: CredentialManagementError) -> ToolResult:
    """The refusal of an action, with everything the agent needs to go on."""

    return ToolResult(
        output=json.dumps({"error": error.message, "code": error.code, **error.details}),
        is_error=True,
        metadata={"code": error.code},
    )


async def handle_change_credential(
    *,
    arguments: dict[str, Any],
    service: CredentialManagement,
    agent: AgentDefinition,
    user_email: str,
    credential_owner_email: str | None,
) -> ToolResult:
    """Run ``change_credential`` in the acting user's own store.

    The values of a shared agent on its owner's executor belong to that owner, so nobody else
    changes them.
    """

    if credential_owner_email != user_email:
        unavailable = credential_owner_email is None
        return credential_error_result(
            CredentialManagementError(
                CREDENTIAL_OWNER_UNAVAILABLE if unavailable else CREDENTIAL_OWNER_MUST_PROVIDE,
                "This turn has no credential owner: the agent's executor scope is not resolved."
                if unavailable
                else "This agent uses its owner's credentials; only the owner can change them.",
            )
        )
    granted = agent.permissions.allowed_credentials if agent.permissions else []
    store = ManagedStore(user_email, agent.agent_id, granted=frozenset(granted))
    try:
        return ToolResult(output=json.dumps(await run_credential_action(service, store, arguments)))
    except CredentialManagementError as exc:
        return credential_error_result(exc)
