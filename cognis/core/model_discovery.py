"""Periodic model discovery for every provider (docs/specs/model-grades.md, "Discovery").

One owner across replicas runs due providers. A provider run first takes a claim
(a fencing token valid for ``CLAIM``) and reads the provider's configuration
revision (``discovered_models.provider_revision``); only the current holder of that
claim, against that revision, may record an outcome, and what it records belongs to
that revision. The upstream fetch runs outside database transactions and
gives up after ``DEADLINE``, before the claim can expire.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any, get_args

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.maintenance_lease import run_periodic_maintenance
from cognis.providers.llm.discovered_models import provider_revision
from cognis.providers.llm.discovery_errors import LiveModelListUnavailable
from cognis.providers.llm.harness_contracts import HarnessKind
from cognis.providers.llm.harness_presets import harness_kind_for_preset, harness_model_entries
from cognis.providers.llm.model_identity import identify
from cognis.providers.llm.model_plans import catalog
from cognis.store.coordination import DatabaseLeaseStore
from cognis.store.models import LLMProvider, ModelDiscoveryState, ProviderModelPresence

logger = logging.getLogger(__name__)

INTERVAL = timedelta(hours=6)
CLAIM = timedelta(minutes=10)
# A run ends before its claim does, so no other run can start while it may still write.
DEADLINE = timedelta(minutes=8)
RETIRE_AFTER_MISSES = 3
RETIRE_AFTER = timedelta(hours=72)
# Catalogs of at most this many models are saved completely.
SMALL_CATALOG = 40
_DATA = Path(__file__).resolve().parents[1] / "providers" / "llm" / "data"


@cache
def bundled_catalog_digest() -> str:
    """Changes when an upgrade ships different bundled model catalogs."""
    digest = hashlib.sha256()
    for name in ("codex_models.json", "model_families.json"):
        digest.update((_DATA / name).read_bytes())
    for harness in get_args(HarnessKind):
        digest.update(json.dumps(harness_model_entries(harness), sort_keys=True).encode())
    return digest.hexdigest()


async def model_listing(llm: Any, provider_id: str) -> dict[str, Any]:
    """The provider's models as people and agents ask for them.

    When the live list is unavailable this is the bundled list with
    ``fallback: true``; the discovery ledger never learns from it.
    """
    try:
        return {"models": await llm.discover_models(provider_id), "fallback": False}
    except LiveModelListUnavailable as exc:
        return {"models": exc.fallback, "fallback": True}


def _plan_families() -> set[str]:
    return {
        family
        for plan in catalog()["plans"].values()
        for families in plan["grades"].values()
        for family in families
    }


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    # SQLite drops the time zone of TIMESTAMP columns.
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


@dataclass(frozen=True)
class _Claim:
    token: str
    # ``provider_revision`` read with the claim, before any upstream call.
    revision: str


def _insert_state(session: AsyncSession, provider_id: str, now: datetime) -> Any:
    """Create the provider's state row unless another replica already did."""
    insert = postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    return (
        insert(ModelDiscoveryState)
        .values(provider_id=provider_id, next_check_at=now, failures=0)
        .on_conflict_do_nothing(index_elements=["provider_id"])
    )


@dataclass
class DiscoveryResult:
    """What one provider run changed."""

    provider_id: str
    ok: bool
    added: list[str] = field(default_factory=list)
    retired: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def changed(self) -> bool:
        """Whether grades and roles may need recomputing."""
        return bool(self.added or self.retired)


def models_to_offer(
    saved: list[dict[str, Any]], discovered: list[dict[str, Any]], removed: set[str]
) -> list[dict[str, Any]]:
    """Discovered entries, not saved by the person, that the planner may use.

    See the spec's rule. They are kept in the presence ledger, never in the
    provider's saved models.
    """
    saved_ids = {entry.get("model_id") for entry in saved}
    saved_families = {identify(str(model_id)).family_key for model_id in saved_ids if model_id}
    families = _plan_families()
    small = len(discovered) <= SMALL_CATALOG
    result = []
    for entry in discovered:
        model_id = entry.get("model_id")
        if not isinstance(model_id, str) or model_id in saved_ids or model_id in removed:
            continue
        family = identify(model_id).family_key
        if small or family in saved_families or family in families:
            result.append(entry)
    return result


