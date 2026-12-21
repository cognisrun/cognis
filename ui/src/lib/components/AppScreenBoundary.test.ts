import { cleanup, render, screen } from '@testing-library/svelte';
import { createRawSnippet } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import { StaleDocumentError } from '$lib/document-coordination';
import AppScreenBoundary from './AppScreenBoundary.svelte';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

/** A screen whose first render throws `failure` and whose later renders show its content. */
function screenFailingOnce(failure: Error) {
  let renders = 0;
  return createRawSnippet(() => ({
    render: () => {
      renders += 1;
      if (renders === 1) throw failure;
      return '<p>Your conversations</p>';
    },
  }));
}

it('recreates a screen whose account changed under it, with no error and the address unchanged', async () => {
  const address = location.href;
  render(AppScreenBoundary, { children: screenFailingOnce(new StaleDocumentError()) });

  expect(await screen.findByText('Your conversations')).toBeVisible();
  expect(screen.queryByTestId('app-render-failure')).toBeNull();
  expect(document.body).not.toHaveTextContent('account or server changed');
  expect(location.href).toBe(address);
});

it('replaces a screen that fails to render with the recovery screen, the address unchanged', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {});
  const address = location.href;
  render(AppScreenBoundary, { children: screenFailingOnce(new TypeError('Simulated render failure')) });

  expect(await screen.findByTestId('app-render-failure')).toHaveTextContent('TypeError: Simulated render failure');
  expect(screen.queryByText('Your conversations')).toBeNull();
  expect(location.href).toBe(address);
});
