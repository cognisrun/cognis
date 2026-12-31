/**
 * Sunburst layouts of the family tree: the focus in the centre disc, ancestors (two slots per
 * person, father first) or descendants (each child's share sized by its own descendants) in rings
 * around it. Angles run clockwise from the bottom, so the father's side fills the left half.
 */
import { lifeSpan, parentGroups, type Box, type Graph } from './genealogy';

export type FanKind = 'ancestors' | 'descendants';
/** Text of a wedge: centre point, rotation in degrees and one font size for every line. */
export interface FanLabel {
  x: number; y: number; rotate: number; size: number; lines: string[];
  /** The widest a line may render; the chart shrinks text that the estimate got wrong. */
  width: number;
}
export interface FanWedge {
  key: string;
  /** Person shown in the wedge; null for an ancestor slot the data does not know. */
  id: string | null;
  generation: number;
  path: string;
  /** A point inside the wedge (its radial and angular middle), where the camera brings it into view. */
  anchor: { x: number; y: number };
  /** Colour branch: 0–7 from the great-grandparents outwards (ancestors) or each child's line
   * (descendants); -1 for the neutral inner rings. `side` is the parents' half for those. */
  branch: number;
  side: number;
  label: FanLabel | null;
  /** An unknown parent whose partner is known: the slot names who is missing. */
  missing: 'father' | 'mother' | null;
}
export interface FanLayout { wedges: FanWedge[]; radius: number; bounds: Box; frame: Box }

/** Radius of the centre disc, then the width of each ring outwards. */
export const FAN_RINGS = [80, 70, 70, 80, 100, 110, 110, 100, 90];
export const MAX_FAN_ANCESTORS = 8;
export const MAX_FAN_DESCENDANTS = 6;
/** Below this font size (tree units) a wedge stays without text; zoom in to read it. */
const MIN_FONT = 2.4;
/** Average glyph advance in em, on the safe side for Czech names with capitals and diacritics. */
const CHAR_WIDTH = 0.6;
const LINE_HEIGHT = 1.2;
const TAU = Math.PI * 2;

const innerRadius = (generation: number) => FAN_RINGS.slice(0, generation).reduce((sum, width) => sum + width, 0);
const outerRadius = (generation: number) => innerRadius(generation + 1);
const point = (radius: number, angle: number) => [radius * Math.sin(angle), -radius * Math.cos(angle)];
const round = (value: number) => Math.round(value * 100) / 100;
const anchor = (r0: number, r1: number, a0: number, a1: number) => {
  const [x, y] = point((r0 + r1) / 2, (a0 + a1) / 2).map(round);
  return { x, y };
};
const xy = (radius: number, angle: number) => point(radius, angle).map(round).join(' ');
/** Degrees in (-180, 180]. */
const turn = (degrees: number) => round(degrees - 360 * Math.ceil((degrees - 180) / 360));

/** An annular sector from angle a0 to a1 (clockwise) between radii r0 and r1. */
export function sectorPath(r0: number, r1: number, a0: number, a1: number): string {
  if (a1 - a0 >= TAU - 1e-9) {
    // A full ring: two half arcs, since one arc cannot end where it starts.
    const ring = (r: number, sweep: number) => `M${xy(r, a0)}A${r} ${r} 0 1 ${sweep} ${xy(r, a0 + Math.PI)}A${r} ${r} 0 1 ${sweep} ${xy(r, a0)}Z`;
    return r0 > 0 ? `${ring(r1, 1)}${ring(r0, 0)}` : ring(r1, 1);
  }
  const large = a1 - a0 > Math.PI ? 1 : 0;
  return `M${xy(r1, a0)}A${r1} ${r1} 0 ${large} 1 ${xy(r1, a1)}L${xy(r0, a1)}A${r0} ${r0} 0 ${large} 0 ${xy(r0, a0)}Z`;
}

/** The name split into two lines at the space closest to its middle; null for one word. */
function splitName(name: string): [string, string] | null {
  const spaces = [...name.matchAll(/ /g)].map((match) => match.index!);
  if (!spaces.length) return null;
  const middle = spaces.reduce((best, index) => (Math.abs(index - name.length / 2) < Math.abs(best - name.length / 2) ? index : best));
  return [name.slice(0, middle), name.slice(middle + 1)];
}

