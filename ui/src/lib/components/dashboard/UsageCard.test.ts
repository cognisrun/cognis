import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { get, writable } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ProviderMonitor } from '$lib/types/api';
import UsageCard from './UsageCard.svelte';

const { monitorList } = vi.hoisted(() => ({ monitorList: vi.fn() }));
vi.mock('$lib/api/client', () => ({ api: { llmProviders: { monitorList } }, asApiError: (e: unknown) => e }));
vi.mock('$lib/stores/auth', () => {
  const store = writable({ user: { email: 'owner@example.com', role: 'user' } });
  return { auth: { subscribe: store.subscribe, getSnapshot: () => get(store) } };
});

const limitWindow = (used: number, minutes: number) => ({
  used_percent: used, window_duration_mins: minutes, resets_at: '2026-12-20T23:10:00Z',
});
const provider = (id: string, name: string, usage: unknown): ProviderMonitor => ({
  provider_id: id, display_name: name,
  monitoring: { enabled: true, interval_minutes: 15, warning_percent: 20, critical_percent: 0 },
  health_status: 'healthy', health_detail: '', health_checked_at: null, checked_at: null, next_refresh_at: null,
  usage, error: null, alert_severity: null, stale: false,
}) as unknown as ProviderMonitor;
const usage = (primary: unknown, secondary: unknown = null, additional: unknown[] = []) => ({
  ok: true, source: 'chatgpt_codex_usage', primary, secondary, additional_rate_limits: additional,
});

beforeEach(() => monitorList.mockReset());

describe('Usage card', () => {
  it('shows one line per provider with its most used window and opens to every window', async () => {
    monitorList.mockResolvedValue([
      provider('claude', 'Claude', usage(limitWindow(41, 300), limitWindow(78, 10080), [
        { limit_id: 'opus', limit_name: 'Opus weekly limit', primary: limitWindow(12, 10080), secondary: null },
      ])),
      provider('codex', 'Codex', usage(limitWindow(23, 10080))),
    ]);
    render(UsageCard, {});

    await waitFor(() => expect(screen.getAllByTestId('dashboard-usage-provider')).toHaveLength(2));
    const [claude, codex] = screen.getAllByTestId('dashboard-usage-provider');
    expect(claude).toHaveTextContent('Claude');
    expect(claude).toHaveTextContent('Weekly');
    expect(claude).toHaveTextContent('78%');
    expect(within(claude).queryAllByTestId('dashboard-usage-limit')).toHaveLength(0);
    expect(codex).toHaveTextContent('Codex');
    expect(codex).toHaveTextContent('23%');

    const toggle = within(claude).getByTestId('dashboard-usage-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    const windows = within(claude).getAllByTestId('dashboard-usage-limit');
    expect(windows.map((item) => item.textContent)).toEqual([
      expect.stringContaining('5-hour'), expect.stringContaining('Weekly'), expect.stringContaining('Opus weekly limit'),
    ]);
    expect(windows[0]).toHaveTextContent('41%');
    expect(windows[0]).toHaveTextContent(/resets/);
    // A provider with a single window has nothing to open.
    expect(within(codex).queryByTestId('dashboard-usage-toggle')).not.toBeInTheDocument();
    expect(screen.getByTestId('dashboard-usage-details')).toHaveAttribute('href', '/usage');
  });

  it('keeps every provider on the card however many are at their limit', async () => {
    monitorList.mockResolvedValue([
      ...['Anthropic', 'Anthropic (Work)', 'Anthropic 2'].map((name, index) => provider(`a${index}`, name, usage(limitWindow(100, 10080)))),
      provider('codex', 'Codex', usage(limitWindow(23, 10080))),
    ]);
    render(UsageCard, {});

    await waitFor(() => expect(screen.getAllByTestId('dashboard-usage-provider')).toHaveLength(4));
    expect(screen.getAllByTestId('dashboard-usage-provider')[3]).toHaveTextContent('Codex');
  });

  it('shows nothing when no provider reports limits', async () => {
    monitorList.mockResolvedValue([provider('local', 'Local', null)]);
    render(UsageCard, {});

    await waitFor(() => expect(monitorList).toHaveBeenCalledOnce());
    expect(screen.queryByTestId('dashboard-providers')).not.toBeInTheDocument();
  });
});
