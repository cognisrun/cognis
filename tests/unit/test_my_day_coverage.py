"""What a My Day edition covers comes from the setup alone, whatever its country or sources."""

from __future__ import annotations

import json
import re
import shutil
import sys
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa

from cognis.core.data_sql import controller_sql
from cognis.core.packages import manifest as package_manifest
from cognis.core.packages.live import owner_actor
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.service import seed_bundled_packages
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.core.workflow_rendering import WorkflowRenderer
from cognis.store.models import PackageLedgerRow, Schedule
from cognis.tools.executor.web.backends.formatting import (
    build_fetch_tool_result,
    render_backend_provenance,
)
from cognis.tools.executor.web.headers import format_response_result
from tests.unit.journal_skill_support import ToolExecutionError, run_program, tool_value
from tests.unit.package_env import ATLAS, OWNER, PackageEnv, package_env
from tests.unit.test_journal_package import make_service, plan

DAY = "2026-06-16"
FIRE = "2026-06-15T19:30:00+00:00"
ZONE = "Pacific/Auckland"
STORY = "https://news.example.org/harbour"
RSS = "https://news.example.org/rss"
INTERESTS = "important national news, important world news, sailing"
# What the package used to name on its own, and stands for no setup in these tests.
FOREIGN = re.compile(r"czech|česk|čt24|seznam|bbc|prague|\bcs\b|czk", re.IGNORECASE)

PAGES = {
    RSS: f"""<rss><channel><title>Harbour News</title><item><title>Harbour reopens</title>
        <link>{STORY}</link><description>Ferries run again.</description>
        <pubDate>Mon, 15 Jun 2026 18:00:00 GMT</pubDate></item></channel></rss>""",
    # The article page itself shows no date; the feed already gave one.
    STORY: f"[[metadata]]\nTitle: Harbour reopens\n[[page:1]]\nURL: {STORY}\n",
    "https://api.frankfurter.dev/v2/rate/AUD/NZD": json.dumps(
        {"date": "2026-06-15", "base": "AUD", "quote": "NZD", "rate": 1.0921}
    ),
    "https://api.frankfurter.dev/v2/rate/VND/CZK": json.dumps(
        {"date": "2026-06-15", "base": "VND", "quote": "CZK", "rate": 0.00087964}
    ),
    "https://api.cnb.cz/cnbapi/exrates/daily?lang=EN": json.dumps(
        {
            "rates": [
                {"currencyCode": "EUR", "rate": 24.5, "amount": 1, "validFor": "2026-06-15"},
                {"currencyCode": "HUF", "rate": 6.2, "amount": 100, "validFor": "2026-06-15"},
            ]
        }
    ),
}


class Setup:
    """One applied My Day setup, run through its installed workflow's inputs and real ledger."""

    def __init__(self, env: PackageEnv) -> None:
        self.env = env
        self.configuration_id = ""
        self.fetched: list[str] = []
        self.document: dict[str, Any] = {}

    async def sql(self, **args: Any) -> Any:
        response = await controller_sql(
            args,
            actor=owner_actor(OWNER),
            factory=self.env.factory,
            store=self.env.store,
            call_id=uuid4().hex,
        )
        data = json.loads(response.output)
        if response.is_error:
            raise ToolExecutionError({"data": data, "outcome_certainty": "known"})
        return tool_value(data)

    async def fetch(self, url: str, **_: Any) -> Any:
        self.fetched.append(url)
        if url not in PAGES:
            # A pair or address the service does not know is a settled tool error.
            raise ToolExecutionError({"data": {}, "outcome_certainty": "known"})
        page = tool_value(text=PAGES[url])
        page.call_id = "page"
        return page

    async def configure(self, sources: dict[str, Any], **config: Any) -> None:
        service = await make_service(self.env)
        review = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            config={
                "agent": ATLAS,
                "timezone": ZONE,
                "morning": True,
                "evening": False,
                "language": "en",
                "sources": sources,
                **config,
            },
        )
        applied = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert applied.status == "applied", applied
        self.configuration_id = applied.configuration_id
        self.document = next(
            op.payload["document"] for op in review.operations if op.kind == "rich_document"
        )

    async def resources(self) -> dict[str, str]:
        async with self.env.factory() as db:
            rows = await db.scalars(sa.select(PackageLedgerRow))
            return {row.resource_key: row.resource_id for row in rows}

    async def context(self) -> tuple[dict[str, Any], dict[str, Any]]:
        resources = await self.resources()
        async with self.env.factory() as db:
            schedule = await db.get(Schedule, resources["morning"])
        workflow = await WorkflowRegistry(self.env.factory).get(
            resources["publish"], owner_email=OWNER
        )
        assert schedule and workflow
        return {step.name: step for step in workflow.steps}, {
            "vars": schedule.task_template["vars"],
            "task": {"trigger": {"scheduled_fire_at": FIRE, "timezone": ZONE}},
            "steps": {},
        }

    async def step(self, name: str, steps: dict[str, Any], context: dict[str, Any]) -> Any:
        async def status(**_: Any) -> Any:
            return tool_value({})

        inputs = WorkflowRenderer().render_native(steps[name].program.inputs, context)
        run = await run_program(
            f"../my-day/{'stage' if name == 'stage' else 'publish'}.py",
            inputs,
            {"data_sql": self.sql, "web_fetch": self.fetch, "package_status": status},
        )
        # The runtime hands outputs on as JSON.
        emitted = json.loads(json.dumps(run.emitted))
        context["steps"][name] = {"outputs": emitted}
        return emitted

    async def edition(self) -> dict[str, Any]:
        ledger = (await self.resources())["ledger"]
        found = await self.sql(
            sources={"b": ledger},
            sql="""SELECT e.decision,
                     (SELECT value FROM b.meta WHERE key = 'facts:' || e.edition_id) AS facts,
                     (SELECT value FROM b.meta WHERE key = 'sections:' || e.edition_id) AS sections,
                     (SELECT string_agg(url || ' ' || outlet) FROM b.stories s
                       WHERE s.edition_id = e.edition_id) AS stories
                   FROM b.editions e""",
        )
        (row,) = found.data["rows"]
        return row


