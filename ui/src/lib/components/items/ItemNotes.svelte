<script lang="ts" module>
  /** Unsaved text per item, so closing the detail or a failed save never loses it (this session only). */
  const drafts = new Map<string, string>();
</script>

<script lang="ts">
  /**
   * The private notes of an item: what was written, then the field that adds one.
   */
  import Pencil from 'lucide-svelte/icons/pencil';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import Button from '$lib/components/ui/Button.svelte';
  import type { ItemCopy } from '$lib/items/copy';
  import type { ItemNote } from '$lib/items/notes';

  let { draftKey, notes, hint = '', copy, when, onadd, onedit, ondelete }: {
    /** The document, list and item the unsaved text belongs to. */
    draftKey: string;
    notes: ItemNote[];
    /** Who can read the notes. */
    hint?: string;
    copy: ItemCopy;
    when: (at: string) => string;
    /** Each resolves to whether it was saved; absent when the reader cannot do it. */
    onadd?: (text: string) => Promise<boolean>;
    onedit?: (id: string, text: string) => Promise<boolean>;
    ondelete?: (id: string) => Promise<boolean>;
  } = $props();

  const MAX = 2000;
  // Notes of an earlier release can be this long.
  const MAX_EDIT = 2048;
  const id = $props.id();
  // The component is keyed by the item, so its first draft key is the only one.
  // svelte-ignore state_referenced_locally
  const key = draftKey;
  let text = $state(drafts.get(key) ?? '');
  let busy = $state(false);
  let failed = $state<string | null>(null);
  let editing = $state<{ id: string; text: string } | null>(null);
  let deleting = $state<string | null>(null);

  $effect(() => {
    if (text) drafts.set(key, text); else drafts.delete(key);
  });

  async function attempt(run: () => Promise<boolean>, problem: string): Promise<boolean> {
    if (busy) return false;
    busy = true;
    failed = null;
    const saved = await run().catch(() => false);
    busy = false;
    if (!saved) failed = problem;
    return saved;
  }
  async function submit() {
    const value = text.trim();
    // drafts, not only state: the detail may have closed while it was saving.
    if (value && await attempt(() => onadd!(value), copy.noteNotSaved)) { text = ''; drafts.delete(key); }
  }
  async function saveEdit() {
    const current = editing;
    if (current?.text.trim() && await attempt(() => onedit!(current.id, current.text.trim()), copy.noteNotSaved)) editing = null;
  }
  async function remove(note: ItemNote) {
    if (await attempt(() => ondelete!(note.id), copy.noteNotDeleted)) deleting = null;
  }
</script>

<section class="item-notes" aria-labelledby="{id}-title" data-testid="item-notes">
  <h3 id="{id}-title">{copy.notes}</h3>
  {#if notes.length}
    <ol>
      {#each notes as note (note.id)}
        <li>
          <div class="note-head">
            <span class="note-meta">
              {note.mine ? copy.noteYou : note.author}{#if note.handle && !note.mine}{' '}<bdi>{note.handle}</bdi>{/if} · <time datetime={note.at}>{when(note.at)}</time>{note.edited ? ` · ${copy.noteEdited}` : ''}
            </span>
            {#if note.mine && editing?.id !== note.id && deleting !== note.id}
              <span class="note-actions">
                {#if onedit}<Button variant="ghost" size="icon-mobile" aria-label={copy.noteEdit} title={copy.noteEdit} disabled={busy}
                  onclick={() => { deleting = null; editing = { id: note.id, text: note.text }; }}><Pencil size={16} aria-hidden="true" /></Button>{/if}
                {#if ondelete}<Button variant="ghost" size="icon-mobile" aria-label={copy.noteDelete} title={copy.noteDelete} disabled={busy}
                  onclick={() => { editing = null; deleting = note.id; }}><Trash2 size={16} aria-hidden="true" /></Button>{/if}
              </span>
            {/if}
          </div>
          {#if editing?.id === note.id}
            <textarea rows="3" maxlength={MAX_EDIT} aria-label={copy.noteEdit} bind:value={editing.text}></textarea>
            <div class="note-buttons">
              <Button variant="secondary" size="sm" disabled={busy} onclick={() => { editing = null; }}>{copy.cancel}</Button>
              <Button size="sm" disabled={busy || !editing.text.trim()} onclick={saveEdit}>{copy.noteSave}</Button>
            </div>
          {:else}<p>{note.text}</p>{/if}
          {#if deleting === note.id}
            <div class="note-buttons" role="group" aria-label={copy.noteDelete}>
              <Button variant="secondary" size="sm" disabled={busy} onclick={() => { deleting = null; }}>{copy.cancel}</Button>
              <Button variant="danger" size="sm" disabled={busy} onclick={() => void remove(note)}>{copy.noteDelete}</Button>
            </div>
          {/if}
        </li>
      {/each}
    </ol>
  {/if}
  {#if onadd}
    <div class="note-new">
      <textarea rows="3" maxlength={MAX} aria-label={copy.noteField} aria-describedby="{id}-hint" placeholder={copy.noteField} readonly={busy} bind:value={text}></textarea>
      <div class="note-foot">
        <span class="note-hint" id="{id}-hint">{hint}</span>
        <Button size="sm" disabled={busy || !text.trim()} onclick={() => void submit()} data-testid="item-note-submit">{copy.noteSave}</Button>
      </div>
    </div>
  {/if}
  <p class="note-problem" role="alert">{failed ?? ''}</p>
</section>

<style>
  .item-notes { display: flex; flex-direction: column; gap: .75rem; }
  h3 { margin: 0; font-size: .875rem; font-weight: 550; color: rgb(var(--color-secondary)); }
  ol { display: flex; flex-direction: column; gap: .75rem; margin: 0; padding: 0; list-style: none; }
  li { display: flex; flex-direction: column; gap: .25rem; }
  li p { margin: 0; font-size: .875rem; line-height: 1.5; white-space: pre-wrap; overflow-wrap: anywhere; }
  .note-head { display: flex; align-items: center; justify-content: space-between; gap: .5rem; }
  .note-meta, .note-hint { min-width: 0; color: rgb(var(--color-muted)); font-size: .8125rem; overflow-wrap: anywhere; }
  .note-actions { display: flex; flex: none; margin-block: -.375rem; }
  .note-new { display: flex; flex-direction: column; align-items: flex-start; gap: .5rem; }
  .note-foot { display: flex; align-items: center; justify-content: space-between; gap: .75rem; width: 100%; }
  .note-foot :global(button) { flex: none; }
  .note-buttons { display: flex; justify-content: flex-end; gap: .5rem; }
  .note-problem { margin: 0; color: rgb(var(--color-danger)); font-size: .8125rem; }
  .note-problem:empty { display: none; }
  textarea {
    width: 100%; padding: .5rem .75rem; border-radius: .625rem; border: 1px solid rgb(var(--color-control-border));
    background: rgb(var(--color-surface)); color: inherit; font: inherit; resize: vertical;
  }
</style>
