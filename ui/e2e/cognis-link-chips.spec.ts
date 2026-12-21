import { expect, test, type Page } from '@playwright/test';

const EDITION = `dlv_${'e'.repeat(32)}`;
const NOTES = `dlv_${'c'.repeat(32)}`;
const GONE = `dlv_${'0'.repeat(32)}`;
const sunIcon = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#f59e0b"/>'
  + '<circle cx="32" cy="32" r="12" fill="#fff"/></svg>';

async function serveLinks(page: Page, requests: string[][]) {
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: {
    email: 'reader@example.com', name: 'Reader', role: 'user', is_active: true,
    force_password_change: false, mfa_enabled: false,
  } }));
  await page.routeWebSocket('**/api/ws', (socket) => {
    socket.send(JSON.stringify({ type: 'authenticated' }));
    socket.onMessage((message) => {
      if (JSON.parse(String(message)).type === 'ping') socket.send(JSON.stringify({ type: 'pong' }));
    });
  });
  await page.route('**/api/v1/link-previews', async (route) => {
    const links = route.request().postDataJSON().links as string[];
    requests.push(links);
    await route.fulfill({ json: { items: links.map((link) => {
      if (link.includes(EDITION)) return {
        link, available: true, kind: 'app', open_href: `/d/${EDITION}`,
        app: { configuration_id: 'pcfg_myday', package_id: 'cognis.my-day', title: 'Můj den',
          icon_url: `data:image/svg+xml;utf8,${encodeURIComponent(sunIcon)}`,
          app: { icon: { name: 'sun' }, accent: 'amber', category: 'life', entry: 'today' }, entry: { kind: 'deliverable', id: EDITION, title: null } },
        document: { kind: 'deliverable', id: EDITION, lineage_id: EDITION, title: 'Ranní vydání · 16. 12.', format: 'rich', icon: null },
      };
      if (link.includes(NOTES)) return {
        link, available: true, kind: 'document', open_href: `/d/${NOTES}`, app: null,
        document: { kind: 'deliverable', id: NOTES, lineage_id: NOTES, title: 'Release notes', format: 'markdown', icon: null },
      };
      return { link, available: false, kind: null, open_href: null, app: null, document: null };
    }) } });
  });
}

for (const theme of ['light', 'dark'] as const) {
  for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`app and document links render as chips at ${viewport.width}px in ${theme}`, async ({ page }, info) => {
      const errors: string[] = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' });
      const requests: string[][] = [];
      await serveLinks(page, requests);
      await page.goto('/chat-deliverable-fixture?app-links&markdown&narrow');

      const reply = page.locator('[data-message-role=assistant]').first();
      const app = reply.getByRole('link', { name: 'Můj den, Ranní vydání · 16. 12.' });
      await expect(app).toBeVisible();
      await expect(app).toHaveAttribute('href', `/d/${EDITION}`);
      await expect.poll(() => app.locator('img').evaluate((node: HTMLImageElement) => node.complete && node.naturalWidth > 0)).toBe(true);
      await expect(reply.getByRole('link', { name: 'Release notes' })).toHaveAttribute('href', `/d/${NOTES}`);
      await expect(reply.locator('[data-kind=unavailable]')).toContainText('archive');
      await expect(reply.getByRole('link', { name: 'ČT24' })).toHaveAttribute('href', 'https://ct24.ceskatelevize.cz/');

      // The chip fits the reading column, with its name and subtitle on one line each.
      const box = (await app.boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
      expect(box.height).toBeGreaterThanOrEqual(44);
      // The user's copy of the message resolves from the same answers: one request for the page.
      expect(requests).toHaveLength(1);
      expect(new Set(requests[0])).toEqual(new Set([`/d/${EDITION}?from=apps`, `/d/${NOTES}`, `/d/${GONE}`]));
      await reply.screenshot({ path: info.outputPath(`cognis-link-chips-${viewport.width}-${theme}.png`) });
      expect(errors).toEqual([]);
    });
  }
}
