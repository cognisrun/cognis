"""Static model comparisons for PDF and script-free readers."""

from __future__ import annotations

import math
from html import escape
from typing import Any

from cognis.models.rich_native import (
    Angle,
    Cell,
    Circuit,
    Fractions,
    Lever,
    NativeBlock,
    Orbit,
    Particles,
    WaterCycle,
    Waves,
)


def _bar(n: int, d: int) -> str:
    pieces = "".join(
        f'<rect x="{i * 300 / d}" y="1" width="{300 / d}" height="22" '
        f'rx="4" fill="{"#126965" if i < n else "#daeae8"}" stroke="white"/>'
        for i in range(d)
    )
    return (
        f'<div>{n}/{d} <svg xmlns="http://www.w3.org/2000/svg" width="300" height="24" '
        f'viewBox="0 0 300 24">{pieces}<path d="M150 0V24" stroke="#152e38" '
        'stroke-dasharray="3 2"/></svg></div>'
    )


def _circle(n: int, d: int) -> str:
    angle = math.tau / d
    end = f"{60 * math.sin(angle):.4f} {-60 * math.cos(angle):.4f}"
    slices = "".join(
        f'<path transform="rotate({360 * i / d})" d="M0 0V-60A60 60 0 0 1 {end}Z" '
        f'fill="{"#126965" if i < n else "#daeae8"}" stroke="white" stroke-width="2"/>'
        for i in range(d)
    )
    return (
        '<div style="display:inline-block;width:48%;text-align:center">'
        '<svg xmlns="http://www.w3.org/2000/svg" width="130" height="130" '
        'viewBox="0 0 130 130"><g transform="translate(65 65)">'
        '<circle r="63" stroke="#126965" fill="white"/>'
        f"{slices}</g></svg><br>{n}/{d}</div>"
    )


def _lamp(p: Circuit, closed: bool, cs: bool) -> str:
    power = p.voltage**2 / p.resistance if closed else 0
    label = (
        ("Sepnuto: žárovka svítí" if cs else "Closed: lamp on")
        if closed
        else ("Rozepnuto: žárovka nesvítí" if cs else "Open: lamp off")
    )
    if not p.simple:
        current = p.voltage / p.resistance if closed else 0
        values = f"{p.voltage} V · {p.resistance} Ω · {current:.3g} A · {power:.3g} W"
        label += " — " + (values.replace(".", ",") if cs else values)
    glow = ""
    if closed:
        strength = 0.16 + 0.84 * math.log1p(power) / math.log(145)
        glow = (
            '<defs><radialGradient id="warm"><stop stop-color="#ffdf53"/>'
            '<stop offset="1" stop-color="#ffaf24" stop-opacity="0"/></radialGradient></defs>'
            f'<circle cx="238" cy="82" r="82" stroke="none" fill="url(#warm)" opacity="{strength}"/>'
            '<path d="M238 22V31 M195 40l7 7 M280 40l-7 7 M290 82h9 M280 121l-6-6" '
            'stroke="#e99920" stroke-width="4"/>'
        )
    return (
        '<div style="display:inline-block;width:49%;text-align:center;vertical-align:top">'
        '<svg xmlns="http://www.w3.org/2000/svg" width="246" height="154" '
        'viewBox="0 0 320 200" stroke="#243842" fill="none" stroke-linecap="round" '
        f'stroke-width="3">{glow}'
        '<path d="M48 140V156Q48 174 66 174H224Q242 174 242 156V134 '
        'M218 134H194V46H155 M95 46H48V70"/>'
        '<rect x="39" y="62" width="18" height="10" rx="3" fill="#daeae8"/>'
        '<rect x="26" y="70" width="44" height="70" rx="8" fill="#126965"/>'
        '<rect x="26" y="70" width="44" height="24" rx="6" fill="#ffb365"/>'
        '<path d="M42 82H54M48 76V88"/><path d="M42 128H54" stroke="white"/>'
        '<rect x="79" y="44" width="92" height="18" rx="8" fill="#daeae8"/>'
        '<circle cx="155" cy="46" r="7" fill="#ffb365"/>'
        f'<path d="M95 46L155 {46 if closed else 13}" stroke-width="9"/>'
        f'<circle cx="155" cy="{46 if closed else 13}" r="10" fill="#126965"/>'
        '<g transform="translate(238 82)">'
        '<path d="M-16 38C-16 26-36 24-36 0A36 36 0 1 1 36 0C36 24 16 26 16 38Z" '
        f'fill="{"#ffeb86" if closed else "#e8f1f0"}"/>'
        '<path d="M-8 39L-14-2L-7 6L0-4L7 6L14-2L8 39"/>'
        '<rect x="-20" y="37" width="40" height="22" rx="7" fill="#daeae8"/>'
        '<path d="M-17 46L17 42M-17 53L17 49"/></g></svg>'
        f"<br>{label}</div>"
    )