/** The largest font size at which some arrangement of the lines fits a width x height box. */
function fit(name: string, span: string, width: number, height: number, maxSize: number): { size: number; lines: string[]; width: number } | null {
  const split = splitName(name);
  const options = [[name, span], ...(split ? [[...split, span]] : []), [name], ...(split ? [split] : [])]
    .map((lines) => lines.filter(Boolean));
  let best: { size: number; lines: string[]; score: number } | null = null;
  for (const lines of options) {
    const longest = Math.max(...lines.map((line) => line.length));
    const size = Math.min(maxSize, width / (longest * CHAR_WIDTH), height / (lines.length * LINE_HEIGHT));
    // The life span is worth a slightly smaller name.
    const score = span && lines.at(-1) === span ? size * 1.15 : size;
    if (size >= MIN_FONT && (!best || score > best.score)) best = { size, lines, score };
  }
  return best && { size: round(best.size), lines: best.lines, width: round(width) };
}

/** Text of a sector: along the ring where the sector is wider than deep, else along the radius;
 * always turned so it reads from left to right. */
export function sectorLabel(name: string, span: string, r0: number, r1: number, a0: number, a1: number, maxSize: number): FanLabel | null {
  if (r0 === 0) {
    const fitted = fit(name, span, r1 * 1.6, r1 * 1.2, maxSize);
    return fitted && { x: 0, y: 0, rotate: 0, ...fitted };
  }
  const angle = ((a0 + a1) / 2) % TAU, depth = r1 - r0, middle = r0 + depth / 2, sweep = a1 - a0;
  const [x, y] = point(middle, angle).map(round);
  const degrees = (angle * 180) / Math.PI;
  if (middle * sweep >= depth * 1.1) {
    // A straight line across the sector: it must stay inside the outer arc and the side edges.
    const half = Math.min(Math.sqrt(Math.max(0, r1 * r1 - (middle + depth * 0.25) ** 2)), middle * Math.tan(Math.min(sweep, 2.4) / 2));
    const fitted = fit(name, span, half * 2 * 0.9, depth * 0.78, maxSize);
    const upright = angle > Math.PI / 2 && angle < (3 * Math.PI) / 2;
    return fitted && { x, y, rotate: turn(upright ? degrees + 180 : degrees), ...fitted };
  }
  const fitted = fit(name, span, depth * 0.88, (r0 + depth * 0.15) * sweep * 0.9, maxSize);
  return fitted && { x, y, rotate: turn(angle > Math.PI ? degrees - 270 : degrees - 90), ...fitted };
}

const maxFont = (generation: number) => (generation === 0 ? 17 : generation <= 3 ? 14 : 12);

function centre(graph: Graph, focus: string): FanWedge {
  const person = graph.people.get(focus)!;
  return {
    key: `0:${focus}`, id: focus, generation: 0, path: sectorPath(0, FAN_RINGS[0], 0, TAU), anchor: { x: 0, y: 0 }, branch: -1, side: -1, missing: null,
    label: sectorLabel(person.name, lifeSpan(person), 0, FAN_RINGS[0], 0, TAU, maxFont(0)),
  };
}

function finish(wedges: FanWedge[], rings: number, framed: number): FanLayout {
  const radius = outerRadius(rings);
  const frameRadius = outerRadius(Math.min(rings, framed));
  return {
    wedges, radius,
    // A lone centre keeps room below it for the note that nobody is recorded.
    bounds: { left: -radius, top: -radius, right: radius, bottom: rings ? radius : radius + 52 },
    frame: { left: -frameRadius, top: -frameRadius, right: frameRadius, bottom: frameRadius },
  };
}

/** The person's own parents (birth, else the strongest group) as [father, mother] slots. */
function parentSlots(graph: Graph, id: string): [string | null, string | null] {
  const parents = parentGroups(graph, id)[0]?.parents ?? [];
  const mother = parents.find((parent) => graph.people.get(parent)?.gender === 'F') ?? null;
  const others = parents.filter((parent) => parent !== mother);
  return mother ? [others[0] ?? null, mother] : [others[0] ?? null, others[1] ?? null];
}