@pytest.fixture
async def setup(tmp_path: Path) -> AsyncIterator[Setup]:
    async with package_env(tmp_path) as env:
        yield Setup(env)


async def test_a_setup_elsewhere_decides_its_own_coverage(setup: Setup) -> None:
    await setup.configure(
        {
            "news": True,
            "rss": [RSS],
            "interests": INTERESTS,
            "limit": 6,
            "markets": "AUD/NZD, XXX/NZD",
        }
    )
    steps, context = await setup.context()
    prepared = await setup.step("prepare", steps, context)

    evidence = prepared["evidence"]
    assert evidence["facts"] == {"AUD/NZD": {"value": 1.0921, "as_of": "2026-06-15"}}
    # The pair without a quote is named, not left out.
    assert evidence["sources"]["AUD/NZD"] == "ok"
    assert evidence["sources"]["XXX/NZD"].startswith("failed:")

    # What the editor reads carries this setup's topics, place and language and no others.
    renderer = WorkflowRenderer()
    brief = " ".join(
        str(renderer.render_native(value, context))
        for value in (steps["edit"].objective, steps["edit"].prompt)
    )
    for expected in (INTERESTS, ZONE, "XXX/NZD", "Harbour News", "edition in en"):
        assert expected in brief
    assert not FOREIGN.search(brief)

    context["steps"]["edit"] = {
        "metadata": {
            "edition": {
                "decision": "Take the ferry",
                "deadline": "",
                "stories": [
                    # A search hit without a date is left out; the feed's story still counts.
                    {
                        "url": "https://other.example.org/regatta",
                        "title": "Regatta starts",
                        "headline": "Regatta starts",
                        "outlet": "Other News",
                        "consequence": "Boats race.",
                    },
                    {
                        "url": STORY,
                        "headline": "Harbour is open again",
                        "consequence": "Ferries run.",
                    },
                ],
            }
        }
    }
    await setup.step("stage", steps, context)
    assert (await setup.step("publish", steps, context))["status"] == "published"
    edition = await setup.edition()
    assert edition["stories"] == f"{STORY} Harbour News"
    assert json.loads(edition["facts"]) == evidence["facts"]


async def test_rates_to_the_koruna_keep_their_source(setup: Setup) -> None:
    await setup.configure({"markets": "EUR/CZK, HUF/CZK, VND/CZK"})
    steps, context = await setup.context()

    evidence = (await setup.step("prepare", steps, context))["evidence"]

    assert {symbol: fact["value"] for symbol, fact in evidence["facts"].items()} == {
        "EUR/CZK": 24.5,
        "HUF/CZK": 0.062,
        # Not on the national bank's list.
        "VND/CZK": 0.00087964,
    }
    assert setup.fetched == [
        "https://api.cnb.cz/cnbapi/exrates/daily?lang=EN",
        "https://api.frankfurter.dev/v2/rate/VND/CZK",
    ]


