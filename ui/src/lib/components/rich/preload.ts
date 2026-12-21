/**
 * Starts loading what opening a Rich document waits for before it can ask for its data: the
 * viewer and its live data controller. A dashboard warms them while idle and when a launcher
 * is pointed at; a document view starts them while it still reads the document's metadata.
 * A failed load surfaces where the viewer is imported to be shown.
 */
export function preloadRichViewer(): void {
  void import('./RichDeliverable.svelte').catch(() => undefined);
  void import('./live-data-controller').catch(() => undefined);
}
