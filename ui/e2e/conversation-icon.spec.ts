import { expect, test, type Page } from '@playwright/test';
import { installTaskCockpitFixture } from './task-cockpit-fixture';

test.use({ serviceWorkers: 'block' });

const email = 'owner@cognis.test';

async function fixture(page: Page) {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installTaskCockpitFixture(page);
  const chat = {
    conversation_id: 'conv-icon-chat', agent_id: 'agent-stage39', title: 'Trip to Rome', title_source: 'cognis',
    icon: 'lucide:plane' as string | null, icon_source: 'cognis', project_id: null, status: 'active',
    context: { type: 'web' }, user_email: email, active_session_id: null, last_message_at: '2026-12-17T08:00:00Z',
  };
  const patches: Record<string, unknown>[] = [];
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email, role: 'user', name: 'Owner' } }));
  await page.route('**/api/v1/conversations?**', (route) => route.fulfill({
    json: { items: [chat], has_more: false, next_cursor: null },
  }));
  await page.route(`**/api/v1/conversations/${chat.conversation_id}**`, (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/read')) return route.fulfill({ json: { ok: true } });
    if (!path.endsWith(chat.conversation_id)) return route.fallback();
    if (route.request().method() === 'PATCH') {
      const body = route.request().postDataJSON();
      patches.push(body);
      Object.assign(chat, body, 'icon' in body ? { icon_source: 'manual' } : {});
    }
    return route.fulfill({ json: chat });
  });
  await page.route(`**/api/v1/chat/v2/conversations/${chat.conversation_id}/snapshot**`, (route) => route.fulfill({ json: {
    schema_version: 2, projection_version: 'icon',
    scope: { key: `conversation:${chat.conversation_id}`, kind: 'conversation', conversation_id: chat.conversation_id },
    conversation: chat, timeline: { items: [], has_more_before: false, before_cursor: null },
    runtime: { active_session_id: null, active_turn_id: null, active_turn_state: null, has_active_turn: false, volatile_items: [] },
    cursor: 'icon', server_time: '2026-12-17T08:00:00Z',
  } }));
  return { errors, patches };
}

test('the rename editor changes the conversation icon through the allowlisted picker', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await fixture(page);
  await page.goto('/chat/conv-icon-chat');

  const heading = page.getByRole('heading', { level: 1 });
  await expect(heading.getByTestId('topic-icon')).toHaveAttribute('data-icon', 'plane', { timeout: 20_000 });
  await heading.getByRole('button', { name: /Trip to Rome/ }).click();

  await page.getByRole('button', { name: 'Change conversation icon' }).click();
  const picker = page.getByTestId('conversation-icon-picker');
  await picker.getByRole('searchbox', { name: 'Search conversation icons' }).fill('plane');
  await expect(picker.getByRole('button', { name: 'Use Plane icon' })).toHaveAttribute('aria-pressed', 'true');
  // The picker offers the allowlist only: arrows and UI chrome are not there.
  await picker.getByRole('searchbox', { name: 'Search conversation icons' }).fill('arrow');
  await expect(picker.getByText(/No icons match/)).toBeVisible();
  await picker.getByRole('searchbox', { name: 'Search conversation icons' }).fill('rock');
  await picker.getByRole('button', { name: 'Use Rocket icon' }).click();

  await expect.poll(() => state.patches).toEqual([{ icon: 'lucide:rocket' }]);
  await expect(picker).toHaveCount(0);
  await expect(heading.getByTestId('topic-icon')).toHaveAttribute('data-icon', 'rocket');
  await expect(heading.getByRole('button', { name: /Trip to Rome/ })).toBeVisible();

  // "No icon" clears it; the title's initials take its place.
  await heading.getByRole('button', { name: /Trip to Rome/ }).click();
  await page.getByRole('button', { name: 'Change conversation icon' }).click();
  await page.getByTestId('conversation-icon-picker').getByRole('button', { name: 'No icon' }).click();
  await expect.poll(() => state.patches.at(-1)).toEqual({ icon: null });
  await expect(heading.getByTestId('topic-icon')).toHaveText('TT');

  // Choosing "No icon" again is still an explicit choice and is saved.
  await heading.getByRole('button', { name: /Trip to Rome/ }).click();
  await page.getByRole('button', { name: 'Change conversation icon' }).click();
  await page.getByTestId('conversation-icon-picker').getByRole('button', { name: 'No icon' }).click();
  await expect.poll(() => state.patches.length).toBe(3);
  expect(state.errors).toEqual([]);
});

