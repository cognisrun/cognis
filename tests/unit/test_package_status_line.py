"""An installed app publishes one short status line that the dashboard reads."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.store.models import PackageConfigurationRow
from tests.unit.package_env import ATLAS, BROOK, OTHER, package_env
from tests.unit.test_journal_package import NEW_CONFIG, make_service
from tests.unit.test_package_tools import APPROVED_OWNER_CHAT, OWNER_CHAT, tools_for


async def set_up_journal(service: Any) -> str:
    planned = await tools_for(service, agent=BROOK)["package_plan"](
        {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG}, OWNER_CHAT
    )
    applied = await tools_for(service, agent=ATLAS)["package_apply"](
        {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]}, APPROVED_OWNER_CHAT
    )
    return str(applied["configuration_id"])


async def listed_line(service: Any, configuration_id: str) -> dict[str, Any] | None:
    listed = await tools_for(service)["package_list"]({}, None)
    (setup,) = [item for item in listed["configurations"] if item["id"] == configuration_id]
    return setup["status_line"]


@pytest.mark.asyncio
async def test_status_line_is_set_read_and_ends_after_eighteen_hours(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up_journal(service)
        assert await listed_line(service, setup) is None
        async with env.factory() as db:
            before = (await db.get(PackageConfigurationRow, setup)).updated_at  # type: ignore[union-attr]

        set_line = await tools_for(service)["package_status"](
            {
                "configuration_id": setup,
                "text": "  Evening ·\n tomorrow 07:00 parcel ",
                "tone": "attention",
            },
            None,
        )

        assert set_line["text"] == "Evening · tomorrow 07:00 parcel"
        line = await listed_line(service, setup)
        assert line is not None
        assert (line["text"], line["tone"]) == ("Evening · tomorrow 07:00 parcel", "attention")
        async with env.factory() as db:
            row = await db.get(PackageConfigurationRow, setup)
            assert row is not None and row.updated_at == before
            stale = {
                **(row.status_line or {}),
                "updated_at": (datetime.now(UTC) - timedelta(hours=19)).isoformat(),
            }
            await db.execute(
                sa.update(PackageConfigurationRow)
                .where(PackageConfigurationRow.configuration_id == setup)
                .values(status_line=stale)
            )
            await db.commit()
        assert await listed_line(service, setup) is None


@pytest.mark.asyncio
async def test_status_line_is_plain_text_of_at_most_eighty_characters(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up_journal(service)
        tools = tools_for(service)

        assert (await tools["package_status"]({"configuration_id": setup, "text": "x" * 80}, None))[
            "text"
        ] == "x" * 80
        for text in ("x" * 81, "   ", "<b>bold</b>"):
            refused = await tools["package_status"]({"configuration_id": setup, "text": text}, None)
            assert refused.get("error"), text
        line = await listed_line(service, setup)
        assert line is not None and line["text"] == "x" * 80


@pytest.mark.asyncio
async def test_only_the_owner_sets_the_status_line(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up_journal(service)

        refused = await tools_for(service, user=OTHER, agent="ember")["package_status"](
            {"configuration_id": setup, "text": "Hello"}, None
        )

        assert refused["error"] == "configuration_not_found"
        assert await listed_line(service, setup) is None
