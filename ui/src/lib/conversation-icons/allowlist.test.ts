import { existsSync, readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import nodes from './conversation-icons.json';

// Vitest runs from ui/.
const uiRoot = `${process.cwd()}/`;
const allowlist = JSON.parse(
  readFileSync(`${uiRoot}../cognis/core/conversation_icon_names.json`, 'utf8'),
) as { lucide_svelte: string; names: string[] };
const lucide = JSON.parse(readFileSync(`${uiRoot}node_modules/lucide-svelte/package.json`, 'utf8')) as { version: string };

describe('conversation icon allowlist', () => {
  it('names only icons that exist in the installed lucide-svelte', () => {
    expect(allowlist.lucide_svelte).toBe(lucide.version);
    const missing = allowlist.names.filter(
      (name) => !existsSync(`${uiRoot}node_modules/lucide-svelte/dist/icons/${name}.svelte`),
    );
    expect(missing).toEqual([]);
  });

  it('matches the UI icon chunk exactly', () => {
    expect(Object.keys(nodes).sort()).toEqual([...allowlist.names].sort());
  });
});