test('the icon picker is reachable by keyboard from the title input', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await fixture(page);
  await page.goto('/chat/conv-icon-chat');

  const heading = page.getByRole('heading', { level: 1 });
  await heading.getByRole('button', { name: /Trip to Rome/ }).click({ timeout: 20_000 });
  const input = page.locator('input:focus');
  await expect(input).toHaveValue('Trip to Rome');
  await input.fill('Rome in spring');
  await page.keyboard.press('Shift+Tab');
  const iconButton = page.getByRole('button', { name: 'Change conversation icon' });
  await expect(iconButton).toBeFocused();
  await page.keyboard.press('Enter');
  const picker = page.getByTestId('conversation-icon-picker');
  await picker.getByRole('searchbox', { name: 'Search conversation icons' }).fill('rock');
  await picker.getByRole('button', { name: 'Use Rocket icon' }).press('Enter');

  // The icon is saved, then the pending rename finishes as a blur would.
  await expect.poll(() => state.patches).toEqual([{ icon: 'lucide:rocket' }, { title: 'Rome in spring' }]);
  await expect(heading.getByRole('button', { name: /Rome in spring/ })).toBeVisible();
  expect(state.errors).toEqual([]);
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test(`dismissing the icon picker keeps the pending rename at ${viewport.width}px`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const state = await fixture(page);
    await page.goto('/chat/conv-icon-chat');

    const heading = page.getByRole('heading', { level: 1 });
    await heading.getByRole('button', { name: /Trip to Rome/ }).click({ timeout: 20_000 });
    await page.locator('input:focus').fill('Rome in spring');
    await page.getByRole('button', { name: 'Change conversation icon' }).click();
    const picker = page.getByTestId('conversation-icon-picker');
    await picker.getByRole('searchbox', { name: 'Search conversation icons' }).click();
    await page.keyboard.press('Escape');
    await expect(picker).toHaveCount(0);
    expect(state.patches).toEqual([]);

    // Leaving the editor afterwards still saves the title, and no icon.
    await page.mouse.click(viewport.width / 2, viewport.height - 200);
    await expect.poll(() => state.patches).toEqual([{ title: 'Rome in spring' }]);
    await expect(heading.getByRole('button', { name: /Rome in spring/ })).toBeVisible();
    expect(state.errors).toEqual([]);
  });
}

test('saving the title with the picker open does not stop later renames from saving', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await fixture(page);
  await page.goto('/chat/conv-icon-chat');

  const heading = page.getByRole('heading', { level: 1 });
  await heading.getByRole('button', { name: /Trip to Rome/ }).click({ timeout: 20_000 });
  const titleInput = page.locator('input:focus');
  await titleInput.fill('Rome in spring');
  const titleHandle = await titleInput.elementHandle();
  await page.getByRole('button', { name: 'Change conversation icon' }).click();
  await page.getByRole('searchbox', { name: 'Search conversation icons' }).fill('zzzz');
  await titleHandle!.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => state.patches).toEqual([{ title: 'Rome in spring' }]);

  await heading.getByRole('button', { name: /Rome in spring/ }).click();
  await page.locator('input:focus').fill('Rome in summer');
  await page.mouse.click(720, 700);
  await expect.poll(() => state.patches).toEqual([{ title: 'Rome in spring' }, { title: 'Rome in summer' }]);
  expect(state.errors).toEqual([]);
});
