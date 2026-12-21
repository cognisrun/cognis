"""My Day's day phases: sunrise and sunset computed in SQL, at fixed instants."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest

from cognis.core.packages.expressions import Evaluator

APP = Path(__file__).parents[2] / "cognis/system_skills/my-day"
PRAGUE = ZoneInfo("Europe/Prague")


def sky_sql(location: str) -> str:
    manifest = json.loads((APP / "cognis-package.json").read_text())
    today = next(item for item in manifest["resources"] if item["key"] == "today")
    context = {"config": {"timezone": "Europe/Prague", "sources": {"location": location}}}
    sql = Evaluator(lambda _: "").evaluate(today["bindings"]["sky"], context)
    # The viewer evaluates at now(); tests fix the instant.
    return sql.replace("now()", "CAST($now AS TIMESTAMPTZ)")


def sky(
    now: str,
    *,
    viewed: str | None = None,
    location: str = "50.5,14.4",
    editions: tuple[tuple[str, str], ...] = (),
) -> dict:
    instant = datetime.fromisoformat(now)
    day = datetime.fromisoformat(viewed or instant.astimezone(PRAGUE).date().isoformat())
    start = day.replace(tzinfo=PRAGUE)
    connection = duckdb.connect()
    connection.execute("SET TimeZone='Europe/Prague'")
    connection.execute("ATTACH ':memory:' AS ledger")
    connection.execute(
        "CREATE TABLE ledger.editions (local_date DATE, phase VARCHAR, edition_at TIMESTAMPTZ)"
    )
    for phase, at in editions:
        stamp = datetime.fromisoformat(at)
        connection.execute(
            "INSERT INTO ledger.editions VALUES (?, ?, ?)",
            [stamp.astimezone(PRAGUE).date(), phase, stamp],
        )
    sql = sky_sql(location)
    theme = json.loads((APP / "today.rich.json").read_text())["metadata"]["viewer_identity"]
    theme_sql = theme["theme"]["query"].replace("${sky}", sql)
    params = {
        "now": instant.isoformat(),
        "day": [start.isoformat(), (start + timedelta(days=1)).isoformat()],
    }
    cursor = connection.execute(f"SELECT * FROM ({sql}) s", params)
    row = dict(zip([c[0] for c in cursor.description], cursor.fetchone(), strict=True))
    cursor = connection.execute(theme_sql, params)
    row["theme"] = dict(zip([c[0] for c in cursor.description], cursor.fetchone(), strict=True))
    return row


def local_minutes(value: datetime) -> int:
    local = value.astimezone(PRAGUE)
    return local.hour * 60 + local.minute


def test_mid_december_sun_at_fifty_and_a_half_north() -> None:
    row = sky("2026-12-15T12:00:00+01:00")
    # Reference values (astral 3.2) for 50.5°N 14.4°E on 15 December: 07:56 and 15:57 CET.
    assert abs(local_minutes(row["sunrise"]) - (7 * 60 + 56)) <= 4
    assert abs(local_minutes(row["sunset"]) - (15 * 60 + 57)) <= 4


@pytest.mark.parametrize(
    ("now", "editions", "phase", "celestial"),
    [
        ("2026-12-15T03:00:00+01:00", (), "night", "moon"),
        # Before sunrise, the morning edition already starts the morning.
        ("2026-12-15T07:40:00+01:00", (), "night", "moon"),
        (
            "2026-12-15T07:40:00+01:00",
            (("morning", "2026-12-15T07:30:00+01:00"),),
            "morning",
            "moon",
        ),
        ("2026-12-15T09:00:00+01:00", (), "morning", "sun"),
        ("2026-12-15T12:00:00+01:00", (), "day", "sun"),
        # Two hours before a 15:58 sunset.
        ("2026-12-15T13:50:00+01:00", (), "day", "sun"),
        ("2026-12-15T14:10:00+01:00", (), "golden", "sun"),
        ("2026-12-15T16:10:00+01:00", (), "evening", "moon"),
        # A published evening edition starts the evening before sunset.
        (
            "2026-12-15T15:00:00+01:00",
            (("evening", "2026-12-15T14:55:00+01:00"),),
            "evening",
            "sun",
        ),
        ("2026-12-15T23:10:00+01:00", (), "night", "moon"),
    ],
)
def test_phase_follows_the_sun(now: str, editions: tuple, phase: str, celestial: str) -> None:
    row = sky(now, editions=editions)
    assert (row["phase"], row["celestial"]) == (phase, celestial)
    assert 0 <= row["arc"] <= 1
    assert row["theme"]["accent"] != "none"
    assert row["theme"]["refresh_at"] > datetime.fromisoformat(now)


def test_sun_arc_runs_from_sunrise_to_sunset() -> None:
    assert sky("2026-12-15T07:57:00+01:00")["arc"] < 0.01
    assert abs(sky("2026-12-15T11:57:00+01:00")["arc"] - 0.5) < 0.01
    assert sky("2026-12-15T15:57:00+01:00")["arc"] > 0.99


def test_tomorrow_follows_the_night() -> None:
    assert str(sky("2026-12-15T23:30:00+01:00")["coming"]) == "2026-12-16"
    assert str(sky("2026-12-16T02:00:00+01:00")["coming"]) == "2026-12-16"
    assert str(sky("2026-12-15T17:00:00+01:00")["coming"]) == "2026-12-16"


def test_other_days_are_neutral() -> None:
    past = sky("2026-12-15T12:00:00+01:00", viewed="2026-12-14")
    future = sky("2026-12-15T12:00:00+01:00", viewed="2026-12-17")
    assert (past["phase"], future["phase"], str(future["coming"])) == (
        "past",
        "future",
        "2026-12-17",
    )
    for row in (past, future):
        assert row["theme"] == {
            "accent": "none",
            "accent_end": None,
            "band_tone": None,
            "celestial": None,
            "arc": None,
            "refresh_at": None,
        }


@pytest.mark.parametrize(
    ("now", "sunrise", "sunset"),
    [
        # Central European Summer Time starts at 02:00 on 29 March 2026 and ends at 03:00 on
        # 25 October 2026; reference values from astral 3.2.
        ("2026-03-29T12:00:00+02:00", "06:45", "19:29"),
        ("2026-10-25T12:00:00+01:00", "06:41", "16:50"),
    ],
)
def test_daylight_saving_days(now: str, sunrise: str, sunset: str) -> None:
    row = sky(now)
    for value, expected in ((row["sunrise"], sunrise), (row["sunset"], sunset)):
        hours, minutes = map(int, expected.split(":"))
        assert abs(local_minutes(value) - (hours * 60 + minutes)) <= 4
    assert row["phase"] == "day"
    assert sky(now.replace("T12:", "T02:"))["phase"] == "night"


def test_without_a_location_the_day_runs_seven_to_seven() -> None:
    row = sky("2026-12-15T12:00:00+01:00", location="")
    assert (local_minutes(row["sunrise"]), local_minutes(row["sunset"])) == (7 * 60, 19 * 60)
    assert sky("2026-12-15T12:00:00+01:00", location="x'; DROP TABLE y")["phase"] == "day"
