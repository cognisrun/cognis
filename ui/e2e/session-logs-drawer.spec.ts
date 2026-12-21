import { expect, test } from '@playwright/test';
import { COMPONENT_RUNTIME_ORIGIN } from './component-runtime';

test.describe('Session logs drawer parity', () => {
  test.use({ serviceWorkers: 'block' });

  test.beforeEach(async ({ page }) => {
    await page.route('**/api/v1/notifications**', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: '[]',
    }));
    await page.goto(`${COMPONENT_RUNTIME_ORIGIN}/session-logs.html`);
  });

  test('locks the page, shows activity, contains boundary scrolling, and restores focus', async ({ page }) => {
    const trigger = page.getByTestId('open-session-drawer');
    // overlays.ts locks the app scroller, not document.body.
    await page.evaluate(() => {
      const owner = document.querySelector<HTMLElement>('[data-app-content="true"]')
        ?? document.scrollingElement as HTMLElement;
      owner.dataset.testScrollOwner = 'true';
    });
    const scroller = page.locator('[data-test-scroll-owner="true"]');
    const originalOverflow = await scroller.evaluate((node) => (node as HTMLElement).style.overflow);
    const originalScroll = await scroller.evaluate((node) => node.scrollTop);
    await trigger.focus();
    await trigger.click();
    const drawer = page.getByRole('dialog', { name: 'Step: Fixture step' });
    await expect(drawer).toBeVisible();
    await expect(drawer.getByTestId('session-activity-status')).toContainText('Agent is working');
    await expect(scroller).toHaveCSS('overflow', 'hidden');

    const viewport = drawer.getByTestId('scoped-timeline-viewport');
    await viewport.hover();
    const pageY = await page.evaluate(() => window.scrollY);
    await page.mouse.wheel(0, -500);
    expect(await page.evaluate(() => window.scrollY)).toBe(pageY);
    expect(await scroller.evaluate((node) => node.scrollTop)).toBe(originalScroll);

    await drawer.getByRole('button', { name: 'Close' }).click();
    await expect(drawer).toHaveCount(0);
    await expect.poll(() => scroller.evaluate((node) => (node as HTMLElement).style.overflow)).toBe(originalOverflow);
    expect(await scroller.evaluate((node) => node.scrollTop)).toBe(originalScroll);
    await expect(trigger).toBeFocused();
  });

  test('shows a question of the step in the transcript and answers it', async ({ page }) => {
    const question = {
      notification_id: 'question-1', notification_type: 'step_question', status: 'pending',
      conversation_id: 'source-conversation', task_id: 'fixture-task', step_name: 'Fixture step',
      step_run_id: 'fixture-step', session_id: null, created_at: '2026-01-01T00:00:00Z',
      resolution: null, resolved_at: null,
      payload: { question: 'Which region should the deployment target?', question_id: 'region' },
    };
    await page.route('**/api/v1/notifications?**', (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify([question]),
    }));
    const resolved = page.waitForRequest((request) => request.url().includes('/notifications/question-1/resolve'));
    await page.route('**/api/v1/notifications/question-1/resolve', (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, notification_id: 'question-1', decision: 'continue' }),
    }));
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.emulateMedia({ colorScheme: 'dark' });
    await page.getByTestId('open-session-drawer').click();
    const drawer = page.getByRole('dialog', { name: 'Step: Fixture step' });
    await expect(drawer.getByText('Which region should the deployment target?')).toBeVisible();
    await page.screenshot({ path: test.info().outputPath('step-log-pending-question-1440-dark.png') });

    await drawer.getByPlaceholder('Custom answer').fill('eu-west');
    await drawer.getByRole('button', { name: 'Send response' }).click();
    expect((await resolved).postDataJSON()).toEqual({
      decision: 'continue',
      response_payload: { answers: [{ question_id: 'region', selected_option_ids: [], custom_answer: 'eu-west' }] },
    });
  });

  test('replaces working dots with authoritative terminal status without remounting the drawer', async ({ page }) => {
    await page.getByTestId('open-session-drawer').click();
    const drawer = page.getByRole('dialog', { name: 'Step: Fixture step' });
    await expect(drawer.getByTestId('session-activity-status')).toContainText('Agent is working');
    await drawer.evaluate((node) => { (node as HTMLElement).dataset.mountMarker = 'preserved'; });

    await page.getByTestId('finish-session-step').evaluate((button) => (button as HTMLButtonElement).click());

    await expect(drawer.getByTestId('session-activity-status')).toHaveText(/^\s*Attempt 1\s*·\s*completed\s*$/);
    await expect(drawer.getByTestId('session-activity-status').locator('[aria-label="Agent is working…"]')).toHaveCount(0);
    await expect(drawer).toHaveAttribute('data-mount-marker', 'preserved');
  });
});
