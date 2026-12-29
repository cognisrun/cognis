"""Work board recap (docs/specs/work-board-v2.md §17): recorded facts, and only the lines
they support."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from cognis.core.packages.live import owner_actor
from cognis.core.workflow_rendering import WorkflowRenderer
from tests.unit.package_env import ATLAS, BROOK, OWNER, package_env
from tests.unit.test_package_work_board import ASSETS, agent, config, refreshing, set_up, sql
from tests.unit.test_package_work_board_views import action, template
from tests.unit.test_project_apps import seed_project
from tests.unit.test_work_board_release_gate import (
    add_work,
    data_service,
    get_deliverable_lineage_head,
    hydrate_deliverable_payload,
)

pytestmark = pytest.mark.asyncio

ZONE = ZoneInfo("Europe/Prague")
ACTS = json.loads((ASSETS / "acts.json").read_text())
OPEN = json.loads((ASSETS / "recap_open.json").read_text())
RECAPS = json.loads((ASSETS / "recaps.json").read_text())
# Quick sweeps read skill sources only in working hours.
ALL_DAY = {"days": [1, 2, 3, 4, 5, 6, 7], "start": "00:00", "end": "23:59"}
MERGE = refreshing(json.loads((ASSETS / "merge.json").read_text()))
SWEEP_OPEN = next(
    s for s in json.loads((ASSETS / "sweep.json").read_text())["steps"] if s["name"] == "open"
)["tool_call"]["args"]["sql"]


def day(n: int) -> date:
    """n days ago on the board."""
    return datetime.now(ZONE).date() - timedelta(days=n)


def at(n: int, hour: int = 11) -> str:
    return datetime(day(n).year, day(n).month, day(n).day, hour, tzinfo=ZONE).isoformat()


def recap_config(*working: int, recap: dict[str, Any] | None = None) -> dict[str, Any]:
    """Code (the account is shared with an agent), chat and mail report what the person did;
    `working`: how many days ago the working days were (default: every day)."""

    def source(name: str, kinds: list[str], talk: bool = False, **activity: Any) -> dict[str, Any]:
        return {
            "id": name,
            "label": name.title(),
            "system": name,
            "agent": ATLAS,
            "collect": {"kind": "skill", "ref": f"skill_{name}"},
            "kinds": kinds,
            "conversations": talk,
            "activity": {"what": "what the person did", **activity},
        }

    cfg = config()
    cfg["owners"] = ["me"]
    cfg["sources"] = [
        source("code", ["pr"], performer="unknown"),
        source("chat", ["ask"], talk=True, performer="me"),
        source("mail", ["ask"], performer="me"),
    ]
    days = sorted({day(n).isoweekday() for n in working}) or [1, 2, 3, 4, 5, 6, 7]
    cfg["working_hours"] = {"days": days, "start": "08:00", "end": "18:00"}
    cfg["recap"] = {"history_from": day(40).isoformat(), **(recap or {})}
    return cfg


def act(source: str, name: str, verb: str, n: int, title: str, **more: Any) -> dict[str, Any]:
    return {
        "source": source,
        "object": f"{source}:{name}",
        "verb": verb,
        "at": at(n),
        "title": title,
        **more,
    }


def read(source: str, first: int = 40, last: int = 1, **more: Any) -> dict[str, Any]:
    base = {
        "source": source,
        "part": "all",
        "from_day": day(first).isoformat(),
        "to_day": day(last).isoformat(),
    }
    return {**base, "complete": True, "rows_read": 5, "reported": 5, **more}


EVERYTHING = [read("code"), read("chat"), read("mail")]


class Board:
    """One board and its morning sweep, with what the agent would stage."""

    def __init__(self, env: Any, ledger: str, resources: dict[str, str]) -> None:
        self.env, self.ledger, self.resources = env, ledger, resources
        self.sweep_id = ""

    async def run(self, statements: Any, who: Any = None, **params: Any) -> list[dict[str, Any]]:
        # A batch that changes nothing returns no rows.
        data = await sql(self.env, who or agent(), self.ledger, statements, **params)
        return data.get("rows", [])

    async def insert(self, table: str, rows: list[dict[str, Any]], types: dict[str, str]) -> None:
        for row in rows:
            names = list(row)
            values = ", ".join(
                f"CAST(${n} AS {types[n]})" if n in types else f"${n}" for n in names
            )
            quoted = ", ".join(f'"{n}"' for n in names)
            await self.run(
                f"INSERT INTO w.{table} (sweep_id, {quoted}) VALUES ('{self.sweep_id}', {values})",
                **{k: json.dumps(v) if isinstance(v, list) else v for k, v in row.items()},
            )

    async def morning(
        self,
        acts: list[dict[str, Any]] = (),
        reads: list[dict[str, Any]] = tuple(EVERYTHING),
        items: list[dict[str, Any]] = (),
        failed: tuple[str, ...] = (),
        merge: list[str] = MERGE,
    ) -> list[dict[str, Any]]:
        """Open, collect, merge and record a full sweep; returns the periods to write."""
        self.sweep_id = "sw_" + uuid4().hex
        sources = ["code", "chat", "mail"]
        await self.run(
            SWEEP_OPEN,
            sweep=self.sweep_id,
            mode="full",
            sources=json.dumps(sources),
            key=None,
            request=None,
            run="full",
            reads="[]",
        )
        await self.insert(
            "stage_items",
            list(items),
            {"last_activity_at": "TIMESTAMPTZ", "last_verified_at": "TIMESTAMPTZ"},
        )
        await self.run(
            [
                f"INSERT INTO w.stage_status VALUES ($sweep, '{s}', {s not in failed}, NULL)"
                for s in sources
            ],
            sweep=self.sweep_id,
        )
        await self.insert("act_stage", list(acts), {"at": "TIMESTAMPTZ"})
        await self.insert("act_stage_reads", list(reads), {"from_day": "DATE", "to_day": "DATE"})
        await self.run(merge, sweep=self.sweep_id)
        await self.run(ACTS, sweep=self.sweep_id)
        (opened,) = await self.run(OPEN, sweep=self.sweep_id)
        return json.loads(opened["periods"])

    async def write(self, *lines: dict[str, Any]) -> dict[str, Any]:
        rows = [{"period": "day", "n": n, **line} for n, line in enumerate(lines, 1)]
        await self.insert(
            "recap_stage", rows, {"starts_on": "DATE", "evidence": "JSON", "absent_from": "JSON"}
        )
        return (await self.run(RECAPS, sweep=self.sweep_id))[0]

    async def lines(self, period: str = "day") -> list[tuple[str, str]]:
        rows = await self.run(
            f"SELECT section, text FROM w.recap_text WHERE period = '{period}' ORDER BY starts_on DESC, n"
        )
        return [(r["section"], r["text"]) for r in rows]

    async def facts(self) -> dict[str, tuple[str, str | None]]:
        rows = await self.run("SELECT key, who, agent FROM w.acts ORDER BY key")
        return {r["key"]: (r["who"], r["agent"]) for r in rows}


@pytest.fixture
async def boards(tmp_path: Path) -> Any:
    async with package_env(tmp_path) as env:
        await seed_project(env)

        async def make(cfg: dict[str, Any]) -> Board:
            _, resources = await set_up(env, cfg=cfg)
            return Board(env, resources["ledger"], resources)

        yield make


async def test_the_last_working_day_covers_the_days_off_after_it(boards: Any) -> None:
    board = await boards(recap_config(0, 3, 4))

    periods = await board.morning(
        [
            act("mail", "goals", "finished", 3, "Q1 goals"),
            act("mail", "disk", "finished", 2, "Disk space", performer="agent:Ada"),
        ]
    )

    latest = next(p for p in periods if p["period"] == "day")
    assert (latest["starts_on"], latest["ends_on"], latest["latest"]) == (
        day(3).isoformat(),
        day(1).isoformat(),
        True,
    )
    result = await board.write(
        {
            "starts_on": day(3).isoformat(),
            "section": "done",
            "text": "I wrote up the Q1 goals.",
            "evidence": ["mail:goals|finished|me"],
        },
        {
            "starts_on": day(3).isoformat(),
            "section": "done",
            "text": "My agent Ada closed a disk space incident.",
            "evidence": ["mail:disk|finished|agent:Ada"],
        },
    )
    assert result == {"written": 1, "lines": 2, "dropped": 0}
    assert [s for s, _ in await board.lines()] == ["done", "since"]


async def test_a_day_without_acts_is_skipped_only_when_its_sources_were_read(boards: Any) -> None:
    board = await boards(recap_config())
    goals = act("mail", "goals", "finished", 4, "Q1 goals")

    unread = [read("code"), read("chat"), read("mail", 40, 3)]
    periods = await board.morning([goals], unread)
    # Yesterday's mail was not read: that is no day off, so no older day stands in for it.
    assert not [p for p in periods if p["period"] == "day" and p["latest"]]

    periods = await board.morning([goals], EVERYTHING)
    latest = next(p for p in periods if p["period"] == "day" and p["latest"])
    assert latest["starts_on"] == day(4).isoformat()
    assert latest["days_off"] == [day(n).isoformat() for n in (3, 2, 1)]


async def test_a_line_claims_only_what_its_facts_support(boards: Any) -> None:
    board = await boards(recap_config(recap={"history_from": day(20).isoformat()}))
    await board.morning(
        [
            act("mail", "review", "reviewed", 1, "Onboarding"),
            act("mail", "rollout", "finished", 1, "Staging rollout", performer="agent:Ada"),
            act("code", "1", "finished", 1, "Export fix"),
            act("mail", "old", "finished", 3, "Older work"),
            act("mail", "call", "scheduled", 1, "Planning", response="accepted"),
        ]
    )
    mine, ada = (
        "mail:review|reviewed|" + day(1).isoformat() + "|me",
        "mail:rollout|finished|agent:Ada",
    )
    export, call = "code:1|finished|unknown", "mail:call|scheduled|" + day(1).isoformat() + "|me"

    def line(text: str, *evidence: str) -> dict[str, Any]:
        return {
            "starts_on": day(1).isoformat(),
            "section": "done",
            "text": text,
            "evidence": list(evidence),
        }

    result = await board.write(
        line("I reviewed the new onboarding.", mine),
        line("My agent Ada fixed the staging rollout.", ada),
        line("The export fix shipped.", export),
        line("I shipped the export fix.", export),
        line("Ada shipped the export fix.", export),
        line("I fixed the staging rollout.", ada),
        line("I finished some older work.", "mail:old|finished|me"),
        line("We agreed on the plan.", call),
        # A fact of the person does not carry what another fact leaves open.
        line("I shipped the export fix after reviewing the onboarding.", export, mine),
        line("Ada fixed the rollout and reviewed the onboarding.", ada, mine),
        line("I reviewed the onboarding and fixed the rollout.", ada, mine),
        line("We met to plan the onboarding.", call, mine),
        # A sentence without a subject is the speaker's, and a topic is read aloud too.
        line("Shipped the export fix.", export),
        {**line("The export fix shipped.", export), "topic": "What I shipped"},
        {**line("I sent the reply.", export), "section": "today"},
        # Stronger than any fact, and no change named.
        line("We fully fixed the export.", export),
        line("We made various improvements to the export.", export),
        # "We" is the person or an agent working for them, so it may rest on anyone's facts.
        line("We shipped the export fix.", export),
        line("We fixed the nested theme next to the export.", export),
        line("We shipped the export fix, and I reviewed the onboarding.", export, mine),
        line("We shipped the export fix and the staging rollout.", export, ada),
        line("We shipped the export fix with Ada, who did the rollout.", export, ada),
        line("With Ada we shipped the export fix.", export),
    )

    assert (result["lines"], result["dropped"]) == (7, 16)
    assert [t for _, t in await board.lines()] == [
        "I reviewed the new onboarding.",
        "My agent Ada fixed the staging rollout.",
        "The export fix shipped.",
        "We shipped the export fix.",
        "We fixed the nested theme next to the export.",
        "We shipped the export fix and the staging rollout.",
        "We shipped the export fix with Ada, who did the rollout.",
    ]


async def test_nothing_is_said_not_to_have_happened_without_a_complete_read(boards: Any) -> None:
    board = await boards(recap_config())
    quote = {
        "source": "mail",
        "key": "mail:quote",
        "system": "mail",
        "kind": "ask",
        "title": "Monitoring quote",
        "status": "waiting_reply",
        "owner": "me",
        "waiting_on": "supplier",
        "last_verified_at": at(0, 0),
        "last_activity_at": at(4),
    }
    asked = act("mail", "quote", "replied", 1, "Monitoring quote")
    sent = "mail:quote|replied|" + day(1).isoformat() + "|me"
    review = act("chat", "plan", "decided", 1, "Security review", members=5)
    decided = "chat:plan|decided|" + day(1).isoformat() + "|me"

    def lines() -> list[dict[str, Any]]:
        first = {"starts_on": day(1).isoformat()}
        return [
            {
                **first,
                "section": "done",
                "text": "I chose the date of the security review.",
                "evidence": [decided],
            },
            {
                **first,
                "section": "blocked",
                "text": "The monitoring quote is blocked: the supplier hasn't replied.",
                "evidence": ["item:mail:quote"],
                "absent_from": ["mail"],
            },
            # Not declared, so it is checked in every source.
            {
                **first,
                "section": "done",
                "text": "I decided on the review and nobody objected.",
                "evidence": [decided],
            },
        ]

    elsewhere = {
        "starts_on": day(1).isoformat(),
        "section": "done",
        "text": "I asked for the quote and got no reply.",
        "evidence": [sent],
        "absent_from": ["code"],
    }

    await board.morning([review], items=[quote])
    await board.write(*lines())
    assert await board.lines() == [
        ("done", "I chose the date of the security review."),
        ("blocked", "The monitoring quote is blocked: the supplier hasn't replied."),
    ]

    # The source counts more than was read for the last two days: the day the item was seen
    # is not covered, and nobody saw it on an earlier one.
    async def again(
        cfg: dict[str, Any], acts: list[dict[str, Any]], reads: list[dict[str, Any]]
    ) -> Any:
        await board.run(
            ["DELETE FROM w.recaps", "DELETE FROM w.recap_lines", "DELETE FROM w.act_reads"]
        )
        await board.morning(acts, reads, items=[quote])
        return await board.write(*lines())

    partial = [
        read("code"),
        read("chat"),
        read("mail", 40, 3),
        read("mail", 2, 1, rows_read=312, reported=362),
    ]
    await again({}, [review], partial)
    assert [s for s, _ in await board.lines()] == ["done"]

    # Never read completely: the line is not kept.
    await again({}, [review], [read("code"), read("chat"), read("mail", 40, 1, complete=False)])
    assert [s for s, _ in await board.lines()] == ["done"]

    # Naming another source that was read completely does not help: the fact is from mail.
    await board.run(["DELETE FROM w.recaps", "DELETE FROM w.recap_lines"])
    unread = [read("code"), read("chat"), read("mail", 40, 1, complete=False)]
    await board.morning([asked], unread, items=[quote])
    assert (await board.write(elsewhere))["dropped"] == 1


async def test_work_under_the_persons_account_names_nobody_until_a_run_resolves_it(
    boards: Any,
) -> None:
    board = await boards(recap_config())
    change = {
        "source": "code",
        "key": "code:7",
        "system": "code",
        "kind": "pr",
        "title": "Export fix",
        "status": "waiting_review",
        "owner": "me",
        "last_verified_at": at(0, 0),
        "last_activity_at": at(1),
        "url": "https://example.org/7",
    }
    merged = act(
        "code", "7", "finished", 1, "Export fix", url="https://example.org/7", performer="me"
    )
    await board.morning([merged], items=[change])
    # The account is shared, so the source cannot say it was the person.
    assert await board.facts() == {"code:7|finished|unknown": ("unknown", None)}
    first = {"starts_on": day(1).isoformat(), "section": "done"}
    await board.write(
        {**first, "text": "The export fix shipped.", "evidence": ["code:7|finished|unknown"]}
    )

    await board.run(
        "INSERT INTO w.runs (work_id, key, verb, agent, final_state, result_md, finished_at) "
        "VALUES ('work_1', 'code:7', 'implement', 'Ada', 'done', 'Shipped', CAST($at AS TIMESTAMPTZ))",
        at=at(1, 12),
    )
    periods = await board.morning([merged], items=[change])

    assert await board.facts() == {"code:7|finished|agent:Ada": ("agent", "Ada")}
    counted = await board.run(
        "SELECT me, agents, unknown FROM w.recap_counts WHERE period = 'day' AND verb = 'finished' AND starts_on = "
        + f"DATE '{day(1)}'"
    )
    assert counted == [{"me": 0, "agents": 1, "unknown": 0}]
    assert day(1).isoformat() in [p["starts_on"] for p in periods if p["period"] == "day"]
    await board.write(
        {
            **first,
            "text": "My agent Ada shipped the export fix.",
            "evidence": ["code:7|finished|agent:Ada"],
        }
    )
    assert await board.lines() == [("done", "My agent Ada shipped the export fix.")]


async def test_an_agents_own_record_resolves_the_same_object(boards: Any) -> None:
    board = await boards(recap_config(recap={"agents": [{"agent": BROOK}]}))
    record = "INSERT INTO w.agent_acts (\"at\", agent, source, verb, url, title) VALUES (CAST($at AS TIMESTAMPTZ), $agent, 'code', 'finished', 'https://example.org/9', 'Token rotation')"
    with pytest.raises(Exception, match="records only its own acts"):
        await board.run(record, agent(BROOK), at=at(1), agent=ATLAS)
    await board.run(record, agent(BROOK), at=at(1), agent=BROOK)

    await board.morning(
        [act("code", "9", "finished", 1, "Rotate tokens", url="https://example.org/9")]
    )

    assert await board.facts() == {f"code:9|finished|agent:{BROOK}": ("agent", BROOK)}


@pytest.mark.parametrize(
    "text",
    [
        "The supplier failed to respond to the quote.",
        "The quote went out without an answer.",
        "I sent the quote and no reply came.",
        "Dodavatel se k nabídce nevyjádřil.",
        "Nabídka zůstala bez odpovědi.",
    ],
)
async def test_every_way_to_say_no_is_checked_against_the_reads(boards: Any, text: str) -> None:
    board = await boards(recap_config())
    partial = [read("code"), read("chat"), read("mail", 40, 1, complete=False)]
    await board.morning([act("mail", "quote", "replied", 1, "Quote")], partial)
    first = {"starts_on": day(1).isoformat(), "evidence": [f"mail:quote|replied|{day(1)}|me"]}

    result = await board.write(
        {**first, "section": "done", "text": text}, {**first, "section": "today", "text": text}
    )
    assert (result["lines"], result["dropped"]) == (0, 2)
    logged = json.dumps(await board.run("SELECT text FROM w.log WHERE kind = 'gap'"))
    assert "absence" in logged and text[:12] not in logged


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Oprava exportu je nasazená.", True),
        ("Dokončili jsme opravu exportu.", True),
        ("Úplně jsme dokončili opravu exportu.", False),
        ("Před posledním nasazením jsme poslali podklady kolegyním.", True),
        ("Já to opravil v exportu.", False),
        ("Dokončili jsme export se Žanetou.", False),
        ("Opravil jsem export.", False),
        ("Opravil export.", False),
        ("Posílám opravu exportu.", False),
        ("Zítra export dokončím.", False),
    ],
)
async def test_czech_first_person_needs_a_fact_of_the_person(
    boards: Any, text: str, kept: bool
) -> None:
    board = await boards(recap_config(recap={"language": "cs", "agents": [{"agent": BROOK}]}))
    await board.run("""UPDATE w.meta SET value = '["Žaneta"]' WHERE key = 'workers'""")
    await board.morning([act("code", "1", "finished", 1, "Export")])
    first = {"starts_on": day(1).isoformat(), "section": "done"}
    result = await board.write({**first, "text": text, "evidence": ["code:1|finished|unknown"]})
    assert result["lines"] == int(kept)


async def test_an_agent_known_only_to_the_settings_needs_its_own_fact(boards: Any) -> None:
    board = await boards(recap_config(recap={"agents": [{"agent": BROOK}]}))
    await board.morning([act("code", "1", "finished", 1, "Export")])
    first = {"starts_on": day(1).isoformat(), "section": "done"}
    line = {**first, "text": f"{BROOK} shipped the export fix."}
    result = await board.write({**line, "evidence": ["code:1|finished|unknown"]})
    assert result["dropped"] == 1


async def test_a_run_that_did_the_work_elsewhere_counts_once(boards: Any) -> None:
    board = await boards(recap_config())
    ticket = {
        "source": "mail", "key": "mail:ticket", "system": "mail", "kind": "ask", "title": "Fix the export", "status": "waiting_reply",
        "owner": "me", "waiting_on": "support", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    merged = act("code", "8", "finished", 1, "Export fix", url="https://example.org/8")
    await board.morning([merged], items=[ticket])
    await board.run(
        "INSERT INTO w.runs (work_id, key, verb, agent, final_state, result_ref, finished_at) "
        "VALUES ('work_8', 'mail:ticket', 'implement', 'Ada', 'done', 'https://example.org/8', CAST($at AS TIMESTAMPTZ))",
        at=at(1, 12),
    )

    for _ in range(2):
        await board.morning([merged], items=[ticket])
        assert await board.facts() == {"code:8|finished|unknown": ("agent", "Ada")}
    # The source says later itself who it was.
    await board.morning([{**merged, "performer": "agent:Ada"}], items=[ticket])
    assert await board.facts() == {"code:8|finished|agent:Ada": ("agent", "Ada")}


async def test_sweeps_that_overlap_keep_each_others_facts(boards: Any) -> None:
    board = await boards(recap_config())
    started = "INSERT INTO w.sweeps (sweep_id, mode, sources, started_at, finished_at) VALUES ('other', 'full', '[]', now(), now())"
    await board.run(started)
    board.sweep_id = "other"
    await board.insert(
        "act_stage", [act("mail", "b", "finished", 1, "Second")], {"at": "TIMESTAMPTZ"}
    )

    await board.morning([act("mail", "a", "finished", 1, "First")])
    await board.run(ACTS, sweep="other")

    assert set(await board.facts()) == {"mail:a|finished|me", "mail:b|finished|me"}


async def test_private_messages_never_reach_the_ledger(boards: Any) -> None:
    board = await boards(recap_config())
    board.sweep_id = "sw_private"
    for private in (
        act("chat", "pair", "replied", 1, "Secret pair", members=2),
        act("chat", "dm", "replied", 1, "Secret chat", members=5, private=True),
        act("chat", "unknown", "replied", 1, "Secret size"),
        act("mail", "doctor", "scheduled", 1, "Secret event", private=True, response="accepted"),
        act("mail", "two", "replied", 1, "Secret two", members=2),
        act("Secret typo", "x", "replied", 1, "Secret source", members=5),
        {**act("chat", "x", "replied", 1, "Secret null", members=5), "source": None},
    ):
        with pytest.raises(AssertionError, match="act_private") as refused:
            await board.insert("act_stage", [private], {"at": "TIMESTAMPTZ"})
        assert "Secret" not in str(refused.value)
    own = (
        'INSERT INTO w.agent_acts ("at", agent, source, members, verb, object, title) '
        "VALUES (now(), current_actor(), $source, $members, 'replied', 'chat:dm', 'Secret act')"
    )
    for source, members in (("chat", 2), ("chat", None), (None, None), ("typo", 5)):
        with pytest.raises(AssertionError, match="agent_act_private"):
            await board.run(own, source=source, members=members)

    dm = {
        "source": "chat", "key": "chat:dm", "system": "chat", "kind": "ask", "title": "Secret question", "status": "waiting_reply",
        "owner": "me", "waiting_on": "me", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning(
        [
            act("chat", "team", "replied", 1, "Release plan", members=6),
            act("mail", "maybe", "scheduled", 1, "Tentative event", response="tentative"),
            act("mail", "none", "scheduled", 1, "Unanswered event"),
            act("mail", "standup", "scheduled", 1, "Standup", response="accepted"),
        ],
        items=[dm],
    )
    done = "UPDATE w.items SET person_state = 'done', person_at = now() - INTERVAL 1 DAY WHERE id = 'chat:dm'"
    await board.run(done, owner_actor(OWNER))
    await board.run(
        "INSERT INTO w.runs (work_id, key, verb, agent, final_state, result_md, finished_at) VALUES "
        "('w1', 'chat:dm', 'reply', 'Ada', 'done', 'Secret answer', now() - INTERVAL 1 DAY), "
        "('w2', 'chat:gone', 'reply', 'Ada', 'done', 'Secret answer', now() - INTERVAL 1 DAY)"
    )
    await board.morning([])
    with pytest.raises(AssertionError, match="recap_evidence") as refused:
        await board.insert(
            "recap_stage",
            [{"period": "day", "starts_on": day(1).isoformat(), "n": 1, "section": "Secret section", "text": "Secret draft", "evidence": ["item:chat:dm"]}],
            {"starts_on": "DATE", "evidence": "JSON"},
        )  # fmt: skip
    assert "Secret" not in str(refused.value)

    dumped = json.dumps(
        [
            await board.run(f"SELECT * FROM w.{t}")
            for t in ("acts", "act_stage", "agent_acts", "recap_items", "recap_stage")
        ],
        default=str,
    )
    assert "Release plan" in dumped and "Standup" in dumped
    for left_out in ("Secret", "Tentative", "Unanswered"):
        assert left_out not in dumped


async def test_a_late_fact_updates_a_recap_only_while_the_person_has_not_edited_it(
    boards: Any,
) -> None:
    board = await boards(recap_config())
    first = {"starts_on": day(1).isoformat(), "section": "done"}
    one, two = act("mail", "a", "finished", 1, "First"), act("mail", "b", "finished", 1, "Second")
    await board.morning([one])
    await board.write(
        {**first, "text": "I finished the first thing.", "evidence": ["mail:a|finished|me"]}
    )

    same = await board.morning([one])
    assert not [p for p in same if p["period"] == "day"]
    late = await board.morning([one, two])
    assert [p["starts_on"] for p in late if p["period"] == "day"] == [day(1).isoformat()]
    await board.write(
        {
            **first,
            "text": "I finished both things.",
            "evidence": ["mail:a|finished|me", "mail:b|finished|me"],
        }
    )

    edit = f"UPDATE w.recap_lines SET person_text = 'Mine', person_at = now() WHERE starts_on = DATE '{day(1)}' AND period = 'day'"
    with pytest.raises(Exception, match="only the person edits a recap"):
        await board.run(edit)
    await board.run(edit, owner_actor(OWNER))
    after = await board.morning([one, two, act("mail", "c", "finished", 1, "Third")])
    assert not [p for p in after if p["period"] == "day"]
    # A writer that was already at work cannot replace it either.
    await board.run(
        f"INSERT INTO w.recap_seen (sweep_id, period, starts_on, ends_on, digest) VALUES ('{board.sweep_id}', 'day', DATE '{day(1)}', DATE '{day(1)}', 'x')"
    )
    await board.write(
        {**first, "text": "I finished three things.", "evidence": ["mail:c|finished|me"]}
    )
    assert await board.lines() == [("done", "Mine")]


async def test_a_quick_sweep_reads_a_skill_source_at_its_own_cadence(boards: Any) -> None:
    cfg = recap_config() | {"working_hours": ALL_DAY}
    mail, code, chat = cfg["sources"]
    mail["delta_minutes"], code["delta_minutes"], chat["delta_minutes"] = 60, 15, 240
    board = await boards(cfg)
    planned = (ASSETS / "plan.sql").read_text()

    async def due(mode: str = "delta") -> tuple[set[str], int]:
        (row,) = await board.run(planned, mode=mode)
        return {s["id"] for s in json.loads(row["skills"])}, row["full_reads"]

    async def later(minutes: int) -> None:
        shift = f"INTERVAL {minutes} MINUTE"
        await board.run(
            f"UPDATE w.sweeps SET started_at = started_at - {shift}, finished_at = finished_at - {shift}"
        )

    everything = {mail["id"], code["id"], chat["id"]}
    await board.morning([])  # a full sweep reads all of them
    assert await due() == (set(), 0)
    await later(28)
    assert await due() == (set(), 0)
    await later(2)
    assert await due() == ({code["id"]}, 0)  # never more often than every 30 minutes
    await later(30)
    assert await due() == ({mail["id"], code["id"]}, 0)
    await later(600)
    assert await due() == (everything, 0)
    assert await due("full") == (everything, 3)
    # Hours behind, each is read once and then waits its cadence again.
    await board.morning([])
    assert await due() == (set(), 0)


async def test_only_updates_are_read_by_date_in_a_full_or_first_read(boards: Any) -> None:
    cfg = recap_config() | {"working_hours": ALL_DAY}
    cfg["sources"][0]["kinds"] = ["pr", "release"]
    cfg["curation"] = {"update_expire_days": 3}
    board = await boards(cfg)
    planned = (ASSETS / "plan.sql").read_text()

    async def asked(mode: str) -> dict[str, tuple[str, str | None, str | None]]:
        (row,) = await board.run(planned, mode=mode)
        return {
            s["id"]: (s["read"], s["since"], s["updates_since"]) for s in json.loads(row["skills"])
        }

    first = await asked("full")
    assert first["code"][:2] == ("full", None)
    age = datetime.now(UTC) - datetime.fromisoformat(first["code"][2] or "")
    assert timedelta(days=3) <= age < timedelta(days=3, hours=1)
    assert first["mail"][2] is None

    await board.morning([])
    # An hour later a quick read takes updates from the last read, a full one from their limit.
    await board.run(
        "UPDATE w.sweeps SET started_at = started_at - INTERVAL 1 HOUR, finished_at = finished_at - INTERVAL 1 HOUR"
    )
    read, since, updates = (await asked("delta"))["code"]
    assert read == "delta" and since is not None and updates == since
    assert (await asked("full"))["code"][2] != since


async def test_facts_and_recaps_outlive_the_log(boards: Any) -> None:
    board = await boards(recap_config(recap={"history_from": day(95).isoformat()}))
    await board.morning([act("mail", "old", "finished", 90, "Old work")], [read("mail", 95, 1)])
    await board.run(
        [
            "INSERT INTO w.log VALUES (now() - INTERVAL 90 DAY, NULL, current_actor(), 'changed', 'old change')",
            "INSERT INTO w.recaps VALUES ('month', DATE '2020-01-01', DATE '2020-01-31', 'en', 'x', 0, now() - INTERVAL 90 DAY)",
        ]
    )
    for _ in range(2):
        await board.morning([act("mail", "old", "finished", 90, "Old work")])
    assert await board.run("SELECT text FROM w.log WHERE text = 'old change'") == []
    assert await board.facts() == {"mail:old|finished|me": ("me", None)}
    assert (await board.run("SELECT count(*) AS n FROM w.recaps WHERE period = 'month'")) == [
        {"n": 1}
    ]


async def test_a_full_sweep_asks_each_source_for_the_days_it_misses(boards: Any) -> None:
    cfg = recap_config()
    cfg["sources"][1]["activity"] |= {"parts": ["room"], "spaces": ["room"]}
    board = await boards(cfg)
    await board.morning(
        [],
        [
            read("mail", 40, 6),
            read("mail", 4, 1),
            read("chat", 40, 1),
            read("chat", 40, 4, part="room"),
            read("chat", 1, 1, part="room"),
            read("chat", 3, 2, part="room", unreachable=True, reason="latest_only"),
        ],
    )

    planned = (ASSETS / "plan.sql").read_text()
    (full,) = await board.run(planned, mode="full")
    wanted = {s["id"]: s["days"] for s in json.loads(full["skills"])}
    assert wanted == {
        "mail": [[day(5).isoformat(), day(5).isoformat()]],
        "code": [[day(40).isoformat(), day(1).isoformat()]],
        # What a source cannot return is a named gap, not read again.
        "chat": None,
    }
    assert {s["id"]: s["activity_spaces"] for s in json.loads(full["skills"])}["chat"] == ["room"]
    asked = {s["id"]: s["activity"] is not None for s in json.loads(full["skills"])}
    assert asked == {"mail": True, "code": True, "chat": False}
    (quick,) = await board.run(planned, mode="delta")
    assert all(s["activity"] is None for s in json.loads(quick["skills"]))
    gaps = await board.run(
        f"SELECT source, first_missing FROM w.recap_coverage WHERE period = 'day' AND starts_on = DATE '{day(1)}' AND complete_days < days ORDER BY source"
    )
    assert [g["source"] for g in gaps] == ["code"]


def spaces_config() -> dict[str, Any]:
    """The chat source holds chats, found by a search, and one channel."""
    cfg = recap_config()
    cfg["sources"][1]["activity"] |= {
        "parts": ["chats", "Platform"],
        "spaces": ["Platform", "Unlisted"],
    }
    return cfg


async def set_activity(board: Board, source: str, **activity: Any) -> None:
    (row,) = await board.run("SELECT value FROM w.meta WHERE key = 'sources'")
    sources = json.loads(row["value"])
    next(s for s in sources if s["id"] == source)["activity"] |= activity
    await board.run("UPDATE w.meta SET value = $v WHERE key = 'sources'", v=json.dumps(sources))


async def test_a_channel_counts_however_few_people_are_in_it(boards: Any) -> None:
    board = await boards(spaces_config())
    acts = [
        act("chat", "small", "replied", 1, "Release plan", space="Platform"),
        act("chat", "pair", "decided", 1, "Rollout date", space="Platform", members=2),
        act("mail", "one", "replied", 1, "Offer"),
        act("mail", "sync", "scheduled", 1, "Short sync", members=2, response="accepted"),
    ]
    await board.morning(acts)
    own = 'INSERT INTO w.agent_acts ("at", agent, source, space, verb, object, title) '
    values = "VALUES (CAST($at AS TIMESTAMPTZ), current_actor(), 'chat', 'Platform', 'replied', 'chat:own', 'Agent answer')"
    await board.run(own + values, at=at(1))
    # The next sweeps keep them, with nothing reported again.
    for _ in range(2):
        await board.morning([])
        kept = await board.run("SELECT object, space FROM w.acts ORDER BY object")
        assert [(k["object"], k["space"]) for k in kept] == [
            ("chat:own", "Platform"),
            ("chat:pair", "Platform"),
            ("chat:small", "Platform"),
            ("mail:one", None),
            ("mail:sync", None),
        ]
    line = {
        "starts_on": day(1).isoformat(),
        "section": "done",
        "text": "I answered on the release plan.",
    }
    result = await board.write({**line, "evidence": [f"chat:small|replied|{day(1)}|me"]})
    assert result["lines"] == 1


async def test_what_only_claims_to_be_a_channel_is_a_chat(boards: Any) -> None:
    board = await boards(spaces_config())
    await board.morning([])
    refused_rows = [
        {"space": None},
        {"space": ""},
        {"space": "channel"},
        {"space": "platform"},
        # A part, but the search that also returns one-to-one chats.
        {"space": "chats"},
        # Named as a space without being read as a part.
        {"space": "Unlisted"},
        {"space": "chats", "members": 2},
        {"space": "Platform", "private": True},
        # The channel of another source.
        {"space": "Platform", "source": "mail", "members": 2},
        {"space": "Platform", "source": "mail"},
        # Two people in a source with chats, called an event.
        {"verb": "scheduled", "response": "accepted", "members": 2},
        {"verb": "scheduled", "response": "accepted", "space": "chats"},
    ]
    for more in refused_rows:
        row = {**act("chat", "dm", "replied", 1, "Secret"), **more}
        with pytest.raises(AssertionError, match="act_private") as refused:
            await board.insert("act_stage", [row], {"at": "TIMESTAMPTZ"})
        assert "Secret" not in str(refused.value)
    own = (
        'INSERT INTO w.agent_acts ("at", agent, source, space, members, verb, object, title) '
        "VALUES (now(), current_actor(), $source, $space, $members, 'replied', 'chat:dm', 'Secret')"
    )
    for source, space, members in (
        ("chat", None, None),
        ("chat", "chats", None),
        ("chat", "Unlisted", None),
        ("chat", "platform", 2),
        ("mail", "Platform", 2),
        ("mail", "Platform", None),
        (None, "Platform", None),
    ):
        with pytest.raises(AssertionError, match="agent_act_private") as refused:
            await board.run(own, source=source, space=space, members=members)
        assert "Secret" not in str(refused.value)


async def test_a_channel_act_about_another_sources_chat_is_refused(boards: Any) -> None:
    cfg = spaces_config()
    rooms = json.loads(json.dumps(cfg["sources"][1]))
    rooms |= {"id": "rooms", "label": "Rooms", "system": "rooms", "key_prefix": "rooms:"}
    cfg["sources"].append(rooms)
    board = await boards(cfg)
    dm = {
        "source": "chat", "key": "chat:dm", "system": "chat", "kind": "ask", "title": "Secret", "status": "waiting_reply",
        "owner": "me", "waiting_on": "x", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning([], items=[dm])
    own = (
        'INSERT INTO w.agent_acts ("at", agent, source, space, verb, object, title) '
        "VALUES (now(), current_actor(), 'rooms', 'Platform', 'replied', $object, 'Secret')"
    )
    await board.run(own, object="rooms:1")
    with pytest.raises(AssertionError, match="agent_act_private"):
        await board.run(own, object="chat:dm")
    staged = {**act("rooms", "1", "replied", 1, "Secret", space="Platform"), "object": "chat:dm"}
    with pytest.raises(AssertionError, match="act_private"):
        await board.insert("act_stage", [staged], {"at": "TIMESTAMPTZ"})


async def test_a_fact_told_again_from_another_sources_channel_stays_as_it_is(boards: Any) -> None:
    cfg = spaces_config()
    rooms = json.loads(json.dumps(cfg["sources"][1]))
    rooms |= {"id": "rooms", "label": "Rooms", "system": "rooms", "key_prefix": "rooms:"}
    cfg["sources"].append(rooms)
    board = await boards(cfg)
    await board.morning([act("chat", "team", "replied", 1, "Plan", members=6)])
    query = "SELECT source, members, space, recorded_at FROM w.acts"
    first = await board.run(query)
    again = {
        **act("rooms", "x", "replied", 1, "Plan", space="Platform", members=2),
        "object": "chat:team",
    }
    await board.morning([again])
    await board.morning([])
    assert await board.run(query) == first


async def test_a_dropped_channel_keeps_an_agents_record_no_sweep_has_seen(boards: Any) -> None:
    board = await boards(spaces_config())
    await board.run(
        'INSERT INTO w.agent_acts ("at", agent, source, space, verb, object, title) '
        "VALUES (CAST($at AS TIMESTAMPTZ), current_actor(), 'chat', 'Platform', 'replied', 'chat:own', 'Answer')",
        at=at(1),
    )
    await set_activity(board, "chat", parts=["chats"], spaces=[])
    for _ in range(2):
        await board.morning([])
        assert await board.run("SELECT object FROM w.acts") == [{"object": "chat:own"}]


async def test_a_name_that_was_no_channel_leaves_nothing_in_a_source_without_chats(
    boards: Any,
) -> None:
    cfg = recap_config()
    cfg["sources"][2]["activity"] |= {"parts": ["Room"], "spaces": ["Room"]}
    board = await boards(cfg)
    await board.morning(
        [
            act("mail", "two", "replied", 1, "Secret", space="Room", members=2),
            act("mail", "one", "replied", 1, "Offer"),
        ]
    )
    await set_activity(board, "mail", parts=["Room"], spaces=[])
    await board.morning([])
    assert await board.run("SELECT object FROM w.acts") == [{"object": "mail:one"}]


@pytest.mark.parametrize(("parts", "kept"), [(["chats", "Platform"], False), (["chats"], True)])
async def test_a_name_that_was_no_channel_takes_its_facts_and_a_dropped_channel_does_not(
    boards: Any, parts: list[str], kept: bool
) -> None:
    board = await boards(spaces_config())
    await board.morning([act("chat", "a", "replied", 1, "Plan", space="Platform")])
    await set_activity(board, "chat", parts=parts, spaces=[])
    await board.morning([], [read("code"), read("chat"), read("mail")])
    assert bool(await board.facts()) is kept


async def test_a_source_that_does_not_say_it_has_no_chats_stays_out(boards: Any) -> None:
    cfg = recap_config()
    del cfg["sources"][2]["conversations"]
    board = await boards(cfg)
    # What an earlier release recorded before the rule, and the recap that told it.
    await board.run(
        [
            'INSERT INTO w.acts (key, "at", day, who, verb, object, title, source, recorded_at) VALUES '
            f"('mail:dm|finished|me', now(), DATE '{day(1)}', 'me', 'finished', 'mail:dm', 'Secret', 'mail', now())",
            f"INSERT INTO w.recaps VALUES ('day', DATE '{day(1)}', DATE '{day(1)}', 'en', 'x', 0, now())",
            "INSERT INTO w.recap_lines (period, starts_on, n, section, text, agents, evidence) VALUES "
            f"('day', DATE '{day(1)}', 1, 'done', 'Secret', '[]', '[{{\"key\": \"mail:dm|finished|me\"}}]')",
        ]
    )
    await board.morning([act("code", "1", "finished", 1, "Export")])
    assert await board.facts() == {"code:1|finished|unknown": ("unknown", None)}
    assert await board.lines() == []
    with pytest.raises(AssertionError, match="act_private"):
        await board.insert(
            "act_stage", [act("mail", "a", "replied", 1, "A")], {"at": "TIMESTAMPTZ"}
        )


async def test_an_edited_recap_keeps_the_persons_words_but_not_a_removed_fact(boards: Any) -> None:
    cfg = recap_config()
    del cfg["sources"][2]["conversations"]
    board = await boards(cfg)
    fact = json.dumps([{"key": "mail:dm|finished|me", "title": "Secret"}])
    line = f"INSERT INTO w.recap_lines (period, starts_on, n, section, text, agents, evidence) VALUES ('day', DATE '{day(1)}', "
    await board.run(
        [
            'INSERT INTO w.acts (key, "at", day, who, verb, object, title, source, recorded_at) VALUES '
            f"('mail:dm|finished|me', now(), DATE '{day(1)}', 'me', 'finished', 'mail:dm', 'Secret', 'mail', now())",
            f"INSERT INTO w.recaps VALUES ('day', DATE '{day(1)}', DATE '{day(1)}', 'en', 'x', 0, now())",
            line + f"1, 'done', 'Secret one', '[]', '{fact}')",
            line + f"2, 'done', 'Secret two', '[]', '{fact}')",
        ]
    )
    edit = "UPDATE w.recap_lines SET person_text = 'My own words', person_at = now() WHERE n = 1"
    await board.run(edit, owner_actor(OWNER))
    await board.morning([])
    assert await board.lines() == [("done", "My own words")]
    kept = [await board.run(f"SELECT * FROM w.{t}") for t in ("acts", "recap_lines")]
    assert "Secret" not in json.dumps(kept, default=str)


async def test_a_fact_read_again_with_its_members_stays(boards: Any) -> None:
    board = await boards(recap_config())
    await board.run(
        'INSERT INTO w.acts (key, "at", day, who, verb, object, title, source, recorded_at) VALUES '
        f"('chat:team|decided|{day(1)}|me', now(), DATE '{day(1)}', 'me', 'decided', 'chat:team', 'Plan', 'chat', now())"
    )
    await board.morning([act("chat", "team", "decided", 1, "Plan", members=5)])
    assert list(await board.facts()) == [f"chat:team|decided|{day(1)}|me"]


async def test_an_absence_is_checked_over_the_days_its_writer_was_given(boards: Any) -> None:
    board = await boards(recap_config())
    quote = act("mail", "quote", "replied", 2, "Quote")
    reads = [read("code"), read("chat"), read("mail", 40, 2), read("mail", 1, 1, complete=False)]
    item = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(2),
    }  # fmt: skip
    await board.morning([quote], reads, items=[item])
    seen = f"UPDATE w.recap_seen SET ends_on = DATE '{day(1)}' WHERE period = 'day' AND starts_on = DATE '{day(2)}'"
    await board.run(seen)
    await board.run(
        'INSERT INTO w.acts (key, "at", day, who, verb, object, title, source, recorded_at) VALUES '
        f"('code:late|finished|unknown', now(), DATE '{day(1)}', 'unknown', 'finished', 'code:late', 'Late', 'code', now())"
    )
    await board.write(
        {
            "starts_on": day(2).isoformat(),
            "section": "open",
            "text": "I sent the quote; no reply came.",
            "evidence": [f"mail:quote|replied|{day(2)}|me", "item:mail:quote"],
            "absent_from": ["mail"],
        }
    )
    assert "open" not in [section for section, _ in await board.lines()]


async def test_only_the_open_item_shows_that_something_did_not_happen(boards: Any) -> None:
    cfg = recap_config()
    del cfg["sources"][2]["activity"]
    board = await boards(cfg)
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning(
        [act("code", "1", "finished", 1, "Export")], [read("code"), read("chat")], items=[ask]
    )
    first = {"starts_on": day(1).isoformat(), "absent_from": ["mail"]}
    fact, text = "code:1|finished|unknown", "No reply to the quote arrived."
    result = await board.write(
        {**first, "section": "done", "text": text, "evidence": [fact]},
        {**first, "section": "open", "text": text, "evidence": [fact]},
        {**first, "section": "open", "text": text, "evidence": ["item:mail:quote"]},
    )
    assert (result["lines"], result["dropped"]) == (1, 2)


async def test_an_item_is_known_up_to_when_it_was_verified_by_a_sweep_that_saw_it(
    boards: Any,
) -> None:
    cfg = recap_config()
    cfg["sources"][2]["retire_unseen"] = False
    board = await boards(cfg)
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(3), "last_activity_at": at(4),
    }  # fmt: skip
    await board.morning([act("code", "1", "finished", 1, "Export")], items=[ask])
    first = {"starts_on": day(1).isoformat(), "section": "blocked", "absent_from": ["mail"]}
    text = "The quote is still waiting for a reply."
    await board.write({**first, "text": text, "evidence": ["item:mail:quote"]})
    seen = day(3)
    assert await board.lines() == [("blocked", f"{text} (as of {seen.day} {seen:%B})")]

    # A complete read that did not see it again proves nothing about it.
    await board.run(["DELETE FROM w.recaps", "DELETE FROM w.recap_lines"])
    await board.morning([])
    assert (await board.write({**first, "text": text, "evidence": ["item:mail:quote"]}))[
        "lines"
    ] == 0


async def test_items_seen_on_different_days_share_no_day_to_state(boards: Any) -> None:
    cfg = recap_config()
    cfg["sources"][2]["retire_unseen"] = False
    board = await boards(cfg)
    first_ask = {
        "source": "mail", "key": "mail:one", "system": "mail", "kind": "ask", "title": "One", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(3), "last_activity_at": at(4),
    }  # fmt: skip
    new_ask = {**first_ask, "key": "mail:two", "title": "Two", "last_verified_at": at(0, 0)}
    await board.morning([act("code", "1", "finished", 1, "Export")], items=[first_ask, new_ask])
    line = {
        "starts_on": day(1).isoformat(),
        "section": "open",
        "text": "Both still wait for a reply.",
    }
    result = await board.write({**line, "evidence": ["item:mail:one", "item:mail:two"]})
    assert (result["lines"], result["dropped"]) == (0, 1)


async def test_a_past_period_ends_with_its_last_day(boards: Any) -> None:
    """What changed later belongs in the later recap; what did not is dated by the end."""
    board = await boards(recap_config(recap={"history_from": day(65).isoformat()}))
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    ended = day(0).replace(day=1) - timedelta(days=1)
    month = ended.replace(day=1)
    back = (day(0) - month).days
    still = {**ask, "key": "mail:old", "title": "Old", "last_activity_at": at(back)}
    await board.morning(
        [act("code", "1", "finished", back, "Export")],
        [read("code", back), read("chat", back), read("mail", back)],
        items=[ask, still],
    )
    text = "The old quote is still waiting for a reply."
    line = {"period": "month", "starts_on": month.isoformat(), "section": "carried"}
    await board.write(
        {**line, "text": "The new quote is with the supplier.", "evidence": ["item:mail:quote"]},
        {**line, "text": text, "evidence": ["item:mail:old"]},
    )
    # On the first days of a month its last one has only just ended.
    if ended < day(1):
        kept = [("carried", f"{text} (as of {ended.day} {ended:%B})")]
        assert await board.lines("month") == kept


async def test_a_cause_that_was_found_is_not_a_fix(boards: Any) -> None:
    board = await boards(recap_config())
    change = {
        "source": "code", "key": "code:7", "system": "code", "kind": "pr", "title": "Clean up faster", "status": "waiting_review",
        "owner": "me", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning(
        [
            act("mail", "disk", "progressed", 1, "Disk alert", line="Found the cause: logs filled the disk."),
            act("mail", "leak", "finished", 1, "Leak", line="Found the cause; the fix is waiting for review."),
            act("mail", "queue", "finished", 1, "Queue", line="The cause was found, but it is not fixed yet."),
            act("mail", "cache", "finished", 1, "Cache", line="The issue is still unresolved."),
            act("mail", "sync", "finished", 1, "Sync resolved", line="The cause was found; the issue still needs fixing."),
            act("mail", "patch", "finished", 1, "Patch"),
            act("mail", "login", "finished", 1, "Login error"),
        ],
        items=[change],
    )  # fmt: skip
    disk, leak, login = (
        f"mail:disk|progressed|{day(1)}|me",
        "mail:leak|finished|me",
        "mail:login|finished|me",
    )
    first = {"starts_on": day(1).isoformat(), "section": "done"}
    waits = "We found the cause of the disk alert, and the fix is waiting for review."
    reviewed = "We found the cause, but the patch is still being reviewed."
    cited = [disk, "item:code:7"]
    result = await board.write(
        {**first, "text": "We fixed the disk alert.", "evidence": [disk]},
        {**first, "text": "The leak is resolved.", "evidence": [leak]},
        {**first, "text": "The disk alert has been fixed.", "evidence": [disk]},
        {**first, "text": "We fixed the queue.", "evidence": ["mail:queue|finished|me"]},
        {**first, "text": "We resolved the cache issue.", "evidence": ["mail:cache|finished|me"]},
        {**first, "text": "We fixed the sync.", "evidence": ["mail:sync|finished|me"]},
        {**first, "text": "The patch was reviewed and merged.", "evidence": ["mail:patch|finished|me"]},
        {**first, "section": "today", "text": "The disk alert is fixed. I'll deploy.", "evidence": [disk]},
        {**first, "text": "We found the cause; the fix is ready.", "evidence": [disk]},
        {**first, "text": waits, "evidence": [disk]},
        {**first, "text": "We found the cause of the disk alert.", "evidence": [disk, "item:code:7"]},
        {**first, "text": waits, "evidence": cited, "absent_from": ["code"]},
        {**first, "text": reviewed, "evidence": cited, "absent_from": ["code"]},
        {**first, "text": "We found the cause of the disk alert.", "evidence": [disk]},
        {**first, "text": "I fixed the login error.", "evidence": [login]},
    )  # fmt: skip
    assert result["dropped"] == 10
    assert [text for _, text in await board.lines()] == [
        "The patch was reviewed and merged.",
        waits,
        reviewed,
        "We found the cause of the disk alert.",
        "I fixed the login error.",
    ]


async def test_added_work_and_a_removed_source_support_an_open_line(boards: Any) -> None:
    board = await boards(recap_config())
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(4),
    }  # fmt: skip
    await board.morning([], items=[ask])
    await add_work(
        board.env, board.ledger, {"item.create": ("board", {"title": "Call back", "kind": "ask"})}
    )
    settings = await board.run(
        "SELECT key, value FROM w.meta WHERE key IN ('authorize', 'targets')"
    )
    apply = json.loads((ASSETS / "apply.json").read_text())
    await board.run(apply, **{r["key"]: r["value"] for r in settings})
    (added,) = await board.run("SELECT id FROM w.items WHERE title = 'Call back'")
    await board.run(
        "UPDATE w.meta SET value = (SELECT to_json(list(s)) FROM (SELECT unnest(from_json(value, '[\"json\"]')) AS s) "
        "WHERE s->>'id' <> 'mail') WHERE key = 'sources'"
    )
    await board.run(
        "UPDATE w.links SET last_verified_at = now() - INTERVAL 3 DAY WHERE source = 'mail'"
    )
    await board.morning([act("code", "1", "finished", 1, "Export")], [read("code"), read("chat")])
    first = {"starts_on": day(1).isoformat()}
    call, quote = f"item:{added['id']}", "item:mail:quote"
    result = await board.write(
        {**first, "section": "open", "text": "The call back is still open.", "evidence": [call], "absent_from": ["board"]},
        {**first, "section": "today", "text": "I'll call back.", "evidence": [call]},
        {**first, "section": "open", "text": "The quote still waits for a reply.", "evidence": [quote], "absent_from": ["mail"]},
    )  # fmt: skip
    assert result["dropped"] == 0
    seen = (datetime.now(ZONE) - timedelta(days=3)).date()
    assert await board.lines() == [
        ("open", "The call back is still open."),
        ("today", "I'll call back."),
        ("open", f"The quote still waits for a reply. (as of {seen.day} {seen:%B})"),
    ]
    # The next sweep keeps them: neither rests on a chat.
    await board.morning([], [read("code"), read("chat")])
    assert len(await board.lines()) == 3


@pytest.mark.parametrize(("partial", "kept"), [(None, 1), (4, 0), (2, 0), (3, 0)])
async def test_the_day_an_item_was_seen_is_covered_outside_the_period_too(
    boards: Any, partial: int | None, kept: int
) -> None:
    """The period is three days ago; the item was seen four or two days ago."""
    cfg = recap_config()
    cfg["sources"][2]["retire_unseen"] = False
    board = await boards(cfg)
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(4 if partial in (3, 4) else 2), "last_activity_at": at(5),
    }  # fmt: skip
    mail = [read("mail")]
    if partial:
        mail = [
            read("mail", 40, partial + 1),
            read("mail", partial, partial, complete=False),
            read("mail", partial - 1, 1),
        ]
    acts = [act("code", str(n), "finished", n, "Export") for n in (1, 2, 3)]
    await board.morning(acts, [read("code"), read("chat"), *mail], items=[ask])
    line = {"starts_on": day(3).isoformat(), "section": "open", "text": "The quote still waits."}
    assert (await board.write({**line, "evidence": ["item:mail:quote"]}))["lines"] == kept


async def test_free_text_about_a_read_and_a_decision_without_a_source_are_refused(
    boards: Any,
) -> None:
    board = await boards(recap_config())
    board.sweep_id = "sw_reads"
    dates = {"from_day": "DATE", "to_day": "DATE"}
    for bad in ({"reason": "Secret talk"}, {"part": "Secret room"}, {"source": "Secret"}):
        with pytest.raises(AssertionError, match="act_read_invalid") as refused:
            await board.insert("act_stage_reads", [{**read("chat"), **bad}], dates)
        assert "Secret" not in str(refused.value)
    with pytest.raises(AssertionError, match="agent_act_private"):
        await board.run(
            'INSERT INTO w.agent_acts ("at", agent, verb, object, title) '
            "VALUES (now(), current_actor(), 'decided', 'dm:1', 'Secret')"
        )


async def test_a_one_letter_agent_needs_its_own_fact(boards: Any) -> None:
    board = await boards(recap_config(recap={"agents": [{"agent": BROOK}]}))
    await board.morning([act("code", "1", "finished", 1, "Export")])
    await board.run("UPDATE w.meta SET value = '[\"Q\"]' WHERE key = 'workers'")
    line = {
        "starts_on": day(1).isoformat(),
        "section": "done",
        "evidence": ["code:1|finished|unknown"],
    }
    result = await board.write(
        {**line, "text": "Q shipped the export."}, {**line, "text": "The export shipped."}
    )
    assert (result["lines"], result["dropped"]) == (1, 1)


async def test_an_accepted_event_of_a_source_with_chats_stays(boards: Any) -> None:
    board = await boards(recap_config())
    webinar = act("chat", "webinar", "scheduled", 1, "Webinar", response="accepted")
    for _ in range(2):
        await board.morning([webinar])
        assert list(await board.facts()) == [f"chat:webinar|scheduled|{day(1)}|me"]


async def test_what_was_seen_today_needs_this_sweeps_own_read(boards: Any) -> None:
    board = await boards(recap_config())
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    export = act("code", "1", "finished", 1, "Export")
    await board.morning([export], items=[ask])
    await board.morning([export])
    # The second sweep read only the code.
    await board.run(
        f"UPDATE w.sweeps SET coverage = '[\"code\"]' WHERE sweep_id = '{board.sweep_id}'"
    )
    await board.run(
        "UPDATE w.links SET missing_since = NULL, state = 'waiting_reply', last_seen_at = now()"
    )
    await board.run(OPEN, sweep=board.sweep_id)
    line = {"starts_on": day(1).isoformat(), "section": "open", "text": "The quote still waits."}
    assert (await board.write({**line, "evidence": ["item:mail:quote"]}))["lines"] == 0


async def test_clearing_an_old_fact_spares_the_same_work_told_with_its_size(boards: Any) -> None:
    board = await boards(recap_config())
    add = 'INSERT INTO w.acts (key, "at", day, who, verb, object, title, source, members, recorded_at) VALUES '
    await board.run(
        [
            add
            + f"('chat:t|finished|me', now(), DATE '{day(3)}', 'me', 'finished', 'chat:t', 'T', 'chat', NULL, now())",
            add
            + f"('chat:t|finished|unknown', now(), DATE '{day(2)}', 'unknown', 'finished', 'chat:t', 'T', 'chat', 6, now())",
        ]
    )
    await board.morning([])
    assert list(await board.facts()) == ["chat:t|finished|unknown"]


async def test_an_item_that_changed_while_the_recap_was_written_supports_nothing(
    boards: Any,
) -> None:
    board = await boards(recap_config())
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    export = act("code", "1", "finished", 1, "Export")
    line = {"starts_on": day(1).isoformat(), "section": "open", "text": "The quote still waits."}
    line |= {"evidence": ["item:mail:quote"]}
    await board.morning([export], items=[ask])
    await board.run("UPDATE w.links SET waiting_on = 'someone' WHERE key = 'mail:quote'")
    assert (await board.write(line))["lines"] == 0
    await board.run("UPDATE w.links SET waiting_on = 'supplier' WHERE key = 'mail:quote'")
    # Given to the writer as it is, the same item supports the line.
    await board.run(["DELETE FROM w.recaps", "DELETE FROM w.recap_lines"])
    await board.morning([export], items=[ask])
    assert (await board.write(line))["lines"] == 1


async def test_an_old_fact_read_again_keeps_nothing_of_its_old_words(boards: Any) -> None:
    board = await boards(recap_config())
    key = f"chat:team|decided|{day(1)}|me"
    await board.run(
        'INSERT INTO w.acts (key, "at", day, who, verb, object, title, line, url, source, recorded_at) VALUES '
        f"('{key}', now(), DATE '{day(1)}', 'me', 'decided', 'chat:team', 'Plan', 'Secret', 'https://example.org/secret', 'chat', now())"
    )
    await board.morning([act("chat", "team", "decided", 1, "Plan", members=5)])
    assert await board.run("SELECT key, line, url FROM w.acts") == [
        {"key": key, "line": None, "url": None}
    ]


async def test_a_stale_or_empty_draft_leaves_the_recap_as_it_is(boards: Any) -> None:
    board = await boards(recap_config())
    export = act("code", "1", "finished", 1, "Export")
    line = {"starts_on": day(1).isoformat(), "section": "done"}
    line |= {"text": "The export shipped.", "evidence": ["code:1|finished|unknown"]}
    await board.morning([export])
    older = board.sweep_id
    await board.morning([export])
    await board.write(line)

    board.sweep_id = older
    await board.write({**line, "text": "The export went out."})
    assert await board.lines() == [("done", "The export shipped.")]

    # A new fact makes it due again; a draft whose only line is refused does not settle it.
    more = act("code", "2", "finished", 1, "Import")
    for _ in range(2):
        periods = await board.morning([export, more])
        assert day(1).isoformat() in [p["starts_on"] for p in periods if p["period"] == "day"]
        result = await board.write({**line, "text": "I shipped the export."})
        assert (result["written"], result["dropped"]) == (0, 1)
        assert await board.lines() == [("done", "The export shipped.")]


@pytest.mark.parametrize("linked", [True, False])
async def test_an_old_line_that_rests_on_a_chat_item_goes(boards: Any, linked: bool) -> None:
    board = await boards(recap_config())
    dm = {
        "source": "chat", "key": "chat:dm", "system": "chat", "kind": "ask", "title": "Secret", "status": "waiting_reply",
        "owner": "me", "waiting_on": "x", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning([], items=[dm] if linked else [])
    evidence = json.dumps([{"key": "item:chat:dm", "title": "Secret"}])
    await board.run(
        [
            f"INSERT INTO w.recaps VALUES ('day', DATE '{day(1)}', DATE '{day(1)}', 'en', 'x', 0, now())",
            "INSERT INTO w.recap_lines (period, starts_on, n, section, text, agents, evidence) VALUES "
            f"('day', DATE '{day(1)}', 1, 'open', 'Secret', '[]', '{evidence}')",
        ]
    )
    await board.morning([], items=[dm] if linked else [])
    assert "Secret" not in json.dumps(await board.run("SELECT * FROM w.recap_lines"), default=str)


async def test_a_source_that_turns_out_to_hold_chats_takes_only_its_own_lines(boards: Any) -> None:
    board = await boards(recap_config())
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning([act("code", "1", "finished", 1, "Export")], items=[ask])
    first = {"starts_on": day(1).isoformat()}
    quote = {
        **first,
        "section": "open",
        "text": "The quote still waits.",
        "evidence": ["item:mail:quote"],
    }
    export = {
        **first,
        "section": "done",
        "text": "The export shipped.",
        "evidence": ["code:1|finished|unknown"],
    }
    assert (await board.write(export, quote))["lines"] == 2
    sources = json.loads(
        (await board.run("SELECT value FROM w.meta WHERE key = 'sources'"))[0]["value"]
    )
    next(s for s in sources if s["id"] == "mail")["conversations"] = True
    await board.run("UPDATE w.meta SET value = $v WHERE key = 'sources'", v=json.dumps(sources))
    await board.morning([])
    assert await board.lines() == [("done", "The export shipped.")]


async def test_a_draft_may_cite_only_what_its_writer_was_given_and_may_still_use(
    boards: Any,
) -> None:
    board = await boards(recap_config())
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning([act("code", "1", "finished", 1, "Export")], items=[ask])
    draft = (
        "INSERT INTO w.recap_stage (sweep_id, period, starts_on, n, section, text, evidence) "
        f"VALUES ($sweep, 'day', DATE '{day(1)}', 1, 'open', 'Secret', json_array($key))"
    )
    fact, item = "code:1|finished|unknown", "item:mail:quote"
    for key in (fact, item):
        await board.run(draft, sweep=board.sweep_id, key=key)
    sources = json.loads(
        (await board.run("SELECT value FROM w.meta WHERE key = 'sources'"))[0]["value"]
    )
    next(s for s in sources if s["id"] == "mail")["conversations"] = True
    await board.run("UPDATE w.meta SET value = $v WHERE key = 'sources'", v=json.dumps(sources))
    for sweep, key in ((board.sweep_id, item), (None, fact), ("other", fact)):
        with pytest.raises(AssertionError, match="recap_evidence") as refused:
            await board.run(draft, sweep=sweep, key=key)
        assert "Secret" not in str(refused.value)


async def test_a_negative_line_shows_its_day_once_that_day_is_past(boards: Any) -> None:
    board = await boards(recap_config())
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning([act("code", "1", "finished", 1, "Export")], items=[ask])
    text = "The quote still waits."
    line = {"starts_on": day(1).isoformat(), "section": "open", "text": text}
    await board.write({**line, "evidence": ["item:mail:quote"]})
    assert await board.lines() == [("open", text)]
    # The same line read a day later.
    await board.run("UPDATE w.recap_lines SET as_of = as_of - 1")
    seen = day(1)
    assert await board.lines() == [("open", f"{text} (as of {seen.day} {seen:%B})")]


async def test_a_plan_rests_on_no_fact_without_a_performer(boards: Any) -> None:
    board = await boards(recap_config())
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    mine = act("mail", "draft", "progressed", 1, "Draft")
    await board.morning([act("code", "1", "finished", 1, "Export"), mine], items=[ask])
    line = {
        "starts_on": day(1).isoformat(),
        "section": "today",
        "text": "I'll ask about the quote.",
    }
    result = await board.write(
        {**line, "evidence": ["item:mail:quote"]},
        {**line, "evidence": ["item:mail:quote", f"mail:draft|progressed|{day(1)}|me"]},
        {**line, "evidence": ["item:mail:quote", "code:1|finished|unknown"]},
    )
    assert (result["lines"], result["dropped"]) == (2, 1)


async def test_an_older_version_in_a_complete_read_confirms_nothing(boards: Any) -> None:
    board = await boards(recap_config())
    kept = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    export = act("code", "1", "finished", 1, "Export")
    await board.morning([export], items=[kept])
    await board.morning([export], items=[{**kept, "status": "answered", "last_verified_at": at(2)}])
    states = await board.run("SELECT state FROM w.links WHERE key = 'mail:quote'")
    assert states == [{"state": "waiting_reply"}]
    line = {"starts_on": day(1).isoformat(), "section": "open", "text": "The quote still waits."}
    assert (await board.write({**line, "evidence": ["item:mail:quote"]}))["lines"] == 0


async def test_a_later_change_does_not_borrow_the_sweeps_confirmation(boards: Any) -> None:
    board = await boards(recap_config())
    ask = {
        "source": "mail", "key": "mail:quote", "system": "mail", "kind": "ask", "title": "Quote", "status": "waiting_reply",
        "owner": "me", "waiting_on": "supplier", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning([act("code", "1", "finished", 1, "Export")], items=[ask])
    # A refresh of the one item changes it before the writer is called.
    await board.run(
        "UPDATE w.links SET waiting_on = 'reviewer', last_seen_at = now() WHERE key = 'mail:quote'"
    )
    await board.run(OPEN, sweep=board.sweep_id)
    line = {"starts_on": day(1).isoformat(), "section": "open", "text": "The quote still waits."}
    assert (await board.write({**line, "evidence": ["item:mail:quote"]}))["lines"] == 0


async def test_a_ticket_that_links_a_chat_tells_only_what_its_own_source_says(boards: Any) -> None:
    board = await boards(recap_config())
    ticket = {
        "source": "code", "key": "code:3", "system": "code", "kind": "pr", "title": "Ticket", "status": "waiting_review",
        "owner": "me", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    merged = {
        **ticket, "key": "code:4", "title": "Merged", "status": "merged", "last_actor": "me", "last_comment": "Secret comment",
    }  # fmt: skip
    opened = {**merged, "status": "waiting_review"}
    await board.morning([act("mail", "x", "finished", 1, "X")], items=[ticket, opened])
    await board.morning([], items=[ticket, merged])
    assert "code:4|finished|unknown" in await board.facts()
    await board.run(
        [
            "UPDATE w.items SET title = 'Secret title' WHERE id = 'code:3'",
            "INSERT INTO w.curation (item_id, verdict, reason, why, next_step, rank, top, fingerprint, sweep_id, curated_at) "
            "VALUES ('code:3', 'actionable', 'asked_me', 'Secret why', 'Secret step', 1, 1, 'f', 's', now())",
            "INSERT INTO w.runs (work_id, key, verb, agent, final_state, result_md, finished_at) "
            "VALUES ('w3', 'code:3', 'implement', 'Ada', 'done', 'Secret result', now() - INTERVAL 1 DAY)",
        ]
    )
    await board.run(refreshing(["SELECT 1"]))
    # The run's result may tell what was said in the chat its item links.
    dm = {
        **ticket,
        "source": "chat",
        "key": "chat:dm",
        "system": "chat",
        "kind": "ask",
        "title": "Secret",
        "status": "waiting_reply",
    }
    await board.morning([], items=[ticket, dm])
    await board.run("UPDATE w.links SET item_id = 'code:3' WHERE key = 'chat:dm'")
    await board.morning([], items=[ticket, dm])
    first = {"starts_on": day(1).isoformat(), "section": "open"}
    line = {**first, "text": "The ticket is in review.", "evidence": ["item:code:3"]}
    assert (await board.write(line))["lines"] == 1
    tables = ("acts", "recap_items", "recap_facts", "recap_lines")
    told = json.dumps([await board.run(f"SELECT * FROM w.{t}") for t in tables], default=str)
    assert "Ticket" in told and "Secret" not in told


async def test_clearing_a_refused_record_keeps_its_twin(boards: Any) -> None:
    board = await boards(recap_config())
    # As an earlier release let them in: the guard judges only new rows.
    add = 'INSERT INTO w.agent_acts ("at", agent, source, members, verb, object, title, recorded_at) VALUES '
    when = f"CAST('{at(1)}' AS TIMESTAMPTZ), 'Ada'"
    await board.run(
        add + f"({when}, NULL, NULL, 'replied', 'chat:dm', 'Status', now() - INTERVAL 1 DAY), "
        f"({when}, 'chat', 6, 'replied', 'chat:team', 'Status', now() - INTERVAL 1 DAY)"
    )
    await board.morning([])
    assert list(await board.facts()) == [f"chat:team|replied|{day(1)}|agent:Ada"]


async def test_a_part_nobody_reported_leaves_the_day_partial(boards: Any) -> None:
    cfg = recap_config()
    cfg["sources"][1]["activity"]["parts"] = ["search", "room"]
    board = await boards(cfg)
    await board.morning([], [read("chat", 2, 1, part="search"), read("chat", 1, 1, part="room")])

    days = await board.run(
        "SELECT day, complete FROM w.activity_days WHERE source = 'chat' ORDER BY day"
    )
    assert [d["complete"] for d in days] == [False, True]

    # A part listed later was not read on any earlier day.
    parts = 'UPDATE w.meta SET value = replace(value, \'["search", "room"]\', \'["search", "room", "archive"]\') WHERE key = \'sources\''
    await board.run(parts)
    again = await board.run(
        "SELECT complete FROM w.activity_days WHERE source = 'chat' AND complete"
    )
    wanted = await board.run("SELECT to_day FROM w.activity_wanted WHERE source = 'chat' AND n = 1")
    assert (again, str(wanted[0]["to_day"])) == ([], day(1).isoformat())


def last_month(n: int) -> int:
    """How many days ago the nth day of last month was."""
    return (day(0) - (day(0).replace(day=1) - timedelta(days=1)).replace(day=1)).days - (n - 1)


async def test_a_month_of_small_changes_puts_its_milestone_first(boards: Any) -> None:
    """The real shape: hundreds of changes under the account, with one-word lines, one
    milestone among them, a larger piece of work and one agent's run."""
    first = (day(0).replace(day=1) - timedelta(days=1)).replace(day=1)
    board = await boards(recap_config(recap={"history_from": first.isoformat()}))
    alert = {
        "source": "code", "key": "code:alert", "system": "code", "kind": "ask", "title": "HighErrorRate", "status": "waiting_reply",
        "owner": "me", "waiting_on": "x", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    small = [
        act(
            "code",
            f"s{n}",
            "finished",
            last_month(1 + n % 27),
            f"fix: small thing {n}",
            line="Merged.",
        )
        for n in range(300)
    ]
    # Words of a milestone in a small change, which is newer than the milestone.
    small.append(
        act(
            "code",
            "typo",
            "finished",
            last_month(28),
            "fix: typo in the migration guide",
            line="Merged.",
        )
    )
    cutover = act(
        "code", "m1", "finished", last_month(3), "Cutover to the new cluster", line="Closed."
    )
    marked = act(
        "code", "m2", "finished", last_month(2), "Orders 2.0", line="Closed.", milestone=True
    )
    large = [
        act("code", "big", verb, last_month(4 + n), "Export service", line="Merged.")
        for n, verb in enumerate(("progressed", "replied", "progressed", "replied", "finished"))
    ]
    pair = [
        act("code", "pair", "progressed", last_month(5), "Import limits"),
        act("code", "pair", "finished", last_month(6), "Import limits", line="Merged."),
    ]
    await board.morning([*small, cutover, marked, *large, *pair], items=[alert])
    await board.run(
        "INSERT INTO w.runs (work_id, key, verb, agent, final_state, result_md, finished_at) "
        "VALUES ('w1', 'code:alert', 'investigate', 'Ada', 'done', $result, CAST($at AS TIMESTAMPTZ))",
        result="## Result\n\n- **Cause:** the `queue` worker ran out of memory at 3.5 GB. We raised its limit.\n\nMore.",
        at=at(last_month(20)),
    )
    await board.morning([], items=[alert])

    facts = await board.run(
        "SELECT object, importance, f.line FROM w.recap_facts f JOIN w.acts USING (key) "
        f"WHERE period = 'month' AND starts_on = DATE '{first}' ORDER BY n"
    )
    order = list(dict.fromkeys(f["object"] for f in facts))
    assert order[:4] == ["code:m1", "code:m2", "code:big", "code:pair"]
    rank = {f["object"]: f["importance"] for f in facts}
    assert (rank["code:m1"], rank["code:pair"], rank["code:alert"], rank["code:s26"]) == (
        1,
        2,
        3,
        3,
    )
    assert rank.get("code:typo", 3) == 3
    (run,) = [f["line"] for f in facts if f["object"] == "code:alert"]
    assert run == "Cause: the queue worker ran out of memory at 3.5 GB."

    # A scripted writer that follows the order: a month has room for eight outcomes.
    keys = await board.run(
        "SELECT arg_min(key, n) AS key, any_value(title) AS title FROM w.recap_facts "
        f"WHERE period = 'month' AND starts_on = DATE '{first}' GROUP BY work ORDER BY min(n) LIMIT 8"
    )
    base = {"period": "month", "starts_on": first.isoformat()}
    lead = {
        **base,
        "section": "lead",
        "text": "We moved to the new cluster and the new export.",
        "evidence": [k["key"] for k in keys[:2]],
    }
    outcomes = [
        {
            **base,
            "section": "outcome",
            "topic": k["title"],
            "text": "We finished it.",
            "evidence": [k["key"]],
        }
        for k in keys
    ]
    result = await board.write(lead, *outcomes)
    assert (result["lines"], result["dropped"]) == (9, 0)
    assert len(await board.lines("month")) == 9


@pytest.mark.parametrize(
    ("result", "line"),
    [
        ("The disk was full. Cleaned up.", "The disk was full."),
        (
            "Summary:\n\n1. See [the log](https://example.org/x) for v1.2 details",
            "See the log for v1.2 details",
        ),
        (
            "We shipped the export fix\nafter validating large exports. More.",
            "We shipped the export fix after validating large exports.",
        ),
        ("word " * 80, " ".join(["word"] * 47) + "…"),
        ("# Only a heading\n\n```", None),
    ],
)
async def test_a_runs_line_is_its_first_sentence_cut_at_a_word(
    boards: Any, result: str, line: str | None
) -> None:
    board = await boards(recap_config())
    alert = {
        "source": "code", "key": "code:alert", "system": "code", "kind": "ask", "title": "DiskPressure", "status": "waiting_reply",
        "owner": "me", "waiting_on": "x", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning([], items=[alert])
    await board.run(
        "INSERT INTO w.runs (work_id, key, verb, agent, final_state, result_md, finished_at) "
        "VALUES ('w1', 'code:alert', 'investigate', 'Ada', 'done', $result, CAST($at AS TIMESTAMPTZ))",
        result=result,
        at=at(1),
    )
    await board.morning([], items=[alert])
    assert await board.run("SELECT line FROM w.acts") == [{"line": line}]


@pytest.mark.parametrize("busy_before", [False, True])
async def test_an_empty_working_day_says_so_before_the_days_off(
    boards: Any, busy_before: bool
) -> None:
    """Nothing two days ago, the last working day; then work on a day off. When the source was
    read and the day before had work, that day's recap covers all three."""
    board = await boards(recap_config(2, 3))
    acts = [act("code", "1", "finished", 1, "Export fix")]
    if busy_before:
        acts.append(act("code", "2", "finished", 3, "Import fix"))
    periods = await board.morning(acts, EVERYTHING if busy_before else [])
    (latest,) = [p for p in periods if p["period"] == "day" and p["latest"]]
    start = day(3 if busy_before else 2)
    assert latest["starts_on"] == start.isoformat()
    base = {"starts_on": start.isoformat()}
    since = {
        **base,
        "section": "since",
        "text": f"On {day(1):%A} we shipped the export fix.",
        "evidence": ["code:1|finished|unknown"],
    }
    done = {
        **base,
        "section": "done",
        "text": "We shipped the import fix.",
        "evidence": ["code:2|finished|unknown"],
    }
    await board.write(*([done] if busy_before else []), since)
    nothing = f"Nothing was recorded on {day(2):%A}."
    lines = await board.run("SELECT text FROM w.recap_text ORDER BY section_rank, n")
    assert [r["text"] for r in lines] == [
        *([done["text"]] if busy_before else []),
        nothing,
        since["text"],
    ]


async def test_a_day_that_had_something_after_all_loses_its_sentence_not_the_persons_edit(
    boards: Any,
) -> None:
    board = await boards(recap_config(2, 3))
    old = act("code", "2", "finished", 3, "Import fix")
    await board.morning([old])
    base = {
        "starts_on": day(3).isoformat(),
        "section": "done",
        "evidence": ["code:2|finished|unknown"],
    }
    await board.write({**base, "text": "We shipped the import fix."})
    nothing = f"Nothing was recorded on {day(2):%A}."
    assert nothing in [text for _, text in await board.lines()]
    edit = "UPDATE w.recap_lines SET person_text = 'My words', person_at = now() WHERE n > 0"
    await board.run(edit, owner_actor(OWNER))
    await board.morning([old, act("code", "3", "finished", 2, "Late fix")])
    assert [
        r["text"]
        for r in await board.run(
            f"SELECT text FROM w.recap_text WHERE starts_on = DATE '{day(3)}' AND period = 'day'"
        )
    ] == ["My words"]


async def test_a_runs_result_about_a_chat_is_not_told(boards: Any) -> None:
    board = await boards(recap_config())
    base = {
        "source": "code", "system": "code", "kind": "ask", "status": "waiting_reply", "owner": "me", "waiting_on": "x",
        "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    items = [
        {**base, "key": "code:a", "title": "A"},
        {**base, "key": "code:b", "title": "B"},
        {
            **base,
            "source": "chat",
            "system": "chat",
            "key": "chat:dm",
            "title": "Chat",
            "url": "https://example.org/dm",
        },
    ]
    await board.morning([], items=items)
    add = "INSERT INTO w.runs (work_id, key, verb, agent, final_state, result_md, result_ref, finished_at) VALUES "
    done = (
        f"'investigate', 'Ada', 'done', 'Secret words here.', $ref, CAST('{at(1)}' AS TIMESTAMPTZ))"
    )
    await board.run(add + f"('w1', 'code:a', {done}", ref="https://example.org/dm")
    await board.run(add + f"('w2', 'code:b', {done}", ref="https://example.org/unknown")
    await board.morning([], items=items)
    assert await board.run("SELECT object, line FROM w.acts ORDER BY object") == [
        {"object": "code:a", "line": None},
        {"object": "code:b", "line": None},
    ]
    # Called an event, the chat the board knows is still a chat.
    event = {
        **act("chat", "dm", "scheduled", 1, "Secret", response="accepted"),
        "url": "https://example.org/dm",
    }
    with pytest.raises(AssertionError, match="act_private"):
        await board.insert("act_stage", [event], {"at": "TIMESTAMPTZ"})


async def test_an_empty_day_alone_needs_no_writer(boards: Any) -> None:
    board = await boards(recap_config())
    periods = await board.morning([], [])
    assert [p for p in periods if p["period"] == "day"] == []
    assert await board.lines() == [("done", f"Nothing was recorded on {day(1):%A}.")]
    # A late fact makes it due again.
    periods = await board.morning([act("code", "1", "finished", 1, "Export fix")], [])
    assert day(1).isoformat() in [p["starts_on"] for p in periods if p["period"] == "day"]


async def test_the_recap_prompt_renders_with_the_periods_to_write(boards: Any) -> None:
    board = await boards(recap_config())
    await board.morning([act("mail", "a", "finished", 1, "First")])
    (opened,) = await board.run(OPEN, sweep=board.sweep_id)
    text = WorkflowRenderer().render_text(
        (ASSETS / "recap.md").read_text(),
        {
            "vars": {"ledger": board.ledger},
            "steps": {
                "plan": {"outputs": {"sweep_id": board.sweep_id}},
                "recap_open": {"outputs": opened},
            },
        },
    )
    assert day(1).isoformat() in text and board.sweep_id in text and "{{" not in text


async def test_the_page_shows_and_copies_the_lines_of_the_chosen_area(boards: Any) -> None:
    board = await boards(recap_config())
    item = {
        "source": "mail", "key": "mail:ask", "system": "mail", "kind": "ask", "title": "Pricing", "status": "waiting_reply",
        "owner": "me", "waiting_on": "support", "last_verified_at": at(0, 0), "last_activity_at": at(1),
    }  # fmt: skip
    await board.morning(
        [
            act("mail", "ask", "replied", 1, "Pricing"),
            act("code", "5", "finished", 1, "Export fix"),
        ],
        items=[item],
    )
    (area,) = await board.run("SELECT area FROM w.items WHERE id = 'mail:ask'")
    first = {"starts_on": day(1).isoformat(), "section": "done"}
    replied = f"mail:ask|replied|{day(1)}|me"
    await board.write(
        {**first, "text": "I answered support about pricing.", "evidence": [replied]},
        {**first, "text": "The export fix shipped.", "evidence": ["code:5|finished|unknown"]},
    )

    async with board.env.factory() as db:
        head = await get_deliverable_lineage_head(db, board.resources["board"])
    await hydrate_deliverable_payload(head, board.env.store)

    async def shown(**params: Any) -> tuple[list[str], str]:
        result = await data_service(board.env.factory).evaluate(
            head, params, page="recap", viewer_email=OWNER, last_good=False
        )
        fields = [b.fields or {} for b in result.blocks.values()]
        lines = next(f["rows"] for f in fields if f.get("rows") and "own_text" in f["rows"][0])
        return [r["text"] for r in lines], next(f["copy_text"] for f in fields if "copy_text" in f)

    title = f"Yesterday, {day(1):%A} {day(1).day} {day(1):%B}"
    assert await shown() == (
        ["I answered support about pricing.", "The export fix shipped."],
        f"{title}\nDone\n- I answered support about pricing.\n- The export fix shipped.",
    )
    assert await shown(recap_area=area["area"]) == (
        ["I answered support about pricing."],
        f"{title}\nDone\n- I answered support about pricing.",
    )


@pytest.mark.parametrize("case", ["friday", "friday, edited", "week"])
async def test_a_period_that_grew_since_its_recap_was_written_shows_each_fact_once(
    boards: Any, case: str
) -> None:
    """A recap keeps the end its period had when it was written: Friday's, written on
    Saturday, ends on Friday; on Monday that period also covers the weekend."""
    if case == "week":
        board = await boards(recap_config())
        monday = day(0).weekday() + 7
        period, start, end, last, params = (
            "week", monday, monday - 2, monday - 6,
            {"recap_period": "Week", "recap_week": day(monday).isoformat()},
        )  # fmt: skip
    else:
        board = await boards(recap_config(0, 3, 4))
        period, start, end, last, params = "day", 3, 3, 1, {}
    acts = [
        act("mail", "goals", "finished", start, "Q1 goals"),
        act("mail", "disk", "finished", last, "Disk space"),
    ]
    await board.morning(acts)
    await board.run(
        [
            f"INSERT INTO w.recaps VALUES ('{period}', DATE '{day(start)}', DATE '{day(end)}', 'en', 'earlier', 0, now())",
            f"INSERT INTO w.recap_lines (period, starts_on, n, section, text, agents, evidence) VALUES ('{period}', DATE '{day(start)}', 1, 'done', 'I wrote the goals.', '[]', '[]')",
        ]
    )
    if case == "friday, edited":
        await board.run(
            f"UPDATE w.recap_lines SET person_text = 'Mine', person_at = now() WHERE starts_on = DATE '{day(start)}'",
            owner_actor(OWNER),
        )
        assert not [p for p in await board.morning(acts) if p["period"] == "day"]

    async with board.env.factory() as db:
        head = await get_deliverable_lineage_head(db, board.resources["board"])
    await hydrate_deliverable_payload(head, board.env.store)
    result = await data_service(board.env.factory).evaluate(
        head, params, page="recap", viewer_email=OWNER, last_good=False
    )

    assert {a: b.error for a, b in result.blocks.items() if b.status == "failed"} == {}
    rows = [(b.fields or {}).get("rows") or [] for b in result.blocks.values()]
    facts = next(r for r in rows if r and "about" in r[0])
    assert [r["title"] for r in facts] == ["Disk space", "Q1 goals"]
    where = f"WHERE period = '{period}' AND starts_on = DATE '{day(start)}'"
    titles = await board.run(f"SELECT ends_on FROM w.recap_titles {where} AND language = 'en'")
    assert [str(r["ends_on"]) for r in titles] == [day(last).isoformat()]
    coverage = await board.run(f"SELECT DISTINCT days FROM w.recap_coverage {where}")
    assert coverage == [{"days": start - last + 1}]


async def test_a_recap_older_than_the_listed_periods_keeps_its_own_end(boards: Any) -> None:
    """A day is listed for 35 days at most."""
    board = await boards(recap_config())
    await board.run(
        f"INSERT INTO w.recaps VALUES ('day', DATE '{day(38)}', DATE '{day(36)}', 'en', 'earlier', 0, now())"
    )
    spans = f"SELECT ends_on FROM w.recap_titles WHERE period = 'day' AND starts_on = DATE '{day(38)}' AND language = 'en'"
    assert [str(r["ends_on"]) for r in await board.run(spans)] == [day(36).isoformat()]


async def test_the_person_rewords_leaves_out_and_undoes(boards: Any) -> None:
    board = await boards(recap_config())
    await board.morning([act("mail", "a", "finished", 1, "First")])
    first = {"starts_on": day(1).isoformat(), "section": "done", "evidence": ["mail:a|finished|me"]}
    await board.write({**first, "text": "I finished it."})
    env, ledger, line = board.env, board.ledger, f"day:{day(1)}:1"

    before = await action(
        env, ledger, "recap_edit", line=line, was="I finished it.", text="Done, at last."
    )
    assert await board.lines() == [("done", "Done, at last.")]
    with pytest.raises(AssertionError, match="rewritten since"):
        await action(env, ledger, "recap_leave_out", line=line, was="I finished it.")
    left = await action(env, ledger, "recap_leave_out", line=line, was="Done, at last.")
    assert await board.lines() == []

    (undo,) = before["rows"]
    # The line was left out since, so undoing the older edit would take that back.
    with pytest.raises(AssertionError, match="rewritten since"):
        await action(env, ledger, "recap_restore", line=line, **undo)
    await action(env, ledger, "recap_restore", line=line, **left["rows"][0])
    assert await board.lines() == [("done", "Done, at last.")]
    await action(env, ledger, "recap_restore", line=line, **undo)
    assert await board.lines() == [("done", "I finished it.")]
    assert await board.run("SELECT person_text, left_out, person_at FROM w.recap_lines") == [
        {"person_text": None, "left_out": None, "person_at": None}
    ]
    # Undone means not edited: a late fact updates it again.
    late = await board.morning([act("mail", "b", "finished", 1, "Second")])
    assert day(1).isoformat() in [p["starts_on"] for p in late if p["period"] == "day"]


async def test_every_word_of_the_recap_page_has_a_label(boards: Any) -> None:
    page = next(p for p in template()["pages"] if p["id"] == "recap")
    assert page["title"] == "Recap"
    en, cs = (json.loads((ASSETS / f"locales/{n}.json").read_text()) for n in ("en", "cs"))
    assert en.keys() == cs.keys()
