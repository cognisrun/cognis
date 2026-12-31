import { expect, test, type Page } from '@playwright/test';

import { expectCaretAtPlaceholder } from './chat-surface-contract-fixture';
import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';

/**
 * The quick composer (one entry point for every new conversation) and Spotlight's project scope, against a
 * seeded API: desktop at 1440, and the phone bottom sheet at 390. Set QUICK_CHAT_SHOTS=<dir> to also write the
 * review captures.
 */
test.use({ serviceWorkers: 'block' });
test.beforeEach(({}, info) => test.skip(
  info.title === PHONE_TEST ? info.project.name !== 'chromium-390' : info.project.name !== 'chromium-1440',
  'Each test runs at the width it is written for',
));

const SHOTS = process.env.QUICK_CHAT_SHOTS;
const SENTENCE = 'Please review the nightly backup report';
const PHONE_TEST = 'on a phone the composer is a bottom sheet with a send button and no shortcut hints';
const agent = (id: string, name: string) => ({
  agent_id: id, name, display_name: name, avatar_url: null, status: 'active', agent_type: 'primary',
  is_contact_only: false, shared_via_project_ids: [], profiles: [],
  default_agent_profile_id: 'default', agent_profiles: { default: { enabled: true }, [`${id}-deep`]: { enabled: true } },
});
const agents = [agent('agent-alpha', 'Alpha'), agent('agent-beta', 'Beta'), agent('agent-gamma', 'Gamma')];
const projects = [{
  project_id: 'proj-shop', name: 'Webshop', color: '#3b82f6', avatar_url: null, metadata: { icon: 'shopping-cart' }, status: 'active',
  description: null, instructions: null, sources: [], grants: [], workflow_ids: [], is_readonly_for_caller: false,
}];

async function setup(page: Page, theme: 'dark' | 'light', size = { width: 1440, height: 900 }) {
  const fixture = await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: true, dashboardConversation: true });
  const seen = { routes: [] as Array<Record<string, unknown>>, created: [] as Array<Record<string, unknown>>, searches: [] as string[] };
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.theme = theme;
  preferences.display.dashboard_workspace_windows = true;
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: 'owner@cognis.test', name: 'Owner', role: 'user' } }));
  await page.route('**/api/v1/notifications**', (route) => route.fulfill({
    json: new URL(route.request().url()).pathname === '/api/v1/notifications' ? [] : { count: 0 },
  }));
  await page.route('**/api/v1/inbox**', (route) => route.fulfill({ json: { items: [], unread_count: 0, next_cursor: null } }));
  await page.route('**/api/v1/agents?**', (route) => route.fulfill({ json: { items: agents, has_more: false, next_cursor: null } }));
  await page.route('**/api/v1/projects**', (route) => (new URL(route.request().url()).pathname === '/api/v1/projects'
    ? route.fulfill({ json: projects }) : route.fallback()));
  await page.route('**/api/v1/conversations/route', (route) => {
    seen.routes.push(route.request().postDataJSON());
    return route.fulfill({ json: {
      agent_id: 'agent-beta', confidence: 0.56, reason: 'classified', alternatives: [{ agent_id: 'agent-alpha', confidence: 0.44 }],
    } });
  });
  await page.route('**/api/v1/conversations', async (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    seen.created.push(route.request().postDataJSON());
    // The fixture serves this conversation to the window that opens.
    return route.fulfill({ json: {
      conversation_id: 'conv-task-chat', agent_id: 'agent-beta', title: 'Release safety review', project_id: null,
      status: 'active', user_email: 'owner@cognis.test', context: { type: 'web', ref: null, platform_data: {}, memory_labels: {} },
    } });
  });
  await page.route('**/api/v1/search/palette?**', (route) => {
    seen.searches.push(new URL(route.request().url()).search);
    return route.fulfill({ json: { items: [], next_cursor: null } });
  });
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'platform', { configurable: true, value: 'MacIntel' });
  });
  await page.setViewportSize(size);
  await page.goto('/');
  await expect(page.getByTestId('control-center')).toBeVisible();
  return { fixture, seen };
}

test('a sentence in Spotlight offers a new chat with the routed agent, and Enter sends it', async ({ page }) => {
  const { fixture, seen } = await setup(page, 'dark');
  await page.keyboard.press('Meta+k');
  const search = page.getByRole('combobox', { name: 'Search Cognis' });
  await expect(search).toBeFocused();
  await search.fill(SENTENCE);
  const palette = page.getByRole('dialog', { name: 'Command palette', exact: true });
  await expect(palette.getByRole('option').first()).toHaveText(new RegExp(`New conversation: ${SENTENCE}`));
  // The router answers once typing pauses, and the chip follows it.
  await expect(page.getByTestId('palette-offer-agent')).toContainText('Beta');
  expect(seen.routes).toEqual([{ text: SENTENCE, project_id: null }]);
  await search.press('Enter');

  await expect.poll(() => fixture.messageRequests().map((request) => request.body.content)).toEqual([SENTENCE]);
  expect(seen.created).toHaveLength(1);
  expect(seen.created[0]).toMatchObject({ agent_id: 'agent-beta', project_id: null });
  await expect(page.getByTestId('workspace-layer')).toBeAttached();
  expect(new URL(page.url()).pathname, 'the dashboard stays the page').toBe('/');
});

