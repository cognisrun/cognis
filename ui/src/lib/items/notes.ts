import { listCell } from './view';

/** One entry of a row's notes (`ItemNotes.list_column` in cognis/models/rich_items.py). */
export interface ItemNote {
  id: string;
  text: string;
  author: string;
  /** Set when somebody wrote it, or reads it, on another Cognis instance. */
  handle: string;
  at: string;
  edited: boolean;
  /** The reader wrote it; the server says so for the signed-in reader. */
  mine: boolean;
}

const text = (value: unknown) => (typeof value === 'string' ? value : '');

export function rowNotes(cell: unknown): ItemNote[] {
  return listCell(cell).flatMap((entry) => {
    const note = (entry ?? {}) as Record<string, unknown>;
    if (!text(note.id) || !text(note.text)) return [];
    return [{ id: text(note.id), text: text(note.text), author: text(note.author), handle: text(note.author_handle), at: text(note.at), edited: note.edited === true, mine: note.mine === true }];
  });
}
