import { render, screen, within } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';

import { fixture } from '$lib/packages.fixtures';
import type { PackageConfigurationSummary } from '$lib/types/api';
import AppsDock from './AppsDock.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

// A bundled icon: the full icon pack is a slow lazy import that this test does not exercise.
const appInfo = { icon: { name: 'house' }, accent: 'amber', category: 'work', entry: 'dashboard' };
const configuration = (overrides: Partial<PackageConfigurationSummary>): PackageConfigurationSummary => ({
  ...fixture((all) => all.configurations[0]), id: 'pcfg_1', title: 'Journal', app: appInfo,
  entry: { kind: 'deliverable', id: 'dlv_journal', title: null }, ...overrides,
});

describe('Apps dock', () => {
  it('shows one launcher per configuration with an app, with its badge', () => {
    render(AppsDock, { apps: [
      configuration({}),
      configuration({ id: 'pcfg_2', title: 'Second app', badge: 3, entry: null }),
      configuration({ id: 'pcfg_3', title: 'Skill only', app: null }),
      configuration({ id: 'pcfg_4', title: 'Gone', status: 'removed' }),
    ] });

    const tiles = screen.getAllByTestId('app-tile');
    expect(tiles.map((tile) => tile.getAttribute('href'))).toEqual(['/d/dlv_journal?from=apps', '/apps/pcfg_2']);
    expect(within(tiles[1]).getByText(/need you/).parentElement).toHaveTextContent('3 need you');
    expect(screen.getByRole('link', { name: 'More' })).toHaveAttribute('href', '/apps');
  });

  it('shows an app\'s status line under its name', () => {
    render(AppsDock, { apps: [configuration({ status_line: { text: 'Evening · tomorrow 07:00 parcel', tone: 'neutral', updated_at: '2026-12-18T18:00:00Z' } })] });

    expect(within(screen.getByTestId('app-tile')).getByTestId('app-status-line')).toHaveTextContent('Evening · tomorrow 07:00 parcel');
  });

  it('marks an app that needs attention and shows its detail on hover', () => {
    render(AppsDock, { apps: [configuration({ status: 'needs_attention', status_detail: 'Apply failed: database connection lost' })] });

    const tile = screen.getByTestId('app-tile');
    expect(tile).toHaveTextContent('Needs attention');
    expect(tile).toHaveAttribute('title', 'Apply failed: database connection lost');
  });

  it('renders nothing without an app', () => {
    render(AppsDock, { apps: [configuration({ app: null })] });

    expect(screen.queryByRole('navigation', { name: 'Apps' })).not.toBeInTheDocument();
  });
});
