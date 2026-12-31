"""Runtime of user-defined vault connections.

``VaultwardenConnections`` owns one client per connection of this replica. A client is created
lazily on first use, bound to the connection row and the account credential it was built from,
unlocked in the background (the first user waits for it, bounded), re-verified against the vault
(throttled), replaced when the connection or its account changes, and closed after an idle
period. Closing a client cancels its tasks and drops its keys.

Persisted state (``last_ok_at``, ``last_error_code``, ``last_error_at`` of the connection row)
is written in short separate transactions, at most once per minute per connection and state,
and only typed codes: never a server message.

Nothing here logs an item ID, a value or a secret: failures are reported by error class.
"""

from __future__ import annotations

import asyncio
import random
import re
import socket
import ssl
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
from prometheus_client import Counter
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from cognis.logging import get_logger
from cognis.models.credential import CredentialAccessError, SourceConfirmation
from cognis.providers.credentials.external import (
    ExternalConnectionChangedError,
    ExternalConnectionHealth,
    ReadOnlyExternalConnectionError,
    UnknownExternalConnectionError,
    vault_identity,
)
from cognis.providers.credentials.vaultwarden import (
    VaultwardenAuthError,
    VaultwardenClient,
    VaultwardenCryptoError,
    VaultwardenEndpoints,
    VaultwardenError,
    VaultwardenKeysChangedError,
    VaultwardenLockedError,
    VaultwardenProtocolError,
    VaultwardenRateLimitedError,
    VaultwardenSnapshotExpiredError,
    VaultwardenTlsError,
    VaultwardenUnavailableError,
    VaultwardenUnsupportedKdfError,
)
from cognis.providers.credentials.vaultwarden_servers import endpoints_for
from cognis.store.models import CredentialRow, CredentialStoreConnectionRow

logger = get_logger(__name__)

VIEW_EVENTS = Counter(
    "cognis_vaultwarden_view_events_total",
    "Vaultwarden access events: sent, or dropped with a bounded reason",
    labelnames=("outcome", "reason"),
)

_DEVICE_NAMESPACE = uuid.UUID("6f1c0e3a-5b7d-4c21-9a4e-2d8f3b6c7a10")

# The only values ever persisted as ``last_error_code`` or returned by a connection test.
ERROR_CODES: Final = (
    "auth_failed",
    "unreachable",
    "tls_error",
    "unsupported_kdf",
    "protocol_error",
    "rate_limited",
    "account_missing",
    "account_invalid",
    "snapshot_expired",
)


def device_identity(connection_id: str, replica_id: str) -> tuple[str, str]:
    """Return the stable ``(device_identifier, device_name)`` of one replica's connection.

    The identifier is a UUID5 of the connection and the replica, so a restarted pod signs in
    as the same Vaultwarden device. The name carries no account data.
    """

    identifier = uuid.uuid5(_DEVICE_NAMESPACE, f"{connection_id}/{replica_id}")
    safe_replica = re.sub(r"[^A-Za-z0-9._-]", "-", replica_id)[:48] or "replica"
    return str(identifier), f"Cognis ({safe_replica})"


def replica_id_for(controller_id: str, *, explicit: bool) -> str:
    """The name of this replica as a Vaultwarden device.

    An explicitly configured controller ID is stable across restarts; without one the host
    name is (a random per-boot ID would register a new device at every start).
    """

    return controller_id if explicit else socket.gethostname()


