// @vitest-environment jsdom
import { render, screen } from '@testing-library/svelte';
import { expect, it } from 'vitest';

import { itemCopy } from '$lib/items/copy';
import { rowNotes } from '$lib/items/notes';
import ItemNotes from './ItemNotes.svelte';

it('names who wrote a note on another instance by name and handle', () => {
  const entry = (id: string, author: string, more: object = {}) => ({ id, text: `Text of ${id}`, author, at: '2026-05-01T08:00:00Z', edited: false, mine: false, ...more });
  const notes = rowNotes([
    entry('one', 'Bob Example', { author_handle: '@bob@b.example.org' }),
    entry('two', 'alice@example.com'),
    entry('three', 'Dora Example', { author_handle: '@dora@a.example.org', mine: true }),
  ]);
  render(ItemNotes, { draftKey: 'k', notes, copy: itemCopy('en'), when: () => 'today' } as never);
  const heads = [...document.querySelectorAll('.note-meta')].map((head) => head.textContent?.replace(/\s+/g, ' ').trim());
  expect(heads).toEqual(['Bob Example @bob@b.example.org · today', 'alice@example.com · today', 'You · today']);
  expect(screen.getByText('@bob@b.example.org').tagName).toBe('BDI');
});