def _comparison(scene: str, caption: str) -> str:
    return (
        '<div style="display:inline-block;width:48%;text-align:center;vertical-align:top">'
        '<svg width="100%" viewBox="0 0 320 256" xmlns="http://www.w3.org/2000/svg">'
        '<rect width="320" height="256" rx="18" fill="#e1eff8"/>'
        f"{scene}</svg><br>{caption}</div>"
    )


def _orbit(p: Orbit, radius: int, cs: bool) -> str:
    rings = "".join(
        f'<circle r="{r * 25}" fill="none" stroke="#146590" '
        + ('stroke-width="2"/>' if r == radius else 'stroke-dasharray="3 6" opacity=".3"/>')
        for r in (2, 3, 4)
    )
    period = f"{math.sqrt(radius**3 / p.mass):.2f}"
    caption = f"{radius} AU · " + (f"{period.replace('.', ',')} r." if cs else f"{period} yr")
    return _comparison(
        f'<g transform="translate(160 128)">{rings}'
        '<circle r="30" fill="#ffce54" opacity=".32"/>'
        f'<circle r="{13 + p.mass}" fill="#ffbd39" stroke="#ca650d"/>'
        '<path d="M-9 -4Q-7 -10 1 -10" fill="none" stroke="#fff9cd" stroke-width="3"/>'
        f'<g transform="rotate(-38) translate({radius * 25} 0)">'
        '<path d="M-12 0H-30m6 -5l-6 5 6 5" stroke="#172943" fill="none" stroke-width="3"/>'
        '<path d="M0 12V38m-5 -6 5 6 5 -6" stroke="#146590" fill="none" stroke-width="3"/>'
        '<circle r="11" fill="#3095ee" stroke="#193d66" stroke-width="2"/>'
        '<path d="M-9 -4Q-6 -11 1 -10L4 -6 -2 -1 -3 4 -8 2ZM4 1L10 -2Q11 6 3 9L1 5Z" '
        'fill="#a4eb95"/></g></g>',
        caption,
    )


def _wave(p: Waves, frequency: int, cs: bool) -> str:
    width = 288 / frequency
    points = " ".join(
        f"{16 + x},{128 - p.amplitude * math.sin(math.tau * x / width):.2f}"
        for x in range(0, 289, 2)
    )
    length = f"{4 / frequency:.3g}"
    return _comparison(
        '<path d="M16 128H304M160 72V184" stroke="#597588" stroke-dasharray="4 4"/>'
        f'<path d="M16 55v-9h{width}v9" fill="none" stroke="#172943" stroke-width="2"/>'
        f'<polyline points="{points}" stroke="#146590" stroke-width="6" fill="none"/>'
        f'<circle cx="{16 + width / 4}" cy="{128 - p.amplitude}" r="5" fill="white" stroke="#146590"/>'
        '<circle cx="160" cy="128" r="10" fill="#ffb534" stroke="#7b4112" stroke-width="2"/>'
        '<circle cx="157" cy="125" r="3" fill="#fff3c9"/>'
        '<path d="M200 205H296l-8 -6m8 6 -8 6" stroke="#146590" stroke-width="3" fill="none"/>',
        f"{frequency} Hz · λ = {length.replace('.', ',') if cs else length} m",
    )


def _particles(cs: bool) -> str:
    labels = (
        ("Pevná látka · kmitání", "Kapalina · posouvání", "Plyn · volný pohyb")
        if cs
        else ("Solid · vibrate", "Liquid · slide", "Gas · fly freely")
    )
    frames = []
    for stage, label in enumerate(labels):
        dots = []
        for i in range(24):
            row, col = divmod(i, 6)
            x = 160 + (col - 2.5) * (22, 30, 45)[stage] + stage * (i * 7 % 11 - 5)
            y = 222 - row * (22, 26, 60)[stage] + stage * (i * 3 % 9 - 4)
            color = "#ffb534" if i == 14 else "#20b2aa"
            dots.append(f'<circle cx="{x}" cy="{y}" r="9" stroke="#174452" fill="{color}"/>')
        frames.append(
            '<div style="display:inline-block;width:33%;text-align:center">'
            '<svg width="100%" viewBox="0 0 320 256" xmlns="http://www.w3.org/2000/svg">'
            '<rect x="12" y="12" width="296" height="232" rx="18" fill="#e1eff8"/>'
            f"{''.join(dots)}</svg><br>{label}</div>"
        )
    return "".join(frames)


