import { describe, expect, it } from 'vitest';
import { COPY, buildGraph } from './genealogy';
import { FAN_RINGS, layoutAncestorFan, layoutDescendantFan, sectorLabel, type FanLayout } from './fan';

const UNKNOWN = { father: 'father unknown', mother: 'mother unknown' };
const rows = (pairs: string[][]) => pairs.map(([child, parent, relation]) => ({ child, parent, relation }));

/** Mid angle of a wedge from its path's first two arc points, in degrees clockwise from the top. */
function angles(path: string) {
  const numbers = [...path.matchAll(/-?[\d.]+/g)].map((match) => Number(match[0]));
  // M x0 y0 A r r 0 large sweep x1 y1 ...
  const [x0, y0, , , , , , x1, y1] = numbers;
  const deg = (x: number, y: number) => ((Math.atan2(x, -y) * 180) / Math.PI + 360) % 360;
  return { from: deg(x0, y0), to: deg(x1, y1) };
}
const wedge = (layout: FanLayout, id: string) => layout.wedges.find((item) => item.id === id)!;

describe('ancestor fan', () => {
  const people = [
    { id: 'me', name: 'Me', birth: '1990', gender: 'M' },
    { id: 'dad', name: 'Dad', gender: 'M' }, { id: 'mum', name: 'Mum', gender: 'F' },
    { id: 'dad-dad', name: 'Paternal grandfather', gender: 'M' }, { id: 'dad-mum', name: 'Paternal grandmother', gender: 'F' },
    { id: 'mum-mum', name: 'Maternal grandmother', gender: 'F' },
  ];
  // Mother listed first: slots follow gender, not row order.
  const parents = rows([['me', 'mum'], ['me', 'dad'], ['dad', 'dad-dad'], ['dad', 'dad-mum'], ['mum', 'mum-mum']]);
  const layout = layoutAncestorFan(buildGraph(people, parents, [], COPY.en), 'me', UNKNOWN);

  it('puts the father on the left half and the mother on the right, clockwise from the bottom', () => {
    expect(angles(wedge(layout, 'dad').path)).toEqual({ from: 180, to: 0 });
    expect(angles(wedge(layout, 'mum').path)).toEqual({ from: 0, to: 180 });
    expect(angles(wedge(layout, 'dad-dad').path)).toEqual({ from: 180, to: 270 });
    expect(angles(wedge(layout, 'dad-mum').path)).toEqual({ from: 270, to: 0 });
    expect(angles(wedge(layout, 'mum-mum').path)).toEqual({ from: 90, to: 180 });
  });

  it('shows the unknown parent of a known person as an empty slot naming who is missing', () => {
    const empty = layout.wedges.filter((item) => item.id === null);
    // The maternal grandfather is missing beside a known grandmother; great-grandparents are all unknown.
    expect(empty.find((item) => item.generation === 2)).toMatchObject({ missing: 'father', label: { lines: ['father unknown'] } });
    expect(empty.filter((item) => item.generation === 3)).toHaveLength(6);
    expect(empty.filter((item) => item.generation === 3).every((item) => item.missing === null)).toBe(true);
    expect(layout.radius).toBe(FAN_RINGS.slice(0, 4).reduce((sum, width) => sum + width, 0));
  });

  it('gives each great-grandparent line its own colour branch, kept by their ancestors', () => {
    const deep = [...people, { id: 'gg', name: 'Great-grandfather', gender: 'M' }, { id: 'ggg', name: 'Great-great-grandmother', gender: 'F' }];
    const graph = buildGraph(deep, [...parents, ...rows([['mum-mum', 'gg'], ['gg', 'ggg']])], [], COPY.en);
    const fan = layoutAncestorFan(graph, 'me', UNKNOWN);
    // Mother's mother's father is the 7th of 8 great-grandparent slots (index 6).
    expect(wedge(fan, 'gg').branch).toBe(6);
    expect(wedge(fan, 'ggg').branch).toBe(6);
    expect(wedge(fan, 'mum').branch).toBe(-1);
  });

  it('stops at the generation limit, with every label readable from left to right', () => {
    const chain = Array.from({ length: 12 }, (_, index) => ({ id: `p${index}`, name: `Person ${index}`, gender: index % 2 ? 'F' : 'M' }));
    const graph = buildGraph(chain, chain.slice(1).map((person, index) => ({ child: `p${index}`, parent: person.id })), [], COPY.en);
    const fan = layoutAncestorFan(graph, 'p0', UNKNOWN);
    expect(Math.max(...fan.wedges.map((item) => item.generation))).toBe(8);
    expect(fan.wedges.some((item) => item.id === 'p9')).toBe(false);
    const labels = fan.wedges.flatMap((item) => (item.label ? [item.label] : []));
    expect(labels.length).toBeGreaterThan(5);
    for (const label of labels) expect(Math.abs(label.rotate)).toBeLessThanOrEqual(90);
  });
});

