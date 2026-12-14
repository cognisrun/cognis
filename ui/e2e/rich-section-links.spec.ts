import { devices, expect, test, type Locator } from '@playwright/test';

// A section link names a heading. On a phone, following one to another page must land the heading in view below
// the sticky page bar with focus on it. Authored tabs share the page bar's pill look.

test.use({ reducedMotion: 'reduce' });

test.describe('phone', () => {
  const { userAgent, deviceScaleFactor, isMobile, hasTouch } = devices['iPhone 13'];
  test.use({ userAgent, deviceScaleFactor, isMobile, hasTouch, viewport: { width: 390, height: 844 } });

  test('a section link opens the page with the heading and lands it below the sticky page bar', async ({ page }, info) => {
    await page.goto('/chat-deliverable-fixture?fixture=kavaLinked&narrow');
    const card = page.getByTestId('rich-deliverable').first();
    const bar = card.locator('.rich-page-navigation.sticky');
    await expect(bar).toBeVisible();

    await card.getByRole('link', { name: 'See orders' }).click();

    await expect(card.getByRole('tablist', { name: 'Document pages' }).getByRole('tab', { name: 'Nákupy' }))
      .toHaveAttribute('aria-selected', 'true');
    const heading = card.getByRole('heading', { name: 'Orders' });
    await expect(heading).toBeFocused();
    // Smooth scrolling is off (reduced motion), but give layout a frame to settle.
    await expect.poll(async () => {
      const [headingBox, barBox] = await Promise.all([heading.boundingBox(), bar.boundingBox()]);
      return headingBox && barBox ? headingBox.y - (barBox.y + barBox.height) : -1;
    }).toBeGreaterThanOrEqual(0);
    const box = (await heading.boundingBox())!;
    expect(box.y + box.height).toBeLessThanOrEqual(844);
    await page.screenshot({ path: info.outputPath('section-link-390.png') });
  });

  test('a long report keeps its text inside the screen', async ({ page }, info) => {
    await page.goto('/chat-deliverable-fixture?fixture=long&narrow');
    const card = page.getByTestId('rich-deliverable').first();
    await expect(card.getByRole('heading', { name: 'Overview section 1' })).toBeVisible();
    // The document's own text; closed contents and page menus sit off screen on purpose.
    const overflow = await card.evaluate(root => [...root.querySelectorAll<HTMLElement>('.rich-block-list :is(h1, h2, h3, p, li)')]
      .filter(node => node.getBoundingClientRect().width > 0)
      .filter(node => node.scrollWidth > node.clientWidth + 1 || node.getBoundingClientRect().right > window.innerWidth + 1)
      .map(node => node.textContent?.slice(0, 40)));
    expect(overflow).toEqual([]);
    await page.screenshot({ path: info.outputPath('long-report-390.png'), fullPage: true });
  });
});

/** The look of a tab: what makes it a pill and not an underlined tab. */
function tabLook(tab: Locator) {
  return tab.evaluate(node => {
    const style = getComputedStyle(node);
    return {
      radius: style.borderTopLeftRadius,
      underline: style.borderBottomWidth,
      background: style.backgroundColor,
      color: style.color,
      height: style.minHeight,
      weight: style.fontWeight,
    };
  });
}

test('authored tabs look like the page tabs: pills, no underline and no divider', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/chat-deliverable-fixture?fixture=kavaLinked');
  const card = page.getByTestId('rich-deliverable').first();
  const pageTab = card.getByRole('tablist', { name: 'Document pages' }).getByRole('tab', { name: 'Přehled' });
  const authoredList = card.getByRole('tablist', { name: 'Origins' });
  const authoredTab = authoredList.getByRole('tab', { name: 'Kenya' });
  await authoredTab.scrollIntoViewIfNeeded();

  expect(await tabLook(authoredTab)).toEqual(await tabLook(pageTab));
  expect((await tabLook(authoredTab)).underline).toBe('0px');
  const divider = await authoredList.evaluate((list: Element) => {
    let node: Element | null = list;
    const widths: string[] = [];
    while (node && !node.classList.contains('rich-disclosure-group')) {
      widths.push(getComputedStyle(node).borderBottomWidth);
      node = node.parentElement;
    }
    return widths;
  });
  expect(divider.every(width => width === '0px')).toBe(true);
});
