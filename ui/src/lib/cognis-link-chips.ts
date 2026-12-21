import { mount, unmount } from 'svelte';
import { classifyCognisLink, linkPreviews } from '$lib/cognis-links';
import { COGNIS_REF_TAG } from '$lib/cognis-ref';
import CognisLinkChip from '$lib/components/chat/CognisLinkChip.svelte';
import type { LinkPreviewItem } from '$lib/types/api';

export interface CognisLinkChipsOptions {
  /** The rendered HTML, so a re-render turns its new links into chips. */
  html?: string | null;
  /** Off while a reply streams: its links settle when the text does. */
  enabled?: boolean;
  resolve?: (href: string) => Promise<LinkPreviewItem>;
  peek?: (href: string) => LinkPreviewItem | undefined;
}

const CHIP_HOST = 'data-cognis-link-chip';

/**
 * Turns links to Cognis documents and apps in rendered Markdown into chips.
 *
 * The link stays as written until its target is known; a known target (a re-render)
 * draws its chip at once. Links in code and links to other sites are left alone.
 */
export function cognisLinkChips(root: HTMLElement, options: CognisLinkChipsOptions = {}) {
  let current = options;
  let generation = 0;
  const mounted = new Set<Record<string, unknown>>();

  function clear(): void {
    for (const component of mounted) void unmount(component);
    mounted.clear();
  }

  function replace(anchor: HTMLAnchorElement, item: LinkPreviewItem, text: string): void {
    if (!anchor.isConnected) return;
    const host = document.createElement('span');
    host.setAttribute(CHIP_HOST, '');
    host.className = 'cognis-link-chip-host';
    anchor.replaceWith(host);
    mounted.add(mount(CognisLinkChip, { target: host, props: { item, text } }));
  }

  function hydrate(): void {
    generation += 1;
    const run = generation;
    clear();
    if (current.enabled === false) return;
    const resolve = current.resolve ?? ((href: string) => linkPreviews.resolve(href));
    const peek = current.peek ?? ((href: string) => linkPreviews.peek(href));
    for (const anchor of root.querySelectorAll<HTMLAnchorElement>('a[href]')) {
      if (anchor.closest(`pre, code, [${CHIP_HOST}], ${COGNIS_REF_TAG}`)) continue;
      const href = anchor.getAttribute('href') ?? '';
      if (!classifyCognisLink(href, window.location.origin)) continue;
      const text = anchor.textContent ?? '';
      const known = peek(href);
      if (known) {
        replace(anchor, known, text);
        continue;
      }
      resolve(href).then(
        (item) => { if (run === generation) replace(anchor, item, text); },
        // Not resolvable now (offline, signed out): the plain link still opens it.
        () => undefined,
      );
    }
  }

  hydrate();
  return {
    update(next: CognisLinkChipsOptions = {}): void {
      const changed = next.html !== current.html || next.enabled !== current.enabled;
      current = next;
      if (changed) hydrate();
    },
    destroy(): void {
      generation += 1;
      clear();
    },
  };
}
