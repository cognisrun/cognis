"""Exercise the bundled Today writer against actual versioned DuckDB artifacts."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from cognis.core.data_sql import controller_sql
from cognis.core.document_sharing import public_link
from cognis.core.packages.live import LiveReader, LiveReadError, owner_actor
from cognis.core.packages.planner import PackageError
from cognis.core.workflow_rendering import WorkflowRenderer
from cognis.store.models import Agent, ArtifactRecordRow, DeliverableRow, PackageLedgerRow, Schedule
from tests.unit.journal_skill_support import ToolExecutionError, ToolFn, run_program, tool_value
from tests.unit.package_env import ATLAS, DUNE, OWNER, package_env
from tests.unit.test_journal_package import NEW_CONFIG, make_service, plan
from tests.unit.test_project_apps import PROJECT, seed_project

STATUS_LINES: list[dict[str, Any]] = []
NARRATIVE = (
    "Klidný den, školka má prázdniny do 3. 1. Revize prošla. "
    "Zůstává jedna odpověď, tj. pro místo konání. Termín je 27. 12."
)


async def package_status(**kwargs: Any) -> Any:
    """The app's status-line tool: records what a publish sets."""
    STATUS_LINES.append(kwargs)
    return tool_value({})


async def check_editor(env: Any, workflow_id: str, phase: str) -> None:
    from cognis.core.agent_loop import WORKFLOW_POLICY
    from cognis.core.workflow_registry import WorkflowRegistry
    from cognis.models.tool import ToolDefinition, ToolSource
    from cognis.models.workflow import StepProfileMode
    from cognis.tools.builtin.workflow import workflow_tools
    from tests.unit.test_step_profile_enforcement import (
        DELETE_NOTES,
        _call,
        _loop,
        _RecordingRouter,
        _registry,
        _ScriptedLLM,
        _turn,
    )

    workflow = await WorkflowRegistry(env.factory).get(workflow_id, owner_email=OWNER)
    assert workflow
    reader = next(step for step in workflow.steps if step.name == "edit")
    assert reader.step_profile.tool_overrides.include == [
        "mcp-server:*googleworkspace*:get_events",
        "mcp-server:*googleworkspace*:search_gmail_messages",
        "builtin:web_search",
    ]
    ctx = _turn(StepProfileMode.HARD)
    ctx.step_definition = (
        reader
        if phase == "morning"
        else next(step for step in workflow.steps if step.name == "recap")
    )
    ctx.policy = WORKFLOW_POLICY

    def mcp(server: str, raw: str) -> ToolDefinition:
        return ToolDefinition(
            name=f"{server}__{raw}",
            description="Test reader.",
            parameters={"type": "object", "properties": {}},
            source=ToolSource(
                type="local_mcp", server_id=f"srv-{server}", server_name=server, raw_tool_name=raw
            ),
        )

    calendar = mcp("mygoogleworkspace1", "get_events")
    mail = mcp("mygoogleworkspace1", "search_gmail_messages")
    other = mcp("other", "get_events")
    write = mcp("mygoogleworkspace1", "create_event")
    ctx.tool_registry = _registry(*workflow_tools(), DELETE_NOTES, calendar, mail, other, write)
    edition = {"decision": "Take the train"} if phase == "morning" else {"narrative": "Rest."}
    args = {"summary": "Edited", "metadata": {"edition": edition}}
    llm = _ScriptedLLM(
        [_call("blocked", DELETE_NOTES.name, {}), _call("finish", "step_complete", args)]
    )
    output = await _loop(llm, _RecordingRouter()).run_step(ctx)
    assert "step_complete" in llm.tool_names[0]
    # Both editions read the calendar and mail the setup enabled; nothing else from that server.
    assert calendar.name in llm.tool_names[0] and mail.name in llm.tool_names[0]
    assert other.name not in llm.tool_names[0] and write.name not in llm.tool_names[0]
    assert "tool_not_in_profile" in str(llm.results)
    assert output and not output.error and output.metadata["edition"] == edition, llm.results


