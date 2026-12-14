import { expect, test, type Page } from '@playwright/test';

async function open(page: Page) {
  // The page clock drives the timer, so no real minutes pass.
  await page.clock.install({ time: new Date('2026-03-10T10:00:00Z') });
  await page.goto('/e2e/fixtures/rich-step-timer/index.html');
  const timer = page.locator('[data-rich-block-type="step_timer"]');
  // The first load compiles the dev bundle.
  await expect(timer.getByRole('button', { name: 'Start' })).toBeVisible({ timeout: 60_000 });
  // From here the page clock moves only when the test runs it.
  // A cold dev bundle can take a while to compile, so pause relative to the page's own clock.
  await page.clock.pauseAt(await page.evaluate(() => Date.now() + 1000));
  return timer;
}

const clock = (timer: ReturnType<Page['locator']>) => timer.locator('[role="timer"]');

test('start, pause and continue follow the clock', async ({ page }) => {
  const timer = await open(page);
  await expect(clock(timer)).toHaveText('0:00');
  await timer.getByRole('button', { name: 'Start' }).click();
  // Half a second of margin: the clock reads whole seconds and frames land a tick late.
  await page.clock.runFor(50_500);
  await expect(clock(timer)).toHaveText('0:50');
  await expect(timer.locator('.st-now')).toHaveText('Second pour');
  await expect(timer.locator('.st-scale')).toContainText('100 g');
  await expect(timer.locator('[aria-current="step"]')).toContainText('Second pour');
  await timer.getByRole('button', { name: 'Pause' }).click();
  await page.clock.runFor(30_000);
  await expect(clock(timer)).toHaveText('0:50');
  await timer.getByRole('button', { name: 'Continue' }).click();
  await page.clock.runFor(10_000);
  await expect(clock(timer)).toHaveText('1:00');
  await timer.getByRole('button', { name: 'Reset' }).click();
  await expect(clock(timer)).toHaveText('0:00');
  await expect(timer.getByRole('button', { name: 'Start' })).toBeVisible();
});

test('a tapped step moves the clock to its start, and the run finishes after the last step', async ({ page }) => {
  const timer = await open(page);
  await timer.getByRole('button', { name: /Final pour, 1:30/ }).click();
  await expect(clock(timer)).toHaveText('1:30');
  await expect(timer.locator('.st-scale')).toContainText('250 g');
  await timer.getByRole('button', { name: 'Start' }).click();
  await page.clock.runFor(125_000);
  await expect(timer.locator('.st-now')).toHaveText('Done');
  await expect(clock(timer)).toHaveText('3:30');
  await expect(timer.getByRole('button', { name: 'Reset' })).toHaveCount(1);
});

test('bound scale and summary follow the dose without resetting the clock', async ({ page }) => {
  const timer = await open(page);
  const dose = timer.getByRole('listitem').filter({ hasText: 'Dose' });
  await expect(dose).toHaveText('Dose (g)15');
  await timer.getByRole('button', { name: 'Start' }).click();
  await page.clock.runFor(20_000);
  // A phone keeps filters behind a toggle.
  if ((page.viewportSize()?.width ?? 1440) < 768) await page.getByText('Filters', { exact: true }).click();
  await page.getByRole('button', { name: '20', exact: true }).click();
  await expect(timer.locator('.st-step').first()).toContainText('0:00 · 66.7 g');
  await expect(timer.locator('.st-sub').first()).toContainText('66.7 g, swirl gently');
  await expect(timer.locator('.st-scale')).toContainText('66.7 g');
  await expect(dose).toHaveText('Dose (g)20');
  await expect(clock(timer)).not.toHaveText('0:00');
  await expect(timer.getByRole('button', { name: 'Pause' })).toBeVisible();
});

test('nothing scrolls sideways', async ({ page }) => {
  const timer = await open(page);
  await timer.getByRole('button', { name: 'Start' }).click();
  await page.clock.runFor(100_000);
  const overflow = await page.evaluate(() => ({
    page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    timer: (() => {
      const element = document.querySelector<HTMLElement>('[data-rich-block-type="step_timer"]')!;
      return element.scrollWidth - element.clientWidth;
    })(),
  }));
  expect(overflow).toEqual({ page: 0, timer: 0 });
});
