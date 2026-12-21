<script lang="ts" module>
  /** A search to run: its query (empty runs the typed one) and the history match it selects. */
  export interface SurfaceSearchRequest {
    id: number;
    query: string;
    session: string | null;
    ref: string | null;
  }
</script>

<script lang="ts">
  /**
   * Find in chat for a chat surface's timeline, loaded when it opens. Matches in the loaded rows follow the query as
   * it is typed and the history paged in while it is open; submitting it also searches the conversation's whole
   * history when the host can. The timeline view owns opening, closing and scrolling to a match.
   */
  import { tick, untrack } from 'svelte';
  import ChatSearchBar from '$lib/components/ChatSearchBar.svelte';
  import {
    findLocalChatMatches,
    findVisibleServerSearchTarget,
    mergeSearchResultsByTarget,
    serverSearchFallbackTargetId,
    type ChatSearchResult,
  } from '$lib/chat-search';
  import { addToast } from '$lib/stores/toasts';
  import type { TimelineItem } from '$lib/chat-v2/types';
  import type { ConversationFlatSearchMatch } from '$lib/types/api';

  interface Props {
    items: TimelineItem[];
    /** The shown timeline; a new one runs the submitted search again. */
    scopeKey: string | null;
    /** The host's loads settled, so a requested search may run. */
    ready: boolean;
    request: SurfaceSearchRequest | null;
    serverSearch?: ((query: string) => Promise<{ matches: ConversationFlatSearchMatch[] }>) | undefined;
    placeholder?: string;
    /** Show a match: `loaded` is false for a history match outside the loaded rows. */
    onSelect: (targetId: string, loaded: boolean) => void;
    onClose: () => void;
    query?: string;
    matchedIds?: Set<string>;
    selectedId?: string | null;
    /** The selected history match when it is outside the loaded rows. */
    remoteMatch?: ConversationFlatSearchMatch['match'] | null;
  }

  let {
    items, scopeKey, ready, request, serverSearch = undefined, placeholder = undefined, onSelect, onClose,
    query = $bindable(''), matchedIds = $bindable(new Set<string>()), selectedId = $bindable(null),
    remoteMatch = $bindable(null),
  }: Props = $props();

  let input = $state<HTMLInputElement | null>(null);
  let loading = $state(false);
  // The submitted query's matches in the whole history, and the scope they were read for.
  let server = $state<{ query: string; scopeKey: string; matches: ConversationFlatSearchMatch[] } | null>(null);
  let ranRequest = 0;

  const results = $derived.by<ChatSearchResult[]>(() => {
    const typed = query.trim();
    if (!typed) return [];
    const history = server && server.query === typed && server.scopeKey === scopeKey ? server.matches : [];
    return mergeSearchResultsByTarget([
      ...findLocalChatMatches(items, typed).map(match => ({ source: 'local' as const, local: match, targetId: match.id })),
      ...history.map(match => ({
        source: 'server' as const,
        server: match,
        targetId: findVisibleServerSearchTarget(items, match) ?? serverSearchFallbackTargetId(match),
      })),
    ]);
  });
  const selectedIndex = $derived(Math.max(0, results.findIndex(result => result.targetId === selectedId)));

  $effect(() => {
    const current = results;
    const index = selectedIndex;
    untrack(() => {
      matchedIds = new Set(current.map(result => result.targetId));
      const selected = current[index];
      remoteMatch = selected?.source === 'server' && !items.some(item => item.id === selected.targetId)
        ? selected.server.match : null;
    });
  });

  /** The find field, for the find shortcut. */
  export function field(): HTMLInputElement | null {
    return input;
  }

  function select(index: number): void {
    if (results.length === 0) return;
    const result = results[(index + results.length) % results.length];
    selectedId = result.targetId;
    onSelect(result.targetId, result.source === 'local' || items.some(item => item.id === result.targetId));
  }

  function setQuery(value: string): void {
    query = value;
    selectedId = null;
  }

  async function run(seed: { session: string | null; ref: string | null } | null = null): Promise<void> {
    const typed = query.trim();
    const searchedScope = scopeKey;
    if (!typed || !searchedScope) return;
    loading = true;
    try {
      const response = serverSearch ? await serverSearch(typed) : { matches: [] };
      if (query.trim() !== typed || scopeKey !== searchedScope) return;
      server = { query: typed, scopeKey: searchedScope, matches: response.matches };
      await tick();
      let target: string | null = null;
      if (seed?.session) {
        const inSession = response.matches.filter(match => match.intaris_session_id === seed.session || match.session_id === seed.session);
        const match = inSession.find(candidate => seed.ref && candidate.match.ref_id === seed.ref) ?? inSession[0];
        if (match) target = findVisibleServerSearchTarget(items, match) ?? serverSearchFallbackTargetId(match);
      }
      const index = target ? results.findIndex(result => result.targetId === target) : -1;
      select(index >= 0 ? index : 0);
    } catch (err) {
      // The loaded rows still match.
      addToast(err instanceof Error ? err.message : 'Conversation search failed', 'error');
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    const handleKeydown = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      onClose();
    };
    window.addEventListener('keydown', handleKeydown);
    return () => window.removeEventListener('keydown', handleKeydown);
  });

  // A requested search runs once the host's loads settle.
  $effect(() => {
    const next = request;
    if (!next || next.id === ranRequest || !ready || !scopeKey) return;
    untrack(() => {
      ranRequest = next.id;
      if (next.query) query = next.query;
      void run({ session: next.session, ref: next.ref });
    });
  });

  // Another timeline shown while a history search is open runs it again there.
  $effect(() => {
    const shown = scopeKey;
    if (!shown || !ready) return;
    untrack(() => {
      if (server && server.scopeKey !== shown && server.query === query.trim()) {
        selectedId = null;
        void run();
      }
    });
  });
</script>

<ChatSearchBar
  bind:inputElement={input}
  bind:query={() => query, setQuery}
  {results}
  {selectedIndex}
  {loading}
  disabled={!scopeKey}
  {placeholder}
  onSubmit={() => void run()}
  onClose={onClose}
  onNext={() => select(selectedIndex + 1)}
  onPrevious={() => select(selectedIndex - 1)}
/>
