"""Quiz authoring, worksheet and reader boundaries."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from cognis.channels.rich_markdown import render_quiz_worksheet, render_rich_markdown
from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering.deliverables import (
    render_pdf_bytes,
    render_standalone_html,
    render_standalone_shell,
)

QUIZ = json.loads((Path(__file__).parents[1] / "fixtures/rich_quiz.json").read_text())


def test_quiz_publications() -> None:
    payload, _ = normalize_required_rich_payload(
        {"blocks": [QUIZ, {"type": "markdown", "content": "Closing text"}]}
    )
    assert payload["blocks"][0] == QUIZ
    text = render_rich_markdown(
        payload, title="Test", full_view_link=None, deliverable_id="", fallback_text=""
    )
    assert "Sort ascending" in text and "Nine" in text
    assert "Praha" not in text and "splits into pairs" not in text
    row = SimpleNamespace(format="rich", title="Test", content=text, rich_payload=payload)
    for target in ("html", "pdf"):
        output = render_standalone_html(row, render_target=target)
        assert output.index("Closing text") < output.index("Answer key") < output.index("Praha")
        assert "Six → Eight" in output


async def test_nested_quizzes_one_end_key_and_no_script_spoilers() -> None:
    from io import BytesIO

    from pypdf import PdfReader

    payload, _ = normalize_required_rich_payload(
        {
            "language": "cs",
            "pages": [
                {
                    "id": "first",
                    "title": "First",
                    "blocks": [{"type": "section", "title": "Part", "blocks": [QUIZ]}],
                },
                {
                    "id": "last",
                    "title": "Last",
                    "blocks": [
                        {
                            **QUIZ,
                            "id": "second",
                            "title": "Second quiz",
                            "questions": [QUIZ["questions"][3]],
                        }
                    ],
                },
            ],
        }
    )
    row = SimpleNamespace(format="rich", title="Test", content="", rich_payload=payload)
    sheet = render_quiz_worksheet(payload, title="Test")
    assert sheet.index("Second quiz") < sheet.index("Řešení") < sheet.index("Praha")
    assert "6. Praha" in sheet
    pdf = await render_pdf_bytes(render_standalone_html(row, render_target="pdf"))
    text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
    assert text.count("Řešení") == 1 and text.count("Praha") == 2
    assert text.index("Second quiz") < text.index("Řešení") < text.index("Praha")
    assert "0,33 ± 0,01" in text


def test_hosted_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cognis.rendering import deliverables

    manifest = SimpleNamespace(styles=[], script="app.js", lazy_chunk_assets=lambda _: ([], []))
    monkeypatch.setattr(deliverables, "resolve_standalone_manifest", lambda: manifest)
    payload, _ = normalize_required_rich_payload(
        {"blocks": [{"type": "section", "blocks": [QUIZ]}]}
    )
    row = SimpleNamespace(format="rich", title="Test", content="", rich_payload=payload)
    shell = render_standalone_shell(row, media_base="", standalone_url="", pdf_url="")
    assert "solution64" in shell and "See the PDF" in shell
    assert "Praha" not in shell and "Leží" not in shell
    assert "Sort ascending" in shell


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [
        (0, "answer", "z"),
        (1, "answer", ["x", "x"]),
        (2, "tolerance", "-1"),
        (2, "answer", "Infinity"),
        (3, "answer", [" "]),
        (4, "answer", ["x", "y"]),
        (4, "answer", ["y"]),
        (1, "explanation", ""),
        (3, "regex", "x"),
    ],
)
def test_invalid_quiz(index: int, field: str, value: object) -> None:
    quiz = deepcopy(QUIZ)
    quiz["questions"][index]["solution"][field] = value
    with pytest.raises(RichPayloadValidationError, match="invalid_quiz_block"):
        normalize_required_rich_payload({"blocks": [quiz]})
