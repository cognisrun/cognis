import { describe, expect, it } from 'vitest';

import { inOrder, SETTLE_MS, StableOrder } from './stable-order';

const at = (now: number, extra: Partial<Parameters<StableOrder['order']>[1]> = {}) => ({ now, interacting: false, ...extra });

describe('StableOrder', () => {
  it('starts with the order the data proposes', () => {
    expect(new StableOrder().order(['a', 'b', 'c'], at(0))).toEqual(['a', 'b', 'c']);
  });

  it('keeps the shown order while a new one waits, then takes it', () => {
    const order = new StableOrder();
    order.order(['a', 'b', 'c'], at(0));
    expect(order.order(['c', 'a', 'b'], at(100))).toEqual(['a', 'b', 'c']);
    expect(order.nextAt()).toBe(100 + SETTLE_MS);
    expect(order.order(['c', 'a', 'b'], at(100 + SETTLE_MS - 1))).toEqual(['a', 'b', 'c']);
    expect(order.order(['c', 'a', 'b'], at(100 + SETTLE_MS))).toEqual(['c', 'a', 'b']);
    expect(order.nextAt()).toBeNull();
  });

  it('holds the order while the person uses the list, however long', () => {
    const order = new StableOrder();
    order.order(['a', 'b'], at(0));
    expect(order.order(['b', 'a'], at(10, { interacting: true }))).toEqual(['a', 'b']);
    expect(order.order(['b', 'a'], at(60_000, { interacting: true }))).toEqual(['a', 'b']);
    expect(order.order(['b', 'a'], at(60_001))).toEqual(['b', 'a']);
  });

  it('takes a new order at once while the page is still assembling', () => {
    const settling = new StableOrder();
    settling.order(['a', 'b'], at(0));
    expect(settling.order(['b', 'a'], at(1, { settling: true }))).toEqual(['b', 'a']);
  });

  it('adds the next page at once, even while the person uses the list, and holds a row that lands above', () => {
    const order = new StableOrder();
    order.order(['a', 'b'], at(0));
    expect(order.order(['a', 'b', 'c', 'd'], at(10, { interacting: true }))).toEqual(['a', 'b', 'c', 'd']);
    expect(order.nextAt()).toBeNull();
    // A row that sorts above the ones shown moves them, so it waits until the person lets go.
    expect(order.order(['n', 'a', 'b', 'c', 'd', 'e'], at(20, { interacting: true }))).toEqual(['a', 'b', 'c', 'd', 'e']);
    expect(order.order(['n', 'a', 'b', 'c', 'd', 'e'], at(20 + SETTLE_MS))).toEqual(['n', 'a', 'b', 'c', 'd', 'e']);
  });

  it('drops what disappeared at once and holds what appeared until the order is taken', () => {
    const order = new StableOrder();
    order.order(['a', 'b', 'c'], at(0));
    expect(order.order(['n', 'a', 'c'], at(10))).toEqual(['a', 'c']);
    expect(order.order(['n', 'a', 'c'], at(10 + SETTLE_MS))).toEqual(['n', 'a', 'c']);
  });

  it('shows the first rows that arrive after an empty list without waiting', () => {
    const order = new StableOrder();
    expect(order.order([], at(0))).toEqual([]);
    expect(order.order(['a', 'b'], at(5))).toEqual(['a', 'b']);
  });
});

describe('inOrder', () => {
  it('orders items by key and leaves out those not yet shown', () => {
    const items = [{ id: 'a' }, { id: 'b' }, { id: 'new' }];
    expect(inOrder(items, (item) => item.id, ['b', 'a'])).toEqual([{ id: 'b' }, { id: 'a' }]);
  });
});
