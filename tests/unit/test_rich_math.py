"""Math admission, asset verification and publication."""

import json
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering import offline_deliverables
from cognis.rendering.deliverables import _markdown_to_html, render_standalone_html
from cognis.rendering.math_worker import ROOT, assets
from cognis.rendering.rich_math import (
    EMPTY,
    MAX_FORMULAS,
    UNCLOSED,
    MathPage,
    Token,
    formulas,
    prepare,
    scan,
    tokens,
    validate,
)
from cognis.ui_assets import StandaloneAssetManifest

CASES = json.loads((Path(__file__).parents[1] / "fixtures/rich_math.json").read_text())
# Units that, repeated on one line, once made the scanner quadratic; shared with the TS tests.
LINEAR = json.loads((Path(__file__).parents[1] / "fixtures/rich_math_linear.json").read_text())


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


def _kind(token: Token) -> str:
    if token.kind == "escape":
        return "escape"
    if token.error == UNCLOSED:
        return "unclosed"
    return "invalid" if token.error else "math"


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_tokens(case: list[Any]) -> None:
    """The shared fixture: accepted TeX and, where given, every token's boundaries and kind."""
    source, expected, *spans = case
    if expected is None:
        with pytest.raises(ValueError):
            tokens(source)
    else:
        assert [key[0] for _, _, key in tokens(source)] == expected
    if spans:
        assert [[t.start, t.end, _kind(t)] for t in scan(source)] == spans[0]


def _scan_seconds(text: str) -> float:
    """Least process CPU time of a few scans: immune to waiting for other processes."""
    best = float("inf")
    for _ in range(3):
        started = time.process_time()
        scan(text)
        best = min(best, time.process_time() - started)
    return best


@pytest.mark.parametrize("unit", LINEAR, ids=repr)
def test_scan_time_grows_linearly_with_one_long_line(unit: str) -> None:
    """Eight times the text takes about eight times the time; a quadratic scan takes 64."""

    def line(size: int) -> str:
        return (unit * (size // len(unit) + 1))[:size]

    small, large = _scan_seconds(line(5_000)), _scan_seconds(line(40_000))
    assert large < 24 * max(small, 0.0005)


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

    explanation = {("x", False): "$.blocks[0].questions[0].solution.explanation"}
    assert validate({"blocks": [quiz("$5")]}) == explanation
    with pytest.raises(RichPayloadValidationError):
        validate({"blocks": [quiz("$x$")]})
    # A document stored before `$` became a delimiter still reads.
    assert formulas({"blocks": [quiz("$x$")]}) == explanation


def _stored_quiz() -> dict[str, object]:
    """A `math: true` quiz that validated before `$…$` was math: its answer is now a formula."""
    question = {
        "id": "q",
        "kind": "short",
        "prompt": r"Solve \(x+1=2\)",
        "solution": {"answer": ["$x$"], "explanation": r"Subtract \(1\)."},
    }
    return {"blocks": [{"type": "quiz", "math": True, "questions": [question]}]}


async def test_stored_document_that_fails_new_validation_still_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _stored_quiz()
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(payload)
    (tmp_path / "renderer.js").write_text("window.offlineRenderer = true;", encoding="utf-8")
    (tmp_path / "renderer.css").write_text("body { margin: 0; }", encoding="utf-8")
    manifest = StandaloneAssetManifest(tmp_path, "renderer.js", ("renderer.css",))
    monkeypatch.setattr(
        offline_deliverables, "resolve_standalone_manifest", lambda **_kwargs: manifest
    )
    row = SimpleNamespace(format="rich", title="Quiz", content="", rich_payload=payload)

    document = offline_deliverables.render_offline_html(
        row, payload=payload, media_resolver=lambda *_args: None
    )
    page = await prepare(row)

    assert "window.offlineRenderer" in document and "katex" in document.lower()
    assert set(page.markup) == {("x+1=2", False), ("1", False)}


def test_markers_never_leak_into_attributes_or_code() -> None:
    page = MathPage({("x", False): '<span class="katex">x</span>'}, "")
    image = page.prose(
        r"![Cost \$5 and $x$](https://example.org/chart.png)", "en", _markdown_to_html
    )
    assert "COGNISMATH" not in image
    assert 'alt="Cost $5 and $x$"' in image
    # Python-Markdown keeps code spans on one line; a span across lines must stay text too.
    for text in ("`a\n$x$ b`", "`` a `$x$` b ``", "```\n$x$\n```"):
        rendered = page.prose(text, "en", _markdown_to_html)
        assert "COGNISMATH" not in rendered and "katex" not in rendered
        assert "$x$" in rendered
    # Whatever a renderer turns into code shows the formula's source there.
    as_code = page.prose(r"$x$ \$", "en", lambda text: f"<pre><code>{text}</code></pre>")
    assert as_code == "<pre><code>$x$ $</code></pre>"


def test_automatic_math_never_exhausts_the_strict_limit() -> None:
    automatic = {"type": "markdown", "content": " ".join(f"$a_{{{i}}}$" for i in range(200))}
    strict = {"type": "markdown", "content": r"Strict \(y\)", "math": True}
    payload, _ = normalize_required_rich_payload({"blocks": [automatic, strict]})
    assert validate(payload) == {("y", False): "$.blocks[1].content"}
    shown = formulas(payload)
    assert len(shown) == MAX_FORMULAS
    assert ("y", False) in shown
    assert (f"a_{{{MAX_FORMULAS - 2}}}", False) in shown
    assert (f"a_{{{MAX_FORMULAS - 1}}}", False) not in shown
    too_many = {**strict, "content": " ".join(f"\\(b_{{{i}}}\\)" for i in range(129))}
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload({"blocks": [automatic, too_many]})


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
