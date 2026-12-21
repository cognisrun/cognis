/**
 * The chat surface contract in a real browser: the same behaviour checks run against the
 * window and the panel variant. Only the network and the socket are fakes; expected values
 * come from these synthetic server responses.
 */
import { expect, test } from '@playwright/test';
import { CONVERSATION, NOW, SCOPE, SESSION, expectCaretAtPlaceholder, message, mockConversation } from './chat-surface-contract-fixture';

for (const variant of ['window', 'panel'] as const) {
  test.describe(`chat surface contract: ${variant}`, () => {
    test.use({ viewport: { width: 1440, height: 900 } });

    test('sends, shows live rows, the session profile, compaction and an approval', async ({ page }) => {
      const wire = await mockConversation(page);
      const errors: string[] = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.goto(`/?surface=${variant}&owner=surface-contract%40cognis.test`);
      const surface = page.locator(`[data-variant="${variant}"]`);

      await expect(surface.getByText('Earlier synthetic reply')).toBeVisible();
      await expect(surface.getByText('Reducing conversation history before the next response.')).toBeVisible();
      // The conversation is pinned to developer; its active session runs architect.
      await expect(surface.getByTitle('Profile: architect')).toBeVisible();

      const composer = surface.getByRole('textbox', { name: /message/i });
      await expectCaretAtPlaceholder(composer);
      await composer.fill('Status update');
      await surface.getByRole('button', { name: /^send/i }).click();
      await expect.poll(() => wire.sent.map(payload => payload.content)).toEqual(['Status update']);
      await expect(composer).toHaveValue('');

      await expect.poll(() => Boolean(wire.socket)).toBe(true);
      wire.socket!.send(JSON.stringify({
        type: 'chat_v2_frame', schema_version: 2, projection_version: 'contract', scope: SCOPE, conversation_id: CONVERSATION,
        cursor_before: `cursor:${SCOPE.key}:1`, cursor_after: `cursor:${SCOPE.key}:2`, runtime: null, server_time: NOW,
        ops: [{ op: 'upsert_item', item: message(9, 'Live synthetic reply') }],
      }));
      await expect(surface.getByText('Live synthetic reply')).toBeVisible();

      await surface.getByRole('button', { name: 'Approve' }).click();
      await expect.poll(() => wire.resolved).toEqual(['notification-approval']);
      expect(errors).toEqual([]);
    });

    test('opens a delegate from Ongoing work and returns to the conversation', async ({ page }) => {
      await mockConversation(page);
      await page.goto(`/?surface=${variant}&owner=surface-contract%40cognis.test`);
      const surface = page.locator(`[data-variant="${variant}"]`);

      const drawer = surface.getByRole('button', { name: /Ongoing work/ });
      await expect(drawer).toContainText('1 running');
      await drawer.click();
      await surface.getByRole('region', { name: 'Agent sessions' }).getByRole('button', { name: 'Review delegate', exact: true }).click();
      const header = surface.getByTestId('child-header');
      await expect(header).toContainText('Review delegate');
      // A delegate is read-only; the parent link returns to the conversation and its composer.
      await expect(surface.getByRole('textbox', { name: /message/i })).toHaveCount(0);
      await header.getByRole('link').click();
      await expect(header).toHaveCount(0);
      await expect(surface.getByRole('textbox', { name: /message/i })).toBeVisible();
    });
  });
}

// The owner always gets the composer: in an agent's main chat (resolved from the agent) and in a topic chat,
// even when the first read of the caller's access fails.
for (const [name, viewport] of [['window', { width: 1440, height: 900 }], ['phone', { width: 390, height: 844 }]] as const) {
  test.describe(`chat surface contract: owner composer, ${name}`, () => {
    test.use({ viewport, hasTouch: name === 'phone' });

    for (const [chat, surface] of [['agent main chat', 'main'], ['topic chat', 'window']] as const) {
      test(`${chat} offers the composer after a failed access read`, async ({ page }) => {
        const wire = await mockConversation(page, 1, 1);
        await page.goto(`/?surface=${surface}&owner=surface-contract%40cognis.test`);
        const view = page.getByTestId('chat-surface');
        await expect(view.getByText('Earlier synthetic reply')).toBeVisible();
        await expect(view.getByRole('textbox', { name: /message/i })).toBeVisible({ timeout: 10_000 });
        expect(wire.detailReads).toBeGreaterThanOrEqual(2);
      });
    }

    test('a read-only viewer gets no composer', async ({ page }) => {
      await mockConversation(page);
      await page.route(url => url.pathname.endsWith(`/conversations/${CONVERSATION}`), route => route.fulfill({ json: {
        conversation_id: CONVERSATION, agent_id: 'engineer', title: 'Shared chat', active_session_id: SESSION,
        status: 'active', agent_profile_id: 'developer', is_readonly_for_caller: true,
      } }));
      await page.goto('/?surface=window&owner=surface-contract%40cognis.test');
      const view = page.getByTestId('chat-surface');
      await expect(view.getByText('Earlier synthetic reply')).toBeVisible();
      // Give the access read time to land; the composer must still not appear.
      await page.waitForTimeout(1_500);
      await expect(view.getByRole('textbox', { name: /message/i })).toHaveCount(0);
    });
  });
}

test.describe('chat surface contract: panel on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test('keeps the composer in view and scrolls a long transcript inside the timeline', async ({ page }) => {
    await mockConversation(page, 40);
    await page.goto('/?surface=panel&owner=surface-contract%40cognis.test');
    const composer = page.getByRole('textbox', { name: /message/i });
    await expect(composer).toBeVisible();
    await expect(page.getByText('Reducing conversation history before the next response.')).toBeVisible();
    const box = (await composer.boundingBox())!;
    expect(box.y + box.height).toBeLessThanOrEqual(844);
    await expectCaretAtPlaceholder(composer);
    // Only the timeline scrolls; the sheet body around the chat does not.
    const sheetBody = page.getByTestId('sheet-content-surface');
    expect(await sheetBody.evaluate(node => node.scrollHeight - node.clientHeight)).toBeLessThanOrEqual(1);
  });
});
