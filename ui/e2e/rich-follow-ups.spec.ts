import { expect, test } from '@playwright/test';
import { deliverable, deliverableId, libraryItem } from './fixtures/resource-revisions/data';

for (const chat of [true, false]) {
  test.describe(chat ? 'Producer chat' : 'Standalone feedback', () => {
    test.use({ viewport: { width: chat ? 1280 : 390, height: 900 }, hasTouch: !chat, isMobile: !chat });
    for (const scenario of ['send', 'sent after expiry', 'failed after expiry']) test(scenario, async ({ page }) => {
      const lost = scenario !== 'send';
      const failed = scenario === 'failed after expiry';
      const comment = 'Find more options under the same limit.';
      const errors: string[] = [];
      const comments: string[] = [];
      const sends: string[] = [];
      const producer = 'conv_source';
      const entry = { thread_id: 'thread', entry_id: 'entry', entry_version_id: 'version',
        version: 1, body: comment, delivery: [], author: { is_self: true, kind: 'verified_user' } };
      const staged = { ...entry, staging_version: 1, inclusion: 'prepared' };
      const review = { preflight_id: 'preflight', manifest_hash: 'b'.repeat(64), task_consequences: null,
        expires_at: new Date(Date.now() + (lost ? -60000 : 60000)).toISOString() };
      const receipt = () => ({ ...review, creation_key: sends[0], delivery: 'accepted', work: 'queued',
        submission_id: 'submission', admission: { kind: 'conversation_turn', conversation_id: producer } });
      page.on('pageerror', err => errors.push(err.message));
      await page.route(url => url.pathname.startsWith('/api/'), async route => {
        const request = route.request();
        const path = new URL(request.url()).pathname;
        const json = (value: unknown) => route.fulfill({ json: value });
        const body = request.postDataJSON();
        if (path === '/api/readyz') return json({ status: 'ok' });
        if (path.endsWith(`/library/items/deliverable/${deliverableId}`)) return json(libraryItem('deliverable'));
        if (path.endsWith('/action-runs')) return json({ items: [], next_cursor: null });
        if (path === '/api/auth/me') return json({ email: 'reader@example.com', role: 'user', is_active: true });
        if (path.endsWith(`/deliverables/${deliverableId}`)) return json({
          ...deliverable(), format: 'rich', rich_payload: { type: 'report',
            blocks: [{ type: 'markdown', content: 'Options' }], follow_ups: [{ label: 'Find more', comment }] },
        });
        if (path.endsWith('/revisions')) return json({ revisions: [deliverable()], latest_revision: 2 });
        if (path.endsWith('/sources/resolve')) return json({
          ...body, latest_content_ref: deliverableId, lineage_id: 'dlv_lineage',
          subject_id: sends.length ? 'new-subject' : 'subject', source_token: 'token', content_digest: 'a'.repeat(64),
          format: 'rich', availability: 'available', permitted_locator_kinds: ['whole'],
          capabilities: { read: true, comment: true, dispatch: true, disclose: true },
        });
        if (path.includes('/drafts/')) return route.fulfill({ status: 404, json: { detail: 'No draft' } });
        if (/\/subjects\/(new-)?subject\/threads$/.test(path)) return json({ items: [], next_cursor: null });
        if (path.endsWith('/destinations')) return json({ options: [
          { available: true, destination: { kind: 'producer_conversation', conversation_id: producer } },
        ] });
        if (path.endsWith('/feedback/threads')) {
          expect(body.anchor.locator).toEqual({ kind: 'whole' });
          comments.push(body.body);
          return json({ thread_id: 'thread', entries: [entry] });
        }
        if (path.endsWith('/staging')) return json({ items: [staged, { ...staged, entry_id: 'other', inclusion: 'included' }] });
        if (path.endsWith('/staging/entry')) {
          expect(body.inclusion).toBe('follow_up');
          return json({ ...staged, staging_version: 2, inclusion: 'follow_up' });
        }
        if (path.endsWith('/preflights')) {
          expect(body.destination).toEqual({ kind: chat ? 'origin_chat' : 'producer_conversation', conversation_id: producer });
          expect(body.selection).toEqual([{ entry_version_id: 'version', expected_entry_version: 1,
            ...(chat ? { staging_version: 2 } : {}) }]);
          return json({ ...review, ...body });
        }
        if (chat && path.includes(`/conversations/${producer}/messages/`)) {
          expect(body).toMatchObject({ content: '', attachments: [], feedback: { preflight_id: 'preflight' } });
          sends.push(body.feedback.creation_key);
          if (lost) return route.abort();
          return json({ status: 'queued', conversation_id: producer, turn_id: 'turn' });
        }
        if (!chat && path.endsWith('/feedback/submissions')) {
          sends.push(body.creation_key);
          if (lost) return route.abort();
          return json(receipt());
        }
        if (path.endsWith(`/${encodeURIComponent(sends[0])}/receipt`))
          return failed ? route.fulfill({ status: 404, json: {} }) : json(receipt());
        errors.push(path);
        return route.abort();
      });
      const url = '/e2e/fixtures/resource-revisions/index.html?surface=chat-deliverable';
      const eligibility = page.waitForResponse(response => response.url().endsWith('/feedback/destinations'));
      await page.goto(url + (chat ? `&chat=${producer}` : ''));
      await expect(page.getByText('Options', { exact: true }).first()).toBeVisible();
      expect((await eligibility).ok()).toBe(true);
      const button = page.getByRole('button', { name: 'Find more' });
      await expect(button).toHaveAttribute('title', comment);
      expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      if (chat) await button.dblclick();
      else await button.tap();
      if (lost) {
        const check = page.getByRole('button', { name: 'Check delivery' });
        await expect(check).toBeVisible();
        await page.reload();
        await expect(check).toBeVisible();
        await expect(button).toBeDisabled();
        await check.click();
      }
      await expect(page.getByText(failed ? /Comment saved but not sent/ : 'Follow-up queued.')).toBeVisible();
      await expect(page.getByRole('button', { name: 'Check delivery' })).toHaveCount(0);
      await expect(button).toBeEnabled();
      expect(comments).toEqual([comment]);
      expect(sends).toEqual([expect.any(String)]);
      expect(errors).toEqual([]);
    });
  });
}