test('gibberish in Spotlight still offers a new chat; the agent changes in place, its name next to its avatar', async ({ page }) => {
  const { seen } = await setup(page, 'dark');
  await page.keyboard.press('Meta+k');
  const search = page.getByRole('combobox', { name: 'Search Cognis' });
  await search.fill('jlkfjalksjfalksjh');
  const palette = page.getByRole('dialog', { name: 'Command palette', exact: true });
  await expect(palette.getByRole('option').first()).toHaveText(/New conversation: jlkfjalksjfalksjh/);
  await expect(palette.getByText('No matches')).toHaveCount(0);
  const chip = page.getByTestId('palette-offer-agent');
  await expect(chip).toContainText('Beta');
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/spotlight-new-chat-offer-1440-dark.png` });
  await chip.click();
  const picker = page.getByTestId('palette-offer-agent-picker');
  await expect(picker.getByRole('button', { name: /Alpha/ })).toContainText('also fits');
  // The router's runner-up was close to its own choice; after a pick of another agent it is not marked any more.
  await picker.getByRole('button', { name: /Gamma/ }).click();
  await expect(chip).toContainText('Gamma');
  await chip.click();
  await expect(picker.getByRole('option', { selected: true })).toContainText('Gamma');
  await expect(picker.getByText('also fits')).toHaveCount(0);
  const alpha = picker.getByRole('button', { name: /Alpha/ });
  const avatar = await alpha.locator('xpath=./*[1]').boundingBox();
  const name = await alpha.getByText('Alpha', { exact: true }).boundingBox();
  expect(name!.x - (avatar!.x + avatar!.width), 'the name follows its avatar').toBeLessThan(16);
  await alpha.click();
  await expect(chip).toContainText('Alpha');
  await search.press('Enter');
  await expect.poll(() => seen.created.length).toBe(1);
  expect(seen.created[0]).toMatchObject({ agent_id: 'agent-alpha' });
});

test('Cmd+Shift+K opens the composer where Spotlight opens; a profile pick is sent with the new chat', async ({ page }) => {
  const { fixture, seen } = await setup(page, 'dark');
  await page.keyboard.press('Meta+k');
  const palette = page.getByRole('dialog', { name: 'Command palette', exact: true });
  // Spotlight scales in; measure it once it has settled at its width.
  await expect.poll(async () => Math.round((await palette.boundingBox())!.width)).toBe(680);
  const spotlight = await palette.boundingBox();
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('command-palette')).toBeHidden();

  await page.keyboard.press('Meta+Shift+k');
  const composer = page.getByTestId('quick-chat-input');
  await expect(composer).toBeFocused();
  const box = await page.getByRole('dialog', { name: 'New conversation', exact: true }).boundingBox();
  expect(Math.abs(box!.x - spotlight!.x), 'same left edge').toBeLessThanOrEqual(1);
  expect(Math.abs(box!.width - spotlight!.width), 'same width').toBeLessThanOrEqual(1);
  expect(Math.abs(box!.y - spotlight!.y), 'same top').toBeLessThanOrEqual(1);
  await expect(page.getByText('⌘⇧K opens it anywhere')).toBeVisible();
  const dialog = page.getByRole('dialog', { name: 'New conversation', exact: true });
  await expect(dialog.getByRole('heading', { name: 'New conversation' })).toBeVisible();
  await expect(page.getByTestId('quick-chat-to')).toContainText('To');
  const send = page.getByTestId('quick-chat-send');
  await expect(send, 'nothing to send yet').toBeDisabled();
  await expectCaretAtPlaceholder(composer);
  const rows = async () => (await composer.boundingBox())!.height;
  expect(await rows(), 'starts two lines high').toBeGreaterThan(40);
  expect(await composer.evaluate((el) => (el as HTMLTextAreaElement).placeholder)).toBe('Write a message…');
  expect(await composer.evaluate((el) => el.scrollWidth <= el.clientWidth), 'the placeholder does not wrap').toBe(true);

  await composer.fill(SENTENCE);
  await expect(send).toBeEnabled();
  await expect(page.getByTestId('quick-chat-agent-name')).toHaveText('Beta');
  await expect(page.getByTestId('quick-chat-auto-hint')).toBeVisible();
  await expect(page.getByTestId('quick-chat-profile')).toContainText('Auto');
  const profile = page.getByTestId('quick-chat-profile').getByRole('combobox');
  await expect(profile).toHaveValue('mode:auto');
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/quick-chat-centered-1440-dark.png` });
  await profile.selectOption('profile:agent-beta-deep');
  await expect(page.getByTestId('quick-chat-profile')).toContainText('agent-beta-deep');
  await composer.press('Enter');
  await expect.poll(() => seen.created.length).toBe(1);
  expect(seen.created[0]).toMatchObject({ agent_id: 'agent-beta', agent_profile_id: 'agent-beta-deep', agent_profile_mode: null });
  await expect.poll(() => fixture.messageRequests().map((request) => request.body.content)).toEqual([SENTENCE]);
});

