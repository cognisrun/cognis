import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import ModelPlanPicker from './ModelPlanPicker.svelte';
import type { ModelPlansResponse } from '$lib/types/api';

const mocks = vi.hoisted(() => ({ list: vi.fn(), apply: vi.fn() }));

vi.mock('$lib/api/client', () => ({
  api: { modelPlans: { list: mocks.list, apply: mocks.apply } },
  asApiError: (error: unknown) => ({ message: error instanceof Error ? error.message : 'Request failed' })
}));

const grade = (name: 'fast' | 'standard' | 'smart' | 'frontier', identity: string | null) =>
  ({ grade: name, identity, targets: [] });

const claude = (available: boolean) => ({
  plan_id: 'claude_subscription', label: 'Claude subscription', description: 'Claude models.',
  presets: ['claude_code'], available,
  grades: available
    ? [
        grade('fast', 'anthropic/claude-haiku@5.5'), grade('standard', 'anthropic/claude-sonnet@5.6'),
        grade('smart', 'anthropic/claude-opus@5.6'), grade('frontier', 'anthropic/claude-opus@5.6')
      ]
    : [grade('fast', null), grade('standard', null), grade('smart', null), grade('frontier', null)]
});

const openrouter = (available: boolean) => ({
  plan_id: 'openrouter', label: 'OpenRouter', description: 'Low-cost quick work.',
  presets: ['openrouter'], available,
  grades: [
    grade('fast', 'openai/gpt-oss-120b'), grade('standard', 'anthropic/claude-sonnet@5.6'),
    grade('smart', 'anthropic/claude-opus@5.6'), grade('frontier', 'anthropic/claude-fable@1.0')
  ]
});

function plans(systemGrades: ModelPlansResponse['system_grades'] = []): ModelPlansResponse {
  return {
    recommended: 'openrouter',
    current: [],
    provider_presets: ['openrouter'],
    plans: [claude(false), openrouter(true)],
    system_grades: systemGrades,
    // The person's own Claude Code provider fills a Claude plan for them.
    personal_plans: [claude(true), openrouter(false)],
    personal_recommended: 'claude_subscription',
    personal_provider_presets: ['claude_code'],
    personal_current: []
  };
}

const applied = { plan: null, dry_run: false, companions_required: false, changes: [], grades: [], capabilities: {} };

describe('ModelPlanPicker', () => {
  afterEach(() => { cleanup(); vi.clearAllMocks(); });

  it('preselects the recommended plan, explains unavailable ones and applies the choice', async () => {
    mocks.list.mockResolvedValue(plans());
    mocks.apply.mockResolvedValue({ plan: 'openrouter', dry_run: false, companions_required: false, changes: [], grades: [], capabilities: {} });
    const onapplied = vi.fn();
    render(ModelPlanPicker, { props: { onapplied } });

    const openrouter = await screen.findByRole('radio', { name: /OpenRouter/ });
    expect(openrouter.getAttribute('aria-checked')).toBe('true');
    expect(screen.getByText('Claude Opus 5.6')).toBeTruthy();
    const claude = screen.getByRole('radio', { name: /Claude subscription/ });
    expect((claude as HTMLButtonElement).disabled).toBe(true);
    expect(claude.textContent).toContain('Add Claude Code first.');

    await fireEvent.click(screen.getByRole('button', { name: 'Use this plan' }));
    await waitFor(() => expect(onapplied).toHaveBeenCalled());
    expect(mocks.apply).toHaveBeenCalledWith({ plan_id: 'openrouter' });
  });

  it("lets a person keep the instance's models without writing anything", async () => {
    mocks.list.mockResolvedValue(plans(['fast', 'standard', 'smart', 'frontier']));
    const onapplied = vi.fn();
    render(ModelPlanPicker, { props: { scope: 'user', onapplied } });

    const instance = await screen.findByRole('radio', { name: /Use this instance's models/ });
    expect(instance.getAttribute('aria-checked')).toBe('true');
    expect(screen.queryByRole('radio', { name: /Claude subscription/ })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Use this plan' }));
    await waitFor(() => expect(onapplied).toHaveBeenCalledWith(null));
    expect(mocks.apply).not.toHaveBeenCalled();
  });

  it('fills only the person\'s own grades from their own subscription', async () => {
    mocks.list.mockResolvedValue(plans(['fast', 'standard', 'smart', 'frontier']));
    mocks.apply.mockResolvedValue(applied);
    const onapplied = vi.fn();
    render(ModelPlanPicker, { props: { scope: 'user', onapplied } });

    await fireEvent.click(await screen.findByRole('radio', { name: /Add my own subscription/ }));
    const own = await screen.findByRole('radio', { name: /Claude subscription/ });
    expect(own.getAttribute('aria-checked')).toBe('true');
    const shared = screen.getByRole('radio', { name: /OpenRouter/ });
    expect((shared as HTMLButtonElement).disabled).toBe(true);
    expect(shared.textContent).toContain('Add your own OpenRouter first.');
    await fireEvent.click(screen.getByRole('button', { name: 'Use this plan' }));
    await waitFor(() => expect(onapplied).toHaveBeenCalledWith(applied));
    expect(mocks.apply).toHaveBeenCalledWith({ plan_id: 'claude_subscription', scope: 'user' });
  });

  it('offers only a subscription of their own when the instance has no models', async () => {
    mocks.list.mockResolvedValue(plans([]));
    render(ModelPlanPicker, { props: { scope: 'user' } });

    const instance = await screen.findByRole('radio', { name: /Use this instance's models/ });
    expect((instance as HTMLButtonElement).disabled).toBe(true);
    expect(instance.textContent).toContain('This instance has no models of its own yet.');
    expect(screen.getByRole('radio', { name: /Add my own subscription/ }).getAttribute('aria-checked')).toBe('true');
    expect(await screen.findByRole('radio', { name: /Claude subscription/ })).toBeTruthy();
  });
});
