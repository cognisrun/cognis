"""Math admission, asset verification and publication."""

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering.deliverables import render_standalone_html
from cognis.rendering.math_worker import ROOT, assets
from cognis.rendering.rich_math import prepare, tokens

CASES = json.loads((Path(__file__).parents[1] / "fixtures/rich_math.json").read_text())


async def test_worker_failure_is_visible_and_content_free(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    block = {"type": "markdown", "content": r"\(privateVariable\)", "math": True}
    row = SimpleNamespace(rich_payload={"blocks": [block]})
    monkeypatch.setattr(sys, "executable", "/bin/false")
    page = await prepare(row)
    assert "Formula unavailable" in page.prose(str(block["content"]), "en")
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
    assert "Formula unavailable" in render_standalone_html(row)
