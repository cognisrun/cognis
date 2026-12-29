<script lang="ts">
  // Standalone documents (public links, exports) have no signed-in session: no Library recordings,
  // no speech-to-text and no chat composer. The intake there takes text, links and files.
  import { actionFileType, type IntakeActionInput, type IntakeDraft } from './actions';
  import { emptyIntakeDraft, intakeLinks, INTAKE_MAX_LINKS, INTAKE_TEXT_MAX_LENGTH } from './intake';

  let { label, description = '', input, value: given, disabled = false, onchange }: {
    action: string;
    label: string;
    description?: string;
    input: IntakeActionInput;
    value: IntakeDraft | '' | undefined;
    disabled?: boolean;
    onchange: (draft: IntakeDraft) => void;
    onsubmit: () => void;
  } = $props();

  const value = $derived(given || emptyIntakeDraft());
  const maxFiles = $derived(input.max_files ?? 10);
  const id = `intake-${crypto.randomUUID().slice(0, 8)}`;

  function text(event: Event) {
    const typed = (event.currentTarget as HTMLTextAreaElement).value;
    onchange({ ...value, text: typed, links: intakeLinks(typed).slice(0, INTAKE_MAX_LINKS) });
  }
  function files(event: Event) {
    const picked = Array.from((event.currentTarget as HTMLInputElement).files ?? []).filter(file =>
      file.size > 0 && file.size <= (input.max_bytes ?? Infinity)
      && (!input.accept?.length || input.accept.some(pattern => {
        const mime = actionFileType(file);
        return mime === pattern || (pattern.endsWith('/*') && mime.startsWith(pattern.slice(0, -1)));
      })));
    onchange({ ...value, files: picked.slice(0, maxFiles) });
  }
</script>

<div class="flex flex-col gap-1.5">
  <label for={id} class="text-sm font-medium">{label}</label>
  {#if description}<p class="text-xs text-secondary">{description}</p>{/if}
  <textarea {id} class="input min-h-24" rows="4" maxlength={INTAKE_TEXT_MAX_LENGTH} {disabled}
    placeholder={input.placeholder || 'Write or paste a link'} value={value.text} oninput={text}></textarea>
  {#if maxFiles}
    <input type="file" multiple={maxFiles > 1} accept={input.accept?.join(',') || undefined} {disabled}
      aria-label={`${label}: files`} class="text-sm" onchange={files} />
  {/if}
</div>