class VaultwardenAccountError(VaultwardenError):
    """The account credential of a connection is missing or unusable; ``code`` says which."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DisabledExternalConnectionError(UnknownExternalConnectionError):
    """The connection is disabled; callers treat it like an unknown one."""


def error_code(error: BaseException, *, unlocking: bool = False) -> str:
    """The typed code of a failure. While unlocking, a failed decryption means a wrong password."""

    if isinstance(error, VaultwardenAccountError):
        return error.code
    if isinstance(error, VaultwardenSnapshotExpiredError):
        return "snapshot_expired"
    if isinstance(error, VaultwardenTlsError):
        return "tls_error"
    if isinstance(error, VaultwardenRateLimitedError):
        return "rate_limited"
    if isinstance(error, VaultwardenUnavailableError | TimeoutError):
        return "unreachable"
    if isinstance(error, VaultwardenAuthError):
        return "auth_failed"
    if isinstance(error, VaultwardenUnsupportedKdfError):
        return "unsupported_kdf"
    if isinstance(error, VaultwardenCryptoError) and unlocking:
        return "auth_failed"
    return "protocol_error"


@dataclass(frozen=True)
class VaultwardenSecrets:
    """The vault account secrets; never printed."""

    email: str = field(repr=False)
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    master_password: str = field(repr=False)


_SECRET_FIELDS: Final = ("email", "client_id", "client_secret", "master_password")


def secrets_from_account(payload: Mapping[str, Any]) -> VaultwardenSecrets:
    """The secrets of a ``bitwarden_account`` payload; raises ``account_invalid`` otherwise."""

    values: dict[str, str] = {}
    for name in _SECRET_FIELDS:
        value = payload.get(name)
        if not isinstance(value, str) or not value:
            raise VaultwardenAccountError("account_invalid")
        values[name] = value
    return VaultwardenSecrets(**values)


def drop_reason(error: BaseException) -> str:
    """Bounded metric label for why a batch of events was dropped."""

    if isinstance(error, VaultwardenAuthError):
        return "auth"
    if isinstance(error, VaultwardenUnavailableError | VaultwardenLockedError):
        return "unavailable"
    if isinstance(error, VaultwardenProtocolError | VaultwardenCryptoError):
        return "protocol"
    return "other"


ViewSender = Callable[[str, Sequence[tuple[str, datetime]]], Awaitable[None]]


class ViewedEventReporter:
    """Bounded, best-effort queue of "item viewed" events for Vaultwarden.

    ``record`` never blocks. A full queue drops the new event; a failed send drops its batch.
    Nothing is retried, so memory stays bounded however long Vaultwarden is down.
    """

    def __init__(
        self,
        *,
        max_queue: int = 1000,
        batch_size: int = 100,
        flush_delay: float = 2.0,
    ) -> None:
        self._max_queue = max_queue
        self._batch_size = batch_size
        self._flush_delay = flush_delay
        self._queue: deque[tuple[str, str, datetime]] = deque()
        self._wake = asyncio.Event()

    @property
    def depth(self) -> int:
        return len(self._queue)

    def record(self, connection_id: str, item_id: str) -> None:
        if len(self._queue) >= self._max_queue:
            VIEW_EVENTS.labels(outcome="dropped", reason="overflow").inc()
            return
        self._queue.append((connection_id, item_id, datetime.now(UTC)))
        self._wake.set()

    async def flush(self, send: ViewSender) -> None:
        """Send everything queued now, in batches per connection."""

        pending: dict[str, list[tuple[str, datetime]]] = {}
        while self._queue:
            connection_id, item_id, viewed_at = self._queue.popleft()
            pending.setdefault(connection_id, []).append((item_id, viewed_at))
        for connection_id, views in pending.items():
            for start in range(0, len(views), self._batch_size):
                batch = views[start : start + self._batch_size]
                failure: Exception | None = None
                try:
                    await send(connection_id, batch)
                except Exception as exc:
                    failure = exc
                if failure is None:
                    VIEW_EVENTS.labels(outcome="sent", reason="none").inc(len(batch))
                    continue
                VIEW_EVENTS.labels(outcome="dropped", reason=drop_reason(failure)).inc(len(batch))
                # Item and connection IDs are locators of secrets: class and count only.
                logger.warning(
                    "vaultwarden: reporting accesses failed, events dropped",
                    extra={
                        "extra_data": {
                            "error_class": type(failure).__name__,
                            "dropped": len(batch),
                        }
                    },
                )

    async def run(self, send: ViewSender) -> None:
        """Flush whenever events arrive, after a short delay that lets a batch collect."""

        while True:
            await self._wake.wait()
            await asyncio.sleep(self._flush_delay)
            self._wake.clear()
            await self.flush(send)


@dataclass(frozen=True)
class _Binding:
    """What a client was built from. Any difference means the client must be replaced."""

    user_email: str
    revision: int
    enabled: bool
    credential_id: str
    # The row of the account credential: a new one under the same ID is another account.
    account_row: str | None
    credential_version: int | None
    server: str
    base_url: str | None
    read_only: bool
    # How many times Cognis wrote to the vault. Not a reason to replace the client, only to
    # look at the vault again.
    writes: int = field(compare=False)

    @property
    def vault(self) -> str:
        """See ``vault_identity``."""

        return vault_identity(self.server, self.base_url, self.account_row, self.credential_version)


@dataclass(frozen=True)
class ConnectionTestResult:
    """Outcome of a connection test: counts or a typed code, never a name or a message."""

    ok: bool
    item_count: int | None
    collection_count: int | None
    error_code: str | None


class _Connection:
    """One client of this replica with its reporter and background tasks (a ``ConnectionHandle``)."""

    def __init__(
        self,
        *,
        connection_id: str,
        binding: _Binding,
        client: VaultwardenClient,
        reporter: ViewedEventReporter,
        now: float,
    ) -> None:
        self.connection_id = connection_id
        self.binding = binding
        self.client = client
        self.reporter = reporter
        self.tasks: list[asyncio.Task[None]] = []
        self.state = "unlocking"  # unlocking | ready | error
        self.failure: tuple[type[VaultwardenError], tuple[Any, ...], str] | None = None
        # Set whenever ``state`` is not "unlocking"; cleared when an attempt starts.
        self.settled = asyncio.Event()
        self.last_used = now
        self.last_checked: float | None = None
        # The latest number of writes known, and the one the last check covered.
        self.writes = binding.writes
        self.checked_writes: int | None = None
        # The unit of work the last check was made for, if one needed its own.
        self.confirmed: SourceConfirmation | None = None
        # The last check did not confirm the snapshot: it is served as stale or not at all.
        self.unconfirmed = False
        self.fresh_lock = asyncio.Lock()
        # The client can no longer serve (its keys changed): only a new client can.
        self.dead = False
        self.closed = False
        self.closing: asyncio.Task[None] | None = None

    def record_view(self, item_id: str) -> None:
        if not self.closed:
            self.reporter.record(self.connection_id, item_id)

    def fail(self, error: VaultwardenError, code: str) -> None:
        self.failure = (type(error), error.args, code)
        self.state = "error"
        self.settled.set()

    def raise_failure(self) -> None:
        assert self.failure is not None
        error_type, args, _ = self.failure
        raise error_type(*args) from None


class VaultwardenConnections:
    """Clients of the vault connections stored in the database, one per connection and replica.

    ``read_account`` returns the decrypted ``bitwarden_account`` payload of
    ``(user_email, credential_id)`` (the provider's ``read_owner_credential``).

    Validity: every use reads the connection row and its account's version (one SELECT in a
    short DB session, closed before any network access) and compares it with what the client
    was built from; a change, a disabled or deleted connection, or another owner retires the
    client and refuses the use. There is no cache, so a change made on any replica is honored
    by the next use. After every await of a use the manager checks that its client is still
    the current one. The idle sweep also re-checks unused clients every ``sweep_interval``, so
    a disabled connection does not keep its keys until it is used again.
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[Any],
        read_account: Callable[[str, str], Awaitable[Mapping[str, Any]]],
        replica_id: str,
        idle_timeout: float = 3600.0,
        unlock_timeout: float = 20.0,
        test_timeout: float = 60.0,
        state_write_interval: float = 60.0,
        sweep_interval: float = 60.0,
        max_stale: timedelta = timedelta(hours=24),
        min_check_interval: timedelta = timedelta(seconds=30),
        initial_delay: float = 5.0,
        max_delay: float = 300.0,
        flush_delay: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
        create_ssl_context: Callable[[], ssl.SSLContext] = httpx.create_ssl_context,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._read_account = read_account
        self._replica_id = replica_id
        self._idle_timeout = idle_timeout
        self._unlock_timeout = unlock_timeout
        self._test_timeout = test_timeout
        self._state_write_interval = state_write_interval
        self._sweep_interval = sweep_interval
        self._max_stale = max_stale
        self._min_check_interval = min_check_interval.total_seconds()
        self._initial_delay = initial_delay
        self._max_delay = max_delay
        self._flush_delay = flush_delay
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._jitter = jitter
        self._create_ssl_context = create_ssl_context
        self._http_client_factory = http_client_factory
        self._connections: dict[str, _Connection] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._written: dict[tuple[str, str], float] = {}
        self._sweeper: asyncio.Task[None] | None = None
        self._closing: set[asyncio.Task[None]] = set()
        self._builds: set[asyncio.Task[_Connection]] = set()
        self._closed = False

    # -- public: used by the credential source -----------------------------------------

    async def acquire(
        self,
        connection_id: str,
        *,
        user_email: str,
        confirm: SourceConfirmation | None = None,
    ) -> _Connection:
        """The unlocked, re-verified connection of ``user_email``.

        Raises ``UnknownExternalConnectionError`` (also for a disabled connection) without
        network access; otherwise the typed error of the failed unlock or verification. A new
        ``confirm`` instance asks the vault whatever was verified a moment ago.
        """

        connection = await self._connection_for(connection_id, user_email)
        connection.last_used = self._clock()
        await self._wait_ready(connection)
        self._require_current(connection)
        await self._ensure_fresh(connection, confirm)
        self._require_current(connection)
        return connection

    async def acquire_writable(
        self, connection_id: str, *, user_email: str, vault: str
    ) -> _Connection:
        """Like ``acquire``, for a connection its owner opened for writing."""

        connection = await self.acquire(connection_id, user_email=user_email)
        if connection.binding.read_only:
            raise ReadOnlyExternalConnectionError("The vault connection is read-only")
        if connection.binding.vault != vault:
            raise ExternalConnectionChangedError("The connection opens another vault now")
        return connection

    async def note_write(self, connection_id: str) -> None:
        """Make every replica look at the vault before it serves the next value.

        The owner can have several connections to one server, and each holds a copy of the vault.
        """

        row = CredentialStoreConnectionRow
        async with self._session_factory() as session:
            server = (
                await session.execute(
                    select(row.user_email, row.server, row.base_url).where(
                        row.connection_id == connection_id
                    )
                )
            ).one_or_none()
        if server is None:
            return  # deleted meanwhile: nobody can use it any more
        user_email, name, base_url = server
        same_server = (
            select(row.connection_id)
            .where(row.user_email == user_email, row.server == name, row.base_url == base_url)
            .order_by(row.connection_id)
            .with_for_update()
        )
        async with self._session_factory() as session, session.begin():
            await session.execute(
                update(row)
                .where(row.connection_id.in_(same_server))
                .execution_options(synchronize_session=False)
                .values(writes=row.writes + 1, updated_at=row.updated_at)
            )

    async def peek(self, connection_id: str, *, user_email: str) -> VaultwardenClient:
        """The client of a connection that is already unlocked; never builds or contacts anything."""

        binding = await self._read_binding(connection_id)
        if binding is None or not binding.enabled:
            await self._drop(connection_id)
        binding = self._authorize(binding, user_email)
        connection = self._connections.get(connection_id)
        if connection is not None and not self._usable(connection, binding):
            async with self._lock(connection_id):
                if self._connections.get(connection_id) is connection:
                    await self._retire(connection)
            connection = None
        if connection is None or connection.state != "ready":
            raise VaultwardenLockedError("Vaultwarden client is not ready")
        return connection.client

    def record_view(self, connection_id: str, item_id: str, *, user_email: str) -> None:
        """Queue "item viewed" on the live client of ``user_email``; dropped when there is none.

        A value is only ever read through that client, so it is missing only when the
        connection was changed or closed between the read and its delivery.
        """

        connection = self._connections.get(connection_id)
        if connection is None or connection.binding.user_email != user_email:
            VIEW_EVENTS.labels(outcome="dropped", reason="unavailable").inc()
            return
        connection.record_view(item_id)

    async def owned_connection_ids(self, user_email: str) -> list[str]:
        """The user's enabled connections, read from the database."""

        async with self._session_factory() as session:
            rows = await session.execute(
                select(CredentialStoreConnectionRow.connection_id)
                .where(
                    CredentialStoreConnectionRow.user_email == user_email,
                    CredentialStoreConnectionRow.enabled.is_(True),
                )
                .order_by(CredentialStoreConnectionRow.connection_id)
            )
            return [row[0] for row in rows.all()]

    def replica_state(
        self, connection_id: str, *, revision: int, credential_version: int | None
    ) -> str:
        """``idle`` | ``unlocking`` | ``ready`` | ``stale`` | ``error`` for this replica.

        Only a client built from exactly this revision and account version counts; anything
        else is ``idle`` here.
        """

        connection = self._connections.get(connection_id)
        if (
            connection is None
            or connection.binding.revision != revision
            or connection.binding.credential_version != credential_version
        ):
            return "idle"
        return self._public_state(connection)[0]

    def health(self) -> list[ExternalConnectionHealth]:
        report = []
        for connection_id in sorted(self._connections):
            state, code = self._public_state(self._connections[connection_id])
            report.append(ExternalConnectionHealth(connection_id, state, code))
        return report

    async def aclose(self) -> None:
        """Close every client and stop every task. Terminal: later use raises."""

        self._closed = True
        # Nothing is published after this point (``_build`` checks the flag with no await
        # before publishing), so cancelling the builds in flight leaves nothing behind.
        builds = list(self._builds)
        for build in builds:
            build.cancel()
        await asyncio.gather(*builds, return_exceptions=True)
        sweeper, self._sweeper = self._sweeper, None
        if sweeper is not None:
            sweeper.cancel()
            await asyncio.gather(sweeper, return_exceptions=True)
        for connection in list(self._connections.values()):
            await self._retire(connection)
        if self._closing:
            await asyncio.gather(*self._closing, return_exceptions=True)

    # -- connection test ----------------------------------------------------------------

    async def test(
        self,
        *,
        user_email: str,
        credential_id: str,
        server: str,
        base_url: str | None,
        device_key: str,
        connection_id: str | None = None,
        revision: int | None = None,
    ) -> ConnectionTestResult:
        """Unlock and sync with a temporary client, then close it.

        Independent of the managed clients. For a saved connection (``connection_id`` and
        ``revision``) the outcome is also persisted like the managed client's.
        """

        code: str | None = None
        counts: tuple[int, int] | None = None
        client: VaultwardenClient | None = None
        try:
            secrets = await self._account_secrets(user_email, credential_id)
            ssl_context = await asyncio.to_thread(self._create_ssl_context)
            client = self._new_client(
                endpoints_for(server, base_url), secrets, device_key, ssl_context
            )
            async with asyncio.timeout(self._test_timeout):
                await client.unlock()
            status = client.status()
            counts = (status.item_count, status.collection_count)
        except Exception as exc:
            code = error_code(exc, unlocking=True)
            logger.warning(
                "vaultwarden: connection test failed",
                extra={"extra_data": {"error_class": type(exc).__name__, "code": code}},
            )
        finally:
            if client is not None:
                await client.aclose()
        if connection_id is not None and revision is not None:
            await self._persist(connection_id, revision, code)
        if code is not None or counts is None:
            return ConnectionTestResult(False, None, None, code or "protocol_error")
        return ConnectionTestResult(True, counts[0], counts[1], None)

    # -- validity -----------------------------------------------------------------------

    async def _read_binding(self, connection_id: str) -> _Binding | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(
                        CredentialStoreConnectionRow.user_email,
                        CredentialStoreConnectionRow.revision,
                        CredentialStoreConnectionRow.enabled,
                        CredentialStoreConnectionRow.credential_id,
                        CredentialStoreConnectionRow.server,
                        CredentialStoreConnectionRow.base_url,
                        CredentialRow.version,
                        CredentialStoreConnectionRow.read_only,
                        CredentialStoreConnectionRow.writes,
                        CredentialRow.row_id,
                    )
                    .select_from(CredentialStoreConnectionRow)
                    .outerjoin(
                        CredentialRow,
                        and_(
                            CredentialRow.user_email == CredentialStoreConnectionRow.user_email,
                            CredentialRow.credential_id
                            == CredentialStoreConnectionRow.credential_id,
                        ),
                    )
                    .where(CredentialStoreConnectionRow.connection_id == connection_id)
                )
            ).first()
        if row is None:
            return None
        return _Binding(
            user_email=row[0],
            revision=int(row[1]),
            enabled=bool(row[2]),
            credential_id=row[3],
            account_row=row[9],
            credential_version=None if row[6] is None else int(row[6]),
            server=row[4],
            base_url=row[5],
            read_only=bool(row[7]),
            writes=int(row[8]),
        )

    @staticmethod
    def _authorize(binding: _Binding | None, user_email: str) -> _Binding:
        """The binding of a connection ``user_email`` may use; nothing says whose it is."""

        if binding is None or binding.user_email != user_email:
            raise UnknownExternalConnectionError("No such Vaultwarden connection")
        if not binding.enabled:
            raise DisabledExternalConnectionError("No such Vaultwarden connection")
        return binding

    def _lock(self, connection_id: str) -> asyncio.Lock:
        return self._locks.setdefault(connection_id, asyncio.Lock())

    @staticmethod
    def _usable(connection: _Connection, binding: _Binding) -> bool:
        return not (connection.closed or connection.dead) and connection.binding == binding

    def _is_current(self, connection: _Connection) -> bool:
        return (
            not (connection.closed or connection.dead)
            and self._connections.get(connection.connection_id) is connection
        )

    def _require_current(self, connection: _Connection) -> None:
        """Refuse a use whose client was replaced or closed while it was waiting."""

        if not self._is_current(connection):
            raise VaultwardenLockedError("Vaultwarden connection was replaced or closed")

    async def _connection_for(self, connection_id: str, user_email: str) -> _Connection:
        binding = await self._read_binding(connection_id)
        if binding is None or not binding.enabled:
            # Gone or disabled for everybody: no client may keep its keys, whoever asks.
            await self._drop(connection_id)
        binding = self._authorize(binding, user_email)
        existing = self._connections.get(connection_id)
        if existing is not None and self._usable(existing, binding):
            existing.writes = max(existing.writes, binding.writes)
            return existing
        async with self._lock(connection_id):
            if self._closed:
                raise VaultwardenLockedError("Vaultwarden connections are closed")
            # Read again under the lock: a caller that swapped the client meanwhile may have
            # seen a newer row, and an older one must never be applied over it.
            binding = await self._read_binding(connection_id)
            if binding is None or not binding.enabled:
                await self._retire_current(connection_id)
            binding = self._authorize(binding, user_email)
            existing = self._connections.get(connection_id)
            if existing is not None and self._usable(existing, binding):
                existing.writes = max(existing.writes, binding.writes)
                return existing
            if existing is not None:
                await self._retire(existing)
            return await self._run_build(connection_id, binding)

    async def _drop(self, connection_id: str) -> None:
        # Only a connection this process holds has a lock: callers cannot grow the table.
        if connection_id in self._connections:
            async with self._lock(connection_id):
                await self._retire_current(connection_id)

    async def _retire_current(self, connection_id: str) -> None:
        connection = self._connections.get(connection_id)
        if connection is not None:
            await self._retire(connection)

    # -- building and closing ------------------------------------------------------------

    async def _account_secrets(self, user_email: str, credential_id: str) -> VaultwardenSecrets:
        failure: str | None = None
        payload: Mapping[str, Any] = {}
        try:
            payload = await self._read_account(user_email, credential_id)
        except CredentialAccessError as exc:
            failure = "account_missing" if exc.code == "credential_not_found" else "account_invalid"
        if failure is not None:
            raise VaultwardenAccountError(failure)
        return secrets_from_account(payload)

    def _new_client(
        self,
        endpoints: VaultwardenEndpoints,
        secrets: VaultwardenSecrets,
        device_key: str,
        ssl_context: ssl.SSLContext,
    ) -> VaultwardenClient:
        device_identifier, device_name = device_identity(device_key, self._replica_id)
        factory = self._http_client_factory
        return VaultwardenClient(
            endpoints=endpoints,
            email=secrets.email,
            client_id=secrets.client_id,
            client_secret=secrets.client_secret,
            master_password=secrets.master_password,
            device_identifier=device_identifier,
            device_name=device_name,
            http_client=None if factory is None else factory(),
            ssl_context=ssl_context if factory is None else None,
            max_stale=self._max_stale,
        )

    async def _run_build(self, connection_id: str, binding: _Binding) -> _Connection:
        """Build in a task of its own, so ``aclose`` can cancel and wait for it.

        Cancelling the caller cancels the build; cancelling the build (shutdown) refuses the
        caller instead of cancelling it.
        """

        # No await between this check and registering the build, so ``aclose`` either sees
        # the build and cancels it, or the build is never started.
        if self._closed:
            raise VaultwardenLockedError("Vaultwarden connections are closed")
        build = asyncio.create_task(self._build(connection_id, binding), name="vaultwarden-build")
        self._builds.add(build)
        build.add_done_callback(self._builds.discard)
        try:
            await asyncio.wait({build})
        except asyncio.CancelledError:
            build.cancel()
            await asyncio.gather(build, return_exceptions=True)
            raise
        if build.cancelled():
            raise VaultwardenLockedError("Vaultwarden connections are closed")
        return build.result()

    async def _build(self, connection_id: str, binding: _Binding) -> _Connection:
        """Read the account, load the CA bundle (in a thread), then construct and publish.

        The publication is fenced: after the last await the manager must be open and the
        connection row must still equal ``binding``. There is no await between that check
        and publishing the client with its tasks, so a cancellation never leaves a client or
        a task nobody owns.
        """

        try:
            secrets = await self._account_secrets(binding.user_email, binding.credential_id)
            ssl_context = await asyncio.to_thread(self._create_ssl_context)
        except VaultwardenAccountError as exc:
            await self._persist(connection_id, binding.revision, exc.code)
            raise
        if await self._read_binding(connection_id) != binding or self._closed:
            raise VaultwardenLockedError("The connection changed or closed while it was built")
        endpoints = endpoints_for(binding.server, binding.base_url)
        client = self._new_client(endpoints, secrets, connection_id, ssl_context)
        reporter = ViewedEventReporter(flush_delay=self._flush_delay)
        connection = _Connection(
            connection_id=connection_id,
            binding=binding,
            client=client,
            reporter=reporter,
            now=self._clock(),
        )

        async def send(_: str, views: Sequence[tuple[str, datetime]]) -> None:
            await client.report_viewed(views)

        connection.tasks = [
            asyncio.create_task(self._keep_unlocked(connection), name="vaultwarden-unlock"),
            asyncio.create_task(reporter.run(send), name="vaultwarden-events"),
        ]
        self._connections[connection_id] = connection
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self._sweep_loop(), name="vaultwarden-sweep")
        return connection

    async def _retire(self, connection: _Connection) -> None:
        """Cancel the connection's tasks and drop its keys. Safe to repeat."""

        if self._connections.get(connection.connection_id) is connection:
            del self._connections[connection.connection_id]
        connection.closed = True
        connection.settled.set()
        for task in connection.tasks:
            task.cancel()
        # Synchronous: the keys are gone even if this coroutine is cancelled below.
        connection.client.forget()
        if connection.closing is None:
            # Finishes even when the caller is cancelled: no task or HTTP client is left behind.
            closing = asyncio.create_task(self._finish_close(connection), name="vaultwarden-close")
            connection.closing = closing
            self._closing.add(closing)
            closing.add_done_callback(self._closing.discard)
        await asyncio.shield(connection.closing)

    @staticmethod
    async def _finish_close(connection: _Connection) -> None:
        await asyncio.gather(*connection.tasks, return_exceptions=True)
        connection.tasks = []
        await connection.client.aclose()

    # -- unlock and freshness --------------------------------------------------------------

    def _backoff(self, delay: float) -> float:
        return delay + self._jitter() * delay * 0.2

    async def _keep_unlocked(self, connection: _Connection) -> None:
        """Unlock; on failure record the typed code and retry with backoff while in use."""

        delay = self._initial_delay
        while True:
            connection.state = "unlocking"
            connection.settled.clear()
            failure: VaultwardenError | None = None
            code = ""
            try:
                await connection.client.unlock()
            except Exception as exc:
                failure = (
                    exc
                    if isinstance(exc, VaultwardenError)
                    else VaultwardenProtocolError("Unlock failed unexpectedly")
                )
                code = error_code(exc, unlocking=True)
                logger.warning(
                    "vaultwarden: unlock failed, retrying",
                    extra={
                        "extra_data": {
                            "connection_id": connection.connection_id,
                            "error_class": type(exc).__name__,
                            "code": code,
                        }
                    },
                )
            if connection.closed:
                return  # retired meanwhile: its outcome is nobody's
            if failure is None:
                connection.state = "ready"
                connection.failure = None
                connection.settled.set()
                await self._persist(connection.connection_id, connection.binding.revision, None)
                return
            connection.fail(failure, code)
            await self._persist(connection.connection_id, connection.binding.revision, code)
            await self._sleep(self._backoff(delay))
            delay = min(delay * 2, self._max_delay)

    async def _wait_ready(self, connection: _Connection) -> None:
        while True:
            if connection.closed:
                raise VaultwardenLockedError("Vaultwarden connection was closed")
            if connection.state == "ready":
                return
            if connection.state == "error":
                connection.raise_failure()
            try:
                await asyncio.wait_for(connection.settled.wait(), self._unlock_timeout)
            except TimeoutError:
                raise VaultwardenUnavailableError("Vaultwarden unlock timed out") from None

    async def _ensure_fresh(
        self, connection: _Connection, confirm: SourceConfirmation | None = None
    ) -> None:
        """Re-verify the snapshot at most once per interval, per ``confirm`` and per write.

        Parallel callers share the check of the interval. A write of any replica ends the
        interval: the value a person just entered must not lose to an older snapshot.
        """

        async with connection.fresh_lock:
            self._require_current(connection)
            last = connection.last_checked
            lately = last is not None and self._clock() - last < self._min_check_interval
            writes = connection.writes
            if confirm is None:
                if lately and (connection.unconfirmed or connection.checked_writes == writes):
                    return
            elif connection.confirmed is confirm or (lately and connection.unconfirmed):
                # A vault that confirmed nothing lately is not asked again for every reader.
                return
            connection.confirmed = None
            connection.unconfirmed = False
            code: str | None = None
            try:
                status = await connection.client.ensure_fresh(self._max_stale)
                if status.stale:
                    connection.unconfirmed = True
                    # Served from the older snapshot while the vault is unreachable.
                    code = "unreachable"
            except Exception as exc:
                current = self._is_current(connection)
                if isinstance(exc, VaultwardenKeysChangedError):
                    connection.dead = True
                connection.unconfirmed = isinstance(
                    exc, (VaultwardenSnapshotExpiredError, VaultwardenAuthError)
                )
                if current:
                    connection.last_checked = self._clock()
                    await self._persist(
                        connection.connection_id, connection.binding.revision, error_code(exc)
                    )
                raise
            # Retired while refreshing: neither the snapshot nor a state is for anyone.
            self._require_current(connection)
            if code is None:
                connection.checked_writes = writes
            connection.confirmed = confirm
            connection.last_checked = self._clock()
            await self._persist(connection.connection_id, connection.binding.revision, code)

    def _public_state(self, connection: _Connection) -> tuple[str, str | None]:
        if connection.state == "error":
            assert connection.failure is not None
            return "error", connection.failure[2]
        if connection.state == "unlocking":
            return "unlocking", None
        try:
            stale = connection.client.status().stale
        except VaultwardenError as exc:
            return "error", error_code(exc)
        return ("stale" if stale else "ready"), None

    # -- persisted state ------------------------------------------------------------------

    async def _persist(self, connection_id: str, revision: int, code: str | None) -> None:
        """Record the outcome on the connection row: ok, or a typed error code.

        A short transaction of its own. A write needs the row to still have ``revision``
        (the client's), and, across replicas as well as here, the previous write of the same
        state to be at least ``state_write_interval`` old. Only a write that landed uses up
        this replica's slot, so an obsolete one never delays the current connection's state.
        ``revision`` and ``updated_at`` never change.
        """

        kind = "ok" if code is None else "error"
        key = (connection_id, kind)
        now = self._clock()
        last = self._written.get(key)
        if last is not None and now - last < self._state_write_interval:
            return
        stamp = self._wall_clock()
        horizon = stamp - timedelta(seconds=self._state_write_interval)
        column = (
            CredentialStoreConnectionRow.last_ok_at
            if code is None
            else CredentialStoreConnectionRow.last_error_at
        )
        values: dict[str, Any] = (
            {"last_ok_at": stamp}
            if code is None
            else {"last_error_code": code, "last_error_at": stamp}
        )
        try:
            async with self._session_factory() as session, session.begin():
                result = await session.execute(
                    update(CredentialStoreConnectionRow)
                    .where(
                        CredentialStoreConnectionRow.connection_id == connection_id,
                        CredentialStoreConnectionRow.revision == revision,
                        or_(column.is_(None), column < horizon),
                    )
                    .values(updated_at=CredentialStoreConnectionRow.updated_at, **values)
                )
            if int(getattr(result, "rowcount", 0) or 0) > 0:
                self._written[key] = now
        except SQLAlchemyError as exc:
            # Best effort: the state is informational and must never fail a resolve.
            logger.warning(
                "vaultwarden: persisting the connection state failed",
                extra={
                    "extra_data": {
                        "connection_id": connection_id,
                        "error_class": type(exc).__name__,
                    }
                },
            )

    # -- idle eviction and revalidation ----------------------------------------------------

    async def sweep(self) -> None:
        """Close idle clients and clients whose connection or account changed."""

        now = self._clock()
        for connection in list(self._connections.values()):
            idle = now - connection.last_used >= self._idle_timeout
            try:
                binding = None if idle else await self._read_binding(connection.connection_id)
            except SQLAlchemyError as exc:
                logger.warning(
                    "vaultwarden: revalidating a connection failed",
                    extra={"extra_data": {"error_class": type(exc).__name__}},
                )
                continue
            if not idle and binding is not None and binding == connection.binding:
                continue
            async with self._lock(connection.connection_id):
                if self._connections.get(connection.connection_id) is connection:
                    await self._retire(connection)
        horizon = self._clock() - self._state_write_interval
        for written_key, written_at in list(self._written.items()):
            if written_at < horizon and written_key[0] not in self._connections:
                del self._written[written_key]
        # Locks are kept: removing one a waiter still holds a reference to would let a second
        # caller build under a new lock. The table only holds connection IDs that existed and
        # were authorized, so it stays bounded by the user's connections.

    async def _sweep_loop(self) -> None:
        while True:
            await self._sleep(self._sweep_interval)
            await self.sweep()
            if not self._connections:
                # The next build starts a new sweeper.
                self._sweeper = None
                return
