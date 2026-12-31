"""A user's connections to Bitwarden-compatible vaults (transport-neutral).

A connection names a vault server and the ``bitwarden_account`` credential that signs in to it.
Every operation is scoped to ``user_email``; another user's connection is ``not_found`` and the
``admin`` role grants nothing extra. The service never reads or returns credential values.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.credential_grants import remove_credential_grants
from cognis.models.credential import BITWARDEN_ACCOUNT_KIND
from cognis.providers.credentials.external import VAULTWARDEN_SOURCE
from cognis.providers.credentials.vaultwarden import (
    VaultwardenConfigurationError,
    validated_base_url,
)
from cognis.providers.credentials.vaultwarden_servers import (
    SERVER_CATALOG,
    SERVER_IDS,
    VaultwardenServer,
)
from cognis.store import credential_store_locks
from cognis.store.credential_store_operators import (
    ACCEPTED_OPERATOR_MODES,
    OPERATOR_MODES,
)
from cognis.store.models import (
    Agent,
    CredentialRow,
    CredentialStoreConnectionRow,
    CredentialStoreOperatorRow,
)

if TYPE_CHECKING:
    from cognis.providers.credentials.vaultwarden_connection import (
        ConnectionTestResult,
        VaultwardenConnections,
    )

PROVIDERS: Final = ("bitwarden",)
SERVERS: Final = SERVER_IDS
MAX_NAME_LENGTH: Final = 80


class CredentialStoreError(Exception):
    """A connection operation was refused; ``code`` is the typed, transport-neutral reason."""

    def __init__(
        self, code: str, message: str, *, details: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: dict[str, Any] = dict(details or {})


class _Unset:
    """Marks a field an update leaves alone (``None`` is a real value for ``base_url``)."""


UNSET: Final = _Unset()


@dataclass(frozen=True)
class CredentialStoreOperator:
    """An agent of the connection owner that links items of the connection without approval."""

    agent_id: str
    mode: str


@dataclass(frozen=True)
class CredentialStoreConnection:
    """One connection as the owner sees it: references the credential, never its values."""

    connection_id: str
    name: str
    provider: str
    server: str
    base_url: str | None
    credential_id: str
    credential_label: str | None
    enabled: bool
    revision: int
    link_count: int
    last_ok_at: datetime | None
    last_error_code: str | None
    last_error_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # What this replica holds: idle | unlocking | ready | stale | error. Not persisted.
    replica_state: str = "idle"
    # Agents can change the vault only through a connection the owner opened for writing.
    read_only: bool = True
    # Where new items go; ``None`` keeps them among the account's own items.
    new_items_collection_id: str | None = None
    operators: tuple[CredentialStoreOperator, ...] = ()


def _not_found() -> CredentialStoreError:
    return CredentialStoreError("not_found", "Credential store connection not found")


def _validated_mode(mode: str) -> str:
    if mode not in OPERATOR_MODES:
        raise CredentialStoreError(
            "validation_error", f"mode must be one of: {', '.join(OPERATOR_MODES)}"
        )
    if mode not in ACCEPTED_OPERATOR_MODES:
        raise CredentialStoreError(
            "credential_store_mode_not_supported",
            f"Operator mode {mode!r} is not supported yet; use one of: "
            f"{', '.join(ACCEPTED_OPERATOR_MODES)}",
        )
    return mode


def _validated_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or len(cleaned) > MAX_NAME_LENGTH or not cleaned.isprintable():
        raise CredentialStoreError(
            "validation_error",
            f"name must be 1-{MAX_NAME_LENGTH} printable characters",
        )
    return cleaned


def _validated_collection_id(collection_id: str | None) -> str | None:
    """A vault ID, or ``None``. Whether the vault accepts items there is decided when writing."""

    if collection_id is None:
        return None
    if not collection_id or len(collection_id) > 200 or not collection_id.isprintable():
        raise CredentialStoreError("validation_error", "new_items_collection_id is not a valid ID")
    return collection_id


def _validated_target(provider: str, server: str, base_url: str | None) -> str | None:
    """The normalized ``base_url``: set for ``custom`` (https only), ``None`` otherwise."""

    if provider not in PROVIDERS:
        raise CredentialStoreError(
            "validation_error", f"provider must be one of: {', '.join(PROVIDERS)}"
        )
    if server not in SERVERS:
        raise CredentialStoreError(
            "validation_error", f"server must be one of: {', '.join(SERVERS)}"
        )
    if server != "custom":
        if base_url is not None:
            raise CredentialStoreError(
                "validation_error", "base_url is only allowed for a custom server"
            )
        return None
    if base_url is None:
        raise CredentialStoreError("validation_error", "base_url is required for a custom server")
    problem: str | None = None
    normalized = ""
    try:
        normalized, _origin = validated_base_url(base_url)
    except VaultwardenConfigurationError as exc:
        problem = str(exc)
    # Raised outside the except block: the message never echoes the URL.
    if problem is not None:
        raise CredentialStoreError("validation_error", problem)
    return normalized


class CredentialStoreService:
    """Owns the ``credential_store_connections`` rows and the deletion of their links."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        connections: VaultwardenConnections | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._connections = connections

    @staticmethod
    def servers() -> tuple[VaultwardenServer, ...]:
        """The selectable servers, the one source for every client."""

        return SERVER_CATALOG

    async def test_saved(self, user_email: str, connection_id: str) -> ConnectionTestResult:
        """Test one of the user's connections with a temporary client; persists the outcome."""

        async with self._session_factory() as session:
            row = await self._owned_row(session, user_email, connection_id)
            target = (row.server, row.base_url, row.credential_id, int(row.revision))
        # The session is closed: the test waits on the network.
        return await self._require_connections().test(
            user_email=user_email,
            credential_id=target[2],
            server=target[0],
            base_url=target[1],
            device_key=connection_id,
            connection_id=connection_id,
            revision=target[3],
        )

    async def test_draft(
        self, user_email: str, *, server: str, base_url: str | None, credential_id: str
    ) -> ConnectionTestResult:
        """Test a connection that is not saved yet; validated exactly like ``create``."""

        normalized_url = _validated_target("bitwarden", server, base_url)
        async with self._session_factory() as session:
            await self._require_account_credential(session, user_email, credential_id, lock=False)
        return await self._require_connections().test(
            user_email=user_email,
            credential_id=credential_id,
            server=server,
            base_url=normalized_url,
            device_key=f"draft/{credential_id}",
        )

    def _require_connections(self) -> VaultwardenConnections:
        if self._connections is None:
            raise CredentialStoreError(
                "vault_runtime_unavailable", "Vault connections are not available"
            )
        return self._connections

    async def list(self, user_email: str) -> list[CredentialStoreConnection]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(CredentialStoreConnectionRow)
                    .where(CredentialStoreConnectionRow.user_email == user_email)
                    .order_by(CredentialStoreConnectionRow.name)
                )
            ).scalars()
            return [await self._project(session, row) for row in rows.all()]

    async def get(self, user_email: str, connection_id: str) -> CredentialStoreConnection:
        async with self._session_factory() as session:
            row = await self._owned_row(session, user_email, connection_id)
            return await self._project(session, row)

    async def create(
        self,
        user_email: str,
        *,
        name: str,
        credential_id: str,
        server: str,
        base_url: str | None = None,
        provider: str = "bitwarden",
        enabled: bool = True,
        read_only: bool = True,
        new_items_collection_id: str | None = None,
        operators: Sequence[tuple[str, str]] = (),
    ) -> CredentialStoreConnection:
        """Create a connection; its ``operators`` (agent ID, mode) are written with it."""

        cleaned = _validated_name(name)
        normalized_url = _validated_target(provider, server, base_url)
        requested_operators = {agent_id: _validated_mode(mode) for agent_id, mode in operators}
        row = CredentialStoreConnectionRow(
            connection_id=f"csc_{uuid.uuid4().hex[:16]}",
            user_email=user_email,
            name=cleaned,
            provider=provider,
            server=server,
            base_url=normalized_url,
            credential_id=credential_id,
            enabled=enabled,
            revision=1,
            read_only=read_only,
            new_items_collection_id=_validated_collection_id(new_items_collection_id),
        )
        async with self._session_factory() as session, session.begin():
            await self._require_account_credential(session, user_email, credential_id)
            await self._insert(session, row)
            for agent_id, mode in sorted(requested_operators.items()):
                await self._write_operator(
                    session,
                    user_email=user_email,
                    connection_id=row.connection_id,
                    agent_id=agent_id,
                    mode=mode,
                )
            return await self._project(session, row)

    async def update(
        self,
        user_email: str,
        connection_id: str,
        *,
        name: str | _Unset = UNSET,
        credential_id: str | _Unset = UNSET,
        server: str | _Unset = UNSET,
        base_url: str | None | _Unset = UNSET,
        read_only: bool | _Unset = UNSET,
        new_items_collection_id: str | None | _Unset = UNSET,
    ) -> CredentialStoreConnection:
        """Change the given fields; ``revision`` grows only when a value really changes.

        Another server or account is another vault: its collections are not known yet, so the
        one for new items is forgotten unless the same call names one.
        """

        async with self._session_factory() as session, session.begin():
            row = await self._owned_row(session, user_email, connection_id, lock=True)
            new_name = row.name if isinstance(name, _Unset) else _validated_name(name)
            new_server = row.server if isinstance(server, _Unset) else server
            if isinstance(base_url, _Unset):
                # Switching away from a custom server drops its URL; switching to one needs it.
                requested_url = row.base_url if new_server == "custom" else None
            else:
                requested_url = base_url
            new_url = _validated_target(row.provider, new_server, requested_url)
            new_credential = (
                row.credential_id if isinstance(credential_id, _Unset) else credential_id
            )
            if new_credential != row.credential_id:
                await self._require_account_credential(session, user_email, new_credential)
            values: dict[str, Any] = {
                "name": new_name,
                "server": new_server,
                "base_url": new_url,
                "credential_id": new_credential,
                "read_only": row.read_only if isinstance(read_only, _Unset) else read_only,
            }
            same_vault = (new_server, new_url, new_credential) == (
                row.server,
                row.base_url,
                row.credential_id,
            )
            if not isinstance(new_items_collection_id, _Unset):
                values["new_items_collection_id"] = _validated_collection_id(
                    new_items_collection_id
                )
            elif not same_vault:
                values["new_items_collection_id"] = None
            if any(getattr(row, field) != value for field, value in values.items()):
                for field, value in values.items():
                    setattr(row, field, value)
                await self._bump(session, row)
            return await self._project(session, row)

    async def set_enabled(
        self, user_email: str, connection_id: str, enabled: bool
    ) -> CredentialStoreConnection:
        async with self._session_factory() as session, session.begin():
            row = await self._owned_row(session, user_email, connection_id, lock=True)
            if row.enabled != enabled:
                row.enabled = enabled
                await self._bump(session, row)
            return await self._project(session, row)

    async def list_operators(
        self, user_email: str, connection_id: str
    ) -> Sequence[CredentialStoreOperator]:
        async with self._session_factory() as session:
            await self._owned_row(session, user_email, connection_id)
            return await self._operators(session, connection_id)

    async def set_operator(
        self, user_email: str, connection_id: str, agent_id: str, mode: str
    ) -> Sequence[CredentialStoreOperator]:
        """Make one of the owner's own agents an operator, or change its mode; returns all."""

        checked_mode = _validated_mode(mode)
        async with self._session_factory() as session, session.begin():
            await self._owned_row(session, user_email, connection_id, lock=True)
            await self._write_operator(
                session,
                user_email=user_email,
                connection_id=connection_id,
                agent_id=agent_id,
                mode=checked_mode,
            )
            return await self._operators(session, connection_id)

    async def remove_operator(
        self, user_email: str, connection_id: str, agent_id: str
    ) -> Sequence[CredentialStoreOperator]:
        """Remove an operator. Links it made and their grants stay: they are ordinary credentials."""

        async with self._session_factory() as session, session.begin():
            await self._owned_row(session, user_email, connection_id, lock=True)
            result = await session.execute(
                delete(CredentialStoreOperatorRow).where(
                    CredentialStoreOperatorRow.connection_id == connection_id,
                    CredentialStoreOperatorRow.agent_id == agent_id,
                )
            )
            if not getattr(result, "rowcount", 0):
                raise CredentialStoreError("not_found", "Operator not found")
            return await self._operators(session, connection_id)

    async def _write_operator(
        self,
        session: AsyncSession,
        *,
        user_email: str,
        connection_id: str,
        agent_id: str,
        mode: str,
    ) -> None:
        """Upsert one operator row inside the caller's transaction (connection row locked).

        The agent must be the owner's own: a missing, foreign, shared or system agent gets the
        same refusal, so the answer does not tell which.
        """

        owned = (
            await session.execute(
                select(Agent.agent_id).where(
                    Agent.agent_id == agent_id,
                    Agent.owner_email == user_email,
                    Agent.is_system.is_(False),
                )
            )
        ).first()
        not_allowed = CredentialStoreError(
            "credential_store_operator_not_allowed",
            "An operator must be one of your own agents",
        )
        if owned is None:
            raise not_allowed
        existing = await session.get(
            CredentialStoreOperatorRow,
            (connection_id, agent_id),
            populate_existing=True,
        )
        if existing is not None:
            existing.mode = mode
            await session.flush()
            return
        refused = False
        try:
            # A savepoint keeps the caller's transaction usable if the agent is deleted meanwhile.
            async with session.begin_nested():
                session.add(
                    CredentialStoreOperatorRow(
                        connection_id=connection_id,
                        agent_id=agent_id,
                        mode=mode,
                        created_by=user_email,
                    )
                )
                await session.flush()
        except IntegrityError:
            refused = True
        if refused:
            raise not_allowed

    @staticmethod
    async def _operators(
        session: AsyncSession, connection_id: str
    ) -> Sequence[CredentialStoreOperator]:
        rows = (
            await session.execute(
                select(CredentialStoreOperatorRow.agent_id, CredentialStoreOperatorRow.mode)
                .where(CredentialStoreOperatorRow.connection_id == connection_id)
                .order_by(CredentialStoreOperatorRow.agent_id)
            )
        ).all()
        return [CredentialStoreOperator(agent_id=str(a), mode=str(m)) for a, m in rows]

    async def delete(
        self, user_email: str, connection_id: str, *, remove_links: bool = False
    ) -> None:
        """Delete a connection; with links, only when ``remove_links`` removes them too.

        One transaction, in lock order: the connection, then its linked credential rows, then the
        owner's agents (sorted by ID) that were granted them.
        """

        async with self._session_factory() as session, session.begin():
            row = await self._owned_row(session, user_email, connection_id, lock=True)
            links = await self._link_rows(session, user_email, connection_id, lock=True)
            if links and not remove_links:
                raise CredentialStoreError(
                    "credential_store_has_links",
                    "Credentials are linked to this connection",
                    details={"link_count": len(links)},
                )
            if links:
                link_ids = {link.credential_id for link in links}
                await remove_credential_grants(
                    session, owner_email=user_email, credential_ids=link_ids
                )
                await session.execute(
                    delete(CredentialRow).where(
                        CredentialRow.user_email == user_email,
                        CredentialRow.credential_id.in_(link_ids),
                    )
                )
            await session.delete(row)

    async def _insert(self, session: AsyncSession, row: CredentialStoreConnectionRow) -> None:
        conflict = False
        try:
            # A savepoint keeps the caller's transaction usable after a lost unique race.
            async with session.begin_nested():
                session.add(row)
                await session.flush()
        except IntegrityError as exc:
            if not _is_name_conflict(exc):
                raise
            conflict = True
        if conflict:
            raise CredentialStoreError(
                "name_conflict", "A connection with this name already exists"
            )
        await session.refresh(row)

    async def _bump(self, session: AsyncSession, row: CredentialStoreConnectionRow) -> None:
        row.revision = int(row.revision) + 1
        row.updated_at = datetime.now(UTC)
        conflict = False
        try:
            async with session.begin_nested():
                await session.flush()
        except IntegrityError as exc:
            if not _is_name_conflict(exc):
                raise
            conflict = True
        if conflict:
            raise CredentialStoreError(
                "name_conflict", "A connection with this name already exists"
            )
        await session.refresh(row)

    @staticmethod
    async def _owned_row(
        session: AsyncSession, user_email: str, connection_id: str, *, lock: bool = False
    ) -> CredentialStoreConnectionRow:
        query = select(CredentialStoreConnectionRow).where(
            CredentialStoreConnectionRow.connection_id == connection_id,
            CredentialStoreConnectionRow.user_email == user_email,
        )
        if lock:
            # The first statement of the transaction is the row write (see
            # ``credential_store_locks``); the read below then sees the committed state.
            if not await credential_store_locks.lock_connection(
                session, user_email=user_email, connection_id=connection_id
            ):
                raise _not_found()
            query = query.execution_options(populate_existing=True)
        row = (await session.execute(query)).scalar_one_or_none()
        if row is None:
            raise _not_found()
        return row

    @staticmethod
    async def _require_account_credential(
        session: AsyncSession, user_email: str, credential_id: str, *, lock: bool = True
    ) -> None:
        """The credential must be the user's own, active ``bitwarden_account``.

        Locks the credential row first (see ``credential_store_locks``), so a concurrent revoke
        or delete either finishes before this check or sees the connection that follows it.
        ``lock=False`` is for a read-only check (a draft test).
        """

        locked = not lock or await credential_store_locks.lock_credential(
            session, user_email=user_email, credential_id=credential_id
        )
        row = (
            (
                await session.execute(
                    select(CredentialRow.kind, CredentialRow.status).where(
                        CredentialRow.user_email == user_email,
                        CredentialRow.credential_id == credential_id,
                    )
                )
            ).first()
            if locked
            else None
        )
        if row is None or row[0] != BITWARDEN_ACCOUNT_KIND:
            raise CredentialStoreError(
                "invalid_credential",
                "credential_id must name one of your Bitwarden account credentials",
            )
        if row[1] != "active":
            raise CredentialStoreError(
                "credential_inactive", "The Bitwarden account credential is not active"
            )

    @staticmethod
    async def _link_rows(
        session: AsyncSession, user_email: str, connection_id: str, *, lock: bool = False
    ) -> Sequence[CredentialRow]:
        query = (
            select(CredentialRow)
            .where(
                CredentialRow.user_email == user_email, CredentialRow.source == VAULTWARDEN_SOURCE
            )
            .order_by(CredentialRow.credential_id)
        )
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        rows = (await session.execute(query)).scalars().all()
        return [
            row
            for row in rows
            if isinstance(row.external_ref, Mapping)
            and row.external_ref.get("connection_id") == connection_id
        ]

    async def _project(
        self, session: AsyncSession, row: CredentialStoreConnectionRow
    ) -> CredentialStoreConnection:
        account = (
            await session.execute(
                select(CredentialRow.label, CredentialRow.version).where(
                    CredentialRow.user_email == row.user_email,
                    CredentialRow.credential_id == row.credential_id,
                )
            )
        ).first()
        label = None if account is None else account[0]
        credential_version = None if account is None else int(account[1])
        links = await self._link_rows(session, row.user_email, row.connection_id)
        return CredentialStoreConnection(
            connection_id=row.connection_id,
            name=row.name,
            provider=row.provider,
            server=row.server,
            base_url=row.base_url,
            credential_id=row.credential_id,
            credential_label=label,
            enabled=bool(row.enabled),
            revision=int(row.revision),
            link_count=len(links),
            last_ok_at=row.last_ok_at,
            last_error_code=row.last_error_code,
            last_error_at=row.last_error_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
            read_only=bool(row.read_only),
            new_items_collection_id=row.new_items_collection_id,
            # This replica's state counts only for a client built from exactly the returned
            # row and account version; otherwise only the persisted status above is shown.
            operators=tuple(await self._operators(session, row.connection_id)),
            replica_state=(
                "idle"
                if self._connections is None
                else self._connections.replica_state(
                    row.connection_id,
                    revision=int(row.revision),
                    credential_version=credential_version,
                )
            ),
        )


def _is_name_conflict(error: IntegrityError) -> bool:
    detail = str(error.orig)
    return "uq_credential_store_connections_name" in detail or (
        "credential_store_connections.user_email" in detail
        and "credential_store_connections.name" in detail
    )


__all__ = [
    "PROVIDERS",
    "SERVERS",
    "UNSET",
    "CredentialStoreConnection",
    "CredentialStoreError",
    "CredentialStoreOperator",
    "CredentialStoreService",
]
