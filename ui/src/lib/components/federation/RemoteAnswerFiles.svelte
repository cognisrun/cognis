<script lang="ts">
  import FileText from 'lucide-svelte/icons/file-text';

  /**
   * Files that an agent of another instance sent with its answer. They stay there, and open like a shared
   * document. Their names are its words.
   */
  let { files, instance }: { files: Array<{ ref: string; name: string }>; instance: string } = $props();
</script>

<ul class="mt-3 flex flex-col gap-2" aria-label={`Files from ${instance}`} data-copy-exclude data-testid="remote-answer-files">
  {#each files as file (file.ref)}
    <li class="min-w-0">
      <!-- Not preloaded on hover: opening it asks the other instance. -->
      <a href={`/library/shared/${encodeURIComponent(file.ref)}`} data-sveltekit-preload-data="off"
        class="flex min-h-11 min-w-0 max-w-md items-center gap-3 rounded-xl bg-inset px-3 py-2 text-foreground no-underline hover:bg-surface-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
        <FileText size={18} class="shrink-0 text-secondary" aria-hidden="true" />
        <span class="min-w-0">
          <span class="block truncate text-sm font-medium"><bdi>{file.name}</bdi></span>
          <span class="block truncate text-xs text-muted">On {instance}</span>
        </span>
      </a>
    </li>
  {/each}
</ul>
