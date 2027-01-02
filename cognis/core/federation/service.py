"""Federation as one running part of the controller.

:class:`FederationService` always exists, so features can register with it and it can say
why federation is not active. Everything that needs this instance's key is in
:class:`FederationRuntime`, which an installation that cannot federate never creates.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis import __version__
from cognis.config import CognisConfig
from cognis.core.federation.destinations import usable_federation_origin
from cognis.core.federation.discovery import build_discovery_document
from cognis.core.federation.events import FederationEvent, ResourceMetadata, ResourceType
from cognis.core.federation.gate import FederationGate
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.instances import InstanceStore
from cognis.core.federation.intake import IntakeProcessor, IntakeStore, RemoteChangeHandler
from cognis.core.federation.key_rotation import KeyRotationStatus, KeyRotator
from cognis.core.federation.key_source import InMemoryDiscoveryStore, RemoteKeySource
from cognis.core.federation.local import (
    FederationUnavailableError,
    FederationUnavailableReason,
    LocalInstance,
    load_local_instance,
)
from cognis.core.federation.outbox import OutboxDelivery
from cognis.core.federation.policy import FederationMode, FederationPolicy
from cognis.core.federation.tokens import RequestSigner, RequestVerifier
from cognis.core.federation.transport import FederationHttpClient, load_tls_context
from cognis.core.federation.workers import FederationWakeup, describe_error
from cognis.logging import get_logger
from cognis.store.federation_models import (
    FederationInboundSyncRow,
    FederationInstanceRow,
    FederationOutboxRow,
)

logger = get_logger(__name__)

# Returns the current metadata of one resource for a person on another instance, given as
# the instance's origin and the username there, or None when that person may not know
# about it. It answers for terminal resources too: this is how the other side learns that
# access ended. The caller already checked that federation is active toward the instance.
ResourceReader = Callable[[InstanceOrigin, str, str], Awaitable[ResourceMetadata | None]]

# Hears that something is going on with a resource of another instance, for example that an
# agent works: its origin, the username here that the event names, and the resource's ID.
# Nobody checked whether that person exists or may know the resource.
ActivityHandler = Callable[[InstanceOrigin, str, str], Awaitable[None]]

# More at once are dropped. Whatever has to arrive comes as an event that is stored.
_MAX_ACTIVITIES = 100


class FederationStatus(BaseModel):
    """The state of federation, for administrators."""

    active: bool
    reason: FederationUnavailableReason | None
    mode: FederationMode
    origin: str | None
    active_key_id: str | None
    key_ids: list[str]
    key_rotation: KeyRotationStatus | None
    trusted_instances: list[str]
    blocked_instances: list[str]
    # Whether programs may use agents with an access key, independent of the mode.
    access_keys_enabled: bool
    known_instances: int
    outbox_backlog: int
    intake_backlog: int
    # Shares that were not stored, because too many waited for the same person.
    dropped_items: int


class FederationRuntime:
    """The parts that act as this instance: gate, client and workers."""

    def __init__(
        self,
        local: LocalInstance,
        key_rotator: KeyRotator,
        client: FederationHttpClient,
        signer: RequestSigner,
        session_factory: async_sessionmaker[AsyncSession],
        policy: FederationPolicy,
        instances: InstanceStore,
        intake: IntakeStore,
        handlers: dict[ResourceType, RemoteChangeHandler],
        **worker_options: Any,
    ) -> None:
        """``worker_options`` go to every :class:`InstanceWorker`."""
        self.local = local
        self.key_rotator = key_rotator
        self.client = client
        self.signer = signer
        self._keys = RemoteKeySource(fetch=client.fetch_discovery, store=instances)
        # Strangers cause the sign-ins with a home instance. So these have a cache and limits
        # of their own: nothing that anybody can observe of other requests changes with them.
        self.login_keys = RemoteKeySource(
            fetch=partial(client.fetch_discovery, counted=False),
            store=InMemoryDiscoveryStore(),
            counted=False,
        )
        self.login_verifier = RequestVerifier(
            origin=local.origin, is_active_toward=policy.is_active_toward, keys=self.login_keys
        )
        self.gate = FederationGate(
            policy,
            RequestVerifier(
                origin=local.origin, is_active_toward=policy.is_active_toward, keys=self._keys
            ),
            self.login_verifier,
            instances,
        )
        self._instances = instances
        self._intake_store = intake
        self.outbox_worker = OutboxDelivery(
            session_factory, client, policy, origin=local.origin, **worker_options
        ).worker
        self.intake = IntakeProcessor(
            session_factory,
            client,
            policy,
            origin=local.origin,
            handlers=handlers,
            **worker_options,
        )

    async def discovery(self) -> tuple[bytes, str]:
        """Return the discovery document as of now, and its entity tag."""
        document = build_discovery_document(
            origin=self.local.origin,
            key_set=await self.local.refresh(),
            software_version=__version__,
        )
        body = document.model_dump_json().encode()
        return body, f'"{hashlib.sha256(body).hexdigest()[:32]}"'

    async def advance_key_rotation(self) -> None:
        """Take the next step of a rotation of this instance's key, if it is due."""
        await asyncio.to_thread(self.key_rotator.advance)

    async def clean_up(self) -> None:
        """Remove what other instances left behind."""
        await self._intake_store.remove_expired()
        await self._instances.remove_forgotten()

    async def aclose(self) -> None:
        """Stop discovery fetches and close connections. The workers must have ended."""
        await self._keys.aclose()
        await self.login_keys.aclose()
        await self.client.aclose()


