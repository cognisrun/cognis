import { mount, unmount } from 'svelte';
import { classifyCognisLink, linkPreviews, type CognisLink } from '$lib/cognis-links';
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
  /** The last answer seen for a link, drawn while the current one loads. */
  remembered?: (href: string) => LinkPreviewItem | undefined;
  /** Told when chips are waiting for their targets, so a chat row can keep its settled height meanwhile. */
  wait?: (pending: PromiseLike<unknown>) => void;
}

const CHIP_HOST = 'data-cognis-link-chip';

/** The chip a link shows until its target is known: the link's words as its name. */
function pendingLinkPreview(href: string, link: CognisLink, text: string): LinkPreviewItem {
  const title = text.trim() || href;
  return {
    link: href, available: true, kind: link.kind, open_href: href,
    app: link.kind === 'app'
      ? { configuration_id: link.id, package_id: '', title, app: null, icon_url: null, entry: null }
      : null,
    document: link.kind === 'document'
      ? { kind: link.id.startsWith('art_') ? 'artifact' : 'deliverable', id: link.id, lineage_id: link.id, title, format: '', icon: null }
      : null,
  };
}

/**
 * Turns links to Cognis documents and apps in rendered Markdown into chips.
 *
 * A link whose target is not known yet shows a chip of the same size at once, named by the link's own words,
 * so the message does not grow when the target arrives; a known target (a re-render) draws its chip directly.
 * Links in code and links to other sites are left alone.
 */
export function cognisLinkChips(root: HTMLElement, options: CognisLinkChipsOptions = {}) {
  let current = options;
  let generation = 0;
  const mounted = new Map<HTMLElement, Record<string, unknown>>();

  function clear(): void {
    for (const component of mounted.values()) void unmount(component);
    mounted.clear();
  }

  function show(host: HTMLElement, item: LinkPreviewItem, text: string, pending = false): void {
    const previous = mounted.get(host);
    // A reader who focused the chip while it loaded keeps focus on it.
    const focused = host.contains(document.activeElement);
    if (previous) void unmount(previous);
    mounted.set(host, mount(CognisLinkChip, { target: host, props: { item, text, pending } }));
    if (focused) [...host.querySelectorAll<HTMLElement>('a')].pop()?.focus();
  }

  function replace(anchor: HTMLAnchorElement, item: LinkPreviewItem, text: string, pending = false): HTMLElement {
    const host = document.createElement('span');
    host.setAttribute(CHIP_HOST, '');
    host.className = 'cognis-link-chip-host';
    anchor.replaceWith(host);
    show(host, item, text, pending);
    return host;
  }

  function hydrate(): void {
    generation += 1;
    const run = generation;
    clear();
    // What another instance wrote must not look like something of this one.
    if (current.enabled === false || root.closest('[data-foreign-instance]')) return;
    const resolve = current.resolve ?? ((href: string) => linkPreviews.resolve(href));
    const peek = current.peek ?? ((href: string) => linkPreviews.peek(href));
    const remembered = current.remembered ?? ((href: string) => linkPreviews.remembered(href));
    const pending: Promise<unknown>[] = [];
    for (const anchor of root.querySelectorAll<HTMLAnchorElement>('a[href]')) {
      if (anchor.closest(`pre, code, [${CHIP_HOST}], ${COGNIS_REF_TAG}`)) continue;
      const href = anchor.getAttribute('href') ?? '';
      const link = classifyCognisLink(href, window.location.origin);
      if (!link) continue;
      const text = anchor.textContent ?? '';
      const known = peek(href);
      if (known) {
        replace(anchor, known, text);
        continue;
      }
      // The last answer seen, or a pending chip of the same size, so the message keeps its layout when
      // the answer arrives.
      const last = remembered(href);
      const host = replace(anchor, last ?? pendingLinkPreview(href, link, text), text, !last);
      pending.push(resolve(href).then(
        (item) => { if (run === generation && host.isConnected) show(host, item, text); },
        // Not resolvable now (offline, signed out): a chip named by the link's words still opens it.
        () => { if (!last && run === generation && host.isConnected) show(host, pendingLinkPreview(href, link, text), text); },
      ));
    }
    if (pending.length) current.wait?.(Promise.all(pending));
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
