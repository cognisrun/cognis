"""Shared model examples through Rich admission and print."""

import json
from pathlib import Path
from typing import Any

import pytest

from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering.rich_native import model_frames

BLOCKS = json.loads((Path(__file__).parents[1] / "fixtures/rich_models.json").read_text())


@pytest.mark.parametrize(
    "params",
    [
        {"name": "circuit", "resistance": 0},
        {"name": "circuit", "voltage": 13},
        {"name": "fractions", "parts": 13},
        {"name": "orbit", "mass": 0},
        {"name": "orbit", "radius": 5},
        {"name": "orbit", "phase": 1},
        {"name": "waves", "frequency": True},
        {"name": "waves", "amplitude": 51},
        {"name": "waves", "speed": 3},
        {"name": "particles", "state": "plasma"},
        {"name": "particles", "heated": 1},
        {"name": "lever", "force": 9},
        {"name": "lever", "distance": 0},
        {"name": "angle", "degrees": 181},
        {"name": "angle", "length": 0},
        {"name": "cell", "kind": "other"},
        {"name": "water_cycle", "route": "other"},
        {"name": "fractions", "shape": "triangle"},
        {"name": "fractions", "parts": 3, "selected": 4},
        {"name": "process", "steps": BLOCKS[2]["parameters"]["steps"] * 2},
        {"name": "process", "steps": []},
        {"name": "circuit", "script": "no"},
        {"name": "unknown"},
    ],
)
def test_invalid_parameters(params: dict[str, Any]) -> None:
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload({"blocks": [{**BLOCKS[0], "parameters": params}]})


def test_model_references() -> None:
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload({"blocks": [{**BLOCKS[0], "version": 2}]})
    payload, _ = normalize_required_rich_payload({"type": "report", "blocks": BLOCKS})
    lamp, bar, process = [model_frames(b, "en") for b in payload["blocks"]]
    assert "1 A · 6 W" in lamp and "0 A · 0 W" in lamp
    assert "2/4" in bar and "1/2" in bar and bar.count("<rect") == 6
    assert process.index("Prepare a draft.") < process.index("Read the draft.")


def test_motion_frames() -> None:
    blocks = json.loads((Path(__file__).parents[1] / "fixtures/orbit-waves.json").read_text())
    payload, _ = normalize_required_rich_payload({"blocks": blocks})
    orbit, waves = [model_frames(block, "en") for block in payload["blocks"]]
    assert "5.20 yr" in orbit and "8.00 yr" in orbit
    assert "2 Hz · λ = 2 m" in waves and "4 Hz · λ = 1 m" in waves


def test_matter_and_moments() -> None:
    blocks = json.loads((Path(__file__).parents[1] / "fixtures/particles-lever.json").read_text())
    payload, _ = normalize_required_rich_payload({"blocks": blocks})
    particles, lever = [model_frames(block, "cs") for block in payload["blocks"]]
    assert [s.count("<circle") for s in particles.split("</svg>")[:-1]] == [24, 24, 24]
    assert "Rovnováha: 4 N × 2 m = 2 N × 4 m = 8 N·m" in lever
    assert "Převažuje vlevo: 8 N·m > 4 N·m" in lever


@pytest.mark.parametrize("degrees", [60, 89, 90, 91])
def test_angle_markers_in_both_print_frames(degrees: int) -> None:
    block = {**BLOCKS[0], "parameters": {"name": "angle", "degrees": degrees}}
    frames = model_frames(block, "en")
    assert frames.count("<rect") == (4 if degrees == 90 else 2)
    assert frames.count("A50 50") == (0 if degrees == 90 else 2)


def test_water_angle_cell_print() -> None:
    blocks = json.loads((Path(__file__).parents[1] / "fixtures/water-angle-cell.json").read_text())
    payload, _ = normalize_required_rich_payload({"blocks": blocks})
    water, angle, cell = [model_frames(block, "cs") for block in payload["blocks"]]
    assert "Řeka" in water and "Podzemní voda" in water
    assert "60° · délka 5" in angle and "60° · délka 3" in angle
    assert "5 Chloroplast" in cell and "Živočišná buňka" in cell


def test_circle_comparison() -> None:
    block = {**BLOCKS[1], "parameters": dict(name="fractions", shape="circle", parts=8, selected=5)}
    payload, _ = normalize_required_rich_payload({"blocks": [block]})
    frame = model_frames(payload["blocks"][0], "cs")
    assert "5/8" in frame and "1/2" in frame and frame.count("<path") == 10
