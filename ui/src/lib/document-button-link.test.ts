import { render } from '@testing-library/svelte';
import { tick } from 'svelte';
import { expect, it, vi } from 'vitest';

const nav = vi.hoisted(() => ({ after: (_: unknown) => {}, mounts: 0 }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), afterNavigate: (run: (navigation: unknown) => void) => { nav.after = run; } }));
vi.mock('$app/state', () => ({ page: { params: { id: 'dlv_doc' }, url: new URL('http://localhost/d/dlv_doc') } }));
vi.mock('$lib/components/library/LibraryResourceView.svelte', async () => {
  const { default: Stub } = await import('$lib/components/ui/Badge.svelte');
  return { default: (...args: unknown[]) => { nav.mounts += 1; return (Stub as unknown as (...rest: unknown[]) => unknown)(...args); } };
});
import DocumentPage from '../routes/(app)/d/[id]/+page.svelte';

const navigate = async (path: string) => { nav.after({ to: { url: new URL(path, 'http://localhost') } }); await tick(); };

it('opens the document again for a link to its button, and only then', async () => {
  render(DocumentPage);
  await navigate('/d/dlv_doc?action=log');
  expect(nav.mounts).toBe(1);
  await navigate('/d/dlv_doc#history');
  expect(nav.mounts).toBe(1);
  await navigate('/d/dlv_doc?action=log');
  await navigate('/d/dlv_doc?action=log');
  expect(nav.mounts).toBe(3);
});
