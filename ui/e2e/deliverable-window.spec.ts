import { expect, test } from '@playwright/test';
import { installLibraryFixture, libraryCatalog } from './library-fixture';

test('deliverable desktop menu opens an isolated revision window from a short link', async ({ page, context }) => {
  await installLibraryFixture(context);
  const headId = 'dlv_release_review';
  const olderId = 'dlv_release_review_older';
  const head = libraryCatalog.find(item => item.id === headId)!;
  const older = { ...head, id: olderId, revision: 2, title: 'Release readiness draft' };
  await context.route(`**/api/v1/library/items/deliverable/${olderId}`, route =>
    route.fulfill({ json: older }));
  await context.route(`**/api/v1/library/deliverables/${olderId}/content`, route =>
    route.fulfill({ json: {
      deliverable_id: olderId, title: older.title, format: 'markdown', status: 'delivered',
      lineage_id: headId, revision: 2, version: 1, latest_deliverable_id: headId, latest_revision: 3,
      revision_count: 2, is_latest: false, content: '# Release readiness draft\n\nThis is the earlier revision.',
    } }));
  await context.route(/\/api\/v1\/deliverables\/dlv_release_review(?:_older)?\/revisions$/, route =>
    route.fulfill({ json: { lineage_id: headId, latest_deliverable_id: headId, revisions: [
      { deliverable_id: headId, revision: 3, format: 'markdown', status: 'delivered', is_latest: true },
      { deliverable_id: olderId, revision: 2, format: 'markdown', status: 'delivered', is_latest: false },
    ] } }));
  await page.goto(`/d/${headId}?rev=2`);
  await expect(page.getByText('This is the earlier revision.', { exact: true })).toBeVisible();
  await page.getByLabel('More document actions').click();
  const action = page.getByRole('button', { name: 'Open in new window' });
  await expect(action).toBeVisible();
  const bounds = await action.boundingBox();
  const viewport = page.viewportSize()!;
  expect(bounds!.x).toBeGreaterThanOrEqual(0);
  expect(bounds!.y).toBeGreaterThanOrEqual(0);
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(viewport.width);
  expect(bounds!.y + bounds!.height).toBeLessThanOrEqual(viewport.height);
  await page.screenshot({ path: test.info().outputPath('desktop-menu.png') });
  const opened = context.waitForEvent('page');
  await action.click();
  const popup = await opened;
  await expect(popup).toHaveURL(new RegExp(`/library/deliverable/${olderId}\\?window=1$`));
  await expect(popup.getByText('This is the earlier revision.', { exact: true })).toBeVisible();
  await expect(popup.getByRole('link', { name: '← Library', exact: true })).toHaveCount(0);
  await expect(popup.getByTestId('sidebar-logo-link')).toHaveCount(0);
  await expect(popup.getByText('Loading document…', { exact: true })).toHaveCount(0);
  await popup.screenshot({ path: test.info().outputPath('isolated-reader.png') });
  await popup.close();
});

test('deliverable menu hides popout on phones', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await installLibraryFixture(page);
  await page.goto('/library/deliverable/dlv_release_review');
  await expect(page.getByRole('heading', { name: 'Release readiness', exact: true })).toBeVisible();
  await page.getByLabel('More document actions').click();
  await expect(page.getByRole('button', { name: 'Copy document', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Open in new window' })).toHaveCount(0);
  await page.screenshot({ path: test.info().outputPath('phone-menu.png') });
});
