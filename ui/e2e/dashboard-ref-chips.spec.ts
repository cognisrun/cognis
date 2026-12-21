import { expect, test } from '@playwright/test';

const TASK = `task_${'7'.repeat(32)}`;

test('a task ID in a document window opens the task in its own window', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.stack ?? error.message));
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    let body: unknown = { items: [], threads: [], data: [], media: [], can_act: false, can_inspect: false };
    if (url.pathname.endsWith('/auth/me')) body = { email: 'owner@example.com', role: 'user' };
    else if (url.pathname.endsWith('/link-previews')) {
      body = { items: (route.request().postDataJSON().links as string[]).map((link) => link === TASK ? {
        link, available: true, kind: 'task', open_href: `/tasks/${TASK}`, app: null, document: null,
        object: { kind: 'task', id: TASK, title: 'Weekly brief', status: 'failed', agent: null, parent_title: null, next_run_at: null, timezone: null, icon: null, agent_main_chat: false },
      } : { link, available: false, kind: null, open_href: null, app: null, document: null, object: null }) };
    } else if (/\/library\/items\/deliverable\/dlv_kava$/.test(url.pathname)) {
      body = { id: 'dlv_kava', title: 'Káva', kind: 'deliverable', format: 'markdown', owner_email: 'owner@example.com',
        lineage_id: 'dlv_kava', revision: 1, status: 'buffered', origin: 'agent', is_readonly: false,
        created_at: '2026-11-27T08:00:00Z', updated_at: '2026-11-27T08:00:00Z', size_bytes: 400 };
    } else if (/\/library\/items\/artifact\/art_notes$/.test(url.pathname)) {
      body = { id: 'art_notes', title: 'Notes', kind: 'artifact', format: 'text/plain', owner_email: 'owner@example.com',
        lineage_id: 'art_notes', revision: 1, status: 'saved', origin: 'agent', is_readonly: false,
        created_at: '2026-11-27T08:00:00Z', updated_at: '2026-11-27T08:00:00Z', size_bytes: 10 };
    } else if (url.pathname.endsWith('/text-preview') || url.pathname.includes('/preview')) {
      body = { content: 'Notes body', truncated: false };
    } else if (url.pathname.endsWith('/content') && url.pathname.includes('dlv_kava')) {
      body = { deliverable_id: 'dlv_kava', title: 'Káva', format: 'markdown', status: 'buffered', lineage_id: 'dlv_kava',
        revision: 1, latest_deliverable_id: 'dlv_kava', latest_revision: 1, revision_count: 1, is_latest: true,
        content: `# Káva\n\nThe order runs in ${TASK}.\n\n\`\`\`\ncognis tasks show ${TASK}\n\`\`\`` };
    } else if (url.pathname.endsWith('/details')) body = { data: [], media: [], size_bytes: 400, can_view_source: false, source: null, errors: {} };
    else if (url.pathname.endsWith('/revisions')) body = { revisions: [] };
    await route.fulfill({ json: body });
  });
  await page.goto('/?launcher');

  const win = page.getByTestId('workspace-window-deliverable:dlv_kava');
  const chip = win.getByRole('link', { name: 'Weekly brief, Task · Failed' });
  await expect(chip).toBeVisible();
  await expect(win.locator('pre')).toContainText(TASK);
  await chip.click();
  await expect(page.getByTestId(`workspace-window-task:${TASK}`)).toBeVisible();
  expect(new URL(page.url()).pathname).toBe('/');
  expect(errors).toEqual([]);
});
