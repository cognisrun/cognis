"""Apps that can take shared content: the entry documents that declare an intake action."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from cognis.api.package_models import PackageAppInfo
from cognis.core.content_labels import last_accessed
from cognis.core.packages.service import PackageService
from cognis.models.rich_actions import ACTION_ADAPTER, IntakeInput
from cognis.store.content_liveness import deliverable_row_is_readable
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.document_people import person_may_read_document
from cognis.store.queries import get_deliverable_lineage_head

logger = logging.getLogger(__name__)


class ShareTarget(BaseModel):
    """One app the share sheet offers, with the intake action it opens prefilled."""

    configuration_id: str
    title: str
    icon_url: str | None = None
    app: PackageAppInfo | None = None
    # The entry document's lineage, as app tiles open it.
    entry_id: str
    action: str
    action_label: str


async def share_targets(
    packages: PackageService, factory: Any, store: Any, email: str
) -> list[ShareTarget]:
    """The person's readable apps whose entry declares an intake action, most recently opened first."""
    configurations = [
        item
        for item in await packages.read_configurations(email)
        if item.entry is not None and item.status != "removed"
    ]
    heads: dict[str, Any] = {}
    async with factory() as db:
        for item in configurations:
            assert item.entry is not None
            head = await get_deliverable_lineage_head(db, item.entry.id)
            if (
                head is not None
                and deliverable_row_is_readable(head)
                and await person_may_read_document(db, head, email)
            ):
                heads[item.entry.id] = head
        opened = await last_accessed(db, "deliverable", heads)
    # Opened apps first, most recent open first (the entry's recorded last access), then never-opened
    # apps by when their setup changed.
    found: list[tuple[tuple[bool, datetime], ShareTarget]] = []
    for item in configurations:
        assert item.entry is not None
        head = heads.get(item.entry.id)
        if head is None:
            continue
        await hydrate_deliverable_payload(head, store)
        try:
            actions = ACTION_ADAPTER.validate_python((head.rich_payload or {}).get("actions", {}))
        except ValueError:
            # A head whose actions no longer validate cannot run any; the app simply is not offered.
            logger.warning("share target skipped: invalid actions lineage=%s", item.entry.id)
            continue
        for name, definition in actions.items():
            if any(isinstance(field, IntakeInput) for field in definition.inputs.values()):
                found.append(
                    (
                        (
                            item.entry.id in opened,
                            opened.get(item.entry.id, item.updated_at),
                        ),
                        ShareTarget(
                            configuration_id=item.id,
                            title=item.title,
                            icon_url=item.icon_url,
                            app=item.app,
                            entry_id=item.entry.id,
                            action=name,
                            action_label=definition.label,
                        ),
                    )
                )
                break
    found.sort(key=lambda pair: pair[0], reverse=True)
    return [target for _, target in found]
