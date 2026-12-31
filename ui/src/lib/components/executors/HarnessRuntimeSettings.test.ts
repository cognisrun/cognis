import { fireEvent, render, screen } from '@testing-library/svelte';
import { expect, it, vi } from 'vitest';
import type { ExecutorConfig } from '$lib/types/api';
import HarnessRuntimeSettings from './HarnessRuntimeSettings.svelte';

it('edits one setting at a time and keeps the others', async () => {
  const onchange = vi.fn();
  render(HarnessRuntimeSettings, {
    executor: { config: { harness_runtime: { max_sessions: 4, codex_path: '/opt/codex' } } } as unknown as ExecutorConfig, onchange
  });
  await fireEvent.click(screen.getByRole('checkbox', { name: /Install automatically/ }));
  expect(onchange).toHaveBeenLastCalledWith({ max_sessions: 4, codex_path: '/opt/codex', auto_install: false });
  await fireEvent.change(screen.getByLabelText(/Path of an existing Codex/), { target: { value: ' ' } });
  expect(onchange).toHaveBeenLastCalledWith({ max_sessions: 4, codex_path: null });
  await fireEvent.change(screen.getByLabelText('Close an idle session after (seconds)'), { target: { value: '120' } });
  expect(onchange).toHaveBeenLastCalledWith({ max_sessions: 4, codex_path: '/opt/codex', idle_seconds: 120 });
});
