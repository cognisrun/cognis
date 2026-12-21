"""A full-size My Day edition stays within the guardrail's tool-argument limit.

Intaris rejects a tool call whose serialized arguments exceed 65,536 characters. A
program step is one python_execute call whose arguments hold the program code and its
rendered inputs, and every nested data_sql call is evaluated the same way.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from cognis.core.data_sql import controller_sql
from cognis.core.packages.live import owner_actor
from cognis.core.workflow_engine import _validate_program_json_value
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.core.workflow_rendering import WorkflowRenderer
from cognis.providers.guardrails.evaluation_context import ARGS_LIMIT, serialized_size
from cognis.store.models import PackageLedgerRow, Schedule
from tests.unit.journal_skill_support import (
    ToolExecutionError,
    ToolFn,
    run_program,
    skill_text,
    tool_value,
)
from tests.unit.package_env import ATLAS, OWNER, package_env
from tests.unit.test_journal_package import NEW_CONFIG, make_service, plan

ZONE = "Europe/Prague"
PROSE = "Příliš žluťoučký kůň úpěl ďábelské ódy a vrátil se domů včas. "


def words(length: int, seed: str = "") -> str:
    """Czech text of exactly ``length`` characters: diacritics escape to six characters."""
    text = (f"{seed} " + PROSE * (length // len(PROSE) + 2))[:length].strip()
    return text + "x" * (length - len(text))


def address(index: int, length: int = 1024) -> str:
    stem = f"https://news.example.org/{index}/"
    return stem + "a" * (length - len(stem))


def feed_sql(day: str) -> tuple[str, dict[str, Any]]:
    """A feed at the documented maximums: 40 stories, 12 events, 10 mail rows, 24 sections."""
    rows = []
    params: dict[str, Any] = {}
    for i in range(40):
        # One feed read returns at most 24,000 bytes (newest first), so story URLs keep a
        # common length and the mail rows are older than the stories.
        url = address(i, 160)
        params |= {
            f"t{i}": f"Story {i} " + "t" * 140,
            f"c{i}": "c" * 260,
            f"o{i}": f"Outlet {i % 4}",
            f"u{i}": url,
            f"p{i}": f"{day}T0{1 + i % 5}:{i:02d}:00+02:00",
            f"g{i}": "g" * 48,
            f"a{i}": "a" * 140,
        }
        rows.append(
            f"('news', $t{i}, $c{i}, $o{i}, $u{i}, $p{i}, $g{i}, 'art_{i:032x}', $u{i}, $a{i})"
        )
    for i in range(12):
        params |= {f"et{i}": words(150, f"Meeting {i}"), f"ed{i}": words(180)}
        rows.append(
            f"('calendar', $et{i}, $ed{i}, NULL, NULL, '{day}T{8 + i:02d}:15:00+02:00',"
            " NULL, NULL, NULL, NULL)"
        )
    for i in range(10):
        params |= {f"mt{i}": words(150, f"Mail {i}"), f"mc{i}": words(260)}
        rows.append(
            f"('mail', $mt{i}, $mc{i}, NULL, NULL, '{day}T00:{i:02d}:00+02:00',"
            " NULL, NULL, NULL, NULL)"
        )
    sections = []
    for i in range(24):
        params |= {
            f"ss{i}": words(40, "Work"),
            f"st{i}": words(160, f"Section {i}"),
            f"sb{i}": words(440) + f" [More](https://example.org/s/{i})",
            f"su{i}": address(100 + i, 900),
            f"sl{i}": words(60),
        }
        sections.append(f"(DATE '{day}', $ss{i}, $st{i}, $sb{i}, $su{i}, {i % 10}, $sl{i})")
    columns = (
        "kind, title, consequence, outlet, url, published_at, topic, image_ref, image_url, alt"
    )
    section_columns = "date, section, title, body_md, url, priority, source_label"
    sql = (
        f"CREATE TABLE morning AS SELECT * FROM (VALUES {', '.join(rows)}) t({columns});"
        f"CREATE TABLE morning_sections AS SELECT * FROM (VALUES {', '.join(sections)})"
        f" t({section_columns});"
        "CREATE TABLE evening AS SELECT * FROM morning_sections"
    )
    return sql, params


def morning_edition(prepared: dict[str, Any], day: str) -> dict[str, Any]:
    stories = prepared["stories"][:6]
    return {
        "decision": words(260, "Decide"),
        "deadline": "12:00",
        "actions": [words(260, f"Reply {i}") for i in range(10)],
        "events": [
            {
                "start": f"{day}T{8 + i:02d}:45:00+02:00",
                "title": words(150, f"Call {i}"),
                "description": words(180),
            }
            for i in range(12)
        ],
        "notes": [words(180, f"Note {i}") for i in range(24)],
        "stories": [
            {
                "url": story[3],
                "title": story[0],
                "outlet": story[2],
                "headline": words(150, f"Headline {i}"),
                "consequence": words(260),
                "topic": words(48),
            }
            for i, story in enumerate(stories)
        ],
    }


def evening_edition(day: str) -> dict[str, Any]:
    tomorrow = f"{day[:8]}{int(day[8:10]) + 1:02d}"
    return {
        "narrative": "The day went well. Most of the work is done. One reply still waits.",
        "decision": words(200, "Start"),
        "done": [words(160, f"Done {i}") for i in range(8)],
        "open": [words(200, f"Open {i}") for i in range(8)],
        "tomorrow": [
            {
                "start": f"{tomorrow}T{8 + i:02d}:00:00+02:00",
                "title": words(150, f"Tomorrow {i}"),
                "description": words(180),
            }
            for i in range(12)
        ],
        "sections": [
            {"section": "Mail", "title": words(160), "body_md": words(500), "url": None}
            for _ in range(6)
        ],
    }


@pytest.mark.asyncio
async def test_a_full_edition_stays_within_the_argument_limit(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        nested: list[int] = []

        async def program_sql(**args: Any) -> Any:
            # Intaris evaluates every nested call of a program as well.
            nested.append(serialized_size(args))
            assert nested[-1] <= ARGS_LIMIT
            return await sql(**args)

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

        status_lines: list[str] = []

        async def package_status(**args: Any) -> Any:
            # The published edition sets the app's dashboard status line, as the tool does.
            nested.append(serialized_size(args))
            line = await service.set_status_line(
                OWNER, args["configuration_id"], args["text"], args.get("tone", "neutral")
            )
            status_lines.append(args["configuration_id"])
            return tool_value(
                {"configuration_id": args["configuration_id"], **line.model_dump(mode="json")}
            )

        async def fetch(url: str, **kwargs: Any) -> Any:
            if "api.cnb.cz" in url:
                rates = [{"currencyCode": "EUR", "rate": 25, "amount": 1, "validFor": "2026-03-30"}]
                return tool_value(text=json.dumps({"rates": rates}))
            if "open-meteo.com" in url:
                current = {"temperature_2m": 8, "wind_speed_10m": 10, "precipitation": 1}
                return tool_value(text=json.dumps({"current": current}))
            return tool_value(
                text=f"[[metadata]]\nPublished: 2026-03-30T04:00:00Z\n[[page:1]]\nURL: {url}\n"
            )

        service = await make_service(env)
        journal = await plan(service, action="configure", config=NEW_CONFIG)
        assert (await service.apply_plan(OWNER, journal.plan_id, journal.plan_hash)).status == (
            "applied"
        )
        day = "2026-03-30"
        statement, params = feed_sql(day)
        feed = await sql(sql=statement, params=params, save_as={"format": "duckdb"})
        review = await plan(
            service,
            package_id="cognis.my-day",
            action="configure",
            config={
                "agent": ATLAS,
                "timezone": ZONE,
                "morning": True,
                "evening": True,
                "journal": True,
                "journal_actions": True,
                "language": "cs",
                "sources": {
                    "calendar": True,
                    "mail": True,
                    "news": True,
                    "feeds": [feed.data["artifact_id"]],
                    "interests": "trains",
                    "limit": 6,
                    "location": "50.08,14.42",
                    "markets": "EUR/CZK",
                },
            },
        )
        result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert result.status == "applied", result.operation_results
        document = next(
            op.payload["document"] for op in review.operations if op.kind == "rich_document"
        )
        capture = document["actions"]["capture"]["workflow"]["steps"][0]["tool_call"]["args"]
        journal_ref = document["data_sources"]["journal"]["artifact"]
        for i in range(40):
            await sql(**{**capture, "params": {"title": f"Item {i}", "when": ""}})
        # Forty Journal items, with long titles, due today and tomorrow or done today.
        await sql(
            sources={"j": journal_ref},
            sql="""UPDATE j.items SET title = $title || ' ' || id,
                       due_at = CAST($due AS TIMESTAMPTZ) + INTERVAL (hash(id) % 30) HOUR""",
            params={"title": words(140), "due": f"{day}T00:00:00+02:00"},
            commit="Seed",
        )
        async with env.factory() as db:
            resources = {
                row.resource_key: row.resource_id
                for row in await db.scalars(sa.select(PackageLedgerRow))
                if row.configuration_id == result.configuration_id
            }
            schedules = {
                key: (await db.get(Schedule, resources[key])).task_template["vars"]
                for key in ("morning", "evening")
            }
        workflow = await WorkflowRegistry(env.factory).get(resources["publish"], owner_email=OWNER)
        assert workflow
        steps = {step.name: step for step in workflow.steps}

        async def run(name: str, context: dict[str, Any]) -> tuple[dict[str, Any], int, int]:
            """Run one program step as the engine dispatches it; return its output and sizes."""
            program = steps[name].program
            assert program
            inputs = WorkflowRenderer().render_native(program.inputs, context)
            _validate_program_json_value(program.input_schema, inputs, label="program inputs")
            args = {
                "code": program.code,
                "description": program.description,
                "inputs": inputs,
                "expected_generation": None,
                "output_schema": program.output_schema,
                "limits": program.limits.model_dump(mode="json", exclude_none=True)
                if program.limits
                else None,
            }
            tools: dict[str, ToolFn] = {
                "data_sql": program_sql,
                "web_fetch": fetch,
                "package_status": package_status,
            }
            asset = "stage.py" if name == "stage" else "publish.py"
            # The installed step runs this asset.
            assert program.code == skill_text(f"../my-day/{asset}")
            done = await run_program(f"../my-day/{asset}", inputs, tools)
            # The runtime hands outputs on as JSON.
            emitted = json.loads(json.dumps(done.emitted))
            _validate_program_json_value(program.output_schema, emitted, label="output")
            context["steps"][name] = {"outputs": emitted}
            return emitted, serialized_size(args), serialized_size(inputs)

        sizes = {}
        for phase, fire, writer in (
            ("morning", f"{day}T05:30:00+00:00", "edit"),
            ("evening", f"{day}T17:00:00+00:00", "recap"),
        ):
            context: dict[str, Any] = {
                "vars": schedules[phase],
                "task": {"trigger": {"scheduled_fire_at": fire, "timezone": ZONE}},
                "steps": {},
            }
            prepared, *_ = await run("prepare", context)
            assert prepared["status"] == "ready"
            edition = (
                morning_edition(prepared["evidence"], day)
                if phase == "morning"
                else evening_edition(day)
            )
            context["steps"][writer] = {"metadata": {"edition": edition}}
            for name in [name for name in ("stage", "publish") if name in steps]:
                done, size, inputs_size = await run(name, context)
                sizes[phase, name] = (size, inputs_size)
            assert done["status"] == "published"

        # The evidence and the edition reach publish through the ledger, so its arguments are
        # its code and a few fixed-size references, whatever the edition holds. Only the
        # small stage step carries what the editor wrote.
        for phase in ("morning", "evening"):
            assert sizes[phase, "publish"][1] <= 2_048
            assert sizes[phase, "publish"][0] <= ARGS_LIMIT - 8_192
            assert sizes[phase, "stage"][0] <= ARGS_LIMIT - 16_384
        assert max(nested) <= ARGS_LIMIT
        # Each published edition updated this setup's status line.
        assert status_lines == [result.configuration_id] * 2
        stored = await sql(
            sources={"b": resources["ledger"]},
            sql="""SELECT e.phase, (SELECT count(*) FROM b.stories s
                       WHERE s.edition_id = e.edition_id) AS stories,
                   json_array_length(m.value) AS sections
                   FROM b.editions e JOIN b.meta m ON m.key = 'sections:' || e.edition_id
                   ORDER BY e.edition_at""",
        )
        assert [row["phase"] for row in stored.data["rows"]] == ["morning", "evening"]
        assert stored.data["rows"][0]["stories"] == 6
        assert all(row["sections"] > 0 for row in stored.data["rows"])