describe('descendant fan', () => {
  const people = ['root', 'a', 'b', 'a1', 'a2', 'a3', 'b1'].map((id) => ({ id, name: id }));
  const parents = rows([['a', 'root'], ['b', 'root'], ['a1', 'a'], ['a2', 'a'], ['a3', 'a'], ['b1', 'b']]);
  const layout = layoutDescendantFan(buildGraph(people, parents, [], COPY.en), 'root');

  it('sizes each child by the people at the edge of its line', () => {
    // a has three children, b one: a takes three quarters of the circle.
    const a = angles(wedge(layout, 'a').path), b = angles(wedge(layout, 'b').path);
    expect(a).toEqual({ from: 180, to: 90 });
    expect(b).toEqual({ from: 90, to: 180 });
    expect(wedge(layout, 'a1').branch).toBe(wedge(layout, 'a').branch);
    expect(wedge(layout, 'b1').branch).not.toBe(wedge(layout, 'a').branch);
  });

  it('draws a single child as a full ring', () => {
    const graph = buildGraph(people, rows([['a', 'root']]), [], COPY.en);
    const path = wedge(layoutDescendantFan(graph, 'root'), 'a').path;
    expect(path.match(/A/g)).toHaveLength(4);
    // The point the camera reveals for keyboard focus lies on the ring, not in its hole.
    const { anchor } = wedge(layoutDescendantFan(graph, 'root'), 'a');
    expect(Math.hypot(anchor.x, anchor.y)).toBe(FAN_RINGS[0] + FAN_RINGS[1] / 2);
  });
});

describe('wedge labels', () => {
  it('reads along a wide sector and turns upright in the bottom half', () => {
    const top = sectorLabel('Anna Nováková', '1900–1980', 150, 220, -0.4, 0.4, 14)!;
    expect(top.rotate).toBe(0);
    expect(top.lines).toEqual(['Anna Nováková', '1900–1980']);
    const bottom = sectorLabel('Anna Nováková', '1900–1980', 150, 220, Math.PI - 0.4, Math.PI + 0.4, 14)!;
    expect(bottom.rotate).toBe(0);
    expect(bottom.y).toBeGreaterThan(0);
  });

  it('reads along the radius in a narrow sector, left to right on both halves', () => {
    const right = sectorLabel('Jan Novák', '1850', 500, 600, Math.PI / 2 - 0.05, Math.PI / 2 + 0.05, 12)!;
    expect(right.rotate).toBe(0);
    const left = sectorLabel('Jan Novák', '1850', 500, 600, (3 * Math.PI) / 2 - 0.05, (3 * Math.PI) / 2 + 0.05, 12)!;
    expect(left.rotate).toBe(0);
    expect(left.x).toBeLessThan(0);
  });

  it('leaves a sector too small for readable text empty', () => {
    expect(sectorLabel('Bartoloměj Vymazal', '1700–1760', 700, 710, 0, 0.002, 12)).toBeNull();
  });
});
