<script lang="ts">
  import { onMount } from 'svelte';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { HERO_INTERVAL_MS, productHref, type ListingAction } from '$lib/store';
  import { accentTone, bannerEdgeTone, type ArtTone } from '$lib/store-art';
  import type { StoreListing } from '$lib/types/api';
  import Pause from 'lucide-svelte/icons/pause';
  import Play from 'lucide-svelte/icons/play';
  import './store.css';

  let { slides, projectId = null, actionOf }: {
    /** The slides in order; the caller leaves out packages that come with Cognis. */
    slides: StoreListing[];
    projectId?: string | null;
    actionOf: (listing: StoreListing) => ListingAction | null;
  } = $props();

  let index = $state(0);
  let hovered = $state(false);
  let focused = $state(false);
  // Off for people who asked for less motion, and after the Pause button.
  let playing = $state(false);
  // The colour along each banner's left edge, read once it has loaded.
  let edges = $state<Record<string, ArtTone>>({});

  onMount(() => {
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
    playing = !reduce.matches;
    // Asking for less motion while the store is open stops the slides; nothing starts them again but Play.
    const changed = () => { if (reduce.matches) playing = false; };
    reduce.addEventListener('change', changed);
    return () => reduce.removeEventListener('change', changed);
  });

  const current = $derived(slides[Math.min(index, slides.length - 1)]);
  const tone = $derived(current ? (current.accent ? accentTone(current.accent) : edges[current.package_id] ?? accentTone(null)) : accentTone(null));
  // The hero only leads to the product page: an app the person already set up gets no Open here.
  const action = $derived.by(() => {
    const found = current ? actionOf(current) : null;
    return found?.kind === 'open' ? null : found;
  });
  const rotating = $derived(playing && !hovered && !focused && slides.length > 1);

  $effect(() => {
    if (!rotating) return;
    const timer = setInterval(() => { index = (index + 1) % slides.length; }, HERO_INTERVAL_MS);
    return () => clearInterval(timer);
  });

  function show(next: number, moveFocus = false): void {
    index = (next + slides.length) % slides.length;
    if (moveFocus) document.getElementById(`store-hero-chip-${index}`)?.focus();
  }

  function onChipKey(event: KeyboardEvent): void {
    const moves: Record<string, number> = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: slides.length - 1 };
    if (!(event.key in moves)) return;
    event.preventDefault();
    show(moves[event.key], true);
  }

  function readEdge(listing: StoreListing, image: HTMLImageElement): void {
    if (listing.accent) return;
    const found = bannerEdgeTone(image);
    if (found) edges = { ...edges, [listing.package_id]: found };
  }
</script>

{#if current}
  <section class="min-w-0 space-y-3" aria-roledescription="carousel" aria-label="New on Cognis Store" data-testid="store-hero-carousel"
    onmouseenter={() => { hovered = true; }} onmouseleave={() => { hovered = false; }}
    onfocusin={() => { focused = true; }} onfocusout={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) focused = false; }}>
    <div id="store-hero-slide" class="store-hero store-art" style:--art-bg={tone.background} data-ink={tone.ink}
      role="tabpanel" aria-roledescription="slide" aria-label={`${index + 1} of ${slides.length}: ${current.name}`}
      aria-live={rotating ? 'off' : 'polite'} data-testid="store-hero" data-package={current.package_id}>
      <div class="store-hero-text">
        <span class="store-art-tag">New on Cognis Store</span>
        <h2 class="store-hero-title">{current.name}</h2>
        <p class="store-hero-tagline">{current.tagline}</p>
        <div class="flex flex-wrap items-center gap-2.5 pt-1">
          {#if action?.href}
            <a href={action.href} class="store-art-pill" data-testid="store-hero-action">{action.label}</a>
          {:else if action}
            <span class="store-art-pill ghost" aria-disabled="true" data-testid="store-hero-action">{action.label}</span>
          {/if}
          <a href={productHref(current.package_id, projectId)} class="store-art-pill ghost" data-testid="store-hero-details">See details</a>
        </div>
      </div>
      <div class="store-hero-art">
        {#if current.banner_url}
          {#key current.package_id}
            <img src={current.banner_url} alt="" decoding="async" fetchpriority="high"
              onload={(event) => readEdge(current, event.currentTarget as HTMLImageElement)} />
          {/key}
        {:else}
          <span class="store-hero-icon"><AppIcon src={current.icon_url} class="store-icon h-28 w-28 sm:h-36 sm:w-36" /></span>
        {/if}
      </div>
    </div>

    {#if slides.length > 1}
      <div class="flex min-w-0 items-center gap-2">
        <div class="flex min-w-0 flex-1 gap-2 overflow-x-auto pb-1 [scrollbar-width:none]" role="tablist" aria-label="Choose an app">
          {#each slides as slide, position (slide.package_id)}
            <Button variant="ghost" size="sm" id={`store-hero-chip-${position}`} role="tab" aria-selected={position === index} aria-controls="store-hero-slide"
              tabindex={position === index ? 0 : -1} onclick={() => show(position)} onkeydown={onChipKey}
              class={`shrink-0 gap-2 rounded-full pl-1.5 pr-3 ${position === index ? 'bg-accent-subtle text-foreground' : 'text-secondary'}`}>
              <AppIcon src={slide.icon_url} class="h-6 w-6" />
              <span class="max-w-[10rem] truncate">{slide.name}</span>
            </Button>
          {/each}
        </div>
        <Button variant="ghost" size="icon" aria-label={playing ? 'Pause the slides' : 'Play the slides'} aria-pressed={!playing}
          onclick={() => { playing = !playing; }} data-testid="store-hero-play">
          {#if playing}<Pause class="h-4 w-4" aria-hidden="true" />{:else}<Play class="h-4 w-4" aria-hidden="true" />{/if}
        </Button>
      </div>
    {/if}
  </section>
{/if}
