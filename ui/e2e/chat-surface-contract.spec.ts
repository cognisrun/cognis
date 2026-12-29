/**
 * The chat surface contract in a real browser: the same behaviour checks run against the
 * window and the panel variant. Only the network and the socket are fakes; expected values
 * come from these synthetic server responses.
 */
import { expect, test } from '@playwright/test';
import {
  CHAT_INVENTORY, CONVERSATION, NOW, SCOPE, SESSION, chatInventory, expectCaretAtPlaceholder, expectTranscriptUnderHeader,
  message, mockConversation,
} from './chat-surface-contract-fixture';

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
      // The delegate and the managed conversation.
      await expect(drawer).toContainText('2 running');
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

    test('Ongoing work shows each child session\'s todo progress, and the child view its own drawer', async ({ page }) => {
      await mockConversation(page);
      await page.goto(`/?surface=${variant}&owner=surface-contract%40cognis.test`);
      const surface = page.locator(`[data-variant="${variant}"]`);

      await surface.getByRole('button', { name: /Ongoing work/ }).click();
      const sessions = surface.getByRole('region', { name: 'Agent sessions' });
      // Expected counts come from the fixture: the delegate did 1 of 3, the managed conversation 2 of 4.
      await expect(sessions.getByRole('button', { name: /^Review delegate todo progress/ })).toHaveAttribute('title', /\(1\/3\) done$/);
      await expect(sessions.getByRole('button', { name: /^Migrate the synthetic billing service.* todo progress/ }))
        .toHaveAttribute('title', /\(2\/4\) done$/);
      // No todos of its own: the conversation's drawer has no Todos section.
      await expect(surface.getByRole('region', { name: 'Todos' })).toHaveCount(0);

      await sessions.getByRole('button', { name: 'Review delegate', exact: true }).click();
      await expect(surface.getByTestId('child-header')).toContainText('Review delegate');
      const childDrawer = surface.getByRole('button', { name: /Ongoing work/ });
      await expect(childDrawer).toContainText('2 open todos');
      await childDrawer.click();
      await expect(surface.getByRole('region', { name: 'Todos' }).getByRole('listitem')).toHaveText(
        ['Read the service code', 'Write the fix', 'Run the tests'],
      );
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

// Every chat offers the page's header actions, "…" menu, composer and reply actions from one header row.
for (const [device, viewport] of [['desktop', { width: 1440, height: 900 }], ['phone', { width: 390, height: 844 }]] as const) {
  test.describe(`chat surface contract: parity, ${device}`, () => {
    test.use({ viewport, hasTouch: device === 'phone' });

    for (const surface of ['window', 'panel', 'main'] as const) {
      test(`the ${surface} chat offers what the page offers, its transcript right under the host header`, async ({ page }) => {
        await mockConversation(page);
        await page.goto(`/?surface=${surface}&owner=surface-contract%40cognis.test`);
        const chat = page.getByTestId('chat-surface');
        await expect(chat.getByText('Earlier synthetic reply')).toBeVisible({ timeout: 30_000 });
        await expect(chat.getByRole('textbox', { name: /message/i })).toBeVisible();
        await expectTranscriptUnderHeader(page, chat);
        expect(await chatInventory(page, chat, 'Earlier synthetic reply')).toEqual(CHAT_INVENTORY[device]);
      });
    }
  });
}

// A task's chat says which task it belongs to and links back to it: a chip in the header row, and an item of the
// "…" menu on a phone.
for (const [device, viewport] of [['desktop', { width: 1440, height: 900 }], ['phone', { width: 390, height: 844 }]] as const) {
  test(`a task chat links to its task, ${device}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await mockConversation(page, 1, 0, { task: { id: 'task-7', title: 'Release review' } });
    await page.goto('/?surface=window&owner=surface-contract%40cognis.test');
    const chat = page.getByTestId('chat-surface');
    await expect(chat.getByText('Earlier synthetic reply')).toBeVisible({ timeout: 30_000 });
    if (device === 'desktop') {
      const link = page.getByTestId('chat-header-origin');
      await expect(link).toHaveText('Task · Release review');
      await expect(link).toHaveAttribute('href', '/tasks/task-7');
    } else {
      await page.getByRole('button', { name: 'More conversation options' }).click();
      await expect(page.getByRole('menuitem', { name: 'Open task' })).toBeVisible();
    }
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

// The mini chat: the same chat as a popover anchored where it was opened (a sheet on a phone).
for (const [device, viewport] of [['desktop', { width: 1440, height: 900 }], ['phone', { width: 390, height: 844 }]] as const) {
  test.describe(`chat surface contract: mini chat, ${device}`, () => {
    test.use({ viewport, hasTouch: device === 'phone' });

    test('sends, answers a pending prompt, opens as a window and holds one subscription', async ({ page }) => {
      const wire = await mockConversation(page);
      const errors: string[] = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.goto('/?surface=mini&owner=surface-contract%40cognis.test');
      const mini = page.locator('[data-variant="mini"]');
      await expect(mini.getByText('Earlier synthetic reply')).toBeVisible();

      const box = (await mini.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
      expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
      if (device === 'desktop') expect(box.width).toBeLessThan(viewport.width / 2);

      const composer = mini.getByRole('textbox', { name: /message/i });
      await composer.fill('Mini status');
      await mini.getByRole('button', { name: /^send/i }).click();
      await expect.poll(() => wire.sent.map(payload => payload.content)).toEqual(['Mini status']);
      await mini.getByRole('button', { name: 'Approve' }).click();
      await expect.poll(() => wire.resolved).toEqual(['notification-approval']);

      const subscriptions = wire.frames.filter(frame => frame.type === 'chat_v2_subscribe'
        && (frame.scope as { key?: string } | undefined)?.key === SCOPE.key);
      expect(subscriptions).toHaveLength(1);

      await page.getByRole('button', { name: 'Open as window' }).click();
      await expect(page.getByTestId('mini-opened-as-window')).toHaveText('1');
      await expect(mini).toHaveCount(0);
      expect(errors).toEqual([]);
    });

    test('beside another host of the same chat it shares one subscription, which outlives the mini chat', async ({ page }) => {
      const wire = await mockConversation(page);
      await page.goto('/?surface=mini&second=1&owner=surface-contract%40cognis.test');
      const mini = page.locator('[data-variant="mini"]');
      const second = page.getByTestId('mini-second-host');
      await expect(mini.getByText('Earlier synthetic reply')).toBeVisible();
      await expect(second.getByText('Earlier synthetic reply')).toBeVisible();
      const forScope = (type: string) => wire.frames.filter(frame => frame.type === type
        && (frame.scope as { key?: string } | undefined)?.key === SCOPE.key);
      expect(forScope('chat_v2_subscribe')).toHaveLength(1);

      await page.getByRole('button', { name: 'Close conversation' }).click();
      await expect(mini).toHaveCount(0);
      expect(forScope('chat_v2_unsubscribe')).toHaveLength(0);
      const composer = second.getByRole('textbox', { name: /message/i });
      await composer.fill('Still live');
      await second.getByRole('button', { name: /^send/i }).click();
      await expect.poll(() => wire.sent.map(payload => payload.content)).toEqual(['Still live']);
    });

    // The owner's detail read as the server answers it for agent work started from a document
    // (tests/unit/test_board_follow_ups.py checks these fields): theirs to edit, controlled by its work item.
    const boardWork = (state: string) => ({
      conversation_id: CONVERSATION, agent_id: 'engineer', title: 'Board work', active_session_id: SESSION,
      status: 'active', agent_profile_id: 'developer', is_readonly_for_caller: false,
      context: { type: 'agent_work', ref: CONVERSATION, platform_data: { kind: 'agent_work' } },
      managed_agent: { channel: 'agent_work', kind: 'agent', link_id: 'board', work_item_id: 'conv:board',
        conversation_state: state, turn_state: 'completed' },
    });
    // Opened from the item, or as the conversation alone: the item takes the message either way.
    for (const [host, query, shown] of [
      ['the mini chat of its item', 'surface=mini&work=conv%3Aboard', '[data-variant="mini"]'],
      ['a mini chat without the item', 'surface=mini', '[data-variant="mini"]'],
      device === 'phone' ? ['a sheet', 'surface=panel', '[data-variant="panel"]']
        : ['a window', 'surface=window', '[data-variant="window"]'],
    ] as const) {
      test(`board work takes the owner's messages through its work item in ${host}`, async ({ page }) => {
        const wire = await mockConversation(page);
        await page.route(url => url.pathname.endsWith(`/conversations/${CONVERSATION}`),
          route => route.fulfill({ json: boardWork('completed') }));
        const sent: { text: string; idempotency_key: string }[] = [];
        await page.route(url => decodeURIComponent(url.pathname) === '/api/v1/work-items/conv:board/send', async route => {
          sent.push(route.request().postDataJSON());
          // The first reply is lost: the draft stays, and sending it again is the same submission.
          if (sent.length === 1) return route.abort();
          await route.fulfill({ status: 202, json: {
            id: 'conv:board', kind: 'conversation', title: 'Review', agent_id: 'engineer', project_id: null,
            origin: { type: 'document', id: 'lin_board', anchor: 'work:review:k1' }, external: null, state: 'running',
            waiting: null, step: null, last_result: null, failure: null, open_url: `/chat/${CONVERSATION}`,
            started_at: NOW, updated_at: NOW, actions: ['open', 'cancel'],
          } });
        });
        await page.goto(`/?${query}&owner=surface-contract%40cognis.test`);
        const chat = page.locator(shown);
        await expect(chat.getByText('Earlier synthetic reply')).toBeVisible();
        const composer = chat.getByRole('textbox', { name: /message/i });
        await composer.fill('Post the reply as drafted.');
        await chat.getByRole('button', { name: /^send/i }).click();
        await expect.poll(() => sent.length).toBe(1);
        await expect(composer).toHaveValue('Post the reply as drafted.');
        await chat.getByRole('button', { name: /^send/i }).click();
        await expect.poll(() => sent.map(payload => payload.text)).toEqual(Array(2).fill('Post the reply as drafted.'));
        expect(sent[0].idempotency_key).toBeTruthy();
        expect(sent[1].idempotency_key).toBe(sent[0].idempotency_key);
        await expect(composer).toHaveValue('');
        // Nothing went to the conversation itself, and the agent's questions are still answered here.
        expect(wire.sent).toEqual([]);
        await chat.getByRole('button', { name: 'Approve' }).click();
        await expect.poll(() => wire.resolved).toEqual(['notification-approval']);
      });
    }

    test('closed board work and a reader get no composer', async ({ page }) => {
      await mockConversation(page);
      let detail: Record<string, unknown> = boardWork('closed');
      await page.route(url => url.pathname.endsWith(`/conversations/${CONVERSATION}`), route => route.fulfill({ json: detail }));
      const mini = page.locator('[data-variant="mini"]');
      await page.goto('/?surface=mini&work=conv%3Aboard&owner=surface-contract%40cognis.test');
      await expect(mini.getByTestId('work-closed-notice')).toBeVisible();
      await expect(mini.getByRole('textbox', { name: /message/i })).toHaveCount(0);

      detail = { ...boardWork('completed'), is_readonly_for_caller: true, managed_agent: null };
      await page.goto('/?surface=mini&owner=surface-contract%40cognis.test');
      await expect(mini.getByText('Earlier synthetic reply')).toBeVisible();
      await page.waitForTimeout(1_000);
      await expect(mini.getByRole('textbox', { name: /message/i })).toHaveCount(0);
    });

    test('a side thread follow-up carries its attachment, and closing returns focus to the anchor', async ({ page }) => {
      await mockConversation(page);
      const followUps: Array<Record<string, unknown>> = [];
      const thread = {
        thread_id: 'thread-1', conversation_id: CONVERSATION, kind: 'explain', status: 'completed', anchor: null,
        quote: 'quoted selection', question: null, after_item_id: null, turn_count: 1, follow_up_allowed: true,
        created_at: NOW, updated_at: NOW,
      };
      await page.route(url => url.pathname.startsWith('/api/v1/side-threads/') || url.pathname.startsWith('/api/v1/artifacts/'), async route => {
        const request = route.request();
        const path = new URL(request.url()).pathname;
        if (path === '/api/v1/artifacts/upload/limits') {
          await route.fulfill({ json: { max_upload_bytes: 1024 * 1024, max_attachments_per_message: 20 } });
          return;
        }
        if (path.startsWith('/api/v1/artifacts/att_notes')) {
          await route.fulfill({ json: { artifact_id: 'att_notes', url: '/api/v1/artifacts/att_notes/content' } });
          return;
        }
        if (path === '/api/v1/artifacts/upload') {
          await route.fulfill({ json: {
            artifact_id: 'att_notes', kind: 'file', mime_type: 'text/plain', filename: 'notes.txt', size_bytes: 12,
            url: '/api/v1/artifacts/att_notes/content',
          } });
          return;
        }
        if (path.endsWith('/messages') && request.method() === 'POST') {
          followUps.push(request.postDataJSON() as Record<string, unknown>);
          await route.fulfill({ status: 202, json: { ...thread, status: 'running' } });
          return;
        }
        await route.fulfill({ json: thread });
      });
      await page.goto('/?surface=mini&thread=thread-1&owner=surface-contract%40cognis.test');
      const mini = page.locator('[data-variant="mini"]');
      await expect(page.getByTestId('mini-chat-context')).toHaveText('quoted selection');

      await mini.locator('input[type="file"]').setInputFiles({ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('synthetic 12') });
      await expect(mini.getByText('notes.txt')).toBeVisible();
      const composer = mini.getByRole('textbox', { name: /message/i });
      await composer.fill('What about this file?');
      await mini.getByRole('button', { name: /^send/i }).click();
      await expect.poll(() => followUps).toHaveLength(1);
      expect(followUps[0].content).toBe('What about this file?');
      expect(followUps[0].attachments).toEqual([expect.objectContaining({ artifact_id: 'att_notes', filename: 'notes.txt' })]);
      await expect(composer).toHaveValue('');

      await page.getByRole('button', { name: 'Close conversation' }).click();
      await expect(mini).toHaveCount(0);
      await expect(page.getByRole('button', { name: 'quoted selection' })).toBeFocused();
    });
  });
}
