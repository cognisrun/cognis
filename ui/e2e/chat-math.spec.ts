import { expect, test } from '@playwright/test';
import { COMPONENT_RUNTIME_ORIGIN } from './component-runtime';

// Real Chat v2 messages with formulas, at phone and desktop widths, with no request off the fixture origin.
for (const width of [390, 1280]) {
  test(`chat typesets formulas in user and assistant messages at ${width}px`, async ({ page }, info) => {
    const external: string[] = [];
    page.on('request', request => {
      if (!request.url().startsWith(COMPONENT_RUNTIME_ORIGIN) && !request.url().startsWith('data:')) external.push(request.url());
    });
    await page.setViewportSize({ width, height: 1000 });
    await page.goto(`${COMPONENT_RUNTIME_ORIGIN}/scoped.html?layout-cases`);
    const shell = page.getByTestId('scoped-timeline-shell');
    const assistant = shell.locator('article.chat-message-assistant').filter({ hasText: 'Conditions' });
    const user = shell.locator('article').filter({ hasText: 'what do' }).first();
    await expect(assistant.locator('.math-display .katex-display').first()).toBeVisible();
    await assistant.scrollIntoViewIfNeeded();

    await expect(assistant.locator('.math-display')).toHaveCount(2);
    await expect(assistant.locator('.math-inline')).toHaveCount(2);
    await expect(assistant.locator('.math-display').first().locator('mfrac')).toHaveCount(3);
    await expect(assistant.locator('.math-inline').nth(1).locator('mo')).toHaveText(['=', '{', '}']);
    await expect(assistant.locator('code.math-source')).toHaveText(String.raw`$\frac{1$`);
    await expect(user.locator('.math-inline .katex')).toHaveCount(1);
    await expect(user).toContainText('what do $5 and $10 cost?');

    // The long display formula scrolls inside the message; the chat itself never scrolls sideways.
    const long = assistant.locator('.math-display').nth(1);
    const sizes = await long.evaluate(node => ({ scroll: node.scrollWidth, client: node.clientWidth }));
    if (width === 390) expect(sizes.scroll).toBeGreaterThan(sizes.client);
    await long.evaluate(node => { node.scrollLeft = node.scrollWidth; });
    expect(await long.evaluate(node => node.scrollLeft)).toBeGreaterThan(width === 390 ? 0 : -1);
    expect(await page.evaluate(() => document.scrollingElement!.scrollWidth <= window.innerWidth)).toBe(true);

    await assistant.screenshot({ path: info.outputPath(`chat-math-${width}.png`) });
    expect(external).toEqual([]);
  });
}
