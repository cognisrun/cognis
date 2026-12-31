<script lang="ts">
  // Loaded on demand by ActionControl: the chat composer stays off every page that has no intake action.
  import AudioLines from 'lucide-svelte/icons/audio-lines';
  import Link from 'lucide-svelte/icons/link';
  import X from 'lucide-svelte/icons/x';
  import ChatV2Composer from '$lib/components/chat-v2/ChatV2Composer.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { api } from '$lib/api/client';
  import { auth } from '$lib/stores/auth';
  import { attachmentKindForMime } from '$lib/chat-v2/attachment-uploads';
  import type { AttachmentRef } from '$lib/types/api';
  import type { LibraryItem } from '$lib/library';
  import { onMount } from 'svelte';
  import { get } from 'svelte/store';
  import { actionFileType, type IntakeActionInput, type IntakeDraft } from './actions';
  import {
    emptyIntakeDraft, intakeLinks, takeSharedDraft, INTAKE_MAX_LINKS, INTAKE_MAX_RECORDINGS, INTAKE_TEXT_MAX_LENGTH,
  } from './intake';
  import { getRichViewerContext } from './viewer-context';

  // An ID of a recording here names nothing on the instance that a foreign document comes from.
  const offersRecordings = !getRichViewerContext()?.foreignInstance?.();
  const RECORDING_FORMAT = 'application/vnd.cognis.recording+json';

  let { action, label, description = '', input, value: given, disabled = false, onchange, onsubmit, onbusy }: {
    /** The action's name: content shared to Cognis for it (/share) fills the draft once. */
    action: string;
    label: string;
    description?: string;
    input: IntakeActionInput;
    /** Empty until the person adds something. */
    value: IntakeDraft | '' | undefined;
    disabled?: boolean;
    onchange: (draft: IntakeDraft) => void;
    /** Enter in the composer submits the form, as Send does in chat. */
    onsubmit: () => void;
    /** True while a voice clip is being transcribed: the form must not submit without its words. */
    onbusy?: (busy: boolean) => void;
  } = $props();

  const value = $derived(given || emptyIntakeDraft());
  onMount(() => {
    void takeSharedDraft(action, input, get(auth).user?.email).then(draft => { if (draft) onchange(draft); })
      .catch(() => { error = 'Could not read what was shared.'; });
  });
  const maxFiles = $derived(input.max_files ?? 10);
  const maxBytes = $derived(input.max_bytes ?? 200 * 1024 * 1024);
  let error = $state('');
  let transcribing = $state(false);
  let pickerOpen = $state(false);
  let recordings = $state<LibraryItem[] | null>(null);
  let recordingsError = $state('');
  const descriptionId = `intake-${crypto.randomUUID().slice(0, 8)}`;

  // Chips for the chosen files, shown by the composer's own attachment strip. Their IDs are local.
  const fileIds = new WeakMap<File, string>();
  function fileId(file: File): string {
    let id = fileIds.get(file);
    if (!id) { id = `local:${crypto.randomUUID()}`; fileIds.set(file, id); }
    return id;
  }
  const previews = new Map<string, string>();
  const attachments = $derived(value.files.map((file): AttachmentRef => {
    const id = fileId(file);
    const mime = actionFileType(file);
    if (mime.startsWith('image/') && !previews.has(id)) previews.set(id, URL.createObjectURL(file));
    return {
      artifact_id: id, kind: attachmentKindForMime(mime), mime_type: mime, filename: file.name,
      size_bytes: file.size, blob_url: previews.get(id) ?? null, upload_state: 'uploaded',
    };
  }));
  $effect(() => () => { for (const url of previews.values()) URL.revokeObjectURL(url); });

  function update(patch: Partial<IntakeDraft>) {
    onchange({ ...value, ...patch });
  }
  function accepted(file: File): boolean {
    const mime = actionFileType(file);
    return !input.accept?.length || input.accept.some(pattern =>
      mime === pattern || (pattern.endsWith('/*') && mime.startsWith(pattern.slice(0, -1))));
  }
  function addFiles(selected: File[]) {
    error = '';
    const room = maxFiles - value.files.length;
    const fitting = selected.filter(file => file.size > 0 && file.size <= maxBytes && accepted(file));
    if (fitting.length < selected.length) error = `Some files were not added: each must be an accepted type and at most ${Math.floor(maxBytes / 1024 / 1024)} MB.`;
    if (fitting.length > room) error = `Up to ${maxFiles} files.`;
    if (room > 0 && fitting.length) update({ files: [...value.files, ...fitting.slice(0, room)] });
  }
  function addLinks(found: string[]) {
    const links = [...new Set([...value.links, ...found])];
    if (links.length > INTAKE_MAX_LINKS) error = `Up to ${INTAKE_MAX_LINKS} links.`;
    update({ links: links.slice(0, INTAKE_MAX_LINKS) });
  }
  // A pasted link becomes a chip; text around it stays in the message.
  function paste(event: ClipboardEvent) {
    const files = Array.from(event.clipboardData?.files ?? []);
    if (files.length) { event.preventDefault(); addFiles(files); return; }
    const text = event.clipboardData?.getData('text/plain') ?? '';
    const found = intakeLinks(text);
    if (!found.length) return;
    addLinks(found);
    let rest = text;
    for (const link of found) rest = rest.split(link).join('');
    if (!rest.trim()) event.preventDefault();
  }
  // A voice clip is transcribed at once and merged into the text, as chat does on send.
  async function recorded(attachment: AttachmentRef) {
    transcribing = true; error = '';
    onbusy?.(true);
    try {
      const spoken = (await api.stt.transcribeArtifact(attachment.artifact_id)).text.trim();
      if (!spoken) { error = "Couldn't transcribe the recording. Try again or type."; return; }
      const text = value.text.trim() ? `${value.text.trimEnd()}\n\n${spoken}` : spoken;
      update({
        text: text.slice(0, INTAKE_TEXT_MAX_LENGTH),
        voice_text: (value.voice_text ? `${value.voice_text}\n\n${spoken}` : spoken).slice(0, INTAKE_TEXT_MAX_LENGTH),
      });
    } catch (caught) {
      error = caught instanceof Error ? caught.message : 'Voice transcription failed';
    } finally {
      transcribing = false;
      onbusy?.(false);
    }
  }
  function removeAttachment(attachment: AttachmentRef) {
    if (attachment.voice_recording) return;
    const url = previews.get(attachment.artifact_id);
    if (url) { URL.revokeObjectURL(url); previews.delete(attachment.artifact_id); }
    update({ files: value.files.filter(file => fileId(file) !== attachment.artifact_id) });
  }
  async function openPicker() {
    pickerOpen = !pickerOpen;
    if (!pickerOpen || recordings) return;
    recordingsError = '';
    try {
      recordings = (await api.library.list({ kind: 'artifact', format: RECORDING_FORMAT, sort: 'updated' }, undefined, 20)).items;
    } catch (caught) {
      recordingsError = caught instanceof Error ? caught.message : 'Could not load recordings.';
    }
  }
  function chooseRecording(item: LibraryItem) {
    pickerOpen = false;
    if (value.recordings.some(chosen => chosen.id === item.id)) return;
    update({ recordings: [...value.recordings, { id: item.id, title: item.title || 'Recording' }] });
  }
