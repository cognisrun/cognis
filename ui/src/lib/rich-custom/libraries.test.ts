import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import pins from '../../../../cognis/rendering/assets/custom-library-pins.json';
import { CUSTOM_LIBRARIES } from './libraries';

describe('custom block libraries', () => {
  it('pins the integrity of the exact files the platform serves', () => {
    const uiRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
    for (const [name, { source }] of Object.entries(pins)) {
      const bytes = readFileSync(resolve(uiRoot, source));
      const integrity = `sha384-${createHash('sha384').update(bytes).digest('base64')}`;
      expect(CUSTOM_LIBRARIES[name as keyof typeof CUSTOM_LIBRARIES].integrity, name).toBe(integrity);
    }
  });

  it('offers exactly the names the payload validator accepts', () => {
    // cognis/models/rich_custom.py CUSTOM_LIBRARIES
    expect(Object.keys(CUSTOM_LIBRARIES).sort()).toEqual(['chartjs', 'd3', 'three']);
  });
});