def _lever(force: int, distance: int, cs: bool) -> str:
    moment = force * distance
    tilt = (moment > 8) - (moment < 8)
    labels = (
        ("Převažuje vlevo", "Rovnováha", "Převažuje vpravo")
        if cs
        else ("Left side drops", "Balanced", "Right side drops")
    )
    x = 160 + distance * 32
    equation = (
        f"8 N·m {'&lt;' if tilt > 0 else '>'} {moment} N·m"
        if tilt
        else f"4 N × 2 m = {force} N × {distance} m = 8 N·m"
    )
    return _comparison(
        '<path d="M160 128L120 210H200Z" fill="#087575"/>'
        f'<g transform="rotate({tilt * 10} 160 128)">'
        '<rect x="16" y="120" width="288" height="16" fill="#ad6936"/>'
        '<circle cx="160" cy="128" r="10" fill="#ffb534"/>'
        '<rect x="81" y="95" width="30" height="25" fill="#3576ad"/>'
        f'<rect x="{x - 15}" y="95" width="30" height="25" fill="#dc7219"/>'
        f'<path transform="rotate({-tilt * 10} 96 90)" d="M96 62V90l-7-8m7 8 7-8" stroke="#172943" stroke-width="3" fill="none"/>'
        f'<path transform="rotate({-tilt * 10} {x} 90)" d="M{x} {90 - force * 7}V90l-7-8m7 8 7-8" stroke="#172943" stroke-width="3" fill="none"/></g>',
        f"{labels[tilt + 1]}: {equation}"
        + (f"<br>4 N × 2 m · {force} N × {distance} m" if tilt else ""),
    )


def _angle(degrees: int, length: int, cs: bool) -> str:
    radians = math.radians(degrees)
    if degrees == 90:
        marker = '<rect x="160" y="163" width="21" height="21" fill="none" stroke="#17334c" stroke-width="2"/>'
    else:
        x, y = 160 + 50 * math.cos(radians), 184 - 50 * math.sin(radians)
        marker = (
            f'<path d="M160 184H210A50 50 0 0 0 {x:.3f} {y:.3f}Z" '
            'fill="#ffdb90" stroke="#d96d12" stroke-width="2"/>'
        )
    return _comparison(
        '<path d="M22 184H298M160 184V40" stroke="#506878" stroke-dasharray="5 4" fill="none"/>'
        f"{marker}"
        '<text x="160" y="30" text-anchor="middle">90°</text>'
        f'<path d="M160 184h{length * 21}" stroke="#13649c" stroke-width="7"/>'
        f'<path transform="rotate({-degrees} 160 184)" d="M160 184h{length * 21}" stroke="#d96d12" stroke-width="7"/>'
        '<circle cx="160" cy="184" r="6" fill="#152d47"/>',
        f"{degrees}° · {'délka' if cs else 'length'} {length}",
    )


def _cell(plant: bool, cs: bool) -> str:
    boundary = (
        '<rect x="18" y="18" width="284" height="220" rx="34" fill="#d2edbe" stroke="#24713b" stroke-width="10"/>'
        '<rect x="30" y="30" width="260" height="196" rx="24" fill="#fffadc" stroke="#137876" stroke-width="4"/>'
        '<ellipse cx="198" cy="66" rx="38" ry="20" fill="#54b97f"/>'
        '<rect x="170" y="97" width="102" height="108" rx="30" fill="#8cdfe1"/>'
        if plant
        else '<ellipse cx="160" cy="128" rx="135" ry="98" fill="#ffe5dc" stroke="#137876" stroke-width="4"/>'
    )
    points = [(90, 115), (160, 30), (136, 190), (18, 70), (198, 66), (220, 150)]
    markers = "".join(
        f'<circle cx="{x}" cy="{y}" r="13" fill="white" stroke="#17334c"/>'
        f'<text x="{x}" y="{y + 6}" font-size="18" text-anchor="middle">{i}</text>'
        for i, (x, y) in enumerate(points[: 6 if plant else 3], 1)
    )
    labels = ("Buňka listu", "Živočišná buňka") if cs else ("Leaf cell", "Animal cell")
    return _comparison(
        boundary + '<circle cx="90" cy="115" r="38" fill="#be8fdb"/>'
        '<ellipse cx="136" cy="190" rx="32" ry="17" fill="#ffa330"/>' + markers,
        labels[0 if plant else 1],
    )


