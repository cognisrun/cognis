"""Managing stored credentials and secrets for a person, through one of their agents.

The operations read and change what is known about a stored value, or remove it. None of them
takes or returns a value: a person types one into the form of ``request_credential``, or it stays
in their vault. A removal always needs a confirmation bound to the value and the uses the caller
was shown, so a call that is repeated later never removes a value stored in between. Revoking or
deleting a linked credential removes only the link; ``trash_vault_item`` is the one operation
that touches the item in the vault.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis import json_codec as json
from cognis.core.credential_grants import current_credential_grants, remove_secret_grants
from cognis.core.credential_search import (
    credential_matches_site,
    similar_credentials,
    similar_secrets,
)
from cognis.core.stored_value_uses import StoredValueUses, ValueUse, find_stored_value_uses
from cognis.models.credential import (
    AUTH_CHALLENGE_METADATA_KEYS,
    EXECUTOR_TOKEN_PURPOSE,
    USER_ONLY_CREDENTIAL_KINDS,
    CredentialAccessError,
    CredentialRecord,
    is_auth_challenge_answer,
)
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.providers.llm import anthropic_subscription, chatgpt_oauth, claude_code_sign_in
from cognis.store.models import AuditLog, LLMProvider, Secret, User

BUILTIN_SOURCE = "builtin"
# Metadata that decides which site may receive the value. It changes only together with the
# value, which the person enters.
SITE_METADATA_KEYS = frozenset({"domain", "origin"})
_FIXED_METADATA_KEYS = SITE_METADATA_KEYS | AUTH_CHALLENGE_METADATA_KEYS | {"purpose"}

# Also covers tokens left over from a provider that no longer exists.
_OAUTH_SECRET_PREFIXES = (
    f"{chatgpt_oauth.CHATGPT_OAUTH_SECRET_PREFIX}_",
    f"{anthropic_subscription.ANTHROPIC_SUBSCRIPTION_SECRET_PREFIX}_",
    f"{claude_code_sign_in.SECRET_PREFIX}_",
)

_PROTECTED_MESSAGES = {
    "vault_account": "This is the sign-in of a vault connection. The user manages it in Settings.",
    "executor_token": "Cognis generated this executor token. Manage it with the executor.",
    "system": "This is a system value. An administrator manages it in Settings.",
    "oauth": "Cognis keeps this sign-in token itself. Disconnect the provider instead.",
}


class CredentialManagementError(Exception):
    """A refused operation. ``code``, ``message`` and ``details`` are safe to show the agent."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


@dataclass(frozen=True)
class ManagedStore:
    """Whose stored values an agent manages, and which of them.

    ``granted`` limits the agent to the credentials it may use. ``None`` means every credential
    and every secret of the owner; ``system`` adds the system secrets to what can be read.
    """

    owner_email: str
    agent_id: str
    granted: frozenset[str] | None = None
    system: bool = False


def _credential_protection(record: CredentialRecord) -> str | None:
    if record.kind in USER_ONLY_CREDENTIAL_KINDS:
        return "vault_account"
    if record.metadata.get("purpose") == EXECUTOR_TOKEN_PURPOSE:
        return "executor_token"
    return None


async def oauth_secret_names(session: AsyncSession, owner_email: str) -> set[str]:
    """Names under which Cognis keeps the sign-in tokens of the owner's LLM providers."""

    providers = (
        await session.execute(select(LLMProvider).where(LLMProvider.owner_email == owner_email))
    ).scalars()
    names: set[str] = set()
    for provider in providers:
        auth = (provider.config or {}).get("auth_config")
        if isinstance(auth, dict) and auth.get("mode") == "oauth":
            for module in (chatgpt_oauth, anthropic_subscription):
                names.add(module.oauth_token_secret_name(provider))
                names.add(module.oauth_pending_secret_name(provider))
    return names


def _secret_protection(
    owner_email: str, name: str, scope: str, oauth_names: set[str]
) -> str | None:
    if name in oauth_names or name.startswith(_OAUTH_SECRET_PREFIXES):
        return "oauth"
    return "system" if owner_email == SYSTEM_USER_EMAIL or scope == "system" else None