/**
 * Ancestor sunburst: generation g has 2^g slots; slot i holds the father (2i) and mother (2i + 1)
 * of the person in slot i of the generation before. Rings reach the deepest known ancestor, and one
 * ring further shows the empty slots of the outermost known people, up to `generations`.
 * `framed` is how many rings an opening view must show.
 */
export function layoutAncestorFan(
  graph: Graph, focus: string, unknown: { father: string; mother: string }, generations = MAX_FAN_ANCESTORS, framed = 4,
): FanLayout {
  if (!graph.people.has(focus)) return finish([], 0, 0);
  const wedges = [centre(graph, focus)];
  let row: (string | null)[] = [focus];
  let rings = 0;
  for (let generation = 1; generation <= generations && row.some(Boolean); generation += 1) {
    const next: (string | null)[] = [];
    for (const child of row) next.push(...(child ? parentSlots(graph, child) : [null, null]));
    rings = generation;
    const sweep = TAU / next.length, r0 = innerRadius(generation), r1 = outerRadius(generation);
    next.forEach((id, slot) => {
      const child = row[slot >> 1];
      if (!child) return;
      const a0 = Math.PI + slot * sweep, a1 = a0 + sweep;
      const branch = generation >= 3 ? slot >> (generation - 3) : -1;
      const side = slot >> (generation - 1);
      const person = id ? graph.people.get(id)! : null;
      const partner = next[slot ^ 1];
      const missing = !id && partner ? (slot % 2 === 0 ? 'father' : 'mother') : null;
      wedges.push({
        key: `${generation}:${slot}`, id, generation, path: sectorPath(r0, r1, a0, a1), anchor: anchor(r0, r1, a0, a1), branch, side, missing,
        label: person ? sectorLabel(person.name, lifeSpan(person), r0, r1, a0, a1, maxFont(generation))
          : missing ? sectorLabel(unknown[missing], '', r0, r1, a0, a1, maxFont(generation) * 0.85) : null,
      });
    });
    row = next;
  }
  return finish(wedges, rings, framed);
}

/**
 * Descendant sunburst: each child takes a share of its parent's arc in proportion to the people at
 * the edge of its own line (descendants without children or at the last shown generation).
 */
export function layoutDescendantFan(graph: Graph, focus: string, generations = MAX_FAN_DESCENDANTS, framed = 3): FanLayout {
  if (!graph.people.has(focus)) return finish([], 0, 0);
  const wedges = [centre(graph, focus)];
  const weights = new Map<string, number>();
  const kids = (id: string, depth: number, path: ReadonlySet<string>) =>
    depth < generations && !path.has(id) ? graph.children.get(id) ?? [] : [];
  const weight = (id: string, depth: number, path: ReadonlySet<string>): number => {
    const key = `${id}@${depth}`;
    const known = weights.get(key);
    if (known !== undefined) return known;
    const next = new Set(path).add(id);
    const list = kids(id, depth, path);
    const value = list.length ? list.reduce((sum, kid) => sum + weight(kid, depth + 1, next), 0) : 1;
    weights.set(key, value);
    return value;
  };
  let rings = 0;
  const place = (id: string, depth: number, a0: number, a1: number, path: ReadonlySet<string>, branch: number) => {
    const list = kids(id, depth, path);
    const total = list.reduce((sum, kid) => sum + weight(kid, depth + 1, new Set(path).add(id)), 0);
    const next = new Set(path).add(id);
    let cursor = a0;
    list.forEach((kid, index) => {
      const end = cursor + ((a1 - a0) * weight(kid, depth + 1, next)) / total;
      const generation = depth + 1, r0 = innerRadius(generation), r1 = outerRadius(generation);
      const person = graph.people.get(kid)!;
      const own = depth === 0 ? index : branch;
      rings = Math.max(rings, generation);
      wedges.push({
        key: `${generation}:${wedges.length}:${kid}`, id: kid, generation, path: sectorPath(r0, r1, cursor, end), anchor: anchor(r0, r1, cursor, end), branch: own % 8, side: -1, missing: null,
        label: sectorLabel(person.name, lifeSpan(person), r0, r1, cursor, end, maxFont(generation)),
      });
      place(kid, generation, cursor, end, next, own);
      cursor = end;
    });
  };
  place(focus, 0, Math.PI, Math.PI + TAU, new Set(), 0);
  return finish(wedges, rings, framed);
}
