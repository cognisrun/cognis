// The opened viewer's toolbar and page bar stay off the chat's critical path. A host that opens a
// document loads them together with the viewer (ResourceReader), and the viewer then renders them
// in the same frame as the content, so neither pushes the content down when it arrives.
import type { Component } from 'svelte';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type ChromeModule = { default: Component<any> } | undefined;

/** The loaded chrome modules; empty until loadViewerChrome() settles. */
export const viewerChrome: { toolbar?: ChromeModule; pages?: ChromeModule } = {};

let request: Promise<void> | null = null;

export function loadViewerChrome(): Promise<void> {
  request ??= Promise.all([import('../document/DocumentToolbar.svelte'), import('./RichPageNavigation.svelte')])
    .then(([toolbar, pages]) => { viewerChrome.toolbar = toolbar; viewerChrome.pages = pages; })
    .catch((error: unknown) => { request = null; throw error; });
  return request;
}
