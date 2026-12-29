"""A Work board updated within one ledger version keeps every view usable.

0.2.6 to 0.2.7 kept schema version 4: only the maintain steps whose SQL changed ran, so
the stored view w.staged_links stayed bound to the old w.staged and every later merge
failed with a binder error.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from cognis.api.package_models import PackagePlanRequest
from cognis.core.packages import manifest as package_manifest
from cognis.core.packages.applier import Applier
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.service import seed_bundled_packages
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_journal_package import make_service
from tests.unit.test_package_work_board import (
    BOARD,
    PLAN,
    agent,
    config,
    json_sweep,
    set_up,
    sql,
)
from tests.unit.test_package_work_board_recap import at, day, recap_config
from tests.unit.test_package_work_board_update import FIXTURES, bundled_release  # noqa: F401
from tests.unit.test_project_apps import seed_project

pytestmark = pytest.mark.asyncio

ROWS = [
    {"key": "tracker:a#1", "status": "changes_requested", "title": "Fix the export"},
    {"key": "tracker:a#2", "status": "waiting_review", "title": "Move tokens"},
]


async def update(env, configuration_id: str) -> None:
    """Plan and apply the update to the bundled release."""
    bundled_packages.cache_clear()
    async with env.factory() as db:
        await seed_bundled_packages(db)
        await db.commit()
    service = await make_service(env)
    update = await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": BOARD, "configuration_id": configuration_id, "action": "configure"}
        ),
    )
    applied = await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
    assert applied.status == "applied", applied
    (ledger_op,) = [op for op in update.operations if op.resource_key == "ledger"]
    assert ledger_op.action == "update"


async def update_to_bundled(env, configuration_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    await update(env, configuration_id)


@pytest.mark.parametrize("bundled_release", ["0_2_6"], indirect=True)
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_0_2_6_board_updates_and_its_next_sweep_merges_staged_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811
    backend: str,
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=config())
        ledger = resources["ledger"]
        assert (await json_sweep(env, ledger, ROWS, release=bundled_release))["new"] == 2

        await update_to_bundled(env, configuration_id, monkeypatch)

        # The next sweep with staged rows merges under the new release.
        rows = [*ROWS, {"key": "tracker:a#3", "status": "waiting_review", "title": "Rotate keys"}]
        merged = await json_sweep(env, ledger, rows)
        assert (merged["new"], merged["retired"]) == (1, 0)


@pytest.mark.parametrize("bundled_release", ["0_2_7"], indirect=True)
async def test_an_update_does_not_warn_about_a_source_only_refreshed_or_imported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811
) -> None:
    """Neither is a try to read the source, so it counts from the update."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=config())
        ledger = resources["ledger"]
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.sweeps (sweep_id, mode, sources, coverage, started_at, finished_at, item_key) "
            "SELECT id, mode, src, src, now() - INTERVAL 20 DAY, now() - INTERVAL 20 DAY, k FROM (VALUES "
            "('sw_item', 'item', '[\"tracker\"]', 'tracker:a#1'), "
            "('sw_seed', 'seed', '[\"mail\"]', NULL)) t(id, mode, src, k)",
        )

        await update_to_bundled(env, configuration_id, monkeypatch)

        late = "SELECT source FROM w.source_health WHERE gap_since IS NOT NULL"
        assert (await sql(env, agent(), ledger, late))["rows"] == []


@pytest.mark.parametrize("bundled_release", ["0_2_7"], indirect=True)
async def test_a_sweep_an_earlier_release_abandoned_after_a_good_read_is_no_gap_once_updated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=config())
        ledger = resources["ledger"]
        steps = json.loads((bundled_release / "sweep.json").read_text())["steps"]
        open_sql = next(s for s in steps if s["name"] == "open")["tool_call"]["args"]["sql"]

        async def open_quick(sweep_id: str) -> None:
            await sql(
                env, agent(), ledger, open_sql, sweep=sweep_id, mode="delta",
                sources='["tracker"]', key=None, request=None, run="delta",
            )  # fmt: skip

        # The earlier release: a quick sweep stops, a full sweep reads the tracker, and
        # the next quick sweep closes the stopped one after it, with no coverage.
        await open_quick("sw_stuck")
        await json_sweep(env, ledger, ROWS, release=bundled_release)
        await open_quick("sw_next")
        health = (
            "SELECT source, gap_since IS NOT NULL AS gap FROM w.source_health "
            "WHERE source = 'tracker'"
        )
        assert (await sql(env, agent(), ledger, health))["rows"] == [
            {"source": "tracker", "gap": True}
        ]

        await update_to_bundled(env, configuration_id, monkeypatch)

        assert (await sql(env, agent(), ledger, health))["rows"] == [
            {"source": "tracker", "gap": False}
        ]
        closed = "SELECT sweep_id, abandoned FROM w.sweeps WHERE abandoned ORDER BY sweep_id"
        assert (await sql(env, agent(), ledger, closed))["rows"] == [
            {"sweep_id": "sw_stuck", "abandoned": True}
        ]


