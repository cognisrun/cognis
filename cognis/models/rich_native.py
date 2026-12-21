"""Versioned, closed Rich model registry. Only authored inputs are persisted."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Parameters(BaseModel):
    """No executable options, reader state or extension keys."""

    model_config = ConfigDict(extra="forbid", strict=True)


class Circuit(Parameters):
    """Ideal constant resistance lamp."""

    name: Literal["circuit"]
    voltage: int = Field(6, ge=1, le=12)
    resistance: int = Field(6, ge=1, le=24)
    closed: bool = True
    simple: bool = False


class Fractions(Parameters):
    """Equal pieces of a fixed whole."""

    name: Literal["fractions"]
    shape: Literal["bar", "circle"] = "bar"
    parts: int = Field(4, ge=2, le=12)
    selected: int = Field(2, ge=0, le=12)

    @model_validator(mode="after")
    def check_whole(self) -> Self:
        """Selection cannot exceed one whole."""
        if self.selected > self.parts:
            raise ValueError("selected must not exceed parts")
        return self


class Orbit(Parameters):
    """Circular test-particle orbit in AU and solar masses."""

    name: Literal["orbit"]
    mass: int = Field(1, ge=1, le=4)
    radius: int = Field(2, ge=2, le=4)
    simple: bool = False


class Waves(Parameters):
    """Transverse wave at 4 m/s, frequency in Hz and amplitude in cm."""

    name: Literal["waves"]
    frequency: int = Field(2, ge=1, le=4)
    amplitude: int = Field(30, ge=10, le=50)
    simple: bool = False


class Particles(Parameters):
    """Schematic motion within a chosen phase."""

    name: Literal["particles"]
    state: Literal["solid", "liquid", "gas"] = "solid"
    heated: bool = False
    simple: bool = False


class Lever(Parameters):
    """Downward force in N against 4 N at 2 m."""

    name: Literal["lever"]
    force: int = Field(2, ge=1, le=8)
    distance: int = Field(4, ge=1, le=4)
    simple: bool = False


class WaterCycle(Parameters):
    """Trace one of two return paths."""

    name: Literal["water_cycle"]
    route: Literal["river", "groundwater"] = "river"
    simple: bool = False


class Angle(Parameters):
    """Opening in degrees and visible arm length in diagram units."""

    name: Literal["angle"]
    degrees: int = Field(60, ge=0, le=180)
    length: int = Field(5, ge=3, le=6)
    simple: bool = False


class Cell(Parameters):
    """Compare a leaf cell and a typical nucleated animal cell."""

    name: Literal["cell"]
    kind: Literal["plant", "animal"] = "plant"
    simple: bool = False


class Stage(Parameters):
    """One named node in a directed sequence."""

    label: Label
    explanation: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]


class Process(Parameters):
    """Each step highlights its own node, in forward order."""

    name: Literal["process"]
    steps: list[Stage] = Field(min_length=2, max_length=6)

    @model_validator(mode="after")
    def unique_labels(self) -> Self:
        """Ensure distinct navigation targets."""
        if len({s.label.casefold() for s in self.steps}) != len(self.steps):
            raise ValueError("use distinct node labels")
        return self


class NativeBlock(Parameters):
    """Fixed v1 registry shared by admission and export."""

    type: Literal["model"]
    title: Label
    version: Literal[1]
    description: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
        | None
    ) = None
    change_description: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
        | None
    ) = None
    parameters: (
        Circuit
        | Fractions
        | Process
        | Orbit
        | Waves
        | Particles
        | Lever
        | WaterCycle
        | Angle
        | Cell
    ) = Field(discriminator="name")
