<script lang="ts">
  import { getContext } from 'svelte';
  import Button from '../ui/Button.svelte';
  import { addDays, browserTimeRangeLocale, isWholeMonths, rangeDays, shiftDateRange, type ShiftUnit } from '$lib/time-range';
  import { ACTION_OVERLAY_TARGET } from './actions';
  import { datePresetChoices, datePresetLabel, type DateRangeDefinition } from './date-presets';

  /**
   * Rich `date_range` adapter for the shared time-range picker. The param value stays a
   * preset name or a `[start, end)` pair of document-timezone dates; the picker shows the
   * inclusive range.
   */
  export let label: string;
  export let definition: DateRangeDefinition;
  /** The selected preset, or null when an explicit range is selected. */
  export let preset: string | null;
  /** Explicit or server-resolved `[start, end)` endpoints in the document timezone. */
  export let dates: unknown[] | null = null;
  export let disabled = false;
  export let onchange: (value: string | string[]) => void;

  const overlayTarget = getContext<(() => HTMLElement | null) | undefined>(ACTION_OVERLAY_TARGET);
  const locale = browserTimeRangeLocale();
  function dayLabel(value: string) {
    if (!value) return label;
    const date = new Date(`${value}T00:00:00Z`);
    const weekday = date.toLocaleDateString(locale, { weekday: 'short', timeZone: 'UTC' });
    const month = locale === 'cs' ? `. ${date.getUTCMonth() + 1}.`
      : ` ${date.toLocaleDateString('en-GB', { month: 'short', timeZone: 'UTC' })}`;
    return `${weekday[0].toUpperCase()}${weekday.slice(1)} ${date.getUTCDate()}${month}`;
  }
  $: quickRanges = datePresetChoices(definition).map(id => ({ id, label: datePresetLabel(id, locale) }));
  // Server values carry the document offset, so their date part is the document-local date.
  $: start = Array.isArray(dates) && dates[0] ? String(dates[0]).slice(0, 10) : '';
  $: endExclusive = Array.isArray(dates) && dates[1] ? String(dates[1]).slice(0, 10) : '';
  $: through = endExclusive ? addDays(endExclusive, -1) : '';
  function apply(from: string, to: string) { onchange([from, addDays(to, 1)]); }
  // Calendar presets step by their calendar unit, explicit whole months by months, the rest by length.
  function shiftUnit(selected: string | null, from: string, to: string): ShiftUnit {
    if (selected && /_(month|year)$/.test(selected)) return 'month';
    if (selected && /_week$/.test(selected)) return 'week';
    return !selected && isWholeMonths(from, to) ? 'month' : 'days';
  }
  function shift(direction: -1 | 1) {
    if (!start || !through) return;
    let [from, to] = shiftDateRange(start, through, direction, shiftUnit(preset, start, through));
    // A whole calendar month can exceed the declared span; keep the length then.
    if (rangeDays(from, to) > definition.max_span_days) [from, to] = shiftDateRange(start, through, direction);
    apply(from, to);
  }
</script>

{#if definition.max_span_days === 1}
  <div class="one-day" role="group" aria-label={label}>
    <Button variant="ghost" aria-label={locale === 'cs' ? 'Předchozí den' : 'Previous day'} disabled={disabled || !start} onclick={() => shift(-1)}>‹</Button>
    <span class="picker">{dayLabel(start)}
    <input type="date" aria-label={label} {disabled} value={start}
      onclick={event => event.currentTarget.showPicker?.()}
      onchange={(event) => {
        const date = event.currentTarget.value;
        if (date) apply(date, date);
        else event.currentTarget.value = start;
      }} /></span>
    <Button variant="ghost" aria-label={locale === 'cs' ? 'Další den' : 'Next day'} disabled={disabled || !start} onclick={() => shift(1)}>›</Button>
    <Button variant="ghost" {disabled} onclick={() => onchange('today')}>{datePresetLabel('today', locale)}</Button>
  </div>
{:else}
{#await import('../ui/TimeRangePicker.svelte') then module}
  <svelte:component this={module.default} {label} {quickRanges} selected={preset} from={start} to={through} {locale} {disabled}
    portalTarget={overlayTarget?.() ?? undefined} onquick={onchange} onapply={apply}
    onshift={start && through ? shift : undefined} />
{/await}
{/if}

<style>
  .one-day { display: flex; align-items: center; gap: .25rem; flex-wrap: wrap; }
  .picker { position: relative; font-weight: 600; padding: .6rem .25rem; }
  .picker:focus-within { outline: 2px solid var(--rich-accent); }
  input { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; }
</style>