@pytest.mark.parametrize("names_backend", [True, False], ids=["current", "older"])
async def test_rates_and_weather_from_current_and_older_executors(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, names_backend: bool
) -> None:
    """The pages carry the text a real executor returns, with and without its [[backend]] part."""
    cnb = PAGES["https://api.cnb.cz/cnbapi/exrates/daily?lang=EN"]
    weather = {"current": {"temperature_2m": 8, "wind_speed_10m": 10, "precipitation": 1}}

    async def fetch(url: str, **options: Any) -> Any:
        body = json.dumps(weather) if "open-meteo.com" in url else cnb
        result = format_response_result(
            httpx.Response(
                200,
                text=body,
                headers={"content-type": "application/json"},
                request=httpx.Request("GET", url),
            ),
            options["format"],
            options={"include_media": options["include_media"]},
        )
        result = build_fetch_tool_result(url=url, content=result.output, metadata=result.metadata)
        if names_backend:
            result.metadata = {
                **(result.metadata or {}),
                "backend": "direct",
                "backends_attempted": ["direct"],
            }
            result = render_backend_provenance(result)
        assert result.output.startswith("[[backend]]" if names_backend else "[[page:1]]")
        return tool_value(text=result.output)

    monkeypatch.setattr(setup, "fetch", fetch)
    await setup.configure({"markets": "EUR/CZK", "location": "50,14"})
    steps, context = await setup.context()

    facts = (await setup.step("prepare", steps, context))["evidence"]["facts"]

    assert facts["EUR/CZK"] == {"value": 24.5, "as_of": "2026-06-15"}
    assert facts["weather"]["celsius"] == 8


def picks(count: int) -> list[dict[str, str]]:
    """The feed's story first, then search hits."""
    first = {"url": STORY, "headline": "Harbour is open again", "consequence": "Ferries run."}
    return [
        first,
        *(
            {
                "url": f"https://other.example.org/{i}",
                "title": f"Regatta {i}",
                "headline": f"Regatta {i}",
                "outlet": "Other News",
                "published_at": "2026-06-15T18:00:00+00:00",
                "consequence": "Boats race.",
            }
            for i in range(1, count)
        ),
    ]