@pytest.mark.asyncio
async def test_morning_without_duckdb_feeds() -> None:
    import asyncio

    import httpx

    ledger = "art_" + "a" * 32
    inputs = {
        "prepare": True,
        "phase": "morning",
        "ledger": ledger,
        "setup": "example",
        "language": "cs",
        "zone": "Europe/Prague",
        "fire": "2026-03-29T06:00:00Z",
        "sources": {
            "feeds": [],
            "news": True,
            "rss": [f"https://example.org/{i}" for i in range(7)],
            "limit": 6,
            "exclude": "casino",
        },
    }

    written = {}
    kept: dict[str, str] = {}

    async def sql(**kwargs: Any) -> Any:
        params = kwargs.get("params", {})
        if kwargs.get("commit") in ("My Day candidates", "My Day draft"):
            kept.update({params[k]: params["v" + k[1:]] for k in params if k[0] == "k"})
            return tool_value({})
        if "commit" in kwargs:
            written.update(params)
        if "starts_with(key, $key)" in kwargs["sql"]:
            keys = sorted(k for k in kept if k.startswith(params["key"]) and k > params["after"])
            rows = [{"key": key, "value": kept[key]} for key in keys]
            return tool_value({"rows": rows, "truncated": False})
        if "SELECT key, value FROM b.meta" in kwargs["sql"]:
            keys = sorted(kept.keys() & set(params.values()))
            rows = [{"key": key, "value": kept[key]} for key in keys]
            return tool_value({"rows": rows, "truncated": False})
        return tool_value(
            {
                "source_vector": {"b": {"lineage_id": ledger, "artifact_id": ledger}},
                "rows": [
                    dict(
                        setup="example",
                        zone="Europe/Prague",
                        version="1",
                        recorded=False,
                        newer=False,
                    )
                ],
            }
        )

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n<rss><channel><title>Daily News - World</title>"
        )
        for title, slug in [
            ("Train timetable", "train"),
            ("Duplicate", "train"),
            ("Casino", "games"),
        ]:
            writer.write(
                f"""<item><title>{title}</title><link>https://example.org/{slug}</link>
<pubDate>Sun, 29 Mar 2026 05:00:00 GMT</pubDate></item>""".encode()
            )
        writer.write(b"</channel></rss>")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    feed_url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/6"
    inputs["sources"]["rss"][-1] = feed_url

    async def fetch(url: str, **kwargs: Any) -> Any:
        if url == feed_url:
            async with httpx.AsyncClient(trust_env=False) as client:
                body = (await client.get(url)).text
                return tool_value(text=f"[[page:1]]\nURL: {url}\n\n{body}")
        if url.endswith("/world"):
            result = tool_value(
                text=f"[[metadata]]\nTitle: Rail news\nPublished: {published}\n[[page:1]]\nURL: {url}\n"
            )
            result.call_id = "world"
            return result
        if url.endswith("/science"):
            result = tool_value(
                text="[[metadata]]\nTitle: Moon mission\nPublished: 2026-03-29T04:30:00Z\n[[page:1]]\nURL: https://example.org/science\n"
            )
            result.call_id = "science"
            return result
        if url.endswith("/train"):
            result = tool_value(
                text="[[metadata]]\nTitle: Rail news\nSite: Railway Times\nPublished: 2026-03-29T04:30:00Z\nCanonical URL: https://example.org/rail\n[[page:1]]\nURL: https://example.org/train\nLazy artifact: tool_artifact:article:media:1"
            )
            result.call_id = "article"
            return result
        if "open-meteo.com" in url:
            return tool_value(
                text='{"current":{"temperature_2m":8,"wind_speed_10m":10,"precipitation":1}}'
            )
        if "api.cnb.cz" in url:
            return tool_value(
                text='{"rates":[{"currencyCode":"EUR","rate":25,"amount":1,"validFor":"2026-03-27"}]}'
            )
        return tool_value(text="Bad gateway")

    async def copy(**kwargs: Any) -> Any:
        assert kwargs["source_artifact_id"] == "tool_artifact:article:media:1"
        return tool_value({"artifact_id": "art_" + "b" * 32})

    tools: dict[str, ToolFn] = {
        "data_sql": sql,
        "web_fetch": fetch,
        "artifact_copy": copy,
        "package_status": package_status,
    }

    def stored(ref: dict[str, Any]) -> Any:
        return json.loads("".join(kept[k] for k in sorted(kept) if k.startswith(ref["key"])))

    async def drafted(basis: dict[str, Any], proposal: dict[str, Any]) -> dict[str, Any]:
        """Publish inputs for this basis and edition, each kept as the workflow keeps it."""
        refs = [
            (await run_program("../my-day/stage.py", {**inputs, "edition": value}, tools)).emitted
            for value in (basis, proposal)
        ]
        return {**inputs, "prepare": False, "basis": refs[0], "edition": refs[1]}

    async with server:
        run = await run_program("../my-day/publish.py", inputs, tools)
    evidence = run.emitted["evidence"]
    basis = stored(run.emitted["basis"])
    assert run.emitted["status"] == "ready"
    assert len(evidence["stories"]) == 1
    assert evidence["stories"][0][0] == "Train timetable"
    assert evidence["stories"][0][2] == "Daily News"
    assert evidence["stories"][0][6] is None
    assert basis["candidates"] and "stories" not in basis
    basis["readers"] = ["web_search"]
    hit = dict(
        title="Rail news",
        headline="Změny na železnici",
        outlet="Rail",
        topic="Svět",
        published_at="2026-03-29T04:30:00Z",
        consequence="Leave earlier",
    )

    async def publish(url: str) -> None:
        proposal = {"decision": "Take the train", "deadline": "", "stories": [{**hit, "url": url}]}
        drafts = await drafted({**basis, "candidates": "", "summary": ""}, proposal)
        await run_program("../my-day/publish.py", drafts, tools)

    for slug in ("invented", "casino"):
        with pytest.raises(ValueError, match="No verified stories"):
            await publish("https://example.org/" + slug)
        assert not written
    await publish("https://example.org/train")
    assert written["story1_0"] == "Změny na železnici"
    assert written["original1"] == "Rail news"
    assert written["story1_2"] == "Railway Times"
    assert written["story1_5"] == "Svět"
    assert written["story1_3"] == "https://example.org/rail"
    assert written["story1_6"] == "art_" + "b" * 32
    written.clear()
    del hit["published_at"]
    published = "2026-03-29T07:15:00+02:00"
    await publish("https://example.org/world")
    assert written["story1_4"] == published
    assert written["story1_2"] == "example.org"
    written.clear()
    for invalid_date in ("", "yesterday", "2026-03-28T05:59:59Z", "2026-03-29T06:00:01Z"):
        published = invalid_date
        with pytest.raises(ValueError, match="verified stories"):
            await publish("https://example.org/world")
        assert not written
    hit["published_at"] = "2026-03-29T04:30:00Z"
    assert basis["events"] == []
    edition = {
        "decision": "Confirm the booking by noon",
        "deadline": "12:00",
        "actions": ["Confirm booking"],
        "events": [
            {"start": "2026-03-29T00:00:00+01:00", "title": "Festival", "description": "All day"},
            {"start": "2026-03-29T14:00:00+02:00", "title": "Tour", "description": "At station"},
        ],
        "notes": ["Bring ticket", "Meet at platform"],
        "stories": [
            {
                "url": "https://example.org/train",
                "headline": "Nový jízdní řád",
                "consequence": "Check departures",
            },
            {
                **hit,
                "url": "https://example.org/science",
                "title": "Moon mission",
                "headline": "Let na Měsíc",
            },
        ],
    }
    facts = {
        "weather": {"celsius": 3, "rain_mm": 0, "wind_kmh": 5},
        "EUR/CZK": {"value": 24.52, "as_of": "2026-03-28"},
    }
    mixed = {**basis, "readers": ["calendar", "mail", "web_search"], "facts": facts}
    STATUS_LINES.clear()
    await run_program("../my-day/publish.py", await drafted(mixed, edition), tools)
    # The all-day festival is skipped; the next timed event follows the phase.
    assert STATUS_LINES == [{"configuration_id": "example", "text": "Ráno · 14:00 Tour"}]
    assert written["decision"] == "Confirm the booking by noon"
    assert json.loads(written["facts_json"]) == facts
    assert [row["description"] for row in json.loads(written["agenda"])] == edition["notes"]
    assert written["story1_3"] == "https://example.org/rail"
    assert written["story2_3"] == "https://example.org/science"
    written.clear()
    # A school holiday that began yesterday and runs on shows as all day today;
    # an entry of a later day is left out and the notes stay with their events.
    ongoing = {
        **edition,
        "events": [
            {
                "start": "2026-03-28T10:00:00+01:00",
                "title": "School holiday",
                "description": "Closed until 5 April",
            },
            {"start": "2026-03-30T09:00:00+02:00", "title": "Dentist", "description": ""},
            edition["events"][1],
        ],
        "notes": ["Kids at home until 5 April", "Not today", "Meet at platform"],
    }
    await run_program("../my-day/publish.py", await drafted(mixed, ongoing), tools)
    assert json.loads(written["agenda"]) == [
        {
            "start": "2026-03-29T00:00:00+01:00",
            "title": "School holiday",
            "description": "Kids at home until 5 April",
        },
        {"start": "2026-03-29T14:00:00+02:00", "title": "Tour", "description": "Meet at platform"},
    ]
    written.clear()
    for field, invalid in [
        ("notes", ["Unmatched"]),
        ("events", [{}]),
        ("actions", [None]),
    ]:
        drafts = await drafted(mixed, {**edition, field: invalid})
        with pytest.raises(ValueError, match=field):
            await run_program("../my-day/publish.py", drafts, tools)
        assert not written
    # A search hit the publisher's page does not confirm is left out; the rest is published.
    invented = {**hit, "url": "https://example.org/invented"}
    await run_program(
        "../my-day/publish.py",
        await drafted(mixed, {**edition, "stories": [edition["stories"][0], invented]}),
        tools,
    )
    assert written["story1_3"] == "https://example.org/rail"
    assert "story2_3" not in written
    written.clear()
    # Publish takes only what this run's earlier steps kept, unchanged.
    drafts = await drafted(mixed, edition)
    for key in [key for key in kept if key.startswith(drafts["edition"]["key"])]:
        kept[key] = kept[key].replace("Confirm the booking", "Cancel the booking")
    with pytest.raises(ValueError, match="kept edition is missing or changed"):
        await run_program("../my-day/publish.py", drafts, tools)
    other_day = {
        **drafts["basis"],
        "key": drafts["basis"]["key"].replace("2026-03-29", "2026-03-28"),
    }
    with pytest.raises(ValueError, match="Invalid basis reference"):
        await run_program("../my-day/publish.py", {**drafts, "basis": other_day}, tools)
    assert not written
    inputs["sources"]["rss"].pop()
    empty = await run_program("../my-day/publish.py", inputs, tools)
    assert empty.emitted["status"] == "unavailable"
    assert empty.emitted["evidence"]["sources"]["rss 1"].startswith("failed:")
    inputs["sources"].update(location="50,14", markets="EUR/CZK,^GSPC")
    partial = (await run_program("../my-day/publish.py", inputs, tools)).emitted
    assert partial["status"] == "ready"
    assert partial["evidence"]["facts"]["EUR/CZK"]["value"] == 25
    assert partial["evidence"]["facts"]["weather"]["celsius"] == 8
    assert partial["evidence"]["sources"]["^GSPC"].startswith("failed:")


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_today(tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        await seed_project(env)
        assert (
            await plan(service, action="configure", project_id=PROJECT, config=NEW_CONFIG)
        ).project_id == PROJECT
        config = {
            "agent": ATLAS,
            "timezone": "Europe/Prague",
            "morning": True,
            "evening": True,
            "sources": {
                "calendar": True,
                "mail": True,
                "news": True,
                "feeds": [],
                "rss": [f"https://example.org/{i}" for i in range(7)],
                "interests": "trains",
                "limit": 6,
            },
            "language": "cs" if backend == "postgres" else "en",
        }
        with pytest.raises(PackageError, match="yourself only"):
            await plan(
                service,
                package_id="cognis.my-day",
                action="configure",
                project_id=PROJECT,
                config=config,
            )
        review = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            config=config,
        )
        from cognis.core import deliverable_writes
        from cognis.core.packages import applier

        observed: set[str] = set()
        publish = deliverable_writes.publish_human_rich_document
        create = applier.controller_sql

        async def probe(kind: str, ref: str) -> None:
            # Independent DB reader after the resource commit but before the
            # applier records completion (or even starts ledger maintenance).
            with pytest.raises(LookupError, match="Personal"):
                await public_link(
                    env.factory,
                    env.store,
                    OWNER,
                    kind,
                    ref,
                    mode=None,
                    ttl_seconds=300,
                    base_url="https://example.org",
                )
            observed.add(kind)

        async def after_document(**kwargs: Any) -> Any:
            row = await publish(**kwargs)
            await asyncio.create_task(probe("deliverable", row.deliverable_id))
            return row

        async def after_sql(arguments: dict[str, Any], **kwargs: Any) -> Any:
            reply = await create(arguments, **kwargs)
            if arguments.get("save_as") and not reply.is_error:
                await asyncio.create_task(
                    probe("artifact", json.loads(reply.output)["artifact_id"])
                )
            return reply

        with monkeypatch.context() as patch:
            patch.setattr(deliverable_writes, "publish_human_rich_document", after_document)
            patch.setattr(applier, "controller_sql", after_sql)
            result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert result.status == "applied", result
        assert observed == {"artifact", "deliverable"}
        async with env.factory() as db:
            resources = {
                row.resource_key: row.resource_id
                for row in await db.scalars(sa.select(PackageLedgerRow))
            }
            variables = {}
            for phase in ("morning", "evening"):
                schedule = await db.get(Schedule, resources[phase])
                assert schedule and schedule.enabled
                assert schedule.creation_origin == "owner_configured"
                variables[phase] = schedule.task_template["vars"]
                assert variables[phase]["phase"] == phase
                assert variables[phase]["notify"] == "short"
        for phase in variables:
            await check_editor(env, resources["publish"], phase)
        for key, kind in (("today", "deliverable"), ("ledger", "artifact")):
            with pytest.raises(LookupError, match="Personal"):
                await public_link(
                    env.factory,
                    env.store,
                    OWNER,
                    kind,
                    resources[key],
                    mode=None,
                    ttl_seconds=300,
                    base_url="https://example.org",
                )

        async def sql(**args: Any) -> Any:
            response = await controller_sql(
                args,
                actor=owner_actor(OWNER),
                factory=env.factory,
                store=env.store,
                call_id=uuid4().hex,
            )
            data = json.loads(response.output)
            if response.is_error:
                raise ToolExecutionError({"data": data, "outcome_certainty": "known"})
            return tool_value(data)

        messages: dict[str, list[str | None]] = {"morning": [], "evening": []}

        async def run(phase: str, fire: str, tool: Any = sql) -> str:
            values = {**variables[phase], "zone": "Europe/Prague", "fire": fire}
            preparation = await run_program(
                "../my-day/publish.py", {**values, "prepare": True}, {"data_sql": tool}
            )
            if preparation.emitted["status"] != "ready":
                return preparation.emitted["status"]
            proposal = (
                {
                    "decision": "Check departures",
                    "deadline": "",
                    "stories": [
                        {
                            "url": "https://example.org/train",
                            "headline": "Nový jízdní řád"
                            if backend == "postgres"
                            else "New timetable",
                            "consequence": "Check departures",
                        }
                    ],
                    "events": [
                        {
                            "start": "2026-03-29T12:00:00+02:00",
                            "title": "Lunch",
                            "description": "Bring tickets",
                        }
                    ],
                }
                if phase == "morning"
                else {
                    # Four sentences; the dates and the abbreviation end in periods too.
                    "narrative": NARRATIVE,
                    "decision": "Answer the reply first",
                    "done": ["Review meeting held"],
                    "open": ["Reply to the venue"],
                    "tomorrow": [
                        {
                            "start": f"{fire[:8]}{int(fire[8:10]) + 1:02d}T09:00:00+02:00",
                            "title": "Standup",
                        },
                        # Began before tomorrow and still runs: all day tomorrow.
                        {
                            "start": "2026-03-28T10:00:00+01:00",
                            "title": "School holiday",
                            "description": "Closed until 5 April",
                        },
                    ],
                    "sections": [],
                }
            )

            async def fetch(**kwargs: Any) -> Any:
                return tool_value(
                    text="[[metadata]]\nPublished: 2026-03-29T04:30:00Z\n[[page:1]]\nURL: https://example.org/train\n"
                )

            staged = await run_program(
                "../my-day/stage.py", {**values, "edition": proposal}, {"data_sql": tool}
            )
            run = await run_program(
                "../my-day/publish.py",
                {**values, "edition": staged.emitted, "basis": preparation.emitted["basis"]},
                {"data_sql": tool, "web_fetch": fetch, "package_status": package_status},
            )
            messages[phase].append(run.emitted.get("message"))
            return run.emitted["status"]

        barrier = asyncio.Barrier(2)
        first_editions = [2]

        async def race(**args: Any) -> Any:
            # Both runs send their first edition together; any later write goes through.
            if args.get("commit") == "My Day edition" and first_editions[0]:
                first_editions[0] -= 1
                await asyncio.wait_for(barrier.wait(), 10)
            return await sql(**args)

        initial = await sql(
            sources={"b": resources["ledger"]}, sql="SELECT count(*) FROM b.editions"
        )
        morning = "2026-03-28T23:30:00+00:00"
        feed = await sql(
            sql="""
                CREATE TABLE morning AS SELECT 'news' AS kind, 'New timetable' AS title,
                    'Check departures' AS consequence, 'Daily' AS outlet,
                    'https://example.org/train' AS url, '2026-03-28T21:00:00Z' AS published_at,
                    'Travel' AS topic, $image AS image_ref,
                    'https://example.org/train' AS image_url, 'Station platform' AS alt;
                INSERT INTO morning SELECT * FROM morning;
                INSERT INTO morning SELECT * REPLACE ('https://example.org/next' AS url,
                    '2026-03-29T04:00:00Z' AS published_at) FROM morning;
                CREATE TABLE evening AS SELECT * FROM (VALUES
                    (DATE '2026-03-29', 'Work', 'Pull request merged',
                     'Two **approvals**. [Details](https://example.org/pr)',
                     'https://example.org/pr', 1, 'Code review'),
                    (DATE '2026-03-29', 'Work', 'Injected', '<img src=x onerror=alert(1)>',
                     NULL, 2, NULL),
                    (DATE '2026-03-29', 'Home', 'Bad link', '[x](javascript:alert(1))',
                     NULL, 3, NULL),
                    (DATE '2026-03-28', 'Home', 'Another day', NULL, NULL, 1, NULL)
                ) t(date, section, title, body_md, url, priority, source_label)
            """,
            params={"image": "art_" + "b" * 32},
            save_as={"format": "duckdb"},
        )
        variables["morning"]["sources"] = {
            "news": True,
            "calendar": True,
            "feeds": [feed.data["artifact_id"]],
        }
        variables["evening"]["sources"] = {
            **variables["evening"]["sources"],
            "calendar": True,
            "feeds": [feed.data["artifact_id"]],
        }
        # Stories a run of the previous day never published, and a set of a later day.
        setup = variables["morning"]["setup"]
        await sql(
            sources={"b": resources["ledger"]},
            sql="INSERT INTO b.meta VALUES ($old, '[]'), ($new, '[]')",
            params={
                "old": f"candidate:{setup}:2026-03-28:morning:0:https://example.org/old",
                "new": f"candidate:{setup}:2026-03-30:morning:0:https://example.org/new",
            },
            commit="Earlier and later candidates",
        )
        outcomes = await asyncio.gather(
            run("morning", morning, race), run("morning", morning, race)
        )
        assert sorted(outcomes) == ["duplicate", "published"]
        # A Markdown link, so chat renders a chip and channels get an absolute URL.
        link = (
            f"[{'Můj den' if backend == 'postgres' else 'My Day'}]"
            f"(/d/{resources['today']}?from=apps)"
        )
        # Only the run that published tells the channel; the duplicate stays silent.
        assert sorted(messages["morning"], key=str) == [
            (
                "Můj den · ráno: Check departures\nDalší: 12:00 Lunch\nZpráva: Nový jízdní řád\n"
                if backend == "postgres"
                else "My Day · morning: Check departures\nNext: 12:00 Lunch\nTop story: New timetable\n"
            )
            + link,
            None,
        ]
        agenda = await sql(
            sources={"b": resources["ledger"]},
            sql="SELECT value FROM b.meta WHERE key LIKE 'agenda:%'",
        )
        assert json.loads(agenda.data["rows"][0]["value"])[0]["title"] == "Lunch"
        with pytest.raises(ToolExecutionError):
            await sql(
                sources={"b": resources["ledger"]},
                sql="UPDATE b.editions SET decision = ''",
                commit="Invalid decision",
            )
        evening = "2026-03-29T17:00:00+00:00"

        async def cancelled(**args: Any) -> Any:
            if args.get("commit") == "My Day edition":
                raise asyncio.CancelledError
            return await sql(**args)

        with pytest.raises(asyncio.CancelledError):
            await run("evening", evening, cancelled)

        async def lost_response(**args: Any) -> Any:
            response = await sql(**args)
            if args.get("commit") == "My Day edition":
                raise ConnectionError
            return response

        with pytest.raises(ConnectionError):
            await run("evening", evening, lost_response)
        assert await run("evening", evening) == "duplicate"
        stored = await sql(
            sources={"b": resources["ledger"]},
            sql="""SELECT e.recap, e.decision, m.key, m.value FROM b.editions e
                   JOIN b.meta m ON m.key LIKE '%:' || e.edition_id
                   WHERE e.phase = 'evening' ORDER BY m.key""",
        )
        meta = {row["key"].split(":")[0]: row["value"] for row in stored.data["rows"]}
        assert stored.data["rows"][0]["decision"] == "Answer the reply first"
        assert json.loads(meta["evening"]) == {
            "done": ["Review meeting held"],
            "open": ["Reply to the venue"],
            "tomorrow": [
                {
                    "start": "2026-03-30T00:00:00+02:00",
                    "title": "School holiday",
                    "description": "Closed until 5 April",
                },
                {"start": "2026-03-30T09:00:00+02:00", "title": "Standup", "description": ""},
            ],
        }
        # Only the valid row of that day; the HTML and javascript: rows are counted.
        assert [
            (row["section"], row["title_md"], row["url"]) for row in json.loads(meta["sections"])
        ] == [("Work", "Pull request merged", "https://example.org/pr")]
        assert meta["refused"] == "2"
        assert await run("evening", "2026-03-30T17:00:00Z") == "published"
        assert messages["evening"][-1] == (
            f"Můj den · večer: {NARRATIVE}\n"
            "Zítra začni: Answer the reply first\nZítra první: 09:00 Standup\n" + link
            if backend == "postgres"
            else f"My Day · evening: {NARRATIVE}\n"
            "Start tomorrow with: Answer the reply first\nFirst tomorrow: 09:00 Standup\n" + link
        )
        assert await run("morning", "2026-03-30T05:30:00Z") == "stale"
        rows = await sql(
            sources={"b": resources["ledger"]},
            sql="SELECT CAST(local_date AS VARCHAR) AS d, phase FROM b.editions ORDER BY edition_at",
        )
        assert rows.data["rows"] == [
            {"d": "2026-03-29", "phase": "morning"},
            {"d": "2026-03-29", "phase": "evening"},
            {"d": "2026-03-30", "phase": "evening"},
        ]
        # Three editions and the planted candidates; both racing morning runs wrote their
        # stories, basis and edition drafts; the two failed evening runs and the next
        # evening their basis and edition drafts.
        assert (
            rows.data["source_vector"]["b"]["revision"]
            == initial.data["source_vector"]["b"]["revision"] + 4 + 6 + 6
        )
        # Published runs dropped their drafts. The runs of the 29th that never published keep
        # theirs through the 30th, while a late run of the day before may still publish.
        drafts = await sql(
            sources={"b": resources["ledger"]},
            sql="""SELECT DISTINCT split_part(key, ':', 3) AS day FROM b.meta
                   WHERE key LIKE 'draft:%' ORDER BY 1""",
        )
        assert drafts.data["rows"] == [{"day": "2026-03-29"}]
        # The published run dropped its stories and the duplicate's wait for the next
        # morning; the earlier day's set is gone and the later day's is untouched.
        kept = await sql(
            sources={"b": resources["ledger"]},
            sql="""SELECT split_part(key, ':', 3) AS day, count(DISTINCT split_part(key, ':', 5)) AS n
                   FROM b.meta WHERE key LIKE 'candidate:%' GROUP BY 1 ORDER BY 1""",
        )
        assert kept.data["rows"] == [{"day": "2026-03-29", "n": 1}, {"day": "2026-03-30", "n": 1}]
        stories = await sql(
            sources={"b": resources["ledger"]},
            sql="SELECT rank, lead, outlet, image_ref FROM b.stories",
        )
        assert stories.data["rows"] == [
            {"rank": 1, "lead": True, "outlet": "Daily", "image_ref": "art_" + "b" * 32}
        ]
        await check_executor_sql(env, resources["ledger"], monkeypatch)
        # With notify off a published edition sends nothing.
        variables["evening"]["notify"] = "off"
        assert await run("evening", "2026-04-01T17:00:00Z") == "published"
        assert messages["evening"][-1] is None
        # Two days later they are gone.
        drafts = await sql(
            sources={"b": resources["ledger"]},
            sql="SELECT key FROM b.meta WHERE key LIKE 'draft:%'",
        )
        assert drafts.data["rows"] == []
        async with env.factory() as db:
            assert list(await db.scalars(sa.select(DeliverableRow.deliverable_id))) == [
                resources["today"]
            ]
        change = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            configuration_id=result.configuration_id,
            config={**config, "morning": False},
        )
        updated = await service.apply_plan(OWNER, change.plan_id, change.plan_hash)
        assert updated.status == "applied"
        async with env.factory() as db:
            disabled = await db.get(Schedule, resources["morning"])
            assert disabled and not disabled.enabled
            ledger = await db.get(ArtifactRecordRow, rows.data["source_vector"]["b"]["artifact_id"])
            assert ledger and ledger.purpose == "cognis__my_day" and ledger.project_id is None
            # Disabling the schedule also revises the expected publication time
            # in the empty state, on the same dashboard.
            revisions = list(
                await db.scalars(sa.select(DeliverableRow).order_by(DeliverableRow.revision))
            )
            assert [row.revision for row in revisions] == [1, 2]
            assert revisions[0].deliverable_id == resources["today"]
            assert revisions[1].lineage_id == resources["today"]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_connected(tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from cognis.rendering import offline_deliverables
    from cognis.ui_assets import StandaloneAssetManifest
    from tests.unit.package_env import OTHER
    from tests.unit.test_document_watch_access import viewer

    # The single HTML download embeds the offline bundle; serve one without a local UI build.
    bundle = tmp_path / "offline-bundle"
    bundle.mkdir()
    (bundle / "renderer.js").write_text("window.offlineRenderer = true;", encoding="utf-8")
    (bundle / "renderer.css").write_text("body { margin: 0; }", encoding="utf-8")
    manifest = StandaloneAssetManifest(bundle, "renderer.js", ("renderer.css",))
    monkeypatch.setattr(
        offline_deliverables, "resolve_standalone_manifest", lambda **_kwargs: manifest
    )

    async with viewer(tmp_path, backend, monkeypatch) as view:
        env = view.env
        service = await make_service(env)
        journal = await plan(service, action="configure", config=NEW_CONFIG)
        assert (
            await service.apply_plan(OWNER, journal.plan_id, journal.plan_hash)
        ).status == "applied"
        review = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            config={
                "agent": ATLAS,
                "timezone": "Europe/Prague",
                "morning": False,
                "evening": False,
                "journal": True,
                "journal_actions": True,
            },
        )
        result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert result.status == "applied", result.operation_results
        document = next(
            op.payload["document"] for op in review.operations if op.kind == "rich_document"
        )
        actions = document["actions"]
        pages = {page["id"]: page["blocks"] for page in document["pages"]}
        assert list(pages) == ["overview", "news", "tasks", "agenda", "evening"]
        assert all(blocks[0]["param"] == "day" for blocks in pages.values())
        # The Journal's own item gestures, and the inverses their undo runs.
        assert set(actions) >= {"done", "reopen", "snooze_until", "unsnooze", "drop", "undrop"}
        assert pages["tasks"][1]["item"]["done"] == {"run": "done", "inputs": {"id": "id"}}
        assert actions["done"]["undo"]["run"] == "reopen"
        assert actions["done"]["label"] == "Done"
        assert all(
            block.get("hide_when_empty") or block.get("empty")
            for block in pages["tasks"]
            if block.get("rows")
        )

        async def execute(args):
            response = await controller_sql(
                args,
                actor=owner_actor(OWNER),
                factory=env.factory,
                store=env.store,
                call_id=uuid4().hex,
            )
            assert not response.is_error, response.output
            return json.loads(response.output)

        binding = document["data_sources"]["journal"]

        async def submit(name, **params):
            call = actions[name]["workflow"]["steps"][0]["tool_call"]
            assert call["args"]["sources"]["j"] == binding["artifact"]
            result = await execute({**call["args"], "params": params})
            # The inverse's inputs, as the workflow returns them for undo.
            context = {"inputs": params, "result": {"value": result}}
            return WorkflowRenderer().render_native(call.get("outputs", {}), context).get("undo")

        await submit("capture", title="Book a room", when="")
        await submit("capture", title="Check booking", when="")

        async def items():
            return (
                await execute(
                    {
                        "sources": {"j": binding["artifact"]},
                        "sql": "SELECT id, state, title FROM j.items WHERE title IN ('Book a room','Check booking') ORDER BY title",
                    }
                )
            )["rows"]

        before = await items()
        target = before[1]["id"]
        await execute(
            {
                "sources": {"j": binding["artifact"]},
                "sql": "UPDATE j.items SET due_at=now() WHERE id=$id",
                "params": {"id": target},
                "commit": "Set deadline",
            }
        )
        undo = await submit("snooze_until", id=target, until="2030-01-01T08:00:00Z")
        assert [x["state"] for x in await items()] == ["open", "snoozed"]
        await submit("unsnooze", **undo)
        assert [x["state"] for x in before] == ["open", "open"]
        undo = await submit("done", id=before[0]["id"])
        assert [x["state"] for x in await items()] == ["done", "open"]
        await submit("reopen", **undo)
        assert await items() == before
        entry = next(
            op.resource_id
            for op in result.operation_results
            if op.resource_id and op.resource_id.startswith("dlv_")
        )
        assert await view.data(OTHER, entry) == 404
        from cognis.core.document_people import PersonGrantRequest, grant_person_on_send, set_person
        from cognis.core.packages.privacy import public_ref_allowed
        from cognis.store.document_people import direct_grant, person_may_read_document
        from cognis.store.library_queries import human_content_clause
        from cognis.store.models import DocumentUserGrant

        async with env.factory() as db:
            ledger = await db.scalar(
                sa.select(PackageLedgerRow.resource_id).where(
                    PackageLedgerRow.configuration_id == result.configuration_id,
                    PackageLedgerRow.resource_key == "ledger",
                )
            )
            assert ledger
            journal_ref = binding["artifact"]
            ordinary = await db.scalar(
                sa.select(DeliverableRow.deliverable_id).where(
                    DeliverableRow.deliverable_id != entry
                )
            )
            assert ordinary
        request = PersonGrantRequest(principal_email=OTHER, expected_version=0)
        for kind, private, control in (
            ("artifact", ledger, journal_ref),
            ("deliverable", entry, ordinary),
        ):
            async with env.factory() as db:
                assert not await public_ref_allowed(db, private)
                assert await public_ref_allowed(db, control)
                with pytest.raises(LookupError, match="Personal"):
                    await set_person(db, OWNER, kind, private, request)
            async with env.factory() as db:

                async def send(ref: str, document_kind=kind) -> str:
                    return await grant_person_on_send(
                        db,
                        owner_email=OWNER,
                        agent_id=ATLAS,
                        kind=document_kind,
                        ref=ref,
                        principal_email=OTHER,
                        delivery_id=uuid4().hex,
                    )

                with pytest.raises(LookupError, match="Personal"):
                    await send(private)
                assert await send(control) == "created"
                await db.rollback()
                await set_person(db, OWNER, kind, control, request)

        # A retained human grant opens an ordinary Journal, never My Day.
        async with env.factory() as db:
            docs = list(await db.scalars(sa.select(DeliverableRow)))
            ordinary = next(d.deliverable_id for d in docs if d.deliverable_id != entry)
            for d in docs:
                if d.deliverable_id == ordinary:
                    continue  # set_person already committed the control grant.
                db.add(
                    DocumentUserGrant(
                        kind="deliverable",
                        lineage_id=d.deliverable_id,
                        owner_email=OWNER,
                        principal_email=OTHER,
                    )
                )
            await db.commit()
        async with env.factory() as db:
            for d in await db.scalars(sa.select(DeliverableRow)):
                expected = d.deliverable_id == ordinary
                assert await person_may_read_document(db, d, OTHER) == expected
                assert (await direct_grant(db, d, OTHER) is not None) == expected
            assert list(
                await db.scalars(
                    sa.select(DeliverableRow.deliverable_id).where(
                        human_content_clause(DeliverableRow, OTHER)
                    )
                )
            ) == [ordinary]
        assert await view.data(OTHER, ordinary) == 200
        assert await view.data(OTHER, entry) == 404
        for suffix in (
            "definition",
            "download.pdf",
            "download.html",
            "download.md",
            "download-live.html",
        ):
            assert (
                await view.client.get(f"/api/v1/deliverables/{entry}/{suffix}")
            ).status_code == 404
        assert await view.data(OWNER, entry) == 200
        assert (
            await view.client.get(f"/api/v1/deliverables/{entry}/download-live.html")
        ).status_code == 403
        async with env.factory() as db:
            assert list(await db.scalars(sa.select(DeliverableRow.revision))) == [1, 1]
        await check_personal_paths(view, entry, ledger, ordinary, journal_ref)


