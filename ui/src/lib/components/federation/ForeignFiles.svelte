<script lang="ts">
  import Download from 'lucide-svelte/icons/download';
  import FileText from 'lucide-svelte/icons/file-text';

  import type { ForeignContactFile } from '$lib/app-contacts';
  import Card from '$lib/components/ui/Card.svelte';
  import { apiUrl } from '$lib/config';
  import { formatBytes } from '$lib/knowledge/format';

  /**
   * What came with a message from another instance. Files and pictures are loaded from this
   * instance, which checks them, and documents open as documents that were shared from there.
   */
  let { files }: { files: ForeignContactFile[] } = $props();
</script>

<ul class="mt-3 max-w-xl space-y-2" aria-label="Attachments">
  {#each files as file, index (index)}
    <li>
      <Card class="min-w-0 overflow-hidden rounded-xl p-0 shadow-none">
        {#if file.picture && file.href}
          <img src={apiUrl(file.href)} alt={file.title} loading="lazy" decoding="async" class="max-h-80 w-full bg-inset object-contain" />
        {/if}
        <div class="flex min-h-11 items-center gap-2 px-3 py-2 text-sm">
          <FileText size={16} class="shrink-0 text-muted" aria-hidden="true" />
          <span class="min-w-0 flex-1 [overflow-wrap:anywhere]">
            {#if file.item_id}
              <!-- Not preloaded on hover: opening a document tells its owner. -->
              <a href={`/library/shared/${encodeURIComponent(file.item_id)}`} data-sveltekit-preload-data="off" class="font-medium text-accent underline-offset-2 hover:underline"><bdi>{file.title}</bdi></a>
            {:else}
              <bdi class="font-medium text-foreground">{file.title}</bdi>
            {/if}
            {#if file.size_bytes}<span class="whitespace-nowrap text-xs text-muted"> · {formatBytes(file.size_bytes)}</span>{/if}
            {#if !file.item_id && !file.href}<span class="block text-xs text-muted">Not available at the moment</span>{/if}
          </span>
          {#if file.href}
            <a href={apiUrl(file.href)} download={file.title} aria-label={`Download ${file.title}`} title="Download"
              class="-mr-2 flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-surface-hover hover:text-foreground">
              <Download size={16} aria-hidden="true" />
            </a>
          {/if}
        </div>
      </Card>
    </li>
  {/each}
</ul>
