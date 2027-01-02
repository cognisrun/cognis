<script lang="ts" module>
  import type Circle from 'lucide-svelte/icons/circle';

  export interface Choice {
    id: string;
    title: string;
    detail?: string;
    icon?: typeof Circle;
    badge?: string;
    disabled?: boolean;
  }
</script>

<script lang="ts">
  import Badge from '$lib/components/ui/Badge.svelte';
  import Group from './Group.svelte';

  /** Rows that choose, with native radio buttons or checkboxes: one tap target each. */
  let { label, heading = '', footnote = '', choices, selected, multiple = false, disabled = false, onchange }: {
    label: string;
    heading?: string;
    footnote?: string;
    choices: Choice[];
    selected: string[];
    multiple?: boolean;
    disabled?: boolean;
    onchange: (selected: string[]) => void;
  } = $props();

  function pick(id: string): void {
    if (!multiple) onchange([id]);
    else onchange(selected.includes(id) ? selected.filter((item) => item !== id) : [...selected, id]);
  }
</script>

<div role={multiple ? 'group' : 'radiogroup'} aria-label={label}>
  <Group {heading} {footnote}>
    {#each choices as choice (choice.id)}
      <li>
        <label class="flex min-h-[56px] cursor-pointer items-center gap-3 px-4 py-3 hover:bg-raised has-[:disabled]:cursor-default has-[:disabled]:opacity-60 has-[:focus-visible]:bg-raised">
          {#if choice.icon}
            {@const Icon = choice.icon}
            <span class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-accent-subtle text-accent" aria-hidden="true"><Icon class="h-4 w-4" /></span>
          {/if}
          <span class="min-w-0 flex-1">
            <span class="block text-sm font-medium text-foreground">{choice.title}</span>
            {#if choice.detail}<span class="block text-xs text-muted">{choice.detail}</span>{/if}
          </span>
          {#if choice.badge}<Badge>{choice.badge}</Badge>{/if}
          <input type={multiple ? 'checkbox' : 'radio'} name={label} class="h-5 w-5 shrink-0 accent-[rgb(var(--color-accent))]"
            checked={selected.includes(choice.id)} disabled={disabled || choice.disabled} onchange={() => pick(choice.id)} />
        </label>
      </li>
    {/each}
  </Group>
</div>
