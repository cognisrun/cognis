"""Work board Areas page: one page for every area, its lists, group actions and links."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cognis.core.packages.live import owner_actor
from cognis.core.rich_data import data_service
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.queries import get_deliverable_lineage_head
from tests.unit import test_package_work_board_views as views
from tests.unit.package_env import OWNER, PackageEnv, package_env
from tests.unit.test_package_work_board import ASSETS, agent, config, refreshing, set_up, sql
from tests.unit.test_package_work_board_views import ME, rows, sweep, template
from tests.unit.test_project_apps import seed_project

pytestmark = pytest.mark.asyncio


def monitored() -> dict[str, Any]:
    """A monitoring source that offers a verb, and a mail source for requests."""
    cfg = config(owners=[ME])
    cfg["sources"][0] |= {
        "id": "monitor",
        "label": "Monitor",
        "system": "monitor",
        "kinds": ["alert"],
        "actions": [{"verb": "acknowledge"}],
    }
    return cfg


def alert(n: int, name: str, status: str = "firing_warning", **extra: Any) -> dict[str, Any]:
    return {
        "source": "monitor",
        "system": "monitor",
        "key": f"monitor:{n}",
        "kind": "alert",
        "status": status,
        "title": f"{name} on host {n}",
        "attrs": json.dumps({"alertname": name, "site": "eu"}),
        **extra,
    }


def ask(n: int, status: str = "unanswered", **extra: Any) -> dict[str, Any]:
    return {
        "source": "mail",
        "system": "inbox",
        "key": f"inbox:{n}",
        "kind": "ask",
        "status": status,
        "title": f"Question {n}",
        "waiting_on": ME,
        **extra,
    }


async def page(env: PackageEnv, board: str, **params: Any) -> dict[str, Any]:
    """The Areas page as its owner opens it: whether it shows, its menu, line and lists."""
    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, board)
    await hydrate_deliverable_payload(head, env.store)
    result = await data_service(env.factory).evaluate(
        head, params, page="areas", viewer_email=OWNER, last_good=False
    )
    failed = {k: (b.status, b.diagnostic) for k, b in result.blocks.items() if b.error}
    assert not failed, failed
    at = "$.pages[4].blocks"
    return {
        "shown": result.page_visibility["areas"],
        "area": result.params["area"],
        "menu": dict(zip(result.options["area"], result.option_labels["area"], strict=True)),
        "line": result.blocks[f"{at}[1]"].fields["content"],
        "groups": result.blocks[f"{at}[3]"].fields["rows"] or [],
        "items": result.blocks[f"{at}[4]"].fields["rows"] or [],
    }


async def scope_of(env: PackageEnv, board: str, group: str, **params: Any) -> str:
    """What the page the person sees knows about a group: its button sends it along."""
    rows = (await page(env, board, **params))["groups"]
    return next(r["group_scope"] for r in rows if r["group_id"] == group)


async def act_on_group(env: PackageEnv, ledger: str, **inputs: str) -> None:
    """The group's button: the document action's two writes, as the person."""
    first, second = template()["actions"]["source_group"]["workflow"]["steps"]
    proposed = await sql(
        env, owner_actor(OWNER), ledger, first["tool_call"]["args"]["sql"], **inputs
    )
    await sql(
        env,
        owner_actor(OWNER),
        ledger,
        second["tool_call"]["args"]["sql"],
        proposal_id=proposed["rows"][0]["id"],
        selected="",
    )


async def test_each_area_shows_its_own_lanes_order_and_groups(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(env, cfg=monitored())
        ledger, board = resources["ledger"], resources["board"]
        await sweep(
            env,
            ledger,
            [
                alert(1, "DiskFull", idle="3"),
                alert(2, "DiskFull", idle="5"),
                alert(3, "ApiDown", "firing_critical", idle="1"),
                ask(1),
                ask(2, "waiting_reply", owner=ME, waiting_on="dana"),
            ],
            ["monitor", "mail"],
        )
        # The area shown as a page leads the menu and opens first.
        shown = await page(env, board)
        assert shown["shown"] is True
        assert shown["area"] == "operations"
        assert shown["menu"] == {
            "operations": "Operations · 3",
            "engineering": "Engineering · 0",
            "communication": "Communication · 2",
            "other": "Other · 0",
        }
        # Most severe group first; a group says its count's worst severity and longest firing.
        assert [(r["grp"], r["key"]) for r in shown["groups"]] == [
            ("ApiDown · eu", "monitor:3"),
            ("DiskFull · eu", "monitor:1"),
            ("DiskFull · eu", "monitor:2"),
        ]
        disk = shown["groups"][1]
        assert (disk["group_severity"], disk["group_age"]) == ("Medium", "firing 5 d")
        assert json.loads(disk["group_verbs"]) == [
            {"value": "acknowledge", "label": "Acknowledge", "count": 2}
        ]
        assert shown["items"] == []

        mail = await page(env, board, area="communication")
        assert [(r["grp"], r["key"]) for r in mail["items"]] == [
            ("Needs you", "inbox:1"),
            ("Waiting on others", "inbox:2"),
        ]
        assert mail["groups"] == []
        empty = await page(env, board, area="engineering")
        assert empty["line"] == "Nothing is open in Engineering."
        assert empty["items"] == empty["groups"] == []


async def test_a_group_is_acknowledged_in_its_source_once_and_stays_quiet_when_it_flaps(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(env, cfg=monitored())
        ledger, board = resources["ledger"], resources["board"]
        await sweep(
            env,
            ledger,
            [alert(1, "DiskFull"), alert(2, "DiskFull"), alert(3, "ApiDown"), ask(1)],
            ["monitor", "mail"],
        )
        group = {"area": "operations", "group": "DiskFull · eu"}
        group["scope"] = await scope_of(env, board, group["group"])
        with pytest.raises(AssertionError, match="does not offer"):
            await act_on_group(env, ledger, **group, verb="silence")
        await act_on_group(env, ledger, **group, verb="acknowledge")
        (action,) = (
            await sql(
                env,
                agent(),
                ledger,
                "SELECT kind, target, CAST(params AS VARCHAR) AS params, authorized, result "
                "FROM w.proposal_actions",
            )
        )["rows"]
        assert json.loads(action.pop("params")) == {
            "verb": "acknowledge",
            "keys": ["monitor:1", "monitor:2"],
        }
        assert action == {
            "kind": "source.action",
            "target": "source:monitor",
            "authorized": "approved",
            "result": "pending",
        }
        # While it is on its way the group says so and does not offer it again.
        rows = {r["key"]: r for r in (await page(env, board))["groups"]}
        assert rows["monitor:1"]["group_state"] == "Requested: Acknowledge"
        assert rows["monitor:1"]["group_verbs"] is None
        assert rows["monitor:3"]["group_state"] == ""
        assert rows["monitor:3"]["group_verbs"] is not None

        with pytest.raises(AssertionError, match="already requested"):
            await act_on_group(env, ledger, **group, verb="acknowledge")

        # ApiDown resolves and fires again, twice within a day: it sorts last and says why.
        for status in ("resolved", "firing_critical", "resolved", "firing_critical"):
            await sweep(env, ledger, [alert(3, "ApiDown", status)], ["monitor"])
            if status == "resolved":
                keys = {r["key"] for r in (await page(env, board))["groups"]}
                assert keys == {"monitor:1", "monitor:2"}
        last = (await page(env, board))["groups"][-1]
        assert (last["key"], last["group_state"]) == ("monitor:3", "flapping")


async def test_a_board_without_signals_has_an_area_per_source_and_no_page_for_only_other(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = config(owners=[ME], presets=["general"])
        cfg["sources"] = cfg["sources"][1:]
        cfg["sources"][0]["kinds"] = ["request"]
        _configuration, resources = await set_up(env, cfg=cfg)
        # Nothing collected yet: no area holds anything.
        assert (await page(env, resources["board"]))["shown"] is False
        await sweep(env, resources["ledger"], [ask(1) | {"kind": "request"}], ["mail"])
        shown = await page(env, resources["board"], area="mail")
        assert shown["shown"] is True
        assert shown["menu"] == {
            "signals": "Notifications · 0",
            "mail": "Mail · 1",
            "other": "Other · 0",
        }
        assert [r["key"] for r in shown["items"]] == ["inbox:1"]


async def test_a_group_acts_on_exactly_the_rows_it_shows(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = monitored()
        # A second monitor names the verb differently and may not be acted in.
        cfg["sources"].append(
            cfg["sources"][0]
            | {"id": "probe", "label": "Probe", "system": "probe"}
            | {"actions": [{"verb": "acknowledge", "label": "Seen"}]}
        )
        cfg["authorize"] = [{"kind": "source.action", "target": "source:probe", "mode": "never"}]
        _configuration, resources = await set_up(env, cfg=cfg)
        ledger, board = resources["ledger"], resources["board"]
        probe = {"source": "probe", "system": "probe"}
        await sweep(
            env,
            ledger,
            [
                # No values for the area's group keys: the same title is one group.
                alert(1, "x", title="Backup late", attrs=None),
                alert(2, "x", title="Backup late", attrs=None),
                alert(3, "Mixed"),
                alert(4, "Mixed", **probe, key="probe:4"),
            ],
            ["monitor", "probe"],
        )
        rows = (await page(env, board))["groups"]
        assert {(r["grp"], r["group_id"]) for r in rows} == {
            ("Backup late", "Backup late"),
            ("Mixed · eu", "Mixed · eu"),
        }
        for row in rows:
            assert [v["value"] for v in json.loads(row["group_verbs"])] == ["acknowledge"]
        scopes = {r["group_id"]: r["group_scope"] for r in rows}
        tap = {"area": "operations", "verb": "acknowledge"}
        with pytest.raises(AssertionError, match="does not allow"):
            await act_on_group(env, ledger, **tap, group="Mixed · eu", scope=scopes["Mixed · eu"])
        # The other monitor's rule does not stop this group, and both rows are acted on.
        await act_on_group(env, ledger, **tap, group="Backup late", scope=scopes["Backup late"])
        (action,) = (
            await sql(
                env, agent(), ledger, "SELECT CAST(params AS VARCHAR) AS p FROM w.proposal_actions"
            )
        )["rows"]
        assert json.loads(action["p"])["keys"] == ["monitor:1", "monitor:2"]


async def test_a_tap_on_a_group_that_changed_since_it_was_shown_is_refused(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = monitored()
        cfg["sources"][0]["actions"] = [
            {"verb": "acknowledge"},
            {"verb": "silence", "kinds": ["alert"]},
        ]
        _configuration, resources = await set_up(env, cfg=cfg)
        ledger, board = resources["ledger"], resources["board"]
        name = "DiskFull · eu"
        tap = {"area": "operations", "group": name, "verb": "silence"}

        async def proposed() -> int:
            found = await sql(env, agent(), ledger, "SELECT count(*) AS n FROM w.proposal_actions")
            return found["rows"][0]["n"]

        await sweep(env, ledger, [alert(1, "DiskFull"), alert(2, "DiskFull")], ["monitor"])
        opened = await scope_of(env, board, name)
        # One joins, one resolves: the page still shows the old two.
        for change in (
            [alert(3, "DiskFull")],
            [alert(3, "DiskFull", "resolved"), alert(2, "DiskFull", "resolved")],
        ):
            await sweep(env, ledger, change, ["monitor"])
            with pytest.raises(AssertionError, match="changed since you opened it"):
                await act_on_group(env, ledger, **tap, scope=opened)
            assert await proposed() == 0
        # An unchanged group is acted on, and a second device's older page cannot repeat it
        # once the first request is through.
        await sweep(env, ledger, [alert(2, "DiskFull")], ["monitor"])
        shown = await scope_of(env, board, name)
        await act_on_group(env, ledger, **tap, scope=shown)
        await sql(
            env,
            agent(),
            ledger,
            "UPDATE w.proposal_actions SET result = 'failed', reason = 'no permission', done_at = now()",
        )
        with pytest.raises(AssertionError, match="changed since you opened it"):
            await act_on_group(env, ledger, **tap, scope=shown)
        assert await proposed() == 1
        # The group says what became of it and offers the action again.
        row = (await page(env, board))["groups"][0]
        assert row["group_state"] == "Failed: Silence (no permission)"
        assert row["group_verbs"] is not None
        await act_on_group(env, ledger, **tap, scope=row["group_scope"])
        assert await proposed() == 2

        # What closes after the person asked is left out when the agent acts.
        await sweep(env, ledger, [alert(2, "DiskFull", "resolved")], ["monitor"])
        claim = json.loads((ASSETS / "claim.json").read_text())
        meta = {
            r["key"]: r["value"]
            for r in (await sql(env, agent(), ledger, "SELECT key, value FROM w.meta"))["rows"]
        }
        (claimed,) = (
            await sql(
                env,
                agent(),
                ledger,
                claim,
                target="source:monitor",
                authorize=meta.get("authorize", "[]"),
                targets=meta.get("targets", "[]"),
            )
        )["rows"]
        assert json.loads(claimed["params"])["keys"] == ["monitor:1", "monitor:2"]
        assert claimed["closed_keys"] == "monitor:2"


async def test_a_row_with_a_closed_object_acts_on_the_open_one_and_a_failed_part_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two alerts with one URL are one piece of work.
    monkeypatch.setattr(
        views,
        "STAGE",
        views.STAGE.replace(
            "'https://example.org/' || $key",
            "'https://example.org/' || replace($key, 'monitor:2', 'monitor:1')",
        ),
    )
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = monitored()
        cfg["sources"].append(
            cfg["sources"][0] | {"id": "probe", "label": "Probe", "system": "probe"}
        )
        _configuration, resources = await set_up(env, cfg=cfg)
        ledger, board = resources["ledger"], resources["board"]
        probe = {"source": "probe", "system": "probe", "key": "probe:4"}
        await sweep(
            env,
            ledger,
            [alert(1, "Pair"), alert(2, "Pair"), alert(3, "Pair"), alert(4, "Pair", **probe)],
            ["monitor", "probe"],
        )
        # One row stands for two alerts, one of which then resolves.
        await sweep(env, ledger, [alert(2, "Pair", "resolved")], ["monitor"])
        row = (await page(env, board))["groups"][0]
        assert json.loads(row["group_verbs"]) == [
            {"value": "acknowledge", "label": "Acknowledge", "count": 3}
        ]
        # Deselecting one source on Today before the tap's approval refuses it: nothing narrower runs.
        first, second = template()["actions"]["source_group"]["workflow"]["steps"]
        tap = {"area": "operations", "group": "Pair · eu", "verb": "acknowledge"}
        steps = [step["tool_call"]["args"]["sql"] for step in (first, second)]
        person = owner_actor(OWNER)
        proposed = await sql(env, person, ledger, steps[0], **tap, scope=row["group_scope"])
        change = "UPDATE w.proposal_actions SET selected = {} WHERE target = 'source:probe'"
        await sql(env, person, ledger, change.format("false"))
        approval = {"proposal_id": proposed["rows"][0]["id"], "selected": ""}
        with pytest.raises(AssertionError, match="changed since you opened it"):
            await sql(env, person, ledger, steps[1], **approval)
        await sql(env, person, ledger, change.format("true"))
        await sql(env, person, ledger, steps[1], **approval)

        sent = await sql(
            env,
            agent(),
            ledger,
            "SELECT target, CAST(params->'keys' AS VARCHAR) AS keys FROM w.proposal_actions ORDER BY n",
        )
        assert {r["target"]: json.loads(r["keys"]) for r in sent["rows"]} == {
            "source:monitor": ["monitor:1", "monitor:3"],
            "source:probe": ["probe:4"],
        }
        # One source fails, the other succeeds after it: the group still says it failed.
        for target, result, reason in (
            ("monitor", "failed", "'no answer'"),
            ("probe", "done", "NULL"),
        ):
            await sql(
                env,
                agent(),
                ledger,
                f"UPDATE w.proposal_actions SET result = '{result}', reason = {reason}, done_at = now() "
                f"WHERE target = 'source:{target}'",
            )
        state = (await page(env, board))["groups"][0]["group_state"]
        assert state == "Failed: Acknowledge (no answer)"


async def test_a_verb_only_some_members_take_is_not_offered_for_the_group(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = monitored()
        cfg["sources"].append(
            cfg["sources"][0]
            | {"id": "probe", "label": "Probe", "system": "probe"}
            | {"actions": [{"verb": "acknowledge"}, {"verb": "silence"}]}
        )
        _configuration, resources = await set_up(env, cfg=cfg)
        ledger, board = resources["ledger"], resources["board"]
        probe = {"source": "probe", "system": "probe", "key": "probe:2"}
        await sweep(
            env, ledger, [alert(1, "Mixed"), alert(2, "Mixed", **probe)], ["monitor", "probe"]
        )
        row = (await page(env, board))["groups"][0]
        assert [v["value"] for v in json.loads(row["group_verbs"])] == ["acknowledge"]
        with pytest.raises(AssertionError, match="does not offer"):
            await act_on_group(
                env,
                ledger,
                area="operations",
                group="Mixed · eu",
                verb="silence",
                scope=row["group_scope"],
            )


@pytest.mark.parametrize(
    ("today", "on_today"),
    [
        ("all", {"monitor:1", "monitor:2", "monitor:3"}),
        ("high_collapsed", {"monitor:2", "monitor:3"}),
        ("none", {"monitor:3"}),
    ],
)
async def test_today_follows_an_areas_today_setting(
    tmp_path: Path, today: str, on_today: set[str]
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = monitored()
        cfg["areas"] = [
            {"id": "ops", "label": "Ops", "match": {"families": ["signal"]}, "today": today}
        ]
        _configuration, resources = await set_up(env, cfg=cfg)
        ledger, board = resources["ledger"], resources["board"]
        await sweep(
            env,
            ledger,
            [
                alert(1, "Slow"),
                alert(2, "Down", "firing_critical"),
                alert(3, "Mine"),  # the person gives it a priority, so it stays
                ask(1),
            ],
            ["monitor", "mail"],
        )
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            refreshing(
                [
                    "INSERT INTO w.prefs (item_id, priority, set_at) VALUES ('monitor:3', 'low', now())"
                ]
            ),
        )
        shown = set()
        for name in ("top", "next_up", "requests", "workbench", "rest"):
            shown |= {r["key"] for r in await rows(env, ledger, name)}
        assert {k for k in shown if k.startswith("monitor:")} == on_today
        assert "inbox:1" in shown
        # The area itself still holds everything.
        whole = await page(env, board, area="ops")
        assert len(whole["items"]) == 3
