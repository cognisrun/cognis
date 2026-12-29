<script lang="ts">
  import CloudRain from 'lucide-svelte/icons/cloud-rain';
  import Thermometer from 'lucide-svelte/icons/thermometer';

  export let facts: string;
  export let locale: string | undefined;
  const indices = new Map([
    ['^GSPC', 'S&P 500'], ['^IXIC', 'Nasdaq'],
    ['^DJI', 'Dow Jones'], ['^STOXX50E', 'Euro Stoxx 50'],
  ]);

  function conditions(raw: string) {
    let data;
    try {
      data = JSON.parse(raw);
    } catch {
      // Older or damaged metadata must not prevent reading the decision.
      return [];
    }
    if (!data || typeof data !== 'object' || Array.isArray(data)) return [];
    const items = [];
    for (const [symbol, fact] of Object.entries<Record<string, number>>(data)) {
      if (symbol === 'weather' && Number.isFinite(fact?.celsius) && Number.isFinite(fact?.rain_mm)) {
        items.push({ weather: true as const, temperature: fact.celsius, rain: fact.rain_mm });
      } else if (Number.isFinite(fact?.value)) {
        items.push({ weather: false as const, symbol: indices.get(symbol) ?? symbol, value: fact.value });
      }
    }
    return items;
  }
  $: items = conditions(facts);
  $: decimal = new Intl.NumberFormat(locale);
  $: quote = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  // Two decimals would show a small rate, such as VND/USD, as zero.
  $: small = new Intl.NumberFormat(locale, { minimumSignificantDigits: 4, maximumSignificantDigits: 4 });
</script>

{#if items.length}
  <div class="conditions">
    {#each items as item}
      {#if item.weather}
        <span>
          <svelte:component this={item.rain > 0 ? CloudRain : Thermometer} size={17} aria-hidden="true" />
          {decimal.format(item.temperature)} °C · {decimal.format(item.rain)} mm
        </span>
      {:else}
        {@const czk = item.symbol.endsWith('/CZK')}
        <span class="quote">{czk ? item.symbol.slice(0, -4) : item.symbol} {(item.value > 0 && item.value < 1 ? small : quote).format(item.value)}{czk ? (locale?.startsWith('cs') ? ' Kč' : ' CZK') : ''}</span>
      {/if}
    {/each}
  </div>
{/if}

<style>
  .conditions, span { display:flex; align-items:center; gap:.4rem }
  .conditions { margin-top:.7rem; flex-wrap:wrap; font-size:var(--rich-fs-label); font-variant-numeric:tabular-nums; color:var(--rich-text-secondary) }
  .quote { border-radius:.6rem; padding:.25rem .55rem; background:var(--rich-surface-solid); overflow-wrap:anywhere }
  @media (max-width: 480px) {
    .conditions:has(> :nth-child(4)) { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)) }
    .conditions > :last-child:nth-child(odd) { grid-column:1 / -1 }
  }
</style>