async def check_personal_paths(
    view: Any, entry: str, ledger: str, ordinary: str, journal_ref: str
) -> None:
    from datetime import UTC, datetime, timedelta
    from unittest.mock import AsyncMock

    from cognis.core.document_chat import DocumentChat
    from cognis.core.feedback.primitives import Actor, FeedbackError
    from cognis.core.library import LibraryFilters, browse
    from cognis.models import feedback as dto
    from cognis.store.document_people import person_may_read_document
    from cognis.store.models import DocumentUserGrant, PackageVersionRow
    from tests.unit.package_env import OTHER

    env = view.env
    actions = make_actions(view)
    chat = DocumentChat(
        factory=env.factory,
        store=env.store,
        actions=actions,
        data=actions.data,
        public=actions.feedback.public,
        scheduler=AsyncMock(),
        transcript=AsyncMock(),
        step_profiles=AsyncMock(),
    )
    owner = Actor.user(OWNER)
    async with env.factory() as db:
        db.add(
            DocumentUserGrant(
                kind="artifact", lineage_id=ledger, owner_email=OWNER, principal_email=OTHER
            )
        )
        await db.commit()
    async with env.factory() as db:
        for ref, expected in [(ledger, False), (journal_ref, True)]:
            row = await db.get(ArtifactRecordRow, ref)
            assert await person_may_read_document(db, row, OTHER) is expected
        for kind, private, control in [
            ("deliverable", entry, ordinary),
            ("artifact", ledger, journal_ref),
        ]:
            mine = (await browse(db, OWNER, LibraryFilters(kind=kind))).items
            for ref in (private, control):
                item = next(i for i in mine if i.id == ref or i.lineage_id == ref)
                for q in ("", item.title):
                    shared = await browse(db, OTHER, LibraryFilters(kind=kind, q=q))
                    assert (item.id in {i.id for i in shared.items}) == (ref == control)

    # Mint a genuine guest capability before the policy becomes restrictive.
    async def protect(enabled: bool) -> None:
        async with env.factory() as db:
            version = await db.scalar(
                sa.select(PackageVersionRow).where(PackageVersionRow.package_id == "cognis.my-day")
            )
            version.manifest = {
                **version.manifest,
                "app": {**version.manifest["app"], "personal_only": enabled},
            }
            await db.commit()

    await protect(False)
    await check_url_tools(env, (entry, ledger), allowed=True)
    from cognis.api.routes import artifacts
    from cognis.models.deliverable import RichPayloadValidationError
    from cognis.store.deliverable_storage import hydrate_deliverable_payload

    view.app.include_router(artifacts.router)
    links = []
    for kind, ref in (("deliverable", entry), ("artifact", ledger)):
        link = await public_link(
            env.factory,
            env.store,
            OWNER,
            kind,
            ref,
            mode=None,
            ttl_seconds=300,
            base_url="https://example.org",
        )
        token = link.url.rsplit("/", 1)[1]
        if kind == "deliverable":
            links.append(f"/api/v1/deliverables/share/{token}/data")
        else:
            verified = env.store.verified_document_link(token)
            assert verified and verified[0] == ledger
            links.append(verified[1])
    for url in links:
        assert (await view.client.get(url)).status_code == 200
    # A different document evaluated with the same author's credentials must
    # not be able to relay the ledger, even after warming the result cache.
    async with env.factory() as db:
        relay = await db.get(DeliverableRow, ordinary)
        original = await db.get(DeliverableRow, entry)
    await hydrate_deliverable_payload(original, env.store)
    relay.rich_payload = original.rich_payload
    assert (await actions.data.evaluate(relay, {}, strict=True)).source_vector
    assert (await actions.data.live_catalog(relay))[0]
    resolved = await actions.feedback.sources.resolve(
        owner,
        dto.ResolveSourceRequest(
            source=dto.DocumentSourceRef(kind="document", content_ref=entry),
            context=dto.StandaloneFeedbackContext(kind="standalone"),
        ),
    )
    request = dto.ShareRequest(
        source=resolved.source,
        expected_content_digest=resolved.content_digest,
        allow_comments=False,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    share = await actions.feedback.public.create_share(owner, resolved.subject_id, request)
    guest = Actor(identity=share.share_id, label="Guest", share_id=share.share_id)
    for actor in (guest, Actor.user(OTHER)):
        await chat.state(actor, resolved.subject_id)
    assert await view.data(OTHER, entry) == 200
    for suffix in ("definition", "download.md", "download.html", "download.pdf"):
        assert (await view.client.get(f"/api/v1/deliverables/{entry}/{suffix}")).status_code == 200
    await protect(True)
    await check_url_tools(env, (entry, ledger), allowed=False)
    for url in links:
        assert (await view.client.get(url)).status_code == 404
    with pytest.raises(RichPayloadValidationError):
        await actions.data.evaluate(relay, {}, strict=True)
    with pytest.raises(RichPayloadValidationError):
        await actions.data.live_catalog(relay)
    with pytest.raises(FeedbackError, match="cannot be shared"):
        await actions.feedback.public.create_share(owner, resolved.subject_id, request)
    for actor in (guest, Actor.user(OTHER)):
        with pytest.raises(FeedbackError):
            await chat.state(actor, resolved.subject_id)
    async with env.factory() as db:
        with pytest.raises(FeedbackError):
            await actions.feedback.sources.authorize(db, guest, resolved.subject_id)


async def check_executor_sql(env: Any, ledger: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI

    from cognis.api.routes import artifacts, transfers
    from cognis.core.binary_transfers import BinaryTransferService
    from cognis.core.tool_router import ToolRouter
    from cognis.models.agent import AgentDefinition, AgentPermissions
    from cognis.models.session import SessionModel
    from cognis.models.tool import ExecutorHandle, ToolCall, ToolResult
    from cognis.store.queries import create_session
    from cognis.tools.builtin.workflow import DATA_SQL_TOOL
    from cognis.tools.executor.data_sql import handle_data_sql
    from cognis.tools.registry import RegisteredTool, ToolExecutionContext, ToolRegistry
    from cognis.transfers.client import BinaryTransferClient

    app = FastAPI()
    app.state.binary_transfers = BinaryTransferService(env.factory, env.store)
    app.state.session_factory = env.factory
    app.state.artifact_store = env.store
    app.include_router(transfers.router)
    app.include_router(artifacts.router)
    http = httpx.ASGITransport(app=app)
    monkeypatch.setattr(
        BinaryTransferClient, "_http", lambda self: httpx.AsyncClient(transport=http)
    )
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=DATA_SQL_TOOL))
    router = ToolRouter(
        guardrails=SimpleNamespace(), session_factory=env.factory, artifact_store=env.store
    )
    agent = AgentDefinition(
        agent_id=ATLAS,
        owner_email=OWNER,
        name="Atlas",
        permissions=AgentPermissions(tool_permissions={"*": "allow"}),
    )
    session = SessionModel(
        session_id=uuid4().hex,
        user_email=OWNER,
        agent_id=ATLAS,
        conversation_id=env.conversations[ATLAS],
    )
    async with env.factory() as db:
        await create_session(
            db, session.conversation_id, OWNER, ATLAS, session_id=session.session_id
        )
        await db.commit()

    async def transport(call: ToolCall, **kwargs: Any) -> ToolResult:
        if "open" in call.arguments:
            grant = call.runtime_metadata["binary_transfer_grant"]
            ref = call.runtime_metadata["data_sql"]["downloads"]["b"]["url"].removeprefix(
                "transfer:"
            )
            async with httpx.AsyncClient(transport=http) as client:
                root = grant["url"] + "/sources/"
                assert (await client.get(root + ref)).status_code == 401
                assert (
                    await client.get(
                        root + ledger, headers={"Authorization": "Bearer " + grant["token"]}
                    )
                ).status_code == 403
        return await handle_data_sql(
            call.arguments,
            ToolExecutionContext(
                executor_handle=ExecutorHandle(executor_id="sql-test", executor_type="in_process"),
                runtime_metadata=call.runtime_metadata,
                execution_scope_id=call.execution_scope_id,
            ),
        )

    executor = SimpleNamespace(
        executor_id="sql-test",
        capabilities=SimpleNamespace(binary_transfers=True),
        tool_execute=transport,
    )

    async def run(**arguments: Any) -> Any:
        result = await router.execute(
            ToolCall(name="data_sql", call_id=uuid4().hex, arguments=arguments),
            session,
            agent,
            registry,
            executor,
        )
        assert not result.is_error, result.output
        return json.loads((result.metadata or {}).get("_raw_output", result.output))

    sid = (await run(open={"b": ledger}))["session"]
    try:
        assert (await run(session=sid, sql="SELECT count(*) AS n FROM b.editions"))["rows"] == [
            {"n": 3}
        ]
    finally:
        await run(session=sid, close=True)