async def test_without_a_verifiable_story_the_edition_says_news_is_missing(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup.configure(
        {
            "news": True,
            "rss": [RSS],
            "limit": 6,
            "interests": INTERESTS,
            "markets": "EUR/CZK",
        }
    )
    steps, context = await setup.context()
    await setup.step("prepare", steps, context)
    monkeypatch.delitem(PAGES, STORY)
    context["steps"]["edit"] = {
        "metadata": {"edition": {"decision": "Take the ferry", "deadline": "", "stories": picks(3)}}
    }
    await setup.step("stage", steps, context)

    published = await setup.step("publish", steps, context)

    assert published["status"] == "published"
    assert "News is missing: no story could be verified." in published["message"]
    edition = await setup.edition()
    assert edition["decision"] == "Take the ferry"
    assert json.loads(edition["facts"])["EUR/CZK"]["value"] == 24.5
    assert edition["stories"] is None
    # Both the overview and the News tab say it, where an edition without news has its notice.
    ledger = (await setup.resources())["ledger"]
    notices = {}
    for page in setup.document["pages"]:
        for block in page["blocks"]:
            query = block.get("rows", {}).get("query", "")
            if "News is missing" in query:
                found = await setup.sql(
                    sources={"ledger": ledger},
                    sql=query,
                    params={"day": [f"{DAY}T00:00:00+12:00", "2026-06-17T00:00:00+12:00"]},
                )
                notices[page["id"]] = [row["notice"] for row in found.data["rows"]]
    missing = "News is missing from this edition: no story could be verified."
    assert notices == {"overview": [missing], "news": [missing]}


async def test_a_morning_of_only_unverified_news_is_not_published(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup.configure({"news": True, "rss": [RSS], "limit": 6})
    steps, context = await setup.context()
    assert (await setup.step("prepare", steps, context))["status"] == "ready"
    monkeypatch.delitem(PAGES, STORY)
    context["steps"]["edit"] = {
        "metadata": {"edition": {"decision": "Take the ferry", "deadline": "", "stories": picks(1)}}
    }
    await setup.step("stage", steps, context)

    with pytest.raises(ValueError, match="No verified stories"):
        await setup.step("publish", steps, context)


async def test_a_slow_executor_keeps_stories_within_the_step_limit(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup.configure({"news": True, "rss": [RSS], "limit": 6, "interests": INTERESTS})
    steps, context = await setup.context()
    await setup.step("prepare", steps, context)
    context["steps"]["edit"] = {
        "metadata": {"edition": {"decision": "Take the ferry", "deadline": "", "stories": picks(6)}}
    }
    await setup.step("stage", steps, context)
    clock = [1000.0]
    program_time = ModuleType("time")
    program_time.__dict__.update(vars(time))
    program_time.__dict__["monotonic"] = lambda: clock[0]
    answered = setup.fetch

    async def fetch(url: str, timeout: int, **options: Any) -> Any:
        # The feed's story needs 16 seconds of plain fetch, 40 % of the timeout; others hang.
        if url == STORY and timeout * 0.4 >= 16:
            clock[0] += 16
            return await answered(url, **options)
        clock[0] += timeout
        raise ToolExecutionError({"data": {}, "outcome_certainty": "known"})

    monkeypatch.setattr(setup, "fetch", fetch)
    monkeypatch.setitem(sys.modules, "time", program_time)

    assert (await setup.step("publish", steps, context))["status"] == "published"

    limit = steps["publish"].program.limits.wall_seconds
    assert clock[0] - 1000 <= limit - 60
    assert (await setup.edition())["stories"] == f"{STORY} Harbour News"


@pytest.mark.parametrize("day", [DAY, "2026-06-15"], ids=["today", "yesterday"])
async def test_a_feed_with_only_sections(setup: Setup, day: str) -> None:
    feed = await setup.sql(
        sql=f"""CREATE TABLE morning_sections AS SELECT DATE '{day}' AS date, 'Harbour' AS section,
                  'Two boats arrive' AS title, NULL::VARCHAR AS body_md, NULL::VARCHAR AS url,
                  1 AS priority, 'Harbour office' AS source_label""",
        save_as={"format": "duckdb"},
    )
    await setup.configure({"feeds": [feed.data["artifact_id"]]})
    steps, context = await setup.context()
    prepared = await setup.step("prepare", steps, context)
    if day != DAY:
        # Nothing for today: refused before anything is written, with the reason.
        assert prepared["status"] == "unavailable"
        assert prepared["evidence"]["sources"] == {"feed 1 morning_sections": "ok: 0 rows"}
        return

    assert prepared["status"] == "ready"
    context["steps"]["edit"] = {
        "metadata": {"edition": {"decision": "Meet the boats", "deadline": ""}}
    }
    await setup.step("stage", steps, context)
    assert (await setup.step("publish", steps, context))["status"] == "published"
    edition = await setup.edition()
    assert edition["decision"] == "Meet the boats"
    assert [row["title_md"] for row in json.loads(edition["sections"])] == ["Two boats arrive"]


@pytest.fixture
def my_day_0_4_6(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The bundled My Day with the version, settings limit and editor text it had before."""
    root = tmp_path / "system_skills"
    shutil.copytree(package_manifest.BUNDLED_ROOT / "my-day", root / "my-day")
    manifest = root / "my-day/cognis-package.json"
    manifest.write_text(
        manifest.read_text()
        .replace('"version": "0.5.0"', '"version": "0.4.6"')
        .replace(
            '"maxLength":300,"default":""},\n        "feeds"',
            '"maxLength":160,"default":""},\n        "feeds"',
        )
    )
    workflow = root / "my-day/publish.json"
    definition = json.loads(workflow.read_text())
    next(s for s in definition["steps"] if s["name"] == "edit")["objective"] = "Earlier rules."
    workflow.write_text(json.dumps(definition))
    monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", root)
    bundled_packages.cache_clear()
    yield
    monkeypatch.undo()
    bundled_packages.cache_clear()


async def test_an_update_keeps_topics_feeds_and_editions(
    my_day_0_4_6: None, setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = {"news": True, "rss": [RSS], "interests": INTERESTS, "markets": "EUR/CZK"}
    await setup.configure(sources)
    before = await setup.resources()
    await setup.sql(
        sources={"b": before["ledger"]},
        sql=f"""INSERT INTO b.editions (edition_id, setup, local_date, phase, edition_at, zone,
                  status, contract_version, decision)
                VALUES ('{setup.configuration_id}:2026-06-01:morning', '{setup.configuration_id}', DATE '2026-06-01', 'morning',
                  TIMESTAMPTZ '2026-06-01T07:30:00Z', '{ZONE}', 'published', 14, 'Kept')""",
        commit="An edition from before the update",
    )

    monkeypatch.undo()
    bundled_packages.cache_clear()
    async with setup.env.factory() as db:
        await seed_bundled_packages(db)
        await db.commit()
    service = await make_service(setup.env)
    review = await plan(
        service,
        package_id="cognis.my-day",
        action="configure",
        configuration_id=setup.configuration_id,
    )
    changed = {op.resource_key for op in review.operations if op.action != "noop"}
    assert changed == {"publish"}
    applied = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
    assert applied.status == "applied", applied

    assert await setup.resources() == before
    assert (await setup.edition())["decision"] == "Kept"
    steps, context = await setup.context()
    assert "Earlier rules." not in steps["edit"].objective
    evidence = (await setup.step("prepare", steps, context))["evidence"]
    assert evidence["interests"] == INTERESTS
    assert [story[3] for story in evidence["stories"]] == [STORY]
    assert evidence["facts"]["EUR/CZK"]["value"] == 24.5
