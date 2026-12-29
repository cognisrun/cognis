// Standalone replacement for deliverable-window.ts (same exports): a published document is never
// an owner's view, so it has no app window to open and no PWA or native host code to carry.

export function deliverableWindowUrl(_internalUrl: string): URL | null {
  return null;
}

export function canOpenDeliverableWindow(): boolean {
  return false;
}

export function openDeliverableWindow(_internalUrl: string): void {}