async def check_url_tools(env: Any, refs: tuple[str, str], *, allowed: bool) -> None:
    from types import SimpleNamespace

    from cognis.core.tool_router import ToolRouter
    from cognis.models.agent import AgentDefinition, AgentPermissions
    from cognis.models.session import SessionModel
    from cognis.models.tool import NativeToolDefinition, ToolCall, ToolResult, ToolSource
    from cognis.tools.builtin.artifact_tools import ARTIFACT_GET_URL_TOOL
    from cognis.tools.registry import RegisteredTool, ToolRegistry

    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=ARTIFACT_GET_URL_TOOL))
    registry.register(
        RegisteredTool(
            definition=NativeToolDefinition(
                name="inspect_link",
                description="Check the link",
                parameters={"type": "object"},
                source=ToolSource(type="executor"),
                read_only=True,
            )
        )
    )

    async def transport(call: ToolCall, **kwargs: Any) -> ToolResult:
        assert call.arguments["url"].startswith(("http://", "https://", "/"))
        return ToolResult(output="resolved")

    executor = SimpleNamespace(executor_id="link-test", tool_execute=transport)
    router = ToolRouter(
        guardrails=SimpleNamespace(), session_factory=env.factory, artifact_store=env.store
    )
    agent = AgentDefinition(
        agent_id=ATLAS,
        owner_email=OWNER,
        name="Atlas",
        permissions=AgentPermissions(tool_permissions={"*": "allow"}),
    )
    session = SessionModel(
        session_id=uuid4().hex,
        user_email=OWNER,
        agent_id=ATLAS,
        conversation_id=env.conversations[ATLAS],
    )
    for ref in refs:
        for field in ("", "signed_url", "public_url"):
            value = f"$artifact:{ref}.{field}" if field else ref
            result = await router.execute(
                ToolCall(name="inspect_link", call_id=uuid4().hex, arguments={"url": value})
                if field
                else ToolCall(
                    name="artifact_get_url", call_id=uuid4().hex, arguments={"artifact_id": value}
                ),
                session,
                agent,
                registry,
                executor,
            )
            if allowed and not field:
                assert not result.is_error, result.output
            elif allowed:
                assert not result.is_error and "resolved" in result.output, result.output
            else:
                assert result.is_error and "personal document" in result.output.lower(), (
                    result.output
                )