class ModelDiscovery:
    """Refresh every provider's models, offer new ones and track missing ones."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        llm: Any,
        *,
        on_changed: Callable[[list[DiscoveryResult]], Awaitable[None]] | None = None,
    ) -> None:
        self.sessions = session_factory
        self.llm = llm
        self.on_changed = on_changed
        self.leases = DatabaseLeaseStore(session_factory)
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Start the one periodic owner across replicas."""
        self._stop.clear()
        self._task = asyncio.create_task(
            run_periodic_maintenance(
                self.run_due,
                stop=self._stop,
                interval_seconds=300,
                resource_key="model-discovery",
                lease_store=self.leases,
            ),
            name="model-discovery",
        )

    async def stop(self) -> None:
        """Cancel the loop."""
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    async def run_due(self) -> list[DiscoveryResult]:
        """Run every provider whose check is due or whose bundled catalog changed."""
        now = _now()
        digest = bundled_catalog_digest()
        async with self.sessions() as session:
            providers = list(
                await session.scalars(
                    select(LLMProvider.provider_id).where(LLMProvider.status == "active")
                )
            )
            states = {
                row.provider_id: row for row in await session.scalars(select(ModelDiscoveryState))
            }
            due = []
            for provider_id in providers:
                state = states.get(provider_id)
                # A provider without a state row has never run; its claim creates it.
                if (
                    state is None
                    or state.catalog_digest != digest
                    or state.next_check_at.replace(tzinfo=state.next_check_at.tzinfo or UTC) <= now
                ):
                    due.append(provider_id)
        results = []
        for provider_id in due:
            if self._stop.is_set():
                break
            result = await self.run_provider(provider_id, force=True)
            if result is not None:
                results.append(result)
        # Planning also depends on agents (companions) and on time (retirement), so the
        # periodic owner reconciles after every cycle, not only after changes.
        if self.on_changed is not None:
            await self.on_changed([result for result in results if result.changed])
        return results

    async def run_all(self) -> list[DiscoveryResult]:
        """Run every active provider now, then reconcile once."""
        async with self.sessions() as session:
            providers = list(
                await session.scalars(
                    select(LLMProvider.provider_id).where(LLMProvider.status == "active")
                )
            )
        results = [
            result
            for provider_id in providers
            if (result := await self.run_provider(provider_id, force=True)) is not None
        ]
        if self.on_changed is not None:
            await self.on_changed([result for result in results if result.changed])
        return results

    async def _claim(self, provider_id: str, *, force: bool) -> _Claim | None:
        """Take the provider's claim atomically.

        ``None`` while another run holds it, and for an absent or inactive
        provider, which gets no state row.
        """
        now = _now()
        token = uuid.uuid4().hex
        async with self.sessions() as session:
            # Lock order: the provider row, then its discovery state, like completion
            # (_release) and provider deletion. The shared lock keeps the provider from
            # being deleted until the claim is committed.
            provider = await session.scalar(
                select(LLMProvider)
                .where(LLMProvider.provider_id == provider_id)
                .with_for_update(read=True)
            )
            if provider is None or provider.status != "active":
                await session.rollback()
                return None
            revision = provider_revision(provider)
            await session.execute(_insert_state(session, provider_id, now))
            conditions = [
                ModelDiscoveryState.provider_id == provider_id,
                or_(
                    ModelDiscoveryState.claim_until.is_(None),
                    ModelDiscoveryState.claim_until <= now,
                ),
            ]
            if not force:
                conditions.append(ModelDiscoveryState.next_check_at <= now)
            claimed = await session.execute(
                update(ModelDiscoveryState)
                .where(*conditions)
                .values(claim_token=token, claim_until=now + CLAIM)
            )
            if getattr(claimed, "rowcount", 0) != 1:
                await session.rollback()
                return None
            await session.commit()
        return _Claim(token, revision)

    async def _release(
        self, session: AsyncSession, provider_id: str, claim: _Claim
    ) -> tuple[ModelDiscoveryState | None, LLMProvider | None, str | None]:
        """Give up the claim inside the completion transaction, or say why not.

        Returns the state and the provider row (locked) when this run may record its
        outcome; otherwise the reason: ``claim_lost`` when the claim expired or
        another run took it, ``provider_changed`` when the provider was edited
        after the claim, which makes the fetched list stale.
        """
        now = _now()
        # Lock order: the provider row first, then its discovery state, as in the
        # claim and in provider deletion (whose delete cascades to the state row);
        # the reverse order deadlocks against a deletion. Holding the provider also
        # keeps an edit from landing between the revision check and the commit.
        provider = await session.scalar(
            select(LLMProvider).where(LLMProvider.provider_id == provider_id).with_for_update()
        )
        released = await session.execute(
            update(ModelDiscoveryState)
            .where(
                ModelDiscoveryState.provider_id == provider_id,
                ModelDiscoveryState.claim_token == claim.token,
                ModelDiscoveryState.claim_until > now,
            )
            .values(claim_token=None, claim_until=None)
        )
        if getattr(released, "rowcount", 0) != 1:
            return None, None, "claim_lost"
        state = await session.get(ModelDiscoveryState, provider_id)
        if provider is None or state is None or provider_revision(provider) != claim.revision:
            if state is not None:
                # The new configuration deserves its own run right away.
                state.next_check_at = now
            return None, None, "provider_changed"
        return state, provider, None

    async def run_provider(
        self, provider_id: str, *, force: bool = False
    ) -> DiscoveryResult | None:
        """Discover one provider's models.

        ``None`` when nothing ran: another run holds the claim, or the provider is
        absent or inactive.
        """
        claim = await self._claim(provider_id, force=force)
        if claim is None:
            return None
        try:
            async with asyncio.timeout(DEADLINE.total_seconds()):
                discovered = await self.llm.discover_models(provider_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Credentials, an offline executor, an upstream error or the deadline:
            # nothing is learned about the models, so the ledger stays as it is.
            category = type(exc).__name__
            logger.info("Model discovery failed provider=%s error=%s", provider_id, category)
            return await self._record_failure(provider_id, claim, category)
        return await self._apply(
            provider_id, claim, [entry for entry in discovered if isinstance(entry, dict)]
        )

    async def _record_failure(
        self, provider_id: str, claim: _Claim, category: str
    ) -> DiscoveryResult:
        async with self.sessions() as session:
            state, _, refused = await self._release(session, provider_id, claim)
            if state is not None:
                state.failures += 1
                state.error = category[:200]
                backoff = min(INTERVAL, timedelta(minutes=15) * (2 ** min(state.failures - 1, 5)))
                state.next_check_at = _now() + backoff
            await session.commit()
        return DiscoveryResult(provider_id, ok=False, error=refused or category)

    async def _apply(
        self, provider_id: str, claim: _Claim, discovered: list[dict[str, Any]]
    ) -> DiscoveryResult:
        now = _now()
        result = DiscoveryResult(provider_id, ok=True)
        listed = {str(entry["model_id"]) for entry in discovered if entry.get("model_id")}
        async with self.sessions() as session:
            state, provider, refused = await self._release(session, provider_id, claim)
            if refused is not None or state is None or provider is None:
                logger.info("Model discovery discarded provider=%s reason=%s", provider_id, refused)
                await session.commit()
                return DiscoveryResult(provider_id, ok=False, error=refused)
            # The provider's saved models are the person's: discovery reads them and
            # never writes them, because resolving a model named without its provider
            # reads them too (a second provider listing the same model would make a
            # legacy binding ambiguous). What the planner may use besides them is the
            # ledger's ``entry``.
            config = dict(provider.config or {})
            bundled = harness_kind_for_preset(config.get("preset")) is not None
            saved = [entry for entry in config.get("models") or [] if isinstance(entry, dict)]
            presence = {
                row.model_id: row
                for row in await session.scalars(
                    select(ProviderModelPresence).where(
                        ProviderModelPresence.provider_id == provider_id
                    )
                )
            }
            saved_ids = {str(entry.get("model_id")) for entry in saved}
            removed = {
                model_id
                for model_id, row in presence.items()
                if row.saved_once and model_id not in saved_ids
            }
            to_offer = {
                str(entry["model_id"]): entry
                for entry in models_to_offer(saved, discovered, removed)
            }
            for model_id in listed | set(presence):
                row = presence.get(model_id)
                if row is None:
                    row = ProviderModelPresence(
                        provider_id=provider_id,
                        model_id=model_id,
                        first_seen_at=now,
                        last_seen_at=now,
                        consecutive_misses=0,
                        saved_once=False,
                        source="bundled" if bundled else "live",
                    )
                    session.add(row)
                    presence[model_id] = row
                if model_id in to_offer:
                    if row.entry is None or row.provider_revision != claim.revision:
                        result.added.append(model_id)
                    row.entry = to_offer[model_id]
                elif model_id in saved_ids or model_id in removed:
                    # Saved (the person's entry wins) or removed by the person.
                    row.entry = None
                if model_id in listed:
                    row.last_seen_at = now
                    row.consecutive_misses = 0
                    row.missing_since = None
                    if row.provider_revision != claim.revision:
                        # First listed under this configuration, which decides whether
                        # the list is live (a miss counts) or bundled (it never does).
                        row.source = "bundled" if bundled else "live"
                    # Listed under this configuration; a model the provider did not
                    # list keeps the revision it was last seen under.
                    row.provider_revision = claim.revision
                elif row.provider_revision != claim.revision:
                    # Never listed under this configuration: a miss here says nothing
                    # about a retirement, and what the old one missed is void.
                    row.consecutive_misses = 0
                    row.missing_since = None
                elif not bundled:
                    was_retired = is_retired(row, now)
                    row.consecutive_misses += 1
                    row.missing_since = row.missing_since or now
                    in_use = model_id in saved_ids or row.entry is not None
                    if not was_retired and is_retired(row, now) and in_use:
                        result.retired.append(model_id)
            for model_id in saved_ids:
                if model_id in presence:
                    presence[model_id].saved_once = True
            state.checked_at = now
            state.next_check_at = now + INTERVAL
            state.catalog_digest = bundled_catalog_digest()
            state.failures = 0
            state.error = None
            await session.commit()
        if result.added or result.retired:
            logger.info(
                "Model discovery provider=%s added=%d retired=%d",
                provider_id,
                len(result.added),
                len(result.retired),
            )
            invalidate = getattr(self.llm, "invalidate_runtime_capability_cache_for_provider", None)
            if callable(invalidate):
                invalidate(provider_id)
        return result


def is_retired(row: ProviderModelPresence, now: datetime) -> bool:
    """A live provider stopped listing the model for long enough."""
    missing_since = _aware(row.missing_since)
    return (
        row.source == "live"
        and row.consecutive_misses >= RETIRE_AFTER_MISSES
        and missing_since is not None
        and now - missing_since >= RETIRE_AFTER
    )


async def retired_models(session: AsyncSession) -> set[tuple[str, str]]:
    """``(provider_id, model_id)`` of every model discovery considers retired.

    Only evidence gathered under the provider's current configuration counts: a
    model the old endpoint stopped listing is not retired on the new one.
    """
    now = _now()
    rows = list(
        await session.scalars(
            select(ProviderModelPresence).where(
                ProviderModelPresence.consecutive_misses >= RETIRE_AFTER_MISSES
            )
        )
    )
    providers = {
        provider.provider_id: provider_revision(provider)
        for provider in await session.scalars(
            select(LLMProvider).where(
                LLMProvider.provider_id.in_({row.provider_id for row in rows})
            )
        )
    }
    return {
        (row.provider_id, row.model_id)
        for row in rows
        if is_retired(row, now) and row.provider_revision == providers.get(row.provider_id)
    }
