import { expect, test, type Page } from '@playwright/test';

import { drag, setup } from './ios-fixture';

/**
 * The chat header's ← and the left-edge swipe at 390: in the Chat app they open the conversation list and never step
 * through the conversations opened before; a chat opened from the dashboard goes back to it.
 */
test.use({ serviceWorkers: 'block' });
test.setTimeout(60_000);

const A = 'conv-task-chat';
const B = 'conv-task-chat-b';

/** A client-side navigation to another conversation, as a conversation-list link does it. */
async function openConversation(page: Page, id: string) {
  await page.evaluate((href) => {
    const link = document.createElement('a');
    link.href = href;
    link.id = 'test-conversation-link';
    document.body.append(link);
    link.click();
    link.remove();
  }, `/chat/${id}`);
  await expect(page).toHaveURL(new RegExp(`/chat/${id}$`));
  await expect(page.getByTestId('chat-v2-composer').first()).toBeVisible();
}

const conversationList = (page: Page) => page.getByRole('dialog', { name: 'Conversation list', exact: true });

async function expectListOpenOn(page: Page, id: string) {
  await expect(conversationList(page)).toBeVisible();
  await page.waitForTimeout(500);
  expect(new URL(page.url()).pathname).toBe(`/chat/${id}`);
}

/** The Chat app as ☰ → Chat reaches it, on the first conversation. */
async function chatApp(page: Page) {
  await setup(page);
  await page.getByRole('button', { name: 'Open navigation' }).click();
  await page.getByRole('dialog', { name: 'Navigation menu' }).getByRole('link', { name: 'Chat' }).click();
  await expect(page).toHaveURL(/\/chat/);
  await openConversation(page, A);
  await expect(page.getByTestId('phone-dock-bar')).toHaveCount(0);
}

test('in the Chat app ← on the second conversation opens the list and stays on it', async ({ page }) => {
  await chatApp(page);
  await openConversation(page, B);
  await page.getByRole('button', { name: 'Open conversations', exact: true }).click();
  await expectListOpenOn(page, B);
});

test('in the Chat app ← on the first conversation opens the list', async ({ page }) => {
  await chatApp(page);
  await page.getByRole('button', { name: 'Open conversations', exact: true }).click();
  await expectListOpenOn(page, A);
});

test('an edge swipe in the Chat app on the second conversation does not go to the first', async ({ page }) => {
  await chatApp(page);
  await openConversation(page, B);
  await drag(page, { from: { x: 6, y: 400 }, dx: 240, dy: 8, steps: 12, stepMs: 20 });
  await expectListOpenOn(page, B);
});

test('a chat opened from the dashboard goes back to the dashboard with ←', async ({ page }) => {
  await setup(page);
  await page.getByTestId(`dashboard-conversation-row-${A}`).click();
  await expect(page).toHaveURL(new RegExp(`/chat/${A}$`));
  await page.getByRole('button', { name: 'Back to Dashboard' }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByTestId('control-center')).toBeVisible();
});
