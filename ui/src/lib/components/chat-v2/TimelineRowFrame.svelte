<script lang="ts">
  import { untrack, type Snippet } from 'svelte';
  import { provideAsyncBlockWait, rememberedRowHeight, rememberRowHeight } from '$lib/chat-v2/row-heights';

  /**
   * One timeline row. Blocks inside it whose content arrives later (a deliverable, comment counts, sent
   * comments, images) report their wait here; while any waits, the row keeps the height it settled at last
   * time at this width, so opening or returning to a chat does not grow rows under the reader. A row never seen
   * at this width starts from its blocks' own size estimates and does not shrink while blocks wait, so content
   * that mounts in stages (a card, then its lazy blocks) does not dip below the estimate in between. Once nothing
   * waits, the row is its natural size again and that size is remembered.
   */
  let { rowKey, itemIds, children }: { rowKey: string; itemIds: string; children: Snippet } = $props();

  let element = $state<HTMLDivElement>();
  let waiting = $state(0);
  let waited = false;
  let width = $state(0);

  // Blocks report from their own effects: the count must not become a dependency of the caller's effect.
  // A row with a waiting block needs its width before the first paint to apply its remembered height; the
  // opening chat restores its reading position right after mounting. Reading it lays the page out, so only
  // such rows read it here (whichever of the first wait and the mount comes second); the others wait for the
  // observer.
  const readWidthForReservation = () => untrack(() => {
    if (!width && waiting > 0 && element) width = element.getBoundingClientRect().width;
  });

  provideAsyncBlockWait(() => {
    untrack(() => { waiting += 1; });
    readWidthForReservation();
    waited = true;
    let done = false;
    return () => {
      if (done) return;
      done = true;
      untrack(() => { waiting -= 1; });
    };
  }, () => untrack(() => {
    const current = width || element?.getBoundingClientRect().width || 0;
    return current > 0 && rememberedRowHeight(rowKey, current) !== null;
  }));

  // A block that ends its wait can hand over to content that mounts a frame or two later (a lazy view, a keyed
  // remount). The reservation outlasts the waits by two frames, so the row never shrinks in between: a
  // shrink clamps the scroll position, and the browser reports that as the reader scrolling away.
  let holding = $state(false);
  // The tallest this row has been while blocks wait; used only when no settled height is known.
  let peak = $state(0);
  $effect(() => {
    if (waiting > 0) {
      holding = true;
      return;
    }
    let frame = 0;
    frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => { holding = false; peak = 0; });
    });
    return () => cancelAnimationFrame(frame);
  });
  const reserved = $derived((waiting > 0 || holding) && width > 0 ? rememberedRowHeight(rowKey, width) ?? (peak || null) : null);

  $effect(() => {
    const node = element;
    if (!node) return;
    readWidthForReservation();
    // The observer reports the size it measured. Asking the row again would lay the page out once per resized
    // row whenever an earlier observer callback changed the page (a streamed message resizes on every frame).
    const observer = new ResizeObserver((entries) => {
      const box = entries.at(-1)?.borderBoxSize?.[0];
      if (!box) return;
      width = box.inlineSize;
      if (waiting > 0 || holding) peak = Math.max(untrack(() => peak), box.blockSize);
      if (waited && waiting === 0 && !holding && box.inlineSize > 0) rememberRowHeight(rowKey, box.inlineSize, box.blockSize);
    });
    observer.observe(node, { box: 'border-box' });
    return () => observer.disconnect();
  });

  $effect(() => {
    // The last wait ended and its hand-over is done: the row's natural height is its settled height.
    if (waiting !== 0 || holding || !waited || !element) return;
    const box = element.getBoundingClientRect();
    if (box.width > 0) rememberRowHeight(rowKey, box.width, box.height);
  });
</script>

<div bind:this={element} class="mb-8 last:mb-0" data-timeline-row-key={rowKey} data-timeline-item-ids={itemIds}
  style:min-height={reserved === null ? undefined : `${reserved}px`}>
  {@render children()}
</div>
