"""Work board areas and families through the real setup and merge (work-board-v2.md §14.7, 1).

A setup without a preset or areas gets a Signals area, one area per source and Other;
choosing a preset or areas later reclassifies open items at the next merge, and an
unchanged merge after that changes nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from cognis.api.package_models import PackagePlanRequest
from cognis.core.packages.live import owner_actor
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_journal_package import make_service
from tests.unit.test_package_work_board import BOARD, MERGE, OPEN, agent, config, set_up, sql
from tests.unit.test_project_apps import seed_project

pytestmark = pytest.mark.asyncio

KINDS = [
    {"kind": "chore", "family": "task", "statuses": [{"status": "open", "lane": "needs_you"}]},
    {"kind": "ping", "family": "signal", "statuses": [{"status": "firing", "lane": "needs_you"}]},
    {"kind": "note", "family": "document", "statuses": [{"status": "new", "lane": "watch"}]},
]
STAGE = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, status, "
    "last_verified_at, evidence_line) VALUES ($sweep, $source, $key, $source, $kind, "
    "'https://example.org/' || $key, $key, $status, now(), 'seen in a test')"
)
# (source, key, kind, status)
ROWS = [
    ("tracker", "tracker:c1", "chore", "open"),
    ("tracker", "tracker:p1", "ping", "firing"),
    ("mail", "mail:n1", "note", "new"),
]


def neutral() -> dict[str, Any]:
    cfg = config(kinds=KINDS)
    del cfg["presets"]
    cfg["sources"][0].update(system="tracker", kinds=["chore", "ping"])
    cfg["sources"][1].update(system="mail", kinds=["note"])
    return cfg


async def merge(env, ledger: str) -> dict[str, Any]:
    sweep_id = "sw_" + uuid4().hex
    sources = json.dumps(["tracker", "mail"])
    await sql(
        env,
        agent(),
        ledger,
        OPEN,
        sweep=sweep_id,
        mode="full",
        sources=sources,
        key=None,
        request=None,
        run="full",
        reads="[]",
    )
    for source, key, kind, status in ROWS:
        await sql(
            env,
            agent(),
            ledger,
            STAGE,
            sweep=sweep_id,
            source=source,
            key=key,
            kind=kind,
            status=status,
        )
    for source in ("tracker", "mail"):
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.stage_status VALUES ($sweep, $source, true, NULL)",
            sweep=sweep_id,
            source=source,
        )
    return (await sql(env, agent(), ledger, MERGE, sweep=sweep_id))["rows"][0]


async def classes(env, ledger: str) -> dict[str, tuple[str, str]]:
    rows = (
        await sql(
            env, owner_actor(OWNER), ledger, "SELECT id, family, area FROM w.items ORDER BY id"
        )
    )["rows"]
    return {row["id"]: (row["family"], row["area"]) for row in rows}


async def reconfigure(env, configuration_id: str, cfg: dict[str, Any]) -> None:
    service = await make_service(env)
    review = await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {
                "package_id": BOARD,
                "configuration_id": configuration_id,
                "action": "configure",
                "config": cfg,
            }
        ),
    )
    applied = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
    assert applied.status == "applied", applied.model_dump_json()


async def test_areas_come_from_sources_then_presets_and_setup_and_follow_changes(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = neutral()
        configuration_id, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        areas = (await sql(env, agent(), ledger, "SELECT id FROM w.area_defs ORDER BY position"))[
            "rows"
        ]
        assert [row["id"] for row in areas] == ["signals", "tracker", "mail"]

        first = await merge(env, ledger)
        assert first["new"] == 3
        assert await classes(env, ledger) == {
            "mail:n1": ("document", "mail"),
            "tracker:c1": ("task", "tracker"),
            "tracker:p1": ("signal", "signals"),
        }

        # The engineering preset's areas: its signal area takes the ping, the rest is Other
        # or the preset's own areas.
        await reconfigure(env, configuration_id, {**cfg, "presets": ["engineering"]})
        again = await merge(env, ledger)
        assert (again["new"], again["changed"], again["retired"]) == (0, 0, 0)
        engineering = await classes(env, ledger)
        assert engineering["tracker:p1"] == ("signal", "operations")
        assert engineering["mail:n1"][0] == "document"

        # Own areas without a signal match: Signals comes first anyway.
        own = [{"id": "chores", "label": "Chores", "match": {"kinds": ["chore"]}}]
        await reconfigure(env, configuration_id, {**cfg, "areas": own})
        await merge(env, ledger)
        assert await classes(env, ledger) == {
            "mail:n1": ("document", "other"),
            "tracker:c1": ("task", "chores"),
            "tracker:p1": ("signal", "signals"),
        }

        # An unchanged merge writes no class change and no log entry for an item.
        items_before = (
            await sql(env, owner_actor(OWNER), ledger, "SELECT * FROM w.items ORDER BY id")
        )["rows"]
        log_before = (
            await sql(
                env,
                owner_actor(OWNER),
                ledger,
                "SELECT count(*) AS n FROM w.log WHERE key IS NOT NULL",
            )
        )["rows"][0]["n"]
        unchanged = await merge(env, ledger)
        assert (unchanged["new"], unchanged["changed"], unchanged["retired"]) == (0, 0, 0)
        items_after = (
            await sql(env, owner_actor(OWNER), ledger, "SELECT * FROM w.items ORDER BY id")
        )["rows"]
        moving = {"last_seen_at", "last_verified_at", "sweep_id", "swept_at"}
        assert [{k: v for k, v in r.items() if k not in moving} for r in items_after] == [
            {k: v for k, v in r.items() if k not in moving} for r in items_before
        ]
        log_after = (
            await sql(
                env,
                owner_actor(OWNER),
                ledger,
                "SELECT count(*) AS n FROM w.log WHERE key IS NOT NULL",
            )
        )["rows"][0]["n"]
        assert log_after == log_before