def make_actions(view: Any) -> Any:
    from unittest.mock import AsyncMock

    from cognis.core.feedback.agents import FeedbackAgents
    from cognis.core.feedback.primitives import Payloads, Tokens
    from cognis.core.feedback.service import FeedbackService
    from cognis.core.feedback.sources import Sources
    from cognis.core.rich_actions import RichActions
    from cognis.core.rich_data import data_service
    from cognis.core.task_queue import TaskQueue
    from cognis.core.workflow_registry import WorkflowRegistry

    env = view.env
    sources = Sources(env.factory, env.store, Tokens(uuid4().hex), AsyncMock())
    payloads = Payloads(env.factory, env.store)
    agents = FeedbackAgents(sources, payloads, AsyncMock(return_value=False))
    feedback = FeedbackService(sources, payloads, agents, AsyncMock(), AsyncMock())
    bus = view.app.state.event_bus
    registry = WorkflowRegistry(env.factory)
    queue = TaskQueue(
        session_factory=env.factory,
        workflow_engine=AsyncMock(),
        workflow_registry=registry,
        event_bus=bus,
    )
    return RichActions(
        factory=env.factory,
        store=env.store,
        feedback=feedback,
        data=data_service(env.factory),
        queue=queue,
        registry=registry,
        bus=bus,
        cluster=AsyncMock(),
    )


async def test_a_journal_whose_update_failed_stays_connected(tmp_path: Path) -> None:
    from cognis.store.models import PackageConfigurationRow

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        journal = await plan(service, action="configure", config=NEW_CONFIG)
        applied = await service.apply_plan(OWNER, journal.plan_id, journal.plan_hash)
        assert applied.status == "applied"
        async with env.factory() as db:
            # What an update that failed part way leaves behind.
            setup = await db.get(PackageConfigurationRow, applied.configuration_id)
            assert setup is not None
            setup.status = "needs_attention"
            await db.commit()
            ledger = await db.scalar(
                sa.select(PackageLedgerRow.resource_id).where(
                    PackageLedgerRow.configuration_id == applied.configuration_id,
                    PackageLedgerRow.resource_key == "journal",
                )
            )
        assert ledger
        review = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            config={
                "agent": ATLAS,
                "timezone": "Europe/Prague",
                "morning": True,
                "evening": True,
                "journal": True,
            },
        )
        document = next(
            op.payload["document"] for op in review.operations if op.kind == "rich_document"
        )
        assert document["data_sources"]["journal"] == {"artifact": ledger}
        # Without Journal edits the same item lists show, with nothing in them that writes.
        assert "actions" not in document
        journal_blocks = [
            block
            for page in document["pages"]
            for block in page["blocks"]
            if "journal." in json.dumps(block.get("rows", ""))
        ]
        items = [block["item"] for block in journal_blocks if block.get("layout") == "items"]
        assert len(items) == 7
        assert all(
            set(item)
            <= {"title_column", "kind_column", "kinds", "due_column", "source", "detail", "limit"}
            for item in items
        )
        # The overview shows the first few of each list; the Tasks page lists them all.
        assert [item.get("limit") for item in items] == [5, 3, 3, None, None, None, None]
        assert "action_history" not in json.dumps(document)
        result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert result.status == "applied", result.operation_results
        async with env.factory() as db:
            schedules = {
                row.task_template["vars"]["phase"]: row.task_template["vars"]
                for row in await db.scalars(
                    sa.select(Schedule).where(Schedule.workflow_id.is_not(None))
                )
                if row.task_template and "phase" in row.task_template.get("vars", {})
            }
        assert {phase: values["journal"] for phase, values in schedules.items()} == {
            "morning": ledger,
            "evening": ledger,
        }
        assert schedules["evening"]["sources"]["journal"] == ledger