test('Spotlight opened from a project dashboard is narrowed to the project and can be cleared', async ({ page }) => {
  const { seen } = await setup(page, 'light');
  await page.getByLabel('Filter dashboard by project').selectOption('proj-shop');
  await page.keyboard.press('Meta+k');
  const search = page.getByRole('combobox', { name: 'Search Cognis' });
  await expect(search).toBeFocused();
  const filter = page.getByTestId('palette-project-filter');
  await expect(filter).toContainText('Webshop');
  await expect.poll(() => seen.searches.at(-1)).toContain('project_id=proj-shop');
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/spotlight-project-filter-1440-light.png` });

  await filter.click();
  await page.getByRole('menuitemradio', { name: 'All projects' }).click();
  await expect(filter).toContainText('All projects');
  await expect.poll(() => seen.searches.at(-1)).not.toContain('project_id');
});

test(PHONE_TEST, async ({ page }) => {
  const { seen } = await setup(page, 'dark', { width: 390, height: 844 });
  await page.keyboard.press('Meta+Shift+k');
  const sheet = page.getByRole('dialog', { name: 'New conversation', exact: true });
  const input = page.getByTestId('quick-chat-input');
  await expect(input).toBeFocused();
  await expect(sheet.getByRole('heading', { name: 'New conversation' })).toBeVisible();
  await expectCaretAtPlaceholder(input);

  // Settled at the bottom of the screen, not a floating card at the top.
  await expect.poll(async () => {
    const box = (await page.getByTestId('quick-chat').boundingBox())!;
    return Math.round(box.y + box.height);
  }).toBeGreaterThan(844 - 120);
  const panel = (await sheet.locator('[data-testid="sheet-content-surface"]').boundingBox())!;
  expect(panel.y, 'the sheet does not start at the top').toBeGreaterThan(844 / 3);
  expect(Math.round(panel.width)).toBeGreaterThanOrEqual(390 - 2);
  expect((await input.boundingBox())!.height, 'three lines high').toBeGreaterThanOrEqual(60);

  const send = page.getByTestId('quick-chat-send');
  await expect(send).toBeVisible();
  await expect(send).toBeDisabled();
  await expect(page.getByTestId('quick-chat-hint')).toHaveCount(0);
  await expect(page.getByText('opens it anywhere')).toHaveCount(0);
  const shots = process.env.QUICK_CHAT_SHOTS;
  if (shots) await page.screenshot({ path: `${shots}/quick-chat-phone-empty-390-dark.png` });

  // A software keyboard takes the lower part of the screen; the sheet follows the visible area above it.
  await page.setViewportSize({ width: 390, height: 520 });
  await expect(input).toBeFocused();
  await expect.poll(async () => {
    const box = (await send.boundingBox())!;
    return Math.round(box.y + box.height);
  }).toBeLessThanOrEqual(520);
  expect((await sheet.locator('[data-testid="sheet-content-surface"]').boundingBox())!.y).toBeGreaterThan(0);
  if (shots) await page.screenshot({ path: `${shots}/quick-chat-phone-keyboard-area-390x520-dark.png` });
  await page.setViewportSize({ width: 390, height: 844 });

  await input.fill(SENTENCE);
  await expect(page.getByTestId('quick-chat-agent-name')).toHaveText('Beta');
  await expect(send).toBeEnabled();
  expect(seen.routes).toEqual([{ text: SENTENCE, project_id: null }]);
  // The picker is a list sheet: the chosen agent first and selected, then the close alternative.
  await page.getByTestId('quick-chat-agent').click();
  const picker = page.getByTestId('quick-chat-agent-picker');
  await expect(picker.getByRole('option', { selected: true })).toContainText('Beta');
  await expect(picker.getByRole('button').nth(1)).toContainText('Alpha');
  await expect(picker.getByRole('button').nth(1)).toContainText('also fits');
  await picker.getByRole('button', { name: /Alpha/ }).click();
  await expect(picker).toHaveCount(0);
  await expect(page.getByTestId('quick-chat-agent-name')).toHaveText('Alpha');
  await expect(page.getByTestId('quick-chat-auto-hint')).toHaveCount(0);
  if (shots) await page.screenshot({ path: `${shots}/quick-chat-phone-typed-390-dark.png` });

  await send.click();
  await expect.poll(() => seen.created.length).toBe(1);
  expect(seen.created[0]).toMatchObject({ agent_id: 'agent-alpha' });
});
