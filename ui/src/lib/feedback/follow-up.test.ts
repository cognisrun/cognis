import 'fake-indexeddb/auto';
import { beforeEach, expect, it, vi } from 'vitest';
import { documentCoordination } from '$lib/document-coordination';
import { feedbackApi } from './api';
import { FeedbackDispatchJournal } from './dispatch-journal';
import duplicates from './follow-up-labels.json';
import { normalizeRichDeliverable } from '$lib/rich-deliverable';
import { followUpProducer, FollowUpSend } from './follow-up';
import type { ResolvedFeedbackSource } from './types';

vi.mock('./api', () => ({ feedbackApi: {
  destinations: vi.fn(), createThread: vi.fn(), preflight: vi.fn(), submit: vi.fn(), receipt: vi.fn(),
} }));
const revision = 'dlv_current';
const source: ResolvedFeedbackSource = {
  subject_id: 'subject', source_token: 'token', content_digest: 'a'.repeat(64),
  source: { kind: 'document', content_ref: revision }, context: { kind: 'standalone' },
  permitted_locator_kinds: ['whole'], availability: 'available', format: 'rich',
  title: null, lineage_id: null, revision: 1, latest_content_ref: revision, canonical_text: null,
  capabilities: { read: true, comment: true, act: false, moderate: false, dispatch: true, disclose: true },
};

beforeEach(async () => {
  await documentCoordination().initialize();
  await documentCoordination().beginLogin();
  await documentCoordination().verified('reader@example.com');
  vi.mocked(feedbackApi.destinations).mockImplementation(async () => ({
    options: [{ available: true, destination: { kind: 'producer_conversation', conversation_id: 'producer' },
      label: 'Original chat', recommended: false, reason: null }],
  }));
});

it('allows only the resolved revision and its producer', async () => {
  expect(await followUpProducer(source, revision)).toBe('producer');
  expect(await followUpProducer({ ...source, latest_content_ref: 'dlv_next' }, revision)).toBeNull();
  expect(await followUpProducer(source, 'dlv_other')).toBeNull();
  expect(await followUpProducer({ ...source, context: { kind: 'chat', conversation_id: 'elsewhere' } }, revision)).toBeNull();
  for (const permission of ['dispatch', 'comment', 'read', 'disclose']) {
    expect(await followUpProducer({
      ...source, capabilities: { ...source.capabilities, [permission]: false },
    }, revision)).toBeNull();
  }
});

it.each(duplicates)('omits ambiguous suggestions %s and %s', (first, second) => {
  const follow_ups = [first, second].map(label => ({ label, comment: 'Explain' }));
  expect(normalizeRichDeliverable({ type: 'report', follow_ups }).follow_ups).toEqual([]);
});

it('retains the original thread creation identity after a lost response', async () => {
  const keys: string[] = [];
  vi.mocked(feedbackApi.createThread).mockImplementation(async request => {
    keys.push(request.creation_key);
    throw new Error('Connection lost');
  });
  const send = new FollowUpSend(source, 'producer', 'Quiz me');
  const first = send.send();
  expect(send.send()).toBe(first);
  await expect(first).rejects.toThrow('Connection lost');
  await expect(send.send()).rejects.toThrow('Connection lost');
  expect(keys).toEqual([expect.any(String), keys[0]]);
});

it('checks the original delivery after a revision removes its suggestion', async () => {
  const key = `rich:${revision}:2:${crypto.randomUUID()}`;
  await new FeedbackDispatchJournal([`rich:${revision}:2`]).freeze({
    preflight_id: 'review', manifest_hash: 'b'.repeat(64), expires_at: new Date(0).toISOString(),
    selection: [], context_items: [], source_summaries: [source], warnings: [],
    destination: { kind: 'producer_conversation', conversation_id: 'producer' },
    update_mode: 'follow_request', task_consequences: null,
  }, key);
  const next: ResolvedFeedbackSource = { ...source, subject_id: 'new', revision: 2,
    lineage_id: revision, latest_content_ref: 'dlv_next', source: { kind: 'document', content_ref: 'dlv_next' } };
  const recovered = await FollowUpSend.recover(next, 'producer', []);
  vi.mocked(feedbackApi.receipt).mockRejectedValueOnce({ status: 404 });
  await expect(recovered!.send()).resolves.toEqual({ delivery: 'rejected' });
  expect(await FollowUpSend.recover(next, 'producer', [])).toBeNull();
});
