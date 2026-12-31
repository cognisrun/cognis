<script lang="ts">
  import { foreignHtml } from '$lib/foreign-html';
  /**
   * An HTML file of another instance, as a still page. A page with scripts could send its own frame
   * to any address, which no policy of the page forbids, so its scripts never run here.
   */
  let { html, title }: { html: string; title: string } = $props();
</script>

<p class="border-b border-separator px-4 py-2 text-xs text-muted">Shown without scripts and without anything it loads from elsewhere. Download the file to open it in full.</p>
<iframe {title} sandbox="" referrerpolicy="no-referrer" srcdoc={foreignHtml(html)} class="h-full min-h-96 w-full border-0 bg-white" data-testid="foreign-html"></iframe>
