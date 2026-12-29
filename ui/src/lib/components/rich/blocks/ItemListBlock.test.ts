import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import type { RichBlock } from '$lib/rich-deliverable';
import Harness from './ItemListBlock.harness.test.svelte';

const rows = [
  { id: 'a', title: 'Write the draft', status: 'doing', owner: 'Alice' },
  { id: 'b', title: 'Review the draft', status: 'todo', owner: 'Bob' },
  { id: 'c', title: 'Publish', status: 'doing', owner: 'Bob' },
];
const move = {
  run: 'set_status', inputs: { id: 'id' }, value_input: 'status',
  targets: [{ value: 'todo', label: 'To do' }, { value: 'doing', label: 'Doing' }, { value: 'done', label: 'Done' }],
};
const board = (group: Record<string, unknown>): RichBlock => ({
  type: 'data_table', layout: 'items', row_key: 'id', id: 'board',
  item: { title_column: 'title', group: { column: 'status', layout: 'columns', move, ...group } },
}) as unknown as RichBlock;

const columnsOf = (container: HTMLElement) => [...container.querySelectorAll<HTMLElement>('.board-column')].map((column) => ({
  value: column.dataset.itemGroup,
  name: column.querySelector('.board-column-head .item-group-name')?.textContent,
  count: column.querySelector('[data-item-group-count]')?.textContent,
  rows: [...column.querySelectorAll('.item-title')].map((title) => title.textContent),
}));

describe('item board', () => {
  it('shows the move targets as columns in order, with an empty one, then other values', () => {
    const { container } = render(Harness, { block: board({}), rows: [...rows, { id: 'd', title: 'Idea', status: 'parked' }], runs: [] });
    expect(columnsOf(container)).toEqual([
      { value: 'todo', name: 'To do', count: '1', rows: ['Review the draft'] },
      { value: 'doing', name: 'Doing', count: '2', rows: ['Write the draft', 'Publish'] },
      { value: 'done', name: 'Done', count: '0', rows: [] },
      { value: 'parked', name: 'parked', count: '1', rows: ['Idea'] },
    ]);
  });

  it('keeps its columns when there are no rows', () => {
    const { container } = render(Harness, { block: board({}), rows: [], runs: [] });
    expect(columnsOf(container).map((column) => column.value)).toEqual(['todo', 'doing', 'done']);
  });

  it('splits the rows into lanes that each hold every column, and collapses a lane', async () => {
    const { container } = render(Harness, { block: board({ lane_column: 'owner' }), rows, runs: [] });
    const lanes = [...container.querySelectorAll<HTMLElement>('[data-item-lane]')];
    expect(lanes.map((lane) => lane.dataset.itemLane)).toEqual(['Alice', 'Bob']);
    expect(lanes.map((lane) => [...lane.querySelectorAll('.board-column')].map((column) => column.querySelectorAll('.item-title').length)))
      .toEqual([[0, 1, 0], [1, 1, 0]]);
    await fireEvent.click(lanes[0].querySelector('[data-item-lane-toggle]')!);
    expect(container.querySelector('[data-item-lane="Alice"] .board-column')).toBeNull();
    expect(container.querySelectorAll('[data-item-lane="Bob"] .board-column')).toHaveLength(3);
  });

  it('moves a row with Move to… on a column with that column\'s value, empty columns included', async () => {
    const runs: Array<{ action: string; inputs: Record<string, unknown> }> = [];
    const { container } = render(Harness, { block: board({}), rows, runs });
    const card = container.querySelector<HTMLElement>('[data-item-key="b"]')!;
    card.focus();
    await fireEvent.keyDown(card, { key: 'm' });
    await fireEvent.click(await screen.findByRole('menuitem', { name: /Done/ }));
    await waitFor(() => expect(runs).toEqual([{ action: 'set_status', inputs: { id: 'b', status: 'done' } }]));
  });

  it('moves a row dropped on an empty column with that column\'s value', async () => {
    const runs: Array<{ action: string; inputs: Record<string, unknown> }> = [];
    const { container } = render(Harness, { block: board({}), rows, runs });
    const done = container.querySelector<HTMLElement>('.board-column[data-item-group="done"]')!;
    const original = document.elementFromPoint;
    // jsdom lays nothing out: the pointer is "over" the Done column, and scrolling is a no-op.
    document.elementFromPoint = () => done;
    Element.prototype.scrollIntoView = () => {};
    try {
      const grip = container.querySelector<HTMLElement>('[data-item-key="a"] .item-grip')!;
      await fireEvent.pointerDown(grip, { button: 0, clientX: 5, clientY: 5 });
      await fireEvent.pointerUp(window, { clientX: 400, clientY: 5 });
    } finally {
      document.elementFromPoint = original;
    }
    await waitFor(() => expect(runs).toEqual([{ action: 'set_status', inputs: { id: 'a', status: 'done' } }]));
  });
});
