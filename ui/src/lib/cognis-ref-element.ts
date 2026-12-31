import { mount, unmount } from 'svelte';
import { linkPreviews } from '$lib/cognis-links';
import { COGNIS_REF_TAG } from '$lib/cognis-ref';
import CognisRefChip from '$lib/components/chat/CognisRefChip.svelte';
import type { LinkPreviewItem } from '$lib/types/api';

// Conversations change state (a worker starts or finishes a turn), so their chips ask again
// while they are on screen and the tab is visible.
const LIVE_KINDS = new Set(['conversation', 'managed_conversation']);
const LIVE_REFRESH_MS = 20_000;

/**
 * `<cognis-ref data-ref="conv_…">conv_…</cognis-ref>`: a bare Cognis ID in rendered Markdown.
 *
 * It asks what the ID names only once it comes near the screen, so a long history costs nothing
 * until it is read; IDs that become visible together go out as one request (`linkPreviews`
 * batches and caches). A readable target becomes a chip; anything else keeps its text, muted, as
 * "Not available".
 *
 * The written ID stays in the element as visually hidden text and the chip is marked
 * `data-copy-exclude`, so copying, search and source-anchored comments still see the message
 * text exactly as written.
 */
class CognisRefElement extends HTMLElement {
  #chip: Record<string, unknown> | null = null;
  #source: HTMLElement | null = null;
  #shown: string | null = null;
  #run = 0;

  connectedCallback(): void {
    const id = this.dataset.ref ?? '';
    if (!id || this.#source || this.dataset.state) return;
    // An ID that another instance wrote names something there, not here.
    if (this.closest('[data-foreign-instance]')) return;
    const known = linkPreviews.peek(id);
    if (known) this.#show(known);
    else if (nearScreen) nearScreen.observe(this);
    else this.resolve();
  }

  disconnectedCallback(): void {
    this.#run += 1;
    nearScreen?.unobserve(this);
    stopWatching(this);
    this.#unmountChip();
    if (this.#source) {
      this.replaceChildren(...Array.from(this.#source.childNodes));
      this.#source = null;
    }
    this.#shown = null;
    delete this.dataset.state;
    this.removeAttribute('title');
  }

  resolve(): void {
    const run = ++this.#run;
    linkPreviews.resolve(this.dataset.ref ?? '').then(
      (item) => { if (run === this.#run && this.isConnected) this.#show(item); },
      // Not resolvable now (offline, signed out, a shared page): the ID stays as written.
      () => undefined,
    );
  }

  #show(item: LinkPreviewItem): void {
    const shown = JSON.stringify(item);
    if (shown === this.#shown) return;
    this.#shown = shown;
    this.#unmountChip();
    if (!item.available) {
      if (this.#source) this.replaceChildren(...Array.from(this.#source.childNodes));
      this.#source = null;
      this.dataset.state = 'unavailable';
      this.title = 'Not available';
      stopWatching(this);
      return;
    }
    this.removeAttribute('title');
    this.dataset.state = 'chip';
    if (!this.#source) {
      this.#source = document.createElement('span');
      this.#source.className = 'cognis-ref-source';
      this.#source.setAttribute('aria-hidden', 'true');
      this.#source.append(...Array.from(this.childNodes));
      this.append(this.#source);
    }
    const host = document.createElement('span');
    host.setAttribute('data-copy-exclude', '');
    this.append(host);
    this.#chip = mount(CognisRefChip, { target: host, props: { item, id: this.dataset.ref ?? '' } });
    if (item.kind && LIVE_KINDS.has(item.kind)) onScreen?.observe(this);
  }

  #unmountChip(): void {
    if (!this.#chip) return;
    void unmount(this.#chip);
    this.#chip = null;
    this.querySelector(':scope > [data-copy-exclude]')?.remove();
  }
}

const observing = typeof IntersectionObserver !== 'undefined';

// First resolution: a little ahead of scrolling, once per element.
const nearScreen = observing
  ? new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      nearScreen?.unobserve(entry.target);
      (entry.target as CognisRefElement).resolve();
    }
  }, { rootMargin: '600px 0px' })
  : null;

// Conversation chips on screen now; one shared timer refreshes them while there are any.
const visible = new Set<CognisRefElement>();
let liveTimer: ReturnType<typeof setInterval> | undefined;

function refreshVisible(): void {
  if (document.hidden) return;
  // One question per ID, all in one batch; every chip of that ID then takes the new answer.
  for (const id of new Set(Array.from(visible, (element) => element.dataset.ref ?? ''))) {
    void linkPreviews.refresh(id).catch(() => undefined);
  }
  for (const element of visible) element.resolve();
}

function syncTimer(): void {
  if (visible.size && liveTimer === undefined) liveTimer = setInterval(refreshVisible, LIVE_REFRESH_MS);
  if (!visible.size && liveTimer !== undefined) {
    clearInterval(liveTimer);
    liveTimer = undefined;
  }
}

function stopWatching(element: CognisRefElement): void {
  onScreen?.unobserve(element);
  visible.delete(element);
  syncTimer();
}

const onScreen = observing
  ? new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const element = entry.target as CognisRefElement;
      // A record queued before the chip left the page or stopped being a chip is stale.
      if (entry.isIntersecting && element.isConnected && element.dataset.state === 'chip') visible.add(element);
      else visible.delete(element);
    }
    syncTimer();
  })
  : null;

export function registerCognisRefElement(): void {
  if (!customElements.get(COGNIS_REF_TAG)) customElements.define(COGNIS_REF_TAG, CognisRefElement);
}