def _water(cs: bool) -> str:
    labels = (
        ("Vypařování", "Kondenzace", "Srážky", "Řeka", "Podzemní voda")
        if cs
        else ("Evaporation", "Condensation", "Precipitation", "River", "Groundwater")
    )
    return (
        '<svg width="100%" viewBox="0 0 540 225" xmlns="http://www.w3.org/2000/svg">'
        '<rect width="540" height="225" rx="18" fill="#e1eff8"/>'
        '<circle cx="45" cy="42" r="22" fill="#ffb534"/>'
        '<ellipse cx="310" cy="46" rx="136" ry="28" fill="white"/>'
        '<path d="M0 155H240V225H0Z" fill="#7ec6ed"/>'
        '<path d="M130 178L440 101L540 149V225H145Z" fill="#efcf98" stroke="#56794b" stroke-width="4"/>'
        '<g stroke="#174d71" stroke-width="3" fill="none">'
        '<path d="M89 164Q65 46 194 46" stroke="#4682b4" stroke-dasharray="5 6"/>'
        '<path d="M185 39l9 7-9 7" stroke="#4682b4"/>'
        '<path d="M403 54V111l-7-9m7 9 7-9"/>'
        '<path d="M402 114L145 176l9-10m-9 10 12 4M403 115Q442 214 149 206l10-7m-10 7 10 7"/></g>'
        f'<text x="96" y="99">{labels[0]}</text><text x="248" y="50">{labels[1]}</text>'
        f'<text x="410" y="87">{labels[2]}</text><text x="263" y="137">{labels[3]}</text>'
        f'<text x="205" y="186">{labels[4]}</text></svg>'
    )


def model_frames(block: dict[str, Any], language: str | None) -> str:
    """Compare reference states without executing reader code."""
    p = NativeBlock.model_validate(block).parameters
    cs = language == "cs"
    if isinstance(p, WaterCycle):
        return _water(cs)
    if isinstance(p, Angle):
        return _angle(p.degrees, p.length, cs) + _angle(p.degrees, 6 if p.length == 3 else 3, cs)
    if isinstance(p, Cell):
        key = (
            "1 Jádro · 2 Membrána · 3 Mitochondrie<br>4 Buněčná stěna · 5 Chloroplast · 6 Centrální vakuola"
            if cs
            else "1 Nucleus · 2 Membrane · 3 Mitochondrion<br>4 Cell wall · 5 Chloroplast · 6 Central vacuole"
        )
        return _cell(True, cs) + _cell(False, cs) + f"<p>{key}</p>"
    if isinstance(p, Particles):
        return _particles(cs)
    if isinstance(p, Lever):
        comparison = (
            (2, 2)
            if p.force * p.distance == 8
            else (8 // p.distance, p.distance)
            if 8 % p.distance == 0
            else (2, 4)
        )
        return _lever(p.force, p.distance, cs) + _lever(*comparison, cs)
    if isinstance(p, Orbit):
        return _orbit(p, p.radius, cs) + _orbit(p, 4 if p.radius != 4 else 2, cs)
    if isinstance(p, Waves):
        return _wave(p, p.frequency, cs) + _wave(p, 4 if p.frequency != 4 else 1, cs)
    if isinstance(p, Circuit):
        return _lamp(p, True, cs) + _lamp(p, False, cs)
    if isinstance(p, Fractions):
        draw = _circle if p.shape == "circle" else _bar
        return draw(p.selected, p.parts) + draw(1, 2)
    return (
        '<ol style="list-style:none;padding-left:14px">'
        + "".join(
            '<li style="border-left:2px solid #126965;padding:4px 0 8px 20px">'
            '<span style="display:inline-block;margin-left:-34px;margin-right:8px;'
            "width:26px;line-height:26px;border-radius:50%;text-align:center;"
            f'background:#126965;color:white">{i}</span>'
            f"<strong>{escape(s.label)}</strong> · {escape(s.explanation)}</li>"
            for i, s in enumerate(p.steps, 1)
        )
        + "</ol>"
    )