async def test_my_day_and_the_journal_count_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.store.deliverable_storage import hydrate_deliverable_payload
    from tests.unit.test_document_watch_access import viewer

    async with viewer(tmp_path, "sqlite", monkeypatch) as view:
        env = view.env
        service = await make_service(env)
        journal = await plan(service, action="configure", config=NEW_CONFIG)
        assert (
            await service.apply_plan(OWNER, journal.plan_id, journal.plan_hash)
        ).status == "applied"
        config = {"agent": ATLAS, "timezone": "Europe/Prague", "morning": False}
        review = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            config={**config, "evening": False, "journal": True, "journal_actions": True},
        )
        result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert result.status == "applied", result.operation_results
        document = next(
            op.payload["document"] for op in review.operations if op.kind == "rich_document"
        )
        journal_ref = document["data_sources"]["journal"]["artifact"]

        async def execute(args: dict[str, Any]) -> dict[str, Any]:
            response = await controller_sql(
                args,
                actor=owner_actor(OWNER),
                factory=env.factory,
                store=env.store,
                call_id=uuid4().hex,
            )
            assert not response.is_error, response.output
            return json.loads(response.output)

        add = document["actions"]["capture"]["workflow"]["steps"][0]["tool_call"]["args"]
        midnight = "timezone('Europe/Prague', date_trunc('day', timezone('Europe/Prague', now())))"
        # title: kind, owner, state, due_at, next_at
        items = {
            "passed an hour ago": ("commitment", None, "open", "now() - INTERVAL 1 HOUR", "NULL"),
            "whole day today": ("deadline", None, "open", midnight, "NULL"),
            "reminder from yesterday": (
                "reminder",
                None,
                "open",
                "NULL",
                f"{midnight} - INTERVAL 1 DAY",
            ),
            "in three days": ("commitment", None, "open", f"{midnight} + INTERVAL 3 DAY", "NULL"),
            "undated decision": ("decision", None, "open", "NULL", "NULL"),
            "snoozed past due": (
                "commitment",
                None,
                "snoozed",
                "now() - INTERVAL 1 HOUR",
                "now() + INTERVAL 1 DAY",
            ),
            "a watch": ("watch", None, "open", "now() - INTERVAL 1 HOUR", "NULL"),
            "answer from Alice": ("waiting_for", "ext:alice", "open", "NULL", "NULL"),
        }
        for title, (kind, owner, state, due, next_at) in items.items():
            await execute({**add, "params": {"title": title, "when": ""}})
            await execute(
                {
                    "sources": {"j": journal_ref},
                    "sql": f"UPDATE j.items SET kind=$kind, state=$state, owner=coalesce($owner, owner), due_at={due}, next_at={next_at} WHERE title=$title",
                    "params": {"kind": kind, "state": state, "owner": owner, "title": title},
                    "commit": "Seed",
                }
            )

        async def evaluated(deliverable_id: str, page: str | None = None) -> dict[str, Any]:
            async with env.factory() as db:
                row = await db.get(DeliverableRow, deliverable_id)
            await hydrate_deliverable_payload(row, env.store)
            # The overview's lists show by daylight; count them at any hour the test runs.
            for shown in row.rich_payload["pages"]:
                for block in shown["blocks"]:
                    block.pop("when", None)
            response = await make_actions(view).data.evaluate(row, {}, strict=True, page=page)
            return response.model_dump(mode="json")["blocks"]

        async with env.factory() as db:
            documents = list(await db.scalars(sa.select(DeliverableRow.deliverable_id)))
        entry = next(
            op.resource_id
            for op in result.operation_results
            if op.resource_id and op.resource_id.startswith("dlv_")
        )
        dashboard = next(ref for ref in documents if ref != entry)

        dek = (await evaluated(dashboard))["$.pages[0].blocks[0]"]["fields"]["dek"]
        # Overdue: the commitment an hour ago and yesterday's reminder; today: the
        # whole-day deadline; on you: every actionable item that is not snoozed, as the lists.
        assert dek == "Overdue: 2. Today: 1. Waiting for you: 5. You wait for others: 1."

        pages = {page["id"]: page["blocks"] for page in document["pages"]}
        on_you = [
            "reminder from yesterday",
            "passed an hour ago",
            "whole day today",
            "in three days",
        ]
        tasks = await evaluated(entry, "tasks")
        # Every item on you, most urgent first; decisions and the snoozed item apart.
        assert {
            block["title"]: [
                row["item"] for row in tasks[f"$.pages[2].blocks[{i}]"]["fields"]["rows"]
            ]
            for i, block in enumerate(pages["tasks"])
            if block.get("layout") == "items"
        } == {
            "On you": on_you,
            "Decide": ["undated decision"],
            "Waiting on others": ["answer from Alice"],
            "Done today": [],
        }

        blocks = await evaluated(entry)
        overview = pages["overview"]
        pills = next(
            blocks[f"$.pages[0].blocks[{i}]"]["fields"]["rows"]
            for i, block in enumerate(overview)
            if "labels(n,label)" in json.dumps(block)
        )
        assert [row["amount"] for row in pills] == [2, 1, 1, 1]
        lists = {
            block["title"]: [
                row["item"] for row in blocks[f"$.pages[0].blocks[{i}]"]["fields"]["rows"]
            ]
            for i, block in enumerate(overview)
            if block.get("layout") == "items"
        }
        # The overview's lists hold what the pills count: overdue, today and this week.
        assert lists == {
            "On you": on_you,
            "Decide": ["undated decision"],
            "Waiting on": ["answer from Alice"],
        }


