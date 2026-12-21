import { render, screen } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';

import { fixture } from '$lib/packages.fixtures';
import type { PackageConfigurationSummary } from '$lib/types/api';
import HomeHeading from './HomeHeading.svelte';

const dayApp = (overrides: Partial<PackageConfigurationSummary>): PackageConfigurationSummary => ({
  ...fixture((all) => all.configurations[0]), package_id: 'cognis.my-day', status: 'active', ...overrides,
});
const line = { text: 'Večer · zítra 07:00 balík', tone: 'neutral' as const, updated_at: '2026-12-18T18:00:00Z' };

describe('Home heading', () => {
  it("adds My Day's status line to the greeting", () => {
    render(HomeHeading, { apps: [dayApp({ status_line: line })] });

    expect(screen.getByTestId('home-day-status')).toHaveTextContent('Dnes: Večer · zítra 07:00 balík');
  });

  it('adds nothing without a line or without My Day', () => {
    render(HomeHeading, { apps: [dayApp({ status_line: null }), dayApp({ package_id: 'cognis.journal', status_line: line })] });

    expect(screen.queryByTestId('home-day-status')).not.toBeInTheDocument();
  });
});
