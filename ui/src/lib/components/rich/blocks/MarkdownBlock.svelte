<script lang="ts">
  import { contentImageResolver, contentImages } from '$lib/content-images';
  import { MATH_MARKDOWN, renderMarkdown } from '$lib/markdown';
  import { blockText, blockTitle, type RichBlock } from '$lib/rich-deliverable';
  import { loadMath, mathState, mayContainMath } from '../math';

  export let block: RichBlock;
  export let cs = false;
  // Formulas render by default; `math: false` keeps the text as written.
  $: math = block.math !== false;
  $: if (math && typeof document !== 'undefined' && mayContainMath(blockText(block))) {
    loadMath().catch(() => undefined);
  }
  const resolveContentImage = contentImageResolver();

  // `$mathState` re-renders once the engine settles: typeset, or each formula as its source.
  $: rendered = render(blockText(block), math, $mathState);

  function render(text: string, typeset: boolean, _state: typeof $mathState): string {
    return renderMarkdown(text, typeset ? MATH_MARKDOWN : undefined);
  }
  $: publicationHtml = renderPublicationMarkdown(rendered, block);
  $: role = typeof block.role === 'string' ? block.role : '';

  function renderPublicationMarkdown(value: string, current: RichBlock): string {
    // Everything below goes into HTML that was sanitized before, so each value is escaped.
    const anchor = typeof current.__publication_anchor === 'string' ? escapeHtml(current.__publication_anchor) : '';
    if (!anchor) return value;
    const level = [2, 3, 4].includes(Number(current.__publication_level))
      ? Number(current.__publication_level)
      : 2;
    const title = blockTitle(current);
    const descriptors = Array.isArray(current.__publication_markdown_headings)
      ? current.__publication_markdown_headings as Array<Record<string, unknown>>
      : [];
    const linkTargets = current.__publication_link_targets && typeof current.__publication_link_targets === 'object'
      ? current.__publication_link_targets as Record<string, string>
      : {};
    let headingIndex = 0;
    const content = value.replace(/<h[1-4](?:\s[^>]*)?>([\s\S]*?)<\/h[1-4]>/gi, (_match, inner) => {
      if (!title && headingIndex === 0) {
        headingIndex += 1;
        return `<h${level} id="${anchor}" tabindex="-1">${inner}</h${level}>`;
      }
      const descriptor = descriptors.find((item) => item.index === headingIndex);
      headingIndex += 1;
      const nestedAnchor = typeof descriptor?.anchor === 'string' ? escapeHtml(descriptor.anchor) : '';
      const id = nestedAnchor ? ` id="${nestedAnchor}" tabindex="-1"` : '';
      const nestedLevel = [2, 3, 4].includes(Number(descriptor?.level)) ? Number(descriptor?.level) : 3;
      return `<h${nestedLevel}${id}>${inner}</h${nestedLevel}>`;
    });
    const withLinks = content.replace(/href="#([^"]+)"/gi, (match, fragment) => {
      const name = slug(fragment);
      const target = Object.hasOwn(linkTargets, name) ? linkTargets[name] : undefined;
      return typeof target === 'string' && target ? `href="#${escapeHtml(target)}"` : match;
    });
    if (!title) return withLinks;
    return `<h${level} id="${anchor}" tabindex="-1">${escapeHtml(title)}</h${level}>${withLinks}`;
  }

  function escapeHtml(value: string): string {
    return value
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;')
      .replaceAll("'", '&#39;');
  }

  function slug(value: string): string {
    return value
      .normalize('NFKD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-|-$/g, '') || 'section';
  }
</script>

<div class="rich-markdown" data-rich-block-type="markdown" data-rich-role={role || undefined} use:contentImages={{ html: publicationHtml, resolve: resolveContentImage }}>{@html publicationHtml}</div>