class FederationService:
    """What the rest of the controller uses of federation."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        controller_id: str,
        deployment_problem: FederationUnavailableReason | None,
        public_origin: InstanceOrigin | None = None,
    ) -> None:
        """Use :meth:`start`."""
        self._session_factory = session_factory
        self.policy = FederationPolicy(session_factory, deployment_problem)
        # Where others reach this instance. Programs with an access key need it also when this
        # instance cannot federate (spec section 11.6).
        self.public_origin = public_origin
        # Sends the push notifications of such programs, over the same pinned transport. Unsigned:
        # a program gets no request token. None when no HTTPS context could be loaded.
        self.program_client: FederationHttpClient | None = None
        self.instances = InstanceStore(session_factory)
        self.intake = IntakeStore(session_factory)
        self.wakeup = FederationWakeup(controller_id)
        self.runtime: FederationRuntime | None = None
        self._handlers: dict[ResourceType, RemoteChangeHandler] = {}
        self._readers: dict[ResourceType, ResourceReader] = {}
        self._activity_handlers: dict[ResourceType, ActivityHandler] = {}
        self._activities: dict[tuple[InstanceOrigin, str], asyncio.Task[None]] = {}

    @classmethod
    async def start(
        cls,
        config: CognisConfig,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        controller_id: str,
        **worker_options: Any,
    ) -> FederationService:
        """Load this instance's identity. A deployment that has none gets no runtime.

        Starts nothing in the background; the composition root runs the workers.
        """
        origin = usable_federation_origin(
            config.public_base_url, config.federation_private_destinations
        )
        problem: FederationUnavailableReason | None = None
        try:
            local = await asyncio.to_thread(load_local_instance, config)
        except FederationUnavailableError as exc:
            problem = exc.reason
        try:
            tls = await asyncio.to_thread(load_tls_context, config.federation_ca_file)
        except FederationUnavailableError as exc:
            tls, problem = None, problem or exc.reason
        if problem is not None:
            service = cls(
                session_factory,
                controller_id=controller_id,
                deployment_problem=problem,
                public_origin=origin,
            )
            if tls is not None and origin is not None:
                service.program_client = FederationHttpClient(
                    private_destinations=config.federation_private_destinations, ssl_context=tls
                )
            return service
        service = cls(
            session_factory,
            controller_id=controller_id,
            deployment_problem=None,
            public_origin=origin,
        )
        signer = RequestSigner(local)
        runtime = service.runtime = FederationRuntime(
            local,
            KeyRotator(config.federation_keys_path, external=config.require_external_crypto),
            FederationHttpClient(
                private_destinations=config.federation_private_destinations,
                signer=signer,
                ssl_context=tls,
            ),
            signer,
            session_factory,
            service.policy,
            service.instances,
            service.intake,
            service._handlers,
            **worker_options,
        )
        service.program_client = runtime.client
        for worker in (runtime.outbox_worker, *runtime.intake.workers):
            service.wakeup.add(worker)
        return service

    def handle_changes(self, resource_type: ResourceType, handler: RemoteChangeHandler) -> None:
        """Register what happens here when a resource on another instance changed."""
        if resource_type in self._handlers:
            raise ValueError(f"{resource_type} already has a handler")
        self._handlers[resource_type] = handler

    def serve_resources(self, resource_type: ResourceType, reader: ResourceReader) -> None:
        """Register who answers questions about resources that this instance owns."""
        if resource_type in self._readers:
            raise ValueError(f"{resource_type} already has a reader")
        self._readers[resource_type] = reader

    def handle_activity(self, resource_type: ResourceType, handler: ActivityHandler) -> None:
        """Register who hears that something is going on with a resource elsewhere."""
        if resource_type in self._activity_handlers:
            raise ValueError(f"{resource_type} already has an activity handler")
        self._activity_handlers[resource_type] = handler

    def note_activity(self, origin: InstanceOrigin, event: FederationEvent) -> None:
        """Pass such an event of a verified instance on, without waiting for the handler.

        So the sender cannot notice whether the person exists. While one is handled, more
        about the same resource are dropped.
        """
        handler = self._activity_handlers.get(event.resource_type)
        key = (origin, event.resource_id)
        if (
            handler is None
            or event.recipient is None
            or key in self._activities
            or len(self._activities) >= _MAX_ACTIVITIES
        ):
            return
        self._activities[key] = asyncio.create_task(
            self._handle_activity(handler, key, event.recipient), name="federation-activity"
        )

    async def _handle_activity(
        self, handler: ActivityHandler, key: tuple[InstanceOrigin, str], username: str
    ) -> None:
        try:
            await handler(key[0], username, key[1])
        except Exception as exc:
            logger.warning(
                "Could not pass on an activity of another instance",
                extra={"extra_data": {"instance": key[0], **describe_error(exc)}},
            )
        finally:
            self._activities.pop(key, None)

    async def read_resource(
        self, origin: InstanceOrigin, username: str, resource_type: ResourceType, resource_id: str
    ) -> ResourceMetadata | None:
        """Answer a person on another instance. None for everything they may not know."""
        reader = self._readers.get(resource_type)
        return None if reader is None else await reader(origin, username, resource_id)

    async def status(self) -> FederationStatus:
        """Describe the current state and the backlogs."""
        state = await self.policy.read()
        async with self._session_factory() as session:
            known, outbox, intake = [
                await session.scalar(select(func.count()).select_from(table)) or 0
                for table in (FederationInstanceRow, FederationOutboxRow, FederationInboundSyncRow)
            ]
            dropped = await session.scalar(select(func.sum(FederationInstanceRow.dropped_items)))
        origin = active_key_id = key_rotation = None
        key_ids: list[str] = []
        if self.runtime is not None:
            key_set = await self.runtime.local.refresh()
            origin = self.runtime.local.origin
            active_key_id, key_ids = key_set.active_kid, key_set.kids
            key_rotation = await asyncio.to_thread(self.runtime.key_rotator.describe, key_set)
        return FederationStatus(
            active=state.active,
            reason=state.unavailable_reason,
            mode=state.mode,
            origin=origin,
            active_key_id=active_key_id,
            key_ids=key_ids,
            key_rotation=key_rotation,
            trusted_instances=sorted(state.trusted),
            blocked_instances=sorted(state.blocked),
            access_keys_enabled=state.access_keys_enabled,
            known_instances=known,
            outbox_backlog=outbox,
            intake_backlog=intake,
            dropped_items=dropped or 0,
        )

    async def aclose(self) -> None:
        """Release network resources after the workers and the server stopped."""
        activities = list(self._activities.values())
        for activity in activities:
            activity.cancel()
        await asyncio.gather(*activities, return_exceptions=True)
        if self.runtime is not None:
            await self.runtime.aclose()
        elif self.program_client is not None:
            await self.program_client.aclose()