@pytest.mark.asyncio
async def test_a_full_morning_fits_the_publish_call() -> None:
    """Forty Czech candidates and the most edited stories a setup allows make one admissible call."""
    from cognis.models.workflow import ProgramStepConfig
    from tests.unit.journal_skill_support import GUARDRAIL_ARGS_LIMIT

    package = Path(__file__).resolve().parents[2] / "cognis" / "system_skills" / "my-day"
    code = (package / "publish.py").read_text(encoding="utf-8")
    ledger = "art_" + "a" * 32
    fire = "2026-03-29T06:00:00+00:00"
    rss = [f"https://example.org/feed/{n}" for n in range(4)]
    sources = {
        "news": True,
        "calendar": True,
        "mail": True,
        "feeds": [],
        "rss": rss,
        "limit": 10,
        "interests": "Česko, svět, umělá inteligence",
        "exclude": "sázky",
    }
    values = {
        "setup": "pcfg_" + "e" * 32,
        "ledger": ledger,
        "phase": "morning",
        "language": "cs",
        "sources": sources,
        "journal": None,
        "entry": "",
        "notify": "off",
    }
    lead = "Vláda schválila úpravu rozpočtu, ministerstvo financí počítá s nižším schodkem"
    body = (
        "Ministryně financí uvedla, že úspory se dotknou provozních výdajů úřadů, "
        "investice do dopravní infrastruktury zůstanou zachovány. Opozice žádá "
        "mimořádnou schůzi a podrobné vyúčtování dopadů na obce a kraje."
    )

    def item(feed: int, n: int) -> str:
        url = f"https://zpravy-{feed}.example.org/domaci/clanek-{n}-uprava-rozpoctu-schodek"
        return (
            f"<item><title>{lead} ({feed}.{n})</title><link>{url}</link>"
            f"<description>{body}</description>"
            f"<pubDate>Sun, 29 Mar 2026 0{n % 6}:{n:02d}:00 GMT</pubDate>"
            f'<media:thumbnail xmlns:media="http://search.yahoo.com/mrss/" '
            f'url="https://img.example.org/{feed}/{n}/foto-ministerstvo-financi.jpg"/></item>'
        )

    kept: dict[str, str] = {}
    written: dict[str, Any] = {}
    calls: list[dict[str, Any]] = []

    async def sql(**kwargs: Any) -> Any:
        calls.append(kwargs)
        params = kwargs.get("params", {})
        if kwargs.get("commit") in ("My Day candidates", "My Day draft"):
            # Prepare drops sets and drafts of other days and stores its own.
            kind = params.get("day", "").split(":")[0]
            for key in [k for k in kept if kind and k.startswith(kind) and k < params["day"]]:
                del kept[key]
            kept.update({params[k]: params["v" + k[1:]] for k in params if k[0] == "k"})
            return tool_value({})
        if "commit" in kwargs:
            written.update(params)
            # The edition drops the set and the drafts its run prepared.
            done = (params["candidates"], params["basis_draft"], params["edition_draft"])
            for key in [k for k in kept if k.startswith(done)]:
                del kept[key]
        if "starts_with(key, $key)" in kwargs["sql"]:
            keys = sorted(k for k in kept if k.startswith(params["key"]) and k > params["after"])
            rows = [{"key": key, "value": kept[key]} for key in keys]
            return tool_value({"rows": rows, "truncated": False})
        if "SELECT key, value FROM b.meta" in kwargs["sql"]:
            keys = sorted(kept.keys() & set(params.values()))
            rows = [{"key": key, "value": kept[key]} for key in keys]
            return tool_value({"rows": rows, "truncated": False})
        return tool_value(
            {
                "source_vector": {"b": {"lineage_id": ledger, "artifact_id": ledger}},
                "rows": [
                    {
                        "setup": values["setup"],
                        "zone": "Europe/Prague",
                        "version": "1",
                        "recorded": False,
                        "newer": False,
                    }
                ],
            }
        )

    async def fetch(url: str, **kwargs: Any) -> Any:
        if url in rss:
            feed = rss.index(url)
            items = "".join(item(feed, n) for n in range(12))
            return tool_value(
                text=f"[[page:1]]\nURL: {url}\n\n<rss><channel><title>Zprávy {feed}</title>"
                f"{items}</channel></rss>"
            )
        page = tool_value(
            text=f"[[metadata]]\nPublished: 2026-03-29T05:00:00Z\n[[page:1]]\nURL: {url}\n"
        )
        page.call_id = "article"
        return page

    tools: dict[str, ToolFn] = {
        "data_sql": sql,
        "web_fetch": fetch,
        "package_status": package_status,
    }
    inputs = {**values, "zone": "Europe/Prague", "fire": fire}
    run = await run_program("../my-day/publish.py", {**inputs, "prepare": True}, tools)
    # Step outputs are stored as JSON.
    prepared = json.loads(json.dumps(run.emitted))
    evidence = prepared["evidence"]
    assert prepared["status"] == "ready" and len(evidence["stories"]) == 40
    picks = evidence["stories"][::4]
    proposal = {
        "decision": "Nejdřív odpověz účetní kvůli podkladům k daňovému přiznání, termín je dnes.",
        "deadline": "12:00",
        "events": [
            {
                "start": f"2026-03-29T{9 + n:02d}:30:00+02:00",
                "title": f"Schůzka s projektovým týmem č. {n}",
                "description": "Připravit přehled rozpracovaných úkolů a rizik.",
            }
            for n in range(3)
        ],
        "actions": [f"Odpovědět na žádost o schválení objednávky č. {n}" for n in range(5)],
        "notes": [],
        "stories": [
            {
                "title": story[0],
                "headline": "Vláda škrtá provozní výdaje, investice do dopravy zůstávají",
                "excerpt": story[1],
                "outlet": story[2],
                "url": story[3],
                "published_at": story[4],
                "topic": "Česko",
                "consequence": (
                    "Úspory se promítnou do rozpočtů obcí a krajů, které musí přehodnotit "
                    "plánované zakázky na letošní a příští rok."
                ),
            }
            for story in picks
        ],
    }
    step = next(
        s
        for s in json.loads((package / "publish.json").read_text())["steps"]
        if s["name"] == "publish"
    )
    program = ProgramStepConfig.model_validate({**step["program"], "code": code})

    def call(rendered: dict[str, Any]) -> int:
        # The python_execute arguments the workflow engine sends for a program step.
        args = {
            "code": program.code,
            "description": program.description,
            "inputs": rendered,
            "expected_generation": None,
            "output_schema": program.output_schema,
            "limits": program.limits.model_dump(mode="json", exclude_none=True),
        }
        return len(json.dumps(args, separators=(",", ":")))

    staged = await run_program("../my-day/stage.py", {**inputs, "edition": proposal}, tools)
    context = {
        "vars": values,
        "task": {"trigger": {"scheduled_fire_at": fire, "timezone": "Europe/Prague"}},
        "steps": {
            "prepare": {"outputs": prepared},
            "edit": {"metadata": {"edition": proposal}},
            "stage": {"outputs": json.loads(json.dumps(staged.emitted))},
        },
    }
    rendered = WorkflowRenderer().render_native(program.inputs, context)
    assert rendered["edition"] == staged.emitted
    # Passing the whole evidence and edition inline, as 0.3.9 did, is refused by Intaris.
    assert call({**rendered, "evidence": evidence, "proposal": proposal}) > GUARDRAIL_ARGS_LIMIT
    assert call(rendered) <= GUARDRAIL_ARGS_LIMIT
    assert all(len(json.dumps(c, separators=(",", ":"))) <= GUARDRAIL_ARGS_LIMIT for c in calls)

    calls.clear()
    # Another run of the same morning prepares and publishes its own set first.
    again = await run_program("../my-day/publish.py", {**inputs, "prepare": True}, tools)
    basis = json.loads(json.dumps(again.emitted["basis"]))
    assert basis["key"] != rendered["basis"]["key"]
    edition = await run_program("../my-day/stage.py", {**inputs, "edition": proposal}, tools)
    run = await run_program(
        "../my-day/publish.py",
        {**inputs, **rendered, "basis": basis, "edition": edition.emitted},
        tools,
    )
    assert run.emitted["status"] == "published"
    written.clear()
    published = await run_program("../my-day/publish.py", {**inputs, **rendered}, tools)
    assert published.emitted["status"] == "published"
    assert not kept
    # Every pick is a prepared story: the Czech headline is shown, the source title kept.
    assert [written[f"original{rank}"] for rank in range(1, 11)] == [s[0] for s in picks]
    assert [written[f"story{rank}_3"] for rank in range(1, 11)] == [s[3] for s in picks]
    assert written["story1_0"] == "Vláda škrtá provozní výdaje, investice do dopravy zůstávají"


@pytest.mark.asyncio
async def test_a_setup_with_many_editions_still_plans_a_change(tmp_path: Path) -> None:
    """The editions file keeps every edition's agenda and facts in its meta table; a setup
    whose table outgrew one query result could not plan any change."""
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        config = {
            "agent": ATLAS,
            "timezone": "Europe/Prague",
            "morning": True,
            "evening": True,
            "sources": {"news": True},
            "language": "en",
        }
        review = await plan(service, package_id="cognis.my-day", action="configure", config=config)
        result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert result.status == "applied", result
        async with env.factory() as db:
            ledger = await db.scalar(
                sa.select(PackageLedgerRow.resource_id).where(
                    PackageLedgerRow.resource_key == "ledger"
                )
            )
        history = await controller_sql(
            {
                "sources": {"b": ledger},
                "sql": [
                    f"INSERT INTO b.meta VALUES ('agenda:{day}', repeat('x', 1000))"
                    for day in range(40)
                ],
                "commit": "synthetic history",
            },
            factory=env.factory,
            store=env.store,
            actor=owner_actor(OWNER),
            call_id="history",
        )
        assert not history.is_error, history.output
        again = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            configuration_id=result.configuration_id,
        )
        assert {op.action for op in again.operations} == {"noop"}
        reader = LiveReader(env.factory, env.store, OWNER)
        every = await reader.table(ledger, "b", "meta", "key", "value")
        assert sum(key.startswith("agenda:") for key in every.values) == 40
        assert every.values["schema_version"] == "1"
        # A row larger than a query result is an error, not a missing row.
        huge = await controller_sql(
            {
                "sources": {"b": ledger},
                "sql": ["INSERT INTO b.meta VALUES ('agenda:huge', repeat('x', 30000))"],
                "commit": "synthetic huge row",
            },
            factory=env.factory,
            store=env.store,
            actor=owner_actor(OWNER),
            call_id="huge",
        )
        assert not huge.is_error, huge.output
        with pytest.raises(LiveReadError):
            await reader.table(ledger, "b", "meta", "key", "value")
        assert (await reader.table(ledger, "b", "meta", "key", "value", keys=["setup"])).values


@pytest.mark.asyncio
async def test_a_rule_thinning_the_ledger_leaves_the_setup_whole(tmp_path: Path) -> None:
    """A lifecycle rule that thins old revisions of data files keeps the first one: its ID
    is the ledger's, so the setup's health and its next plan still find the file."""
    from datetime import UTC, datetime, timedelta

    from cognis.core.content_dependencies import RichPurposeChecker
    from cognis.core.content_lifecycle import ContentLifecycleService
    from cognis.core.content_lifecycle_rule_service import ContentLifecycleRuleService, RuleViewer
    from cognis.core.content_lifecycle_rules import LifecycleRuleInput
    from cognis.store.models import Setting

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        config = {
            "agent": ATLAS,
            "timezone": "Europe/Prague",
            "morning": True,
            "evening": True,
            "sources": {"news": True},
            "language": "en",
        }
        review = await plan(service, package_id="cognis.my-day", action="configure", config=config)
        result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert result.status == "applied", result
        configuration = result.configuration_id
        assert configuration is not None
        async with env.factory() as db:
            ledger = await db.scalar(
                sa.select(PackageLedgerRow.resource_id).where(
                    PackageLedgerRow.resource_key == "ledger"
                )
            )
            db.add(Setting(key="content.lifecycle_enabled", value=True, category="content"))
            await db.commit()
        assert ledger is not None
        # Three editions later the ledger has more revisions than the rule keeps.
        for day in range(3):
            written = await controller_sql(
                {
                    "sources": {"b": ledger},
                    "sql": [f"INSERT INTO b.meta VALUES ('agenda:{day}', 'x')"],
                    "commit": "an edition",
                },
                factory=env.factory,
                store=env.store,
                actor=owner_actor(OWNER),
                call_id=f"edition-{day}",
            )
            assert not written.is_error, written.output
        lifecycle = ContentLifecycleService(
            session_factory=env.factory,
            artifact_store=env.store,
            purpose_checker=RichPurposeChecker(env.factory, env.store, None),
        )
        rules = ContentLifecycleRuleService(
            session_factory=env.factory,
            lifecycle=lifecycle,
            clock=lambda: datetime.now(UTC) + timedelta(days=10),
        )
        await rules.create_rule(
            RuleViewer(email=OWNER),
            LifecycleRuleInput.model_validate(
                {
                    "name": "Thin data files",
                    "conditions": {"field": "filename", "op": "glob", "value": "*.duckdb"},
                    "action": {"type": "trash_revisions", "keep_last": 2},
                    "state": "active",
                }
            ),
        )

        await rules.sweep()

        detail = await service.get_configuration(OWNER, configuration)
        assert [issue.code for issue in detail.health.issues] == []
        again = await plan(
            service, package_id="cognis.my-day", action="configure", configuration_id=configuration
        )
        assert {op.action for op in again.operations} == {"noop"}
        async with env.factory() as db:
            lineage = sa.func.coalesce(ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id)
            statuses = dict(
                (
                    await db.execute(
                        sa.select(ArtifactRecordRow.revision, ArtifactRecordRow.status).where(
                            lineage == ledger
                        )
                    )
                )
                .tuples()
                .all()
            )
        newest = max(statuses)
        # Everything but the first revision and the two newest went to Trash.
        assert sorted(number for number, status in statuses.items() if status == "trashed") == list(
            range(2, newest - 1)
        )