</script>

<div class="intake" role="group" aria-label={label} aria-describedby={description ? descriptionId : undefined}>
  <span class="text-sm font-medium">{label}</span>
  {#if description}<p id={descriptionId} class="text-xs text-secondary">{description}</p>{/if}
  {#if value.links.length || value.recordings.length}
    <ul class="intake-chips" aria-label="Added links and recordings">
      {#each value.links as link (link)}
        <li class="intake-chip">
          <Link size={14} aria-hidden="true" /><span class="truncate" title={link}>{link.replace(/^https?:\/\//, '')}</span>
          <Button variant="ghost" size="icon" class="intake-chip-remove" aria-label={`Remove link ${link}`} {disabled} onclick={() => update({ links: value.links.filter(item => item !== link) })}><X size={14} aria-hidden="true" /></Button>
        </li>
      {/each}
      {#each value.recordings as recording (recording.id)}
        <li class="intake-chip">
          <AudioLines size={14} aria-hidden="true" /><span class="truncate">{recording.title}</span>
          <Button variant="ghost" size="icon" class="intake-chip-remove" aria-label={`Remove recording ${recording.title}`} {disabled} onclick={() => update({ recordings: value.recordings.filter(item => item.id !== recording.id) })}><X size={14} aria-hidden="true" /></Button>
        </li>
      {/each}
    </ul>
  {/if}
  <!-- The recorder hands its clip to `attachments`; the clip becomes text, so the setter keeps no chip for it. -->
  <ChatV2Composer
    bind:value={() => value.text, (text: string) => update({ text })}
    bind:attachments={() => attachments, () => {}}
    placeholder={input.placeholder || 'Write, paste a link, attach files or record'}
    ariaLabel={label}
    {disabled}
    busy={transcribing}
    minRows={3}
    showSend={false}
    allowQueue={false}
    allowSlashCommands={false}
    maxLength={INTAKE_TEXT_MAX_LENGTH}
    onSend={onsubmit}
    onFiles={maxFiles ? addFiles : undefined}
    onPaste={paste}
    onRecorded={(attachment: AttachmentRef) => void recorded(attachment)}
    onSendRecorded={() => {}}
    onRemoveAttachment={removeAttachment}
  >
    {#snippet settings()}
      {#if offersRecordings}
        <Button variant="ghost" size="glyph" aria-label="Add a recording from Library" aria-expanded={pickerOpen}
          disabled={disabled || value.recordings.length >= INTAKE_MAX_RECORDINGS} onclick={() => void openPicker()}>
          <AudioLines size={17} aria-hidden="true" />
        </Button>
      {/if}
    {/snippet}
  </ChatV2Composer>
  {#if pickerOpen}
    <div class="intake-picker" role="listbox" aria-label="Recordings">
      {#if recordingsError}<p class="text-sm text-danger" role="alert">{recordingsError}</p>
      {:else if !recordings}<p class="text-sm text-muted" role="status">Loading recordings…</p>
      {:else if !recordings.length}<p class="text-sm text-muted">No recordings in your Library.</p>
      {:else}
        {#each recordings as item (item.id)}
          <Button variant="ghost" role="option" aria-selected={value.recordings.some(chosen => chosen.id === item.id)} class="intake-option" onclick={() => chooseRecording(item)}>
            <AudioLines size={14} aria-hidden="true" /><span class="truncate">{item.title || 'Recording'}</span>
          </Button>
        {/each}
      {/if}
    </div>
  {/if}
  {#if transcribing}<p class="text-xs text-info" role="status">Transcribing voice…</p>{/if}
  {#if error}<p class="text-sm text-danger" role="alert">{error}</p>{/if}
</div>

<style>
  .intake { display: flex; flex-direction: column; gap: .4rem; min-width: 0; }
  .intake-chips { display: flex; flex-wrap: wrap; gap: .4rem; margin: 0; padding: 0; list-style: none; }
  .intake-chip { display: inline-flex; align-items: center; gap: .35rem; max-width: 100%; padding: .2rem .25rem .2rem .55rem; border-radius: 999px; background: rgb(var(--color-surface-raised, var(--color-surface))); border: 1px solid rgb(var(--color-control-border)); font-size: .8125rem; }
  .intake-chip > span { max-width: 16rem; }
  .intake-chip :global(.intake-chip-remove) { width: 2rem; height: 2rem; min-height: 0; border-radius: 999px; }
  .intake-picker { display: flex; flex-direction: column; max-height: 14rem; overflow-y: auto; padding: .25rem; border: 1px solid rgb(var(--color-control-border)); border-radius: .75rem; }
  .intake-picker :global(.intake-option) { justify-content: flex-start; gap: .5rem; min-height: 44px; padding: 0 .6rem; border-radius: .5rem; }
  .intake-picker :global(.intake-option[aria-selected='true']) { background: rgb(var(--color-surface-hover)); }
</style>
