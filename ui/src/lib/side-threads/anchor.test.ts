import { describe, expect, it } from 'vitest';
import { explainRequest } from './anchor';
import type { FeedbackAnchorCandidate, FeedbackSourceRef } from '$lib/feedback/types';

const source: FeedbackSourceRef = {
  kind: 'transcript', conversation_id: 'c1', source_item_id: 'item-7', field_path: ['content'],
  source_event: { store: 's', session_id: 'sess', seq: 4, event_id: 'ev-9', event_type: 'assistant_message' },
};
const candidate = (kind: 'text' | 'whole'): FeedbackAnchorCandidate => ({
  locator: kind === 'text'
    ? { kind: 'text', range: { representation: 'feedback-text-v1', text_digest: 'dig', start: 12, end: 20, exact: 'the quote', prefix: 'before ', suffix: ' after' } }
    : { kind: 'whole' },
} as FeedbackAnchorCandidate);

describe('explainRequest', () => {
  it('maps a text selection of a transcript item to the contract anchor', () => {
    expect(explainRequest(candidate('text'), source)).toEqual({
      anchor: { source_item_id: 'item-7', source_event_id: 'ev-9', field_path: ['content'], start: 12, end: 20, text_digest: 'dig' },
      quote: 'the quote', context_before: 'before ', context_after: ' after',
    });
  });

  it('maps a selection of a document to the document and, in a Rich document, to its block field', () => {
    const document: FeedbackSourceRef = { kind: 'document', content_ref: 'dlv_report' };
    expect(explainRequest(candidate('text'), document)).toMatchObject({
      anchor: { source_item_id: 'dlv_report', source_event_id: null, field_path: [], start: 12, end: 20 }, quote: 'the quote',
    });
    const { locator } = candidate('text');
    const rich = { locator: { kind: 'rich', block_id: 'risks', identity: 'semantic', item_key: null, field_path: ['content'],
      range: 'range' in locator ? locator.range : null } } as FeedbackAnchorCandidate;
    expect(explainRequest(rich, document)?.anchor.field_path).toEqual(['risks', 'content']);
  });

  it('rejects selections without a text range', () => {
    expect(explainRequest(candidate('whole'), source)).toBeNull();
    expect(explainRequest(candidate('whole'), { kind: 'document', content_ref: 'dlv_report' })).toBeNull();
  });
});