@pytest.mark.parametrize(
    ("instant", "start", "end"),
    [
        ("2026-03-28T22:59:59Z", "2026-03-28T00:00:00+01:00", "2026-03-29T00:00:00+01:00"),
        ("2026-03-28T23:00:01Z", "2026-03-29T00:00:00+01:00", "2026-03-30T00:00:00+02:00"),
        ("2026-10-24T21:59:59Z", "2026-10-24T00:00:00+02:00", "2026-10-25T00:00:00+02:00"),
        ("2026-10-24T22:00:01Z", "2026-10-25T00:00:00+02:00", "2026-10-26T00:00:00+01:00"),
    ],
)
def test_today_at_local_midnight(instant: str, start: str, end: str) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from cognis.core.rich_evaluation import resolve_date_preset

    now = datetime.fromisoformat(instant).astimezone(ZoneInfo("Europe/Prague"))
    assert [t.isoformat() for t in resolve_date_preset("today", now)] == [start, end]


async def test_a_writer_that_cannot_read_the_journal_is_refused_before_anything_is_made(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        async with env.factory() as db:
            await db.execute(
                sa.update(Agent).where(Agent.agent_id == DUNE).values(display_name="Dune")
            )
            await db.commit()
        service = await make_service(env)
        journal = await plan(service, action="configure", config=NEW_CONFIG)
        applied = await service.apply_plan(OWNER, journal.plan_id, journal.plan_hash)
        assert applied.status == "applied"

        base = {"timezone": "Europe/Prague", "morning": True, "evening": False}

        async def my_day(agent: str, **options: Any) -> Any:
            config = {**base, "agent": agent, **options}
            return await plan(
                service, package_id="cognis.my-day", action="configure", config=config
            )

        # Dune is not one of the Journal's agents.
        with pytest.raises(PackageError) as refused:
            await my_day(DUNE, journal=True)
        assert (refused.value.status, refused.value.code) == (422, "invalid_config")
        [error] = refused.value.details["errors"]
        assert error["path"] == "/journal"
        assert error["message"] == refused.value.message
        assert "Dune cannot read your Journal data" in error["message"]
        assert "Add this agent in the Journal setup" in error["message"]
        assert "turn this option off" in error["message"]

        # Each way out the message names leads to a plan.
        await my_day(ATLAS, journal=True)
        alone = await my_day(DUNE, journal=False)
        applied = await service.apply_plan(OWNER, alone.plan_id, alone.plan_hash)
        assert applied.status == "applied"

        # An existing setup cannot change its writer, so it is not told to.
        with pytest.raises(PackageError) as refused:
            await plan(
                service,
                package_id="cognis.my-day",
                action="configure",
                configuration_id=applied.configuration_id,
                config={**base, "agent": DUNE, "journal": True},
            )
        assert "Dune cannot read your Journal data" in refused.value.message
        assert "choose an agent" not in refused.value.message


async def test_a_journal_whose_first_revision_is_gone_can_still_be_connected(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        journal = await plan(service, action="configure", config=NEW_CONFIG)
        applied = await service.apply_plan(OWNER, journal.plan_id, journal.plan_hash)
        assert applied.status == "applied"
        async with env.factory() as db:
            lineage = await db.scalar(
                sa.select(PackageLedgerRow.resource_id).where(
                    PackageLedgerRow.configuration_id == applied.configuration_id,
                    PackageLedgerRow.resource_key == "journal",
                )
            )
        assert lineage is not None
        written = await controller_sql(
            {
                "sources": {"j": lineage},
                "sql": ["INSERT INTO j.meta VALUES ('note', 'x')"],
                "commit": "a second revision",
            },
            factory=env.factory,
            store=env.store,
            actor=owner_actor(OWNER),
            call_id="second-revision",
        )
        assert not written.is_error, written.output
        # The lineage keeps the ID of its first revision after that one is purged.
        async with env.factory() as db:
            await db.execute(
                sa.delete(ArtifactRecordRow).where(ArtifactRecordRow.artifact_id == lineage)
            )
            await db.commit()

        assert await LiveReader(env.factory, env.store, OWNER).agent_reads(lineage, ATLAS)
        assert not await LiveReader(env.factory, env.store, OWNER).agent_reads(lineage, DUNE)


def _release_0_4_9(tmp_path: Path) -> Path:
    """My Day 0.4.9: the calendar and mail readers are fixed googleworkspace tools."""
    root = tmp_path / "my-day-0.4.9"
    shutil.copytree(Path(__file__).resolve().parents[2] / "cognis/system_skills/my-day", root)
    manifest = json.loads((root / "cognis-package.json").read_text())
    manifest["version"] = "0.4.9"
    del manifest["requires"]
    overrides = next(r for r in manifest["resources"] if r["key"] == "publish")["overrides"]
    calendar = (
        "['mcp-server:*googleworkspace*:get_events'] "
        "if config.sources.calendar | default(false) else []"
    )
    mail = (
        "['mcp-server:*googleworkspace*:search_gmail_messages'] "
        "if config.sources.mail | default(false) else []"
    )
    overrides["/steps/5/step_profile/tool_overrides/include"] = {
        "$eval": f"({calendar}) + ({mail}) + (['builtin:web_search'] if config.sources.news "
        "| default(false) and config.sources.interests | default('') else [])"
    }
    overrides["/steps/7/step_profile/tool_overrides/include"] = {
        "$eval": f"({calendar}) + ({mail})"
    }
    for resource in manifest["resources"]:
        if resource["kind"] == "schedule":
            del resource["vars"]["tools"]
    (root / "cognis-package.json").write_text(json.dumps(manifest))
    return root


def _calendar_integration(tmp_path: Path) -> Path:
    """A synthetic integration that provides calendar and email through one MCP server."""
    root = tmp_path / "example-calendar"
    root.mkdir()
    manifest = {
        "schema_version": 1,
        "id": "test.example-calendar",
        "name": "Example Calendar",
        "publisher": "test",
        "version": "1.0.0",
        "license": "MIT",
        "summary": "Synthetic calendar and mail",
        "config_schema": {
            "type": "object",
            "required": ["token"],
            "properties": {"token": {"type": "string", "x-cognis": "credential"}},
        },
        "integration": {
            "provides": {
                "calendar": {"resource": "mcp", "operations": {"list_events": "events_in_range"}},
                "email": {"resource": "mcp", "operations": {"search_messages": "find_threads"}},
            }
        },
        "resources": [
            {
                "key": "mcp",
                "kind": "mcp_server",
                "name": "example-calendar",
                "transport": "streamable_http",
                "url": "https://mcp.example.org/mcp",
                "headers": {
                    "Authorization": {"$text": "Bearer $credential:{{ config.token }}.token"}
                },
            }
        ],
    }
    (root / "cognis-package.json").write_text(json.dumps(manifest))
    return root


async def _ledger(env: Any, configuration_id: str) -> dict[str, str]:
    async with env.factory() as db:
        return {
            row.resource_key: row.resource_id
            for row in await db.scalars(
                sa.select(PackageLedgerRow).where(
                    PackageLedgerRow.configuration_id == configuration_id
                )
            )
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("connected", [True, False])
async def test_a_0_4_9_setup_keeps_its_data_and_reads_through_the_persons_connection(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch, connected: bool
) -> None:
    """A persisted 0.4.9 setup updates with its data; with a connection it reads through
    it, without one it keeps its googleworkspace tools."""
    from cognis.api.package_models import PackagePlanRequest
    from cognis.core.packages import manifest as manifest_module
    from cognis.core.packages import service as service_module
    from cognis.core.packages.manifest import load_package_dir
    from cognis.core.workflow_registry import WorkflowRegistry
    from tests.unit.test_package_integration_apply import _seed

    shipped = manifest_module.bundled_packages()
    calendar = load_package_dir(_calendar_integration(tmp_path))

    def bundle(**packages: Any) -> None:
        found = {**shipped, calendar.manifest.id: calendar, **packages}
        for module in (manifest_module, service_module):
            monkeypatch.setattr(module, "bundled_packages", lambda: found)

    bundle(**{"cognis.my-day": load_package_dir(_release_0_4_9(tmp_path))})
    config = {
        "agent": ATLAS,
        "timezone": "Europe/Prague",
        "morning": True,
        "evening": True,
        "sources": {"calendar": True, "mail": True},
    }
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        service = await make_service(env)
        old = await plan(service, package_id="cognis.my-day", action="configure", config=config)
        assert old.package_version == "0.4.9"
        setup = await service.apply_plan(OWNER, old.plan_id, old.plan_hash)
        assert setup.status == "applied", setup
        before = await _ledger(env, str(setup.configuration_id))
        kept = await controller_sql(
            {
                "sources": {"b": before["ledger"]},
                "sql": ["INSERT INTO b.meta VALUES ('kept', 'yes')"],
                "commit": "existing data",
            },
            factory=env.factory,
            store=env.store,
            actor=owner_actor(OWNER),
            call_id="existing-data",
        )
        assert not kept.is_error, kept.output
        provider = None
        if connected:
            connection = await service.create_plan(
                OWNER,
                PackagePlanRequest.model_validate(
                    {
                        "package_id": "test.example-calendar",
                        "action": "configure",
                        "config": {"token": "tok"},
                    }
                ),
            )
            applied_connection = await service.apply_plan(
                OWNER, connection.plan_id, connection.plan_hash
            )
            assert applied_connection.status == "applied", applied_connection
            provider = applied_connection.configuration_id

        bundle()
        service = await make_service(env)
        update = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            configuration_id=setup.configuration_id,
        )
        assert update.package_version == "0.5.0"
        assert update.config.get("integrations", {}) == (
            {"calendar": provider, "email": provider} if connected else {}
        )
        applied = await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
        assert applied.status == "applied", applied

        after = await _ledger(env, str(setup.configuration_id))
        assert after["ledger"] == before["ledger"] and after["today"] == before["today"]
        meta = await LiveReader(env.factory, env.store, OWNER).table(
            after["ledger"], "b", "meta", "key", "value"
        )
        assert meta.values["kept"] == "yes"
        async with env.factory() as db:
            for phase in ("morning", "evening"):
                schedule = await db.get(Schedule, after[phase])
                assert schedule is not None
                assert schedule.task_template["vars"]["tools"] == (
                    {"calendar": "events_in_range", "mail": "find_threads"}
                    if connected
                    else {"calendar": "get_events", "mail": "search_gmail_messages"}
                )
        workflow = await WorkflowRegistry(env.factory).get(after["publish"], owner_email=OWNER)
        assert workflow
        editor = next(step for step in workflow.steps if step.name == "edit")
        assert editor.step_profile.tool_overrides.include == (
            [
                "mcp-server:example-calendar:events_in_range",
                "mcp-server:example-calendar:find_threads",
            ]
            if connected
            else [
                "mcp-server:*googleworkspace*:get_events",
                "mcp-server:*googleworkspace*:search_gmail_messages",
            ]
        )
