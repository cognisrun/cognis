import type { FeedbackAnchorCandidate, FeedbackSourceRef } from '$lib/feedback/types';
import type { CreateExplainRequest } from './types';

/** Build the Explain request from a mapped text selection of a stable assistant transcript source or a document. */
export function explainRequest(
  candidate: FeedbackAnchorCandidate,
  source: FeedbackSourceRef
): Omit<CreateExplainRequest, 'kind'> | null {
  const { locator } = candidate;
  const range = 'range' in locator ? locator.range : null;
  if (!range || (source.kind !== 'transcript' && source.kind !== 'document')) return null;
  if (source.kind === 'transcript' && locator.kind !== 'text') return null;
  return {
    anchor: {
      ...(source.kind === 'transcript'
        ? { source_item_id: source.source_item_id, source_event_id: source.source_event.event_id ?? null, field_path: source.field_path }
        : { source_item_id: source.content_ref, source_event_id: null,
          field_path: locator.kind === 'rich' ? [locator.block_id, ...locator.field_path] : [] }),
      start: range.start,
      end: range.end,
      text_digest: range.text_digest,
    },
    quote: range.exact,
    context_before: range.prefix,
    context_after: range.suffix,
  };
}
