import { expect, it } from 'vitest';
import Gauge from 'lucide-svelte/icons/gauge';
import LayoutGrid from 'lucide-svelte/icons/layout-grid';
import { navigationItems } from './navigation';

it('gives Apps the grid, Dashboard the gauge and each navigation destination its own icon', () => {
  expect(navigationItems.find(item => item.href === '/apps')?.icon).toBe(LayoutGrid);
  expect(navigationItems.find(item => item.href === '/')?.icon).toBe(Gauge);
  expect(new Set(navigationItems.map(item => item.icon)).size).toBe(navigationItems.length);
});
