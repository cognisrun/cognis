import { renderMarkdown, type MarkdownRenderContext } from '$lib/markdown';
import type { StoreListing } from '$lib/types/api';

// A description or release notes written by someone else load nothing from anywhere:
// an image is its alt text, and a video player stays text.
const publisherContext: MarkdownRenderContext = { cacheKey: 'store-publisher', resolveImage: () => null, embeds: false };

/**
 * Markdown from a package's publisher. Instance packages are written by people in this Cognis;
 * bundled ones by Cognis itself and render as before.
 */
export const renderPackageMarkdown = (markdown: string, source: StoreListing['source']): string =>
  renderMarkdown(markdown, source === 'bundled' ? undefined : publisherContext);
