import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

// Every chat, the full page included, edits in the one shared composer.
const composerSource = readFileSync(resolve('src/lib/components/chat-surface/SurfaceComposer.svelte'), 'utf8');

function effectAfter(marker: string): string {
  const start = composerSource.indexOf(marker);
  expect(start).toBeGreaterThan(-1);
  return composerSource.slice(start, composerSource.indexOf('});', start));
}

describe('composer draft swap on conversation switch', () => {
  it('swaps the native value and re-measures the textarea height', () => {
    // SurfaceConversation.submission.test.ts shows the swapped draft; jsdom cannot measure height.
    const swap = effectAfter('if (currentId === activeConversationId) return;');
    expect(swap).toContain('message = hydrated.input.text;');
    const measure = effectAfter('// The textarea grows with its content');
    expect(measure).toContain('void message;');
    expect(measure).toContain('void tick().then(');
    expect(measure).toContain('textarea.style.height = `${textarea.scrollHeight}px`;');
  });
});
