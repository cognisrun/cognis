import { expect, test } from '@playwright/test';
import { createHash } from 'node:crypto';
import { CONVERSATION, mockConversation, mockShell, NOW, SESSION } from './chat-surface-contract-fixture';
import { deliverable, deliverableId, libraryItem } from './fixtures/resource-revisions/data';

const THREAD = 'session-explanation';
const COMMAND = 'for name in $(ls /srv/reports); do gzip -9 "/srv/reports/$name"; done; du -sh /srv/reports';
const DESCRIPTION = 'Compress all reports and show their total size';

for (const width of [1440, 390]) {
  test.describe(`${width}px`, () => {
    test.use({ viewport: { width, height: 844 }, hasTouch: width === 390 });

    test('a selection in a document is explained in a mini chat', async ({ page }, info) => {
      await mockConversation(page);
      await mockShell(page);
      const text = deliverable().content;
      const digest = createHash('sha256').update(text).digest('hex');
      const created: Record<string, any>[] = [];
      const followed: unknown[] = [];
      const thread = { thread_id: THREAD, conversation_id: CONVERSATION, kind: 'explain', status: 'completed', anchor: null,
        after_item_id: null, question: '', answer_preview: 'Explained.', turn_count: 1, follow_up_allowed: true,
        created_at: NOW, updated_at: NOW };
      await page.route(url => url.pathname.startsWith('/api/'), async route => {
        const request = route.request(), path = new URL(request.url()).pathname;
        const json = (value: unknown, status = 200) => route.fulfill({ json: value, status });
        if (path === `/api/v1/library/items/deliverable/${deliverableId}`) return json(libraryItem('deliverable'));
        if (path.endsWith('/sharing')) return json({ agents: [], project_id: null, owner_agent_id: null });
        if (path.endsWith('/people')) return json({ kind: 'deliverable', lineage_id: deliverableId, items: [], remote: [] });
        if (path.endsWith('/action-runs')) return json({ items: [], can_act: false, can_inspect: false });
        if (path.endsWith('/details')) return json({ data: [], media: [], size_bytes: 1, can_view_source: false, source: null, errors: {} });
        if (path.endsWith('/dock-open-items')) return json({ items: [], revision: 1 });
        if (path.endsWith('/revisions')) return json({ revisions: [] });
        if (path.endsWith('/content')) return json(deliverable());
        const descriptor = { representation: 'feedback-text-v1', text_digest: digest, length: text.length, available_ranges: [[0, text.length]] };
        if (path.endsWith('/sources/resolve')) return json({
          source: { kind: 'document', content_ref: deliverableId }, context: { kind: 'standalone' },
          subject_id: '00000000-0000-4000-8000-000000000001', source_token: 'token', content_digest: digest,
          availability: 'available', permitted_locator_kinds: ['whole', 'text'], lineage_id: deliverableId, revision: 2,
          latest_content_ref: deliverableId, title: 'Release readiness report', format: 'markdown', canonical_text: descriptor,
          capabilities: { read: true, comment: true, dispatch: true, act: true, moderate: false, disclose: false }, explainable: true,
        });
        if (path.endsWith('/sources/text')) return json({ scope: request.postDataJSON().scope, content_digest: digest, descriptor,
          text_page: { representation: 'feedback-text-v1', text_digest: digest, start: 0, end: text.length, total_length: text.length, text } });
        if (path.includes('/drafts/')) return json({ detail: 'No draft' }, 404);
        if (path.endsWith('/threads')) return json({ items: [], next_cursor: null });
        if (path.endsWith('/destinations')) return json({ options: [] });
        if (path === `/api/v1/documents/${deliverableId}/side-threads`) { created.push(request.postDataJSON()); return json(thread, 202); }
        if (path === `/api/v1/side-threads/${THREAD}/messages`) { followed.push(request.postDataJSON()); return json(thread, 202); }
        return route.fallback();
      });
      await page.goto(`/library/deliverable/${deliverableId}`);
      const paragraph = page.getByText('Final readiness findings.', { exact: true }).last();
      await expect(paragraph).toBeVisible();
      // The selection adapter loads with the comment controls; select again until it answers.
      await expect(async () => {
        const box = await paragraph.evaluate(node => { const range = document.createRange(); range.selectNodeContents(node); const { left, right, top, height } = range.getBoundingClientRect(); return { left, right, y: top + height / 2 }; });
        await page.mouse.move(box.left + 1, box.y); await page.mouse.down();
        await page.mouse.move(box.right - 1, box.y, { steps: 6 }); await page.mouse.up();
        await expect(page.getByRole('button', { name: 'Explain', exact: true })).toBeVisible({ timeout: 1000 });
      }).toPass({ timeout: 20_000 });
      await page.screenshot({ path: info.outputPath('document-selection.png') });
      await page.getByRole('button', { name: 'Explain', exact: true }).click();
      const chat = page.getByRole('dialog', { name: 'Explanation' });
      await expect(chat).toContainText('Final readiness findings.');
      await expect(chat).toContainText('Earlier synthetic reply');
      const start = text.indexOf('Final');
      expect(created).toEqual([expect.objectContaining({ kind: 'explain', quote: 'Final readiness findings.',
        anchor: { source_item_id: deliverableId, source_event_id: null, field_path: [], start, end: text.length, text_digest: digest } })]);
      await page.screenshot({ path: info.outputPath('document-explanation.png') });
      // The sheet of a phone must sit above the reader, so its composer takes the click.
      await chat.getByRole('textbox').click();
      await chat.getByRole('textbox').fill('Why final?');
      await page.keyboard.press('Control+Enter');
      await expect.poll(() => followed).toEqual([expect.objectContaining({ content: 'Why final?' })]);
    });

    test('a shell call without a description gets one on request', async ({ page }, info) => {
      const call = (index: number, args: Record<string, unknown>) => ({
        id: `tool:${index}`, call_id: `call-${index}`, kind: 'tool_call', tool_name: 'bash', arguments: args, status: 'running',
        is_error: false, attachments: [], file_diffs: [], truncated: false, has_full_output: false, sort_key: `0001:${String(index).padStart(10, '0')}:0000:tool`, created_at: NOW, started_at: NOW, stable: true, partial: false,
        source_refs: [{ store: 'intaris', session_id: SESSION, seq: index, event_type: 'tool_call' }],
      });
      await mockConversation(page, 1, 0, { runningTurn: true, items: [call(1, { command: COMMAND }), call(2, { command: 'date', description: 'Show the date' })] });
      await mockShell(page);
      const asked: unknown[] = [];
      await page.route('**/api/v1/notifications**', route => route.fulfill({ json: [] }));
      await page.route('**/api/v1/command-descriptions**', route => {
        if (route.request().method() !== 'POST') return route.fulfill({ json: { conversation_id: CONVERSATION, descriptions: {} } });
        asked.push(route.request().postDataJSON());
        return route.fulfill({ json: { call_id: 'call-1', description: DESCRIPTION } });
      });
      await page.goto(`/chat/${CONVERSATION}`);
      const describe = page.getByRole('button', { name: 'Describe command' });
      await expect(async () => {
        if (!await describe.count()) await page.getByRole('button', { name: /Running commands|2 tools/ }).first().click();
        await expect(describe).toHaveCount(1, { timeout: 2000 });
      }).toPass();
      await describe.scrollIntoViewIfNeeded();
      await page.screenshot({ path: info.outputPath('command-before.png') });
      await describe.click();
      await expect(describe).toHaveCount(0);
      await expect(page.getByText(DESCRIPTION).first()).toBeVisible();
      expect(asked).toEqual([{ conversation_id: CONVERSATION, call_id: 'call-1', command: COMMAND }]);
      await page.screenshot({ path: info.outputPath('command-after.png') });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });
  });
}
