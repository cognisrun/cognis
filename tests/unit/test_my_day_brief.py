import json
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from cognis.core.packages.planner import fill_template
from cognis.core.workflow_rendering import WorkflowRenderer
from cognis.rendering.deliverables import render_standalone_html

APP = Path("cognis/system_skills/my-day")
JOURNAL = Path("cognis/system_skills/journal")


def test_static_brief() -> None:
    rows = {
        "decision": {
            "facts": '{"EUR/CZK":{"value":24.5},"VND/USD":{"value":0.000038432}}',
            "decision": "Odjet",
        },
        "day_agenda": {"start": "2026-12-15T12:15:00Z", "zone": "Europe/Prague", "title": "Oběd"},
        "news": {"title": "Svět", "outlet": "News & Co", "image_ref": None, "rank": 6},
    }
    payload = {
        "type": "dashboard",
        "number_format": {"locale": "cs"},
        "blocks": [
            {"type": "data_table", "layout": layout, "columns": list(row), "rows": [row]}
            for layout, row in rows.items()
        ],
    }
    for target in ("html", "pdf"):
        page = render_standalone_html(
            SimpleNamespace(format="rich", rich_payload=payload), render_target=target
        )
        assert "VND/USD 0,00003843" in page
        assert "24,50" in page and "13:15" in page and "Rozhodnutí" in page
        assert "News &amp; Co" in page and "image_ref" not in page and "T12:15" not in page


def test_prague_task_counts_match_lists() -> None:
    bindings = json.loads((APP / "cognis-package.json").read_text())["resources"][2]["bindings"]
    bindings.update(timezone="Europe/Prague")
    pages = fill_template(
        (APP / "journal.json").read_text(),
        json.loads((APP / "locales/cs.json").read_text()),
        bindings,
    )
    now = "TIMESTAMPTZ '2026-12-15T10:00:00Z'"
    with duckdb.connect() as db:
        # A Journal file as the package creates it, with its attention view read at the
        # same fixed moment as My Day's queries.
        db.execute("ATTACH ':memory:' AS journal")
        db.execute("USE journal")
        db.execute((JOURNAL / "schema/v2.sql").read_text())
        attention = (JOURNAL / "schema/attention.sql").read_text()
        db.execute(attention.replace("j.v_attention", "v_attention").replace("now()", now))
        db.execute("USE memory")
        db.execute(
            """
        INSERT INTO journal.meta VALUES ('timezone','Europe/Prague');
        INSERT INTO journal.items(id,kind,title,agent_id,owner,source,state,urgency,due_at,next_at,
          created_at,created_by,updated_at,updated_by)
        SELECT id,kind,'Test','demo',owner,'chat','open','digest',due_at,next_at,
          TIMESTAMPTZ '2026-12-14T08:00Z','demo',TIMESTAMPTZ '2026-12-14T08:00Z','demo'
        FROM (VALUES
          ('today','deadline','2026-12-15T17:00Z','2026-12-16T07:00Z','user:demo'),
          ('next','deadline','2026-12-16T08:00Z',NULL,'user:demo'),
          ('later','deadline','2026-12-31T08:00Z',NULL,'user:demo'),
          ('pushed','reminder','2026-12-05T08:00Z','2026-12-21T08:00Z','user:demo'),
          ('early','reminder','2026-12-17T08:00Z','2026-12-16T07:00Z','user:demo'),
          ('event','event','2026-12-15T08:00Z',NULL,'user:demo'),
          ('choice','decision',NULL,NULL,'user:demo'),
          ('last','commitment',NULL,'2026-12-22T22:59Z','user:demo'),
          ('excluded','commitment',NULL,'2026-12-22T23:00Z','user:demo'),
          ('auto','deadline','2026-12-15T17:00Z',NULL,'agent:demo'),
          ('vendor','waiting_for',NULL,NULL,'ext:Demo')
        ) AS seed(id,kind,due_at,next_at,owner);
        """.replace("Z'", ":00Z'")
        )

        def rows(block):
            query = block["rows"]["query"].replace("now()", now)
            result = db.execute(
                query, {"day": ["2026-12-15T00:00:00+01:00", "2026-12-16T00:00:00+01:00"]}
            )
            names = [c[0] for c in result.description]
            return [dict(zip(names, row, strict=True)) for row in result.fetchall()]

        counts = {row["label"]: row["amount"] for row in rows(pages["overview"][0])}
        assert counts == {"Po termínu": 0, "Dnes": 1, "Tento týden": 4, "Čekáš na": 1}
        groups = {b["title"]: rows(b) for b in pages["tasks"] if "rows" in b}
        # Items beyond this week follow under Later (0.3.8); the week ends before day 8.
        assert [(x["id"], x["bucket"]) for x in groups["Na tobě"]] == [
            ("today", "Dnes"),
            ("early", "Tento týden"),
            ("next", "Tento týden"),
            ("pushed", "Tento týden"),
            ("last", "Tento týden"),
            ("excluded", "Později"),
            ("later", "Později"),
        ]
        assert [x["id"] for x in groups["Rozhodnout"]] == ["choice"]
        assert len(groups["Čekáš na ostatní"]) == counts["Čekáš na"]
        for label in ("Po termínu", "Dnes", "Tento týden"):
            assert counts[label] == sum(x["bucket"] == label for x in groups["Na tobě"])


@pytest.mark.parametrize(
    ("outputs", "expected"),
    [
        ({"status": "published", "message": "Evening edition is ready."}, True),
        ({"status": "published"}, False),
        ({"status": "published", "message": ""}, False),
        ({"status": "duplicate", "message": "Evening edition is ready."}, False),
        ({"status": "duplicate"}, False),
    ],
)
def test_edition_message_condition_is_a_boolean(outputs: dict[str, str], expected: bool) -> None:
    steps = json.loads((APP / "publish.json").read_text())["steps"]
    tell = next(step for step in steps if step["name"] == "tell")

    sent = WorkflowRenderer().render_expression(
        tell["condition"]["if"], {"steps": {"publish": {"outputs": outputs}}}
    )

    assert sent is expected
