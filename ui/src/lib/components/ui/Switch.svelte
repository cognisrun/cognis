<script lang="ts">
  /**
   * The iOS switch: one setting that takes effect at once. The caller owns the state, so a change that fails goes
   * back. Label it with a `<label for>`, and describe it with `describedby`.
   */
  let { id, checked, disabled = false, describedby, onchange, ...rest }: {
    id: string;
    checked: boolean;
    disabled?: boolean;
    describedby?: string;
    onchange: (checked: boolean) => void;
    [attribute: `data-${string}`]: string;
  } = $props();
</script>

<input {id} class="switch" type="checkbox" role="switch" {checked} {disabled} aria-describedby={describedby}
  onchange={(event) => {
    const next = event.currentTarget.checked;
    event.currentTarget.checked = checked;
    onchange(next);
  }} {...rest} />

<style>
  .switch {
    appearance: none; flex: none; position: relative; width: 51px; height: 31px; margin: 0; border-radius: 999px;
    background: rgb(var(--color-foreground) / .16); cursor: pointer; transition: background-color .2s;
  }
  .switch::before {
    content: ''; position: absolute; top: 2px; left: 2px; width: 27px; height: 27px; border-radius: 50%;
    background: rgb(var(--color-surface)); transition: transform .2s;
  }
  /* A 44 pt target around the 31 pt track. */
  .switch::after { content: ''; position: absolute; inset: -6.5px -3px; }
  .switch:checked { background: rgb(var(--color-success)); }
  .switch:checked::before { transform: translateX(20px); }
  .switch:focus-visible { outline: 2px solid rgb(var(--color-accent)); outline-offset: 2px; }
  .switch:disabled { opacity: .5; cursor: default; }
  @media (prefers-reduced-motion: reduce) { .switch, .switch::before { transition: none; } }
</style>
