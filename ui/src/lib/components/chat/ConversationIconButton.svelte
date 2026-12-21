<script lang="ts">
  import AnchoredPanel from '$lib/components/ui/AnchoredPanel.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import TopicIcon from '$lib/components/TopicIcon.svelte';
  import { loadConversationIconCatalog } from '$lib/conversation-icons';

  /**
   * The conversation's topic icon next to its title; a press opens the icon
   * picker, limited to the conversation icon allowlist. A choice is saved at once.
   */
  type Props = {
    icon?: string | null;
    title?: string | null;
    disabled?: boolean;
    /** Reports when the picker opens and closes, for example to keep a title editor open meanwhile. */
    onOpenChange?: (open: boolean) => void;
    /** Saves the chosen `lucide:<name>` icon, or null for no icon. */
    onChange: (icon: string | null) => void | Promise<void>;
  };
  let { icon = null, title = null, disabled = false, onOpenChange, onChange }: Props = $props();

  let open = $state(false);
  let button = $state<HTMLSpanElement>();
  let picked = $state('');
  // The picker and its icons load only when someone opens it.
  const picker = $derived(open ? import('$lib/components/projects/ProjectIconPicker.svelte') : null);

  function show(): void {
    picked = icon ?? '';
    open = true;
    onOpenChange?.(true);
  }

  // Focus returns to this button before the picker unmounts, on every screen
  // size (the phone sheet does not restore it), so a surrounding editor sees
  // focus stay with it rather than a removed element losing it.
  function close(): void {
    button?.querySelector('button')?.focus({ preventScroll: true });
    open = false;
    onOpenChange?.(false);
  }

  // Only an explicit click saves. "No icon" on an unset conversation is still
  // a choice: it stops a generated icon from appearing later.
  function choose(id: string): void {
    close();
    void onChange(id || null);
  }
</script>

<span bind:this={button} class="inline-flex shrink-0">
  <Button
    variant="ghost"
    size="icon"
    aria-label="Change conversation icon"
    title="Change conversation icon"
    aria-haspopup="dialog"
    aria-expanded={open}
    data-testid="conversation-icon-button"
    {disabled}
    onpointerdown={(event: PointerEvent) => event.preventDefault()}
    onclick={show}
  >
    <TopicIcon {icon} {title} class="h-6 w-6 text-xs" iconClass="h-4 w-4" />
  </Button>
</span>

<AnchoredPanel {open} label="Conversation icon" width={440}
  anchor={() => (button ? [button.getBoundingClientRect()] : [])}
  onClose={close}>
  <div class="max-h-[min(28rem,70vh)] overflow-y-auto px-3 pb-3" data-testid="conversation-icon-picker">
    {#await picker then module}
      {#if module}
        <module.default
          bind:value={picked}
          source={loadConversationIconCatalog}
          legend="Conversation icon"
          hint=""
          defaultLabel="No icon"
          searchLabel="Search conversation icons"
          sourceLabel="Lucide"
          onPick={choose}
        >
          {#snippet preview()}<TopicIcon icon={picked || null} {title} class="h-10 w-10 text-sm" iconClass="h-6 w-6" />{/snippet}
        </module.default>
      {/if}
    {:catch}
      <p class="mt-3 text-sm text-danger" role="alert">Could not load the icon picker.</p>
    {/await}
  </div>
</AnchoredPanel>
