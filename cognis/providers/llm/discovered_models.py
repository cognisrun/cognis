"""Which discovered models count: observations of a provider's current configuration.

Model discovery records what a provider lists in ``provider_model_presence``. An
observation counts (planning, offers, validation of provider-qualified targets and
request metadata) only while the provider still has the configuration that produced
it, so an edited endpoint or credential never serves what the old one listed
(docs/specs/model-grades.md).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.models import LLMProvider, ProviderModelPresence

# Settings that do not change what the endpoint lists: the person's saved models and
# the monitoring thresholds.
_NOT_OBSERVED = frozenset({"models", "monitoring"})


def provider_revision(provider: LLMProvider) -> str:
    """The configuration of ``provider`` that an observation of its models belongs to."""
    config = {
        key: value for key, value in (provider.config or {}).items() if key not in _NOT_OBSERVED
    }
    value = [config, provider.location, provider.backend, provider.owner_email]
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


async def current_observations(
    session: AsyncSession, providers: Sequence[LLMProvider], *, model_id: str | None = None
) -> dict[tuple[str, str], dict[str, Any]]:
    """Offered discoveries of ``providers`` made under their current configuration.

    Maps ``(provider_id, model_id)`` to the discovered model entry.
    """
    revisions = {provider.provider_id: provider_revision(provider) for provider in providers}
    if not revisions:
        return {}
    query = select(
        ProviderModelPresence.provider_id,
        ProviderModelPresence.model_id,
        ProviderModelPresence.entry,
        ProviderModelPresence.provider_revision,
    ).where(
        ProviderModelPresence.provider_id.in_(revisions),
        ProviderModelPresence.entry.is_not(None),
    )
    if model_id is not None:
        query = query.where(ProviderModelPresence.model_id == model_id)
    rows = await session.execute(
        query.order_by(ProviderModelPresence.provider_id, ProviderModelPresence.model_id)
    )
    return {
        (provider_id, observed_model): entry
        for provider_id, observed_model, entry, revision in rows
        if revision == revisions[provider_id] and isinstance(entry, dict)
    }