def require_changeable_secret(
    owner_email: str, name: str, scope: str, oauth_names: set[str]
) -> None:
    """Refuse a secret that an agent may not write or delete."""

    _refuse_protected(_secret_protection(owner_email, name, scope, oauth_names))


def _confirmation_of(identity: list[Any], uses: Iterable[ValueUse]) -> str:
    seen = json.dumps([identity, [use.as_dict() for use in uses]])
    return hashlib.sha256(seen.encode()).hexdigest()[:16]


def _timestamp(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


class CredentialManagement:
    """The operations behind ``change_credential`` and ``manage_credentials``."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        credentials: EncryptedDBCredentialsProvider,
        *,
        values_changed: Callable[[str], None],
    ) -> None:
        self._session_factory = session_factory
        self._credentials = credentials
        # Tells running consumers of the owner's values (MCP servers) to look again.
        self._values_changed = values_changed

    async def list_credentials(
        self,
        store: ManagedStore,
        *,
        domain: str | None = None,
        query: str | None = None,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        """Every credential of the store with what uses it and which others look alike."""

        records = [
            record
            for record in await self._credentials.list_credentials(store.owner_email)
            if self._visible(store, record)
        ]
        uses = await self._uses(store, {record.credential_id for record in records})
        needle = (query or "").strip().casefold()
        found = []
        for record in records:
            if kind is not None and record.kind != kind:
                continue
            if domain is not None and not credential_matches_site(record.metadata, domain):
                continue
            if needle and not any(
                needle in text.casefold() for text in (record.credential_id, record.label)
            ):
                continue
            view = self._credential_view(record)
            view["used_by"] = _summary(uses.of_credential(record.credential_id))
            similar = similar_credentials(
                records,
                credential_id=record.credential_id,
                kind=record.kind,
                label=record.label,
                metadata=record.metadata,
            )
            if similar:
                view["similar_to"] = [match.record.credential_id for match in similar]
            found.append(view)
        return found

    async def get_credential(self, store: ManagedStore, credential_id: str) -> dict[str, Any]:
        """One credential with everything that uses it, and the confirmation for its removal."""

        self._require_granted(store, credential_id)
        async with self._session_factory() as session:
            await self._require_current_grant(session, store, credential_id)
        record = self._require_visible(
            store,
            credential_id,
            await self._credentials.get_credential(credential_id, store.owner_email),
        )
        uses = (await self._uses(store, {credential_id})).of_credential(credential_id)
        view = {**self._credential_view(record), "used_by": [use.as_dict() for use in uses]}
        if "protected" not in view:
            view["confirmation"] = self._credential_confirmation(record, self._others(store, uses))
        return view

    async def update_credential(
        self, store: ManagedStore, credential_id: str, changes: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Change the label, the description or single metadata keys (``None`` removes one)."""

        metadata_changes = dict(changes.get("metadata") or {})
        fixed = sorted(_FIXED_METADATA_KEYS.intersection(metadata_changes))
        if fixed:
            raise CredentialManagementError(
                "credential_metadata_fixed",
                f"{', '.join(fixed)} cannot be changed alone, because it decides where the value "
                "may be used. Ask the user to enter the value again with request_credential, the "
                "same credential_id and the new metadata.",
            )
        async with self._session_factory() as session, session.begin():
            record = await self._locked_credential(session, store, credential_id)
            metadata = {**record.metadata, **metadata_changes}
            updated: CredentialRecord = await self._credentials.update_credential_details_in(
                session,
                credential_id,
                store.owner_email,
                label=changes.get("label", record.label),
                description=changes.get("description", record.description),
                metadata={key: value for key, value in metadata.items() if value is not None},
            )
            self._audit(session, store, "update", credential_id=credential_id)
        return self._credential_view(updated)

    async def revoke_credential(
        self, store: ManagedStore, credential_id: str, *, confirmation: str | None = None
    ) -> dict[str, Any]:
        """Make a credential unusable but keep its record. A new value makes it active again."""

        return await self._remove_credential(store, credential_id, "revoke", confirmation)

    async def delete_credential(
        self, store: ManagedStore, credential_id: str, *, confirmation: str | None = None
    ) -> dict[str, Any]:
        """Delete a credential and its grants. Of a linked one only the link goes."""

        return await self._remove_credential(store, credential_id, "delete", confirmation)

    async def _remove_credential(
        self, store: ManagedStore, credential_id: str, operation: str, confirmation: str | None
    ) -> dict[str, Any]:
        try:
            async with self._session_factory() as session, session.begin():
                record = await self._locked_credential(session, store, credential_id)
                found = await find_stored_value_uses(
                    session, owner_email=store.owner_email, credential_ids={credential_id}
                )
                others = self._others(store, found.of_credential(credential_id))
                _require_confirmation(
                    f"Credential {credential_id}",
                    others,
                    self._credential_confirmation(record, others),
                    confirmation,
                )
                remove = (
                    self._credentials.revoke_credential_in
                    if operation == "revoke"
                    else self._credentials.delete_credential_in
                )
                await remove(session, credential_id, store.owner_email)
                self._audit(
                    session, store, operation, credential_id=credential_id, uses=len(others)
                )
        except CredentialAccessError as exc:
            raise CredentialManagementError(exc.code, exc.message) from exc
        self._values_changed(store.owner_email)
        result: dict[str, Any] = {
            "credential_id": credential_id,
            "status": "revoked" if operation == "revoke" else "deleted",
            "stopped_uses": [use.as_dict() for use in others],
        }
        if record.source != BUILTIN_SOURCE:
            result["vault_item_kept"] = True
        return result

    async def trash_vault_item(
        self, store: ManagedStore, credential_id: str, *, confirmation: str | None = None
    ) -> dict[str, Any]:
        """Move the vault item behind a linked credential to the vault's trash.

        The links stay, so an item the user restores in the vault works again. The confirmation
        binds the state of the item and the uses of every credential linked to it. The vault is
        not part of the transaction that checks them; it refuses an item that changed since.
        """

        self._require_granted(store, credential_id)
        async with self._session_factory() as session:
            await self._require_current_grant(session, store, credential_id)
        self._require_visible(
            store,
            credential_id,
            await self._credentials.get_credential(credential_id, store.owner_email),
        )
        linked = await self._credentials.linked_item(credential_id, store.owner_email)
        if linked is None:
            raise CredentialManagementError(
                "credential_not_linked",
                f"Cognis itself keeps credential {credential_id}; there is no vault item. Use "
                "delete to remove it.",
            )
        try:
            connection = await self._credentials.resolve_store(
                store.owner_email, linked.external_ref["connection_id"]
            )
            if connection.read_only:
                raise CredentialManagementError(
                    "vault_read_only",
                    f"The connection to the vault {connection.name} is read-only, so nothing was "
                    "changed. Its owner can allow changes in Settings.",
                )
            item = await self._credentials.describe_external_item(
                store.owner_email, linked.external_ref
            )
            async with self._session_factory() as session, session.begin():
                record = await self._locked_credential(session, store, credential_id)
                siblings = await self._credentials.credentials_of_item_in(
                    session, store.owner_email, linked.external_ref
                )
                if credential_id not in siblings:
                    raise CredentialManagementError(
                        "stored_value_changed",
                        f"Credential {credential_id} no longer stands for this vault item.",
                    )
                found = await find_stored_value_uses(
                    session, owner_email=store.owner_email, credential_ids=set(siblings)
                )
                others = [
                    use
                    for sibling in siblings
                    for use in (
                        self._others(store, found.of_credential(sibling))
                        if sibling == credential_id
                        else found.of_credential(sibling)
                    )
                ]
                identity = [
                    "vault_item",
                    connection.vault,
                    item.item_id,
                    _timestamp(item.revision),
                    record.version,
                ]
                _require_confirmation(
                    f"The vault item {item.name}",
                    others,
                    _confirmation_of(identity, others),
                    confirmation,
                )
            outcome = "unknown"
            try:
                await self._credentials.trash_external_item(
                    store.owner_email,
                    linked.external_ref,
                    vault=connection.vault,
                    expected_revision=item.revision,
                )
                outcome = "trashed"
            except CredentialAccessError as exc:
                outcome = exc.code
                raise
            finally:
                async with self._session_factory() as session, session.begin():
                    self._audit(
                        session,
                        store,
                        "trash_vault_item",
                        credential_id=credential_id,
                        uses=len(others),
                        outcome=outcome,
                    )
                # Also when the outcome is unknown: running consumers look again.
                self._values_changed(store.owner_email)
        except CredentialAccessError as exc:
            raise CredentialManagementError(exc.code, exc.message) from None
        return {
            "credential_id": credential_id,
            "vault_item": "in_trash",
            "store_name": connection.name,
            "item_name": item.name,
            "linked_credentials_kept": siblings,
            "stopped_uses": [use.as_dict() for use in others],
        }

    async def list_secrets(self, store: ManagedStore) -> list[dict[str, Any]]:
        """Every stored secret, with what uses it and which others look alike."""

        async with self._session_factory() as session:
            rows = await self._secret_rows(session, store)
            oauth_names = await oauth_secret_names(session, store.owner_email)
            uses = await find_stored_value_uses(
                session, owner_email=store.owner_email, credential_ids=()
            )
        known = [
            {"name": row.name, "scope": row.scope, "agent_id": row.agent_id, "row": row}
            for row in rows
        ]
        found = []
        for row in rows:
            view = self._secret_view(row, oauth_names)
            view["used_by"] = _summary(_secret_uses(uses, row))
            similar = similar_secrets(known, name=row.name, scope=row.scope, agent_id=row.agent_id)
            if similar:
                view["similar_to"] = [
                    f"{match.record['name']} ({match.record['scope']})" for match in similar
                ]
            found.append(view)
        return found

    async def get_secret(
        self,
        store: ManagedStore,
        name: str,
        *,
        scope: str | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """One secret with everything that uses it, and the confirmation for its removal."""

        async with self._session_factory() as session:
            row = await self._secret_row(session, store, name, scope, agent_id)
            view = self._secret_view(row, await oauth_secret_names(session, store.owner_email))
            uses = await find_stored_value_uses(
                session, owner_email=store.owner_email, credential_ids=()
            )
        found = _secret_uses(uses, row)
        view["used_by"] = [use.as_dict() for use in found]
        if "protected" not in view:
            view["confirmation"] = _secret_confirmation(row, found)
        return view

    async def update_secret(
        self,
        store: ManagedStore,
        name: str,
        *,
        description: str | None,
        scope: str | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Change the description of a secret."""

        async with self._session_factory() as session, session.begin():
            row, oauth_names = await self._locked_secret(session, store, name, scope, agent_id)
            row.description = description
            await session.flush()
            await session.refresh(row)
            self._audit(session, store, "update", secret_name=name, scope=row.scope)
        return self._secret_view(row, oauth_names)

    async def revoke_secret(
        self,
        store: ManagedStore,
        name: str,
        *,
        scope: str | None = None,
        agent_id: str | None = None,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Remove the value of a secret but keep its record. A new value makes it usable again."""

        return await self._remove_secret(store, name, "revoke", scope, agent_id, confirmation)

    async def delete_secret(
        self,
        store: ManagedStore,
        name: str,
        *,
        scope: str | None = None,
        agent_id: str | None = None,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Delete a secret."""

        return await self._remove_secret(store, name, "delete", scope, agent_id, confirmation)

    async def _remove_secret(
        self,
        store: ManagedStore,
        name: str,
        operation: str,
        scope: str | None,
        agent_id: str | None,
        confirmation: str | None,
    ) -> dict[str, Any]:
        async with self._session_factory() as session, session.begin():
            row, _ = await self._locked_secret(session, store, name, scope, agent_id)
            uses = await find_stored_value_uses(
                session, owner_email=store.owner_email, credential_ids=()
            )
            found = _secret_uses(uses, row)
            _require_confirmation(
                f"Secret {name}", found, _secret_confirmation(row, found), confirmation
            )
            if operation == "revoke":
                row.revoke()
            else:
                await session.delete(row)
            await session.flush()
            # An agent that lists a secret without a value could not start any more.
            await remove_secret_grants(session, owner_email=store.owner_email, name=name)
            self._audit(
                session, store, operation, secret_name=name, scope=row.scope, uses=len(found)
            )
        self._values_changed(store.owner_email)
        return {
            "name": name,
            "scope": row.scope,
            "agent_id": row.agent_id,
            "status": "revoked" if operation == "revoke" else "deleted",
            "stopped_uses": [use.as_dict() for use in found],
        }

    async def _uses(self, store: ManagedStore, credential_ids: set[str]) -> StoredValueUses:
        async with self._session_factory() as session:
            return await find_stored_value_uses(
                session, owner_email=store.owner_email, credential_ids=credential_ids
            )

    @staticmethod
    def _visible(store: ManagedStore, record: CredentialRecord) -> bool:
        if is_auth_challenge_answer(record.credential_id, record.metadata):
            return False
        return store.granted is None or (
            record.credential_id in store.granted
            and record.kind not in USER_ONLY_CREDENTIAL_KINDS
            and (record.scope != "agent" or record.agent_id == store.agent_id)
        )

    @staticmethod
    def _require_granted(store: ManagedStore, credential_id: str) -> None:
        """Refuse before anything is read, so a refusal never tells whether the ID exists."""

        if store.granted is not None and credential_id not in store.granted:
            raise CredentialManagementError(
                "credential_not_allowed",
                f"Credential {credential_id} is not granted to this agent. An agent with the "
                "manage_credentials tool can manage every credential of the user.",
            )

    async def _require_current_grant(
        self,
        session: AsyncSession,
        store: ManagedStore,
        credential_id: str,
        *,
        for_change: bool = False,
    ) -> None:
        """Refuse when the grant was withdrawn after the turn read it."""

        if store.granted is not None:
            granted = await current_credential_grants(
                session,
                agent_id=store.agent_id,
                acting_user_email=store.owner_email,
                for_change=for_change,
            )
            self._require_granted(replace(store, granted=granted), credential_id)

    def _require_visible(
        self, store: ManagedStore, credential_id: str, record: CredentialRecord | None
    ) -> CredentialRecord:
        if record is None or not self._visible(store, record):
            raise CredentialManagementError(
                "credential_not_found", f"Credential {credential_id} does not exist."
            )
        return record

    async def _locked_credential(
        self, session: AsyncSession, store: ManagedStore, credential_id: str
    ) -> CredentialRecord:
        """The credential, locked for the transaction, if this agent may change it."""

        self._require_granted(store, credential_id)
        locked = await self._credentials.read_locked_credential(
            session, credential_id, store.owner_email
        )
        await self._require_writer(session, store)
        await self._require_current_grant(session, store, credential_id, for_change=True)
        record = self._require_visible(store, credential_id, locked)
        _refuse_protected(_credential_protection(record))
        return record

    @staticmethod
    async def _require_writer(session: AsyncSession, store: ManagedStore) -> None:
        role = await session.scalar(select(User.role).where(User.email == store.owner_email))
        if role is None or role == "viewer":
            raise CredentialManagementError("forbidden", "Viewer accounts are read-only.")

    @staticmethod
    def _others(store: ManagedStore, uses: list[ValueUse]) -> list[ValueUse]:
        """The uses without the calling agent's own grant, which it gives up knowingly."""

        return [use for use in uses if (use.type, use.id) != ("agent", store.agent_id)]

    @staticmethod
    def _credential_confirmation(record: CredentialRecord, uses: list[ValueUse]) -> str:
        # The creation time tells a credential from a later one with the same ID.
        identity = [record.credential_id, _timestamp(record.created_at), record.version]
        return _confirmation_of(identity, uses)

    @staticmethod
    def _credential_view(record: CredentialRecord) -> dict[str, Any]:
        view: dict[str, Any] = {
            "credential_id": record.credential_id,
            "kind": record.kind,
            "label": record.label,
            "description": record.description,
            "metadata": record.metadata,
            "source": record.source,
            "field_names": record.field_names,
            "scope": record.scope,
            "agent_id": record.agent_id,
            "status": record.status,
            "expires_at": _timestamp(record.expires_at),
            "updated_at": _timestamp(record.updated_at),
        }
        protection = _credential_protection(record)
        return {**view, "protected": protection} if protection else view

    async def _secret_rows(
        self, session: AsyncSession, store: ManagedStore, name: str | None = None
    ) -> list[Secret]:
        query = select(Secret).order_by(Secret.name, Secret.user_email, Secret.scope)
        owned = Secret.user_email == store.owner_email
        if store.system:
            owned = owned | ((Secret.user_email == SYSTEM_USER_EMAIL) & (Secret.scope == "system"))
        query = query.where(owned)
        if name is not None:
            query = query.where(Secret.name == name)
        return list((await session.execute(query)).scalars())

    async def _secret_row(
        self,
        session: AsyncSession,
        store: ManagedStore,
        name: str,
        scope: str | None,
        agent_id: str | None,
    ) -> Secret:
        rows = [
            row
            for row in await self._secret_rows(session, store, name)
            if (scope is None or row.scope == scope)
            and (agent_id is None or row.agent_id == agent_id)
        ]
        if not rows:
            raise CredentialManagementError("secret_not_found", f"Secret {name} does not exist.")
        if len(rows) > 1:
            raise CredentialManagementError(
                "secret_ambiguous",
                f"Several secrets are named {name}. Pass scope, and agent_id for an agent's own.",
                secrets=[{"scope": row.scope, "agent_id": row.agent_id} for row in rows],
            )
        return rows[0]

    async def _locked_secret(
        self,
        session: AsyncSession,
        store: ManagedStore,
        name: str,
        scope: str | None,
        agent_id: str | None,
    ) -> tuple[Secret, set[str]]:
        """The secret, locked for the transaction, if an agent may change it."""

        # Write first, then read (see ``credential_store_locks``).
        await session.execute(
            update(Secret)
            .where(Secret.user_email == store.owner_email, Secret.name == name)
            .values(updated_at=Secret.updated_at)
        )
        await self._require_writer(session, store)
        row = await self._secret_row(session, store, name, scope, agent_id)
        oauth_names = await oauth_secret_names(session, store.owner_email)
        require_changeable_secret(row.user_email, row.name, row.scope, oauth_names)
        return row, oauth_names

    @staticmethod
    def _secret_view(row: Secret, oauth_names: set[str]) -> dict[str, Any]:
        view: dict[str, Any] = {
            "name": row.name,
            "scope": row.scope,
            "agent_id": row.agent_id,
            "description": row.description,
            "status": "revoked" if row.revoked else "active",
            "updated_at": _timestamp(row.updated_at),
        }
        protection = _secret_protection(row.user_email, row.name, row.scope, oauth_names)
        return {**view, "protected": protection} if protection else view

    @staticmethod
    def _audit(session: AsyncSession, store: ManagedStore, operation: str, **details: Any) -> None:
        session.add(
            AuditLog(
                log_id=f"audit_{uuid.uuid4().hex[:12]}",
                event_type="credential_management",
                user_email=store.owner_email,
                agent_id=store.agent_id,
                details={"operation": operation, **details},
            )
        )


def _secret_confirmation(row: Secret, uses: list[ValueUse]) -> str:
    # A new value keeps the row but moves its timestamp.
    return _confirmation_of([row.secret_id, _timestamp(row.updated_at)], uses)


def _secret_uses(uses: StoredValueUses, row: Secret) -> list[ValueUse]:
    return uses.of_secret(
        row.name, owner_email=row.user_email, scope=row.scope, agent_id=row.agent_id
    )


def _summary(uses: list[ValueUse]) -> list[str]:
    return sorted({f"{use.type}: {use.name}" for use in uses})


def _refuse_protected(protection: str | None) -> None:
    if protection is not None:
        raise CredentialManagementError(
            "stored_value_protected", _PROTECTED_MESSAGES[protection], protected=protection
        )


def _require_confirmation(
    label: str, uses: list[ValueUse], expected: str, confirmation: str | None
) -> None:
    if confirmation == expected:
        return
    if confirmation is not None:
        code, reason = "stored_value_changed", "Its value or its uses are not the confirmed ones."
    elif uses:
        code, reason = "stored_value_in_use", "It is in use."
    else:
        code, reason = "confirmation_required", "Nothing else that is saved uses it."
    next_step = (
        "Tell the user what will stop working. After their consent repeat the call with this "
        "confirmation."
        if uses
        else "If the value stored now should go, repeat the call with this confirmation."
    )
    raise CredentialManagementError(
        code,
        f"{label} was not changed. {reason} {next_step}",
        used_by=[use.as_dict() for use in uses],
        confirmation=expected,
    )
