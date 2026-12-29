import { describe, expect, it } from 'vitest';

import { restoreFocus } from './focus';

describe('restoreFocus', () => {
  it('falls back to the first tabbable control, never to the untabbable backdrop', () => {
    const root = document.createElement('div');
    root.innerHTML = `
      <button tabindex="-1" aria-label="Dismiss"></button>
      <button disabled>Busy</button>
      <input aria-label="Name" />
    `;
    document.body.append(root);
    const gone = document.createElement('button');

    restoreFocus(gone, root);

    expect(document.activeElement).toBe(root.querySelector('input'));
    root.remove();
  });
});