@pytest.mark.parametrize("bundled_release", ["0_2_35"], indirect=True)
async def test_a_board_updated_between_two_pages_of_a_read_starts_that_read_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811
) -> None:
    """An earlier release did not store which scope a cursor belongs to."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=config())
        ledger = resources["ledger"]
        await json_sweep(env, ledger, ROWS, release=bundled_release)
        await sql(
            env, agent(), ledger,
            "INSERT INTO w.cursors (source, cursor, read, started_at, sweeps, updated_at) "
            "VALUES ('mail', 'page-2', 'full', now(), 1, now())",
        )  # fmt: skip

        await update_to_bundled(env, configuration_id, monkeypatch)

        plan = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
        (mail,) = [s for s in json.loads(plan["skills"]) if s["id"] == "mail"]
        assert (mail["cursor"], mail["read"]) == (None, "full")
        assert (await json_sweep(env, ledger, ROWS))["new"] == 0


@pytest.mark.parametrize("bundled_release", ["0_2_40", "0_2_41"], indirect=True)
async def test_a_board_updates_when_a_recap_was_written_before_its_period_ended(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811
) -> None:
    """Friday's recap, written on Saturday, on a Monday: the plan refused the new board,
    since its Recap page listed every fact once per end date the period has had."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=recap_config(0, 3, 4))
        ledger = resources["ledger"]
        await sql(
            env, agent(), ledger,
            [
                'INSERT INTO w.acts (key, "at", day, who, verb, object, title, source, recorded_at) '
                f"VALUES ('mail:goals|finished|me', TIMESTAMPTZ '{at(3)}', DATE '{day(3)}', 'me', "
                "'finished', 'mail:goals', 'Q1 goals', 'mail', now())",
                f"INSERT INTO w.recaps VALUES ('day', DATE '{day(3)}', DATE '{day(3)}', 'en', 'earlier', 0, now())",
            ],
        )  # fmt: skip

        await update_to_bundled(env, configuration_id, monkeypatch)

        spans = (
            "SELECT CAST(ends_on AS VARCHAR) AS ends_on FROM w.recap_titles "
            f"WHERE period = 'day' AND starts_on = DATE '{day(3)}' AND language = 'en'"
        )
        assert (await sql(env, agent(), ledger, spans))["rows"] == [{"ends_on": str(day(1))}]


@pytest.mark.parametrize("bundled_release", ["0_2_6"], indirect=True)
async def test_a_board_left_broken_by_the_0_2_7_update_merges_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=config())
        ledger = resources["ledger"]
        meta = await sql(env, agent(), ledger, "SELECT key, value FROM w.meta")
        before = {row["key"]: row["value"] for row in meta["rows"]}

        # The 0.2.7 update as it ran then: only the steps whose SQL changed.
        release = FIXTURES / "work_board_0_2_7"
        root = tmp_path / "release_0_2_7"
        shutil.copytree(release, root / "work-board")
        monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", root)
        maintain = Applier._maintain

        async def changed_only(
            self, op, lineage, alias, meta, steps, *args: Any, **kwargs: Any
        ) -> None:
            steps = [s for s in steps if before.get(s["digest_row"]) != s["digest"]]
            await maintain(self, op, lineage, alias, meta, steps, *args, **kwargs)

        monkeypatch.setattr(Applier, "_maintain", changed_only)
        await update(env, configuration_id)
        with pytest.raises(AssertionError, match="BinderException"):
            await json_sweep(env, ledger, ROWS, release=release)

        await update_to_bundled(env, configuration_id, monkeypatch)

        assert (await json_sweep(env, ledger, ROWS))["new"] == 2
