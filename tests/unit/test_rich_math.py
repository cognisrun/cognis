"""Math admission, asset verification and publication."""

import json
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering.deliverables import render_standalone_html
from cognis.rendering.math_worker import ROOT, assets
from cognis.rendering.rich_math import EMPTY, MAX_FORMULAS, formulas, prepare, tokens

CASES = json.loads((Path(__file__).parents[1] / "fixtures/rich_math.json").read_text())


async def test_worker_failure_is_visible_and_content_free(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    block = {"type": "markdown", "content": r"\(privateVariable\)", "math": True}
    row = SimpleNamespace(rich_payload={"blocks": [block]})
    monkeypatch.setattr(sys, "executable", "/bin/false")
    page = await prepare(row)
    assert page.prose(str(block["content"]), "en").startswith('<code class="math-source"')
    assert r"\(privateVariable\)</code>" in page.prose(str(block["content"]), "en")
    assert "operation=prepare exit_code=1" in caplog.text
    assert "privateVariable" not in caplog.text


@pytest.mark.parametrize(("source", "expected"), CASES)
def test_tokens(source: str, expected: list[str] | None) -> None:
    if expected is None:
        with pytest.raises(ValueError):
            tokens(source)
    else:
        assert [key[0] for _, _, key in tokens(source)] == expected


def test_integrity(tmp_path: Path) -> None:
    root = tmp_path / "assets"
    shutil.copytree(ROOT, root)
    next(root.glob("fonts/*.ttf")).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="integrity"):
        assets(root)


@pytest.mark.parametrize("tex", ["x" * 513, "{" * 17 + "x" + "}" * 17, r"\url{x}"])
def test_admission(tex: str) -> None:
    block = {"type": "markdown", "content": rf"\({tex}\)"}
    normalize_required_rich_payload({"blocks": [block]})
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload({"blocks": [{**block, "math": True}]})


async def test_publication() -> None:
    block = {"type": "markdown", "content": r"**Test** \(\frac{1}{2}\)", "math": True}
    payload, _ = normalize_required_rich_payload({"blocks": [block]})
    row = SimpleNamespace(format="rich", title="Test", content="", rich_payload=payload)
    page = await prepare(row)
    result = render_standalone_html(row, math_page=page, render_target="pdf")
    assert "<math " in result and "mfrac" in result and "data:font/ttf" in result
    assert '<code class="math-source"' in render_standalone_html(row)


SAMPLE = (
    r"$$\frac{6}{x+2}+\frac{x+2}{2-x}+\frac{x^2}{x^2-4}=0$$"
    "\n"
    r"Podmínky: $x \neq \pm 2$, výsledek: $K=\{8\}$"
)


def _row(blocks: list[dict[str, object]]) -> SimpleNamespace:
    payload, _ = normalize_required_rich_payload({"blocks": blocks})
    return SimpleNamespace(format="rich", title="Test", content="", rich_payload=payload)


async def test_markdown_math_is_typeset_without_opt_in() -> None:
    row = _row([{"type": "markdown", "content": SAMPLE}])
    result = render_standalone_html(row, math_page=await prepare(row), render_target="pdf")
    assert result.count('class="math-display"') == 1
    assert result.count('class="math-inline"') == 2
    assert result.count("<mfrac>") == 3
    # The set braces of K={8} are typeset as fences, not dropped as TeX grouping.
    assert '<mo stretchy="false">{</mo><mn>8</mn><mo stretchy="false">}</mo>' in result
    assert '<code class="math-source"' not in result and "COGNISMATH" not in result


async def test_markdown_document_rows_are_typeset() -> None:
    row = SimpleNamespace(format="markdown", title="Test", content=SAMPLE, rich_payload=None)
    result = render_standalone_html(row, math_page=await prepare(row))
    assert result.count("<mfrac>") == 3


async def test_each_formula_falls_back_alone() -> None:
    content = (
        r"Good $x^2$, broken $\frac{1$, evil $\href{javascript:alert(1)}{x}$, "
        "costs $5 a $10, `$code$`, \\$7."
    )
    row = _row([{"type": "markdown", "content": content}])
    result = render_standalone_html(row, math_page=await prepare(row))
    assert result.count('class="math-inline"') == 1
    assert result.count('<code class="math-source"') == 2
    assert r"\frac{1$</code>" in result
    assert 'href="javascript' not in result and "<a " not in result.split("document-content")[-1]
    assert "costs $5 a $10" in result and "<code>$code$</code>" in result and "$7." in result


async def test_math_false_keeps_text() -> None:
    row = _row([{"type": "markdown", "content": "$x$ and $$y$$", "math": False}])
    page = await prepare(row)
    assert page is EMPTY
    assert "$x$ and $$y$$" in render_standalone_html(row, math_page=page)


def test_stored_text_with_invalid_math_still_loads() -> None:
    block = {"type": "markdown", "content": r"Old $\frac{1$ text, $x^" + "{" * 20 + "$"}
    normalize_required_rich_payload({"blocks": [block]})
    assert formulas({"blocks": [block]}) == {}
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload({"blocks": [{**block, "math": True}]})


def test_dollar_answer_keys() -> None:
    def quiz(answer: str) -> dict[str, object]:
        question = {
            "id": "q",
            "kind": "short",
            "prompt": "Price?",
            "solution": {"answer": [answer], "explanation": "$x$"},
        }
        return {"type": "quiz", "math": True, "questions": [question]}

    assert formulas({"blocks": [quiz("$5")]}) == {
        ("x", False): "$.blocks[0].questions[0].solution.explanation"
    }
    with pytest.raises(RichPayloadValidationError):
        formulas({"blocks": [quiz("$x$")]})


async def test_full_document_typesets_in_batches() -> None:
    content = "\n\n".join(f"$x_{{{i}}}+\\frac{{{i}}}{{2}}$" for i in range(MAX_FORMULAS))
    row = _row([{"type": "markdown", "content": content}])
    started = time.monotonic()
    page = await prepare(row)
    elapsed = time.monotonic() - started
    result = render_standalone_html(row, math_page=page)
    assert len(page.markup) == MAX_FORMULAS
    assert result.count('class="math-inline"') == MAX_FORMULAS
    assert "://" not in page.css
    print(f"typeset {MAX_FORMULAS} formulas in {elapsed:.2f}s")
