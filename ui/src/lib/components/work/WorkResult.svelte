<script lang="ts">
  /**
   * What a piece of agent work produced: the agent's message as chat renders it (markdown, the same
   * safe subset), in a box of bounded height that scrolls inside (about 12 lines on a phone, 16 on
   * wider screens), and the deliverable and files it made as cards that open like they do in chat.
   * A run that made only a deliverable shows its card as the content. The box never sets a scroll
   * trap: `overscroll-behavior: contain` keeps the page still at its ends.
   */
  import FileText from 'lucide-svelte/icons/file-text';
  import ChevronRight from 'lucide-svelte/icons/chevron-right';
  import Button from '$lib/components/ui/Button.svelte';
  import { documentLink } from '$lib/share-links';
  import { renderMarkdown } from '$lib/markdown';
  import type { AttachmentRef, WorkItemResult } from '$lib/types/api';
  import { workCopy, type WorkLanguage } from './work-item-view';

  let { result, language = 'en', onopen, label = '', whole = false }: {
    result: Partial<Pick<WorkItemResult, 'summary' | 'deliverable_id' | 'deliverable_title' | 'attachments'>>;
    language?: WorkLanguage;
    /** Open the whole run (its mini chat or page); absent where the host has none. */
    onopen?: (anchor: HTMLElement) => void;
    /** Show the text at its full height: the host itself scrolls. */
    whole?: boolean;
    /** Names the region for assistive technology. */
    label?: string;
  } = $props();

  const copy = $derived(workCopy(language));
  const text = $derived((result.summary ?? '').trim());
  const html = $derived(text ? renderMarkdown(text) : '');
  const files = $derived((result.attachments ?? []).map((file): AttachmentRef => ({
    artifact_id: file.artifact_id, filename: file.filename ?? copy.file, kind: file.mime_type?.startsWith('image/') ? 'image' : 'file',
    mime_type: file.mime_type ?? 'application/octet-stream', size_bytes: file.size_bytes ?? 0,
  } as AttachmentRef)));
  let MessageAttachments = $state<typeof import('$lib/components/MessageAttachments.svelte').default | null>(null);
  $effect(() => {
    if (files.length && !MessageAttachments) void import('$lib/components/MessageAttachments.svelte').then((module) => { MessageAttachments = module.default; });
  });

  let box = $state<HTMLElement | null>(null);
  let overflowing = $state(false);
  let atEnd = $state(true);
  function measure() {
    if (!box) return;
    overflowing = box.scrollHeight > box.clientHeight + 1;
    atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 2;
  }
  $effect(() => {
    void html;
    if (!box) return;
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    observer?.observe(box);
    return () => observer?.disconnect();
  });
</script>

<div class="work-output" data-testid="work-result">
  {#if html}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex (a scrollable region needs keyboard access) -->
    <div class="work-result-text chat-markdown prose prose-sm max-w-none break-words prose-p:my-1 prose-a:text-accent prose-a:underline prose-a:underline-offset-2" class:whole
      bind:this={box} onscroll={measure} role="region" aria-label={label || copy.result} tabindex="0"
      data-testid="work-result-text" data-overflowing={overflowing ? 'true' : undefined} data-faded={overflowing && !atEnd ? 'true' : undefined}>
      {@html html}
    </div>
    {#if overflowing && onopen}
      <Button variant="ghost" size="sm" class="work-show-all" data-testid="work-result-show-all"
        onclick={(event) => onopen(event.currentTarget as HTMLElement)}>{copy.showAll}</Button>
    {/if}
  {/if}
  {#if result.deliverable_id}
    <a class="work-doc" class:primary={!html} href={documentLink(result.deliverable_id)} data-workspace-launch data-testid="work-result-deliverable">
      <span class="work-doc-icon" aria-hidden="true"><FileText size={html ? 18 : 22} /></span>
      <span class="work-doc-text">
        <span class="work-doc-title">{result.deliverable_title || copy.document}</span>
        <span class="work-doc-kind">{copy.document}</span>
      </span>
      <ChevronRight size={16} aria-hidden="true" class="work-doc-chevron" />
    </a>
  {/if}
  {#if files.length && MessageAttachments}
    <div class="work-files" data-testid="work-result-files"><MessageAttachments attachments={files} /></div>
  {/if}
</div>

<style>
  .work-output { display: flex; flex-direction: column; gap: .5rem; min-width: 0; }
  /* 12 lines of the body text on a phone, 16 from a tablet up; scrolls inside, never chains to the page. */
  .work-result-text {
    --work-lines: 12; max-height: calc(var(--work-lines) * 1.5em); font-size: .875rem; line-height: 1.5;
    overflow-y: auto; overscroll-behavior: contain; -webkit-overflow-scrolling: touch; color: inherit;
  }
  @media (min-width: 768px) { .work-result-text { --work-lines: 16; } }
  .work-result-text.whole { max-height: none; }
  /* A quiet fade says there is more below; it leaves at the end of the text. */
  .work-result-text[data-faded='true'] {
    -webkit-mask-image: linear-gradient(to bottom, black calc(100% - 2.25rem), transparent);
    mask-image: linear-gradient(to bottom, black calc(100% - 2.25rem), transparent);
  }
  .work-result-text > :global(:first-child) { margin-top: 0; }
  .work-result-text > :global(:last-child) { margin-bottom: 0; }
  .work-output :global(.work-show-all) { align-self: flex-start; }
  .work-doc {
    display: flex; align-items: center; gap: .625rem; min-height: 44px; padding: .5rem .75rem; border-radius: .75rem;
    color: inherit; text-decoration: none; min-width: 0;
    background: color-mix(in srgb, currentColor 6%, transparent);
  }
  .work-doc:active { opacity: .7; }
  .work-doc.primary { min-height: 56px; }
  .work-doc-icon { display: grid; place-items: center; flex: none; color: rgb(var(--color-accent)); }
  .work-doc-text { display: flex; flex-direction: column; flex: 1; min-width: 0; }
  .work-doc-title { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .work-doc-kind { font-size: .75rem; opacity: .65; }
  .work-doc :global(.work-doc-chevron) { flex: none; opacity: .5; }
</style>
