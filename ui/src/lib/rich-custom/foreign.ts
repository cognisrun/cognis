import type { Readable } from 'svelte/store';

/**
 * Whether this browser keeps the code of a custom view from contacting anybody. Only Chromium does,
 * and only it has `userAgentData`. WebKit opens connections for `<link rel="preconnect">` although
 * the frame's policy forbids every load, and Firefox was not examined.
 */
export function framesAreSealed(): boolean {
  return typeof navigator !== 'undefined' && 'userAgentData' in navigator;
}

/** Context: what the reader decided about the custom views of a document from another instance. */
export const FOREIGN_VIEW_CONSENT = Symbol('foreign-view-consent');
export interface ForeignViewConsent {
  /** Whether the reader started one before. It counts for every view and later revision of the document. */
  given: Readable<boolean>;
  give(): void;
}
