import { getContext, setContext } from 'svelte';

import type { MiniChatAnchor } from '$lib/chat/mini-chat';
import type { FeedbackAnchorCandidate, FeedbackSourceRef } from './types';

/**
 * The signed-in app explains a selection in a document beside the chat that produced it. Standalone
 * and public viewers never provide it: side threads and the mini chat must not enter their bundle.
 */
export type DocumentExplainer = (
  candidate: FeedbackAnchorCandidate, source: FeedbackSourceRef, anchor: MiniChatAnchor,
) => Promise<void>;

const key = Symbol('feedback-document-explainer');

export function provideDocumentExplainer(explain: DocumentExplainer): void { setContext(key, explain); }
/** Call during component initialisation; undefined outside the signed-in app. */
export function documentExplainer(): DocumentExplainer | undefined { return getContext<DocumentExplainer | undefined>(key); }
