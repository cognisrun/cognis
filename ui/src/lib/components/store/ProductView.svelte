<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import ExternalLinkMark from '$lib/components/ExternalLinkMark.svelte';
  import { goto } from '$app/navigation';
  import { api } from '$lib/api/client';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import HealthDot from '$lib/components/packages/HealthDot.svelte';
  import PlanFlow from '$lib/components/packages/PlanFlow.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import './store.css';
  import Button from '$lib/components/ui/Button.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { appLaunchHref, canSetUpInProject, planFailure } from '$lib/packages';
  import { blockedLabel, categoryLabel, comesWithText, formatBytes, languageNames, orderShots, readmeParts, setsUp, shotShape, type ShotShape, webUrl, withoutTitle } from '$lib/store';
  import { lifecycleFailure, versionOf } from '$lib/store-lifecycle';
  import { renderPackageMarkdown } from '$lib/store-markdown';
  import { auth } from '$lib/stores/auth';
  import { addToast } from '$lib/stores/toasts';
  import type { PackageConfigurationDetail, PackageDetail, PackagePlanResult, Project, StoreCatalog, StoreProduct } from '$lib/types/api';
  import BadgeCheck from 'lucide-svelte/icons/badge-check';
  import AvailableSheet from './AvailableSheet.svelte';
  import CapabilityList from './CapabilityList.svelte';
  import GetSheet from './GetSheet.svelte';
  import InstanceOffer from './InstanceOffer.svelte';
  import ListingCard from './ListingCard.svelte';
  import PublisherAvatar from './PublisherAvatar.svelte';
  import PublisherControls from './PublisherControls.svelte';
  import RemotePublisher from './RemotePublisher.svelte';
  import StoreAudiences from './StoreAudiences.svelte';
  import UpdatePanel from './UpdatePanel.svelte';

  /** `projectId`: the setup was started from a project page, so the app is set up in that project. */
  let { packageId, projectId = null }: { packageId: string; projectId?: string | null } = $props();

  let product = $state<StoreProduct | null>(null);
  let catalog = $state<StoreCatalog | null>(null);
  // The package's setup form and plan flow; loaded beside the listing.
  let detail = $state<PackageDetail | null>(null);
  let error = $state('');
  let flowError = $state('');
  let project = $state<Project | null>(null);
  let projectError = $state('');
  let flow = $state<'setup' | 'adopt' | null>(null);
  let expanded = $state(false);
  let historyOpen = $state(false);
  let technicalOpen = $state(false);
  // The open screenshot by URL: the strip reorders as images load, so a position could point at another one.
  let lightbox = $state<string | null>(null);
  // Each screenshot's natural size once it has loaded: portrait images are phone panels, landscape ones
  // desktop captures, and every card takes its image's own ratio.
  let sizes = $state<Record<string, { width: number; height: number }>>({});
  const shapes = $derived(Object.fromEntries(Object.entries(sizes).map(([url, size]) => [url, shotShape(size)])) as Record<string, ShotShape>);
  // What the last change did, in words; replaced by the next one.
  let notice = $state('');
  let getOpen = $state(false);
  let availableOpen = $state(false);
  let withdrawVersion = $state<string | null>(null);
  let withdrawBusy = $state(false);
  let withdrawError = $state('');
  // Set up exists for an app or integration the person has: included with Cognis, or an instance one they got.
  const canSetUp = $derived($auth.user?.role !== 'viewer' && product !== null && setsUp(product.kind) && product.installed_version !== null);
  const projectBlocked = $derived(projectError || (project && !canSetUpInProject(project) ? 'You need to be a member of this project to set up an app in it.' : ''));
  const configurations = $derived(product?.configurations.filter((item) => item.status !== 'removed') ?? []);
  const sameName = $derived(catalog && product ? catalog.listings.filter((item) => item.publisher.id === product!.publisher.id && item.package_id !== product!.package_id) : []);
  const readme = $derived(readmeParts(product ? withoutTitle(product.description_md, product.name) : ''));
  const technical = $derived(product?.capabilities.filter((item) => item.technical.length) ?? []);
  const longMore = $derived(readme.more.length > 320);
  const shots = $derived(product ? orderShots(product.screenshots, shapes) : []);
  const computerShots = $derived(shots.filter((shot) => shapes[shot.url] === 'wide'));
  const open = $derived(shots.findIndex((shot) => shot.url === lightbox));
  const facts = $derived(product ? [
    ['Category', categoryLabel(catalog?.categories ?? [], product.category)],
    ['Version', product.latest_version],
    ['Needs Cognis', product.information.requires_cognis ?? 'Any'],
    ['License', product.information.license],
  ] as const : []);

  // Keyed by the image's own src: a slot of the unkeyed strip can already show another screenshot.
  function measure(image: Element): void {
    const url = image.getAttribute('src');
    if (!(image instanceof HTMLImageElement) || !url || !image.naturalWidth || sizes[url]) return;
    sizes = { ...sizes, [url]: { width: image.naturalWidth, height: image.naturalHeight } };
  }
  // Until an image has loaded, its card keeps a phone panel's ratio.
  function ratio(url: string): string {
    const size = sizes[url];
    return size ? `aspect-ratio: ${size.width} / ${size.height}` : 'aspect-ratio: 1290 / 2796';
  }
  // Getting is for oneself and only offered for an instance package the person does not have yet.
  const canGet = $derived(product !== null && product.source !== 'bundled' && product.got === null && product.can_install.some((item) => item.type === 'user'));
  // A version that needs a newer Cognis, or an app whose instance is silent, is shown but cannot be got: the button says why.
  const blocked = $derived.by(() => {
    if (!product?.install_blocked || product.got !== null || $auth.user?.role === 'viewer') return null;
    return blockedLabel(product.install_blocked, versionOf(product, product.latest_version)?.requires_cognis ?? product.information.requires_cognis);
  });
  // What someone who has an app from another instance should know about its updates.
  const remoteNote = $derived.by(() => {
    if (!product?.remote) return null;
    const { instance, offered } = product.remote;
    if (product.install_blocked === 'instance_unreachable') return `${instance} isn’t answering right now.${product.got ? ' The app keeps working, without updates.' : ''}`;
    if (product.install_blocked === 'not_usable') return `The version that ${instance} offers can’t be used with this Cognis.`;
    return offered ? null : `${instance} doesn’t offer this app any more. It keeps working, without updates.`;
  });
  const comesWith = $derived(product ? comesWithText(product) : null);
  const canMakeAvailable = $derived(product?.can_install.some((item) => item.type !== 'user') ?? false);
  // Release dates are calendar dates: shown in UTC so they do not move with the reader's time zone.
  const day = (value: string | null): string => (value
    ? new Date(value).toLocaleDateString('en', { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' }) : '');

  // The newest read wins: an answer that arrives after a newer request was made never replaces it.
  let detailRequest = 0;
  async function loadDetail(): Promise<PackageDetail | null> {
    const mine = ++detailRequest;
    flowError = '';
    try {
      // For the project the setup is for, when there is one: an instance app is described by the release that setup would use.
      const loaded = await api.packages.detail(packageId, projectId);
      if (mine !== detailRequest) return null;
      detail = loaded;
      return loaded;
    } catch (caught) {
      // A failed read leaves no form behind: the one from before may be for another release or project.
      if (mine !== detailRequest) return null;
      detail = null;
      flowError = `The setup could not be loaded: ${planFailure(caught).message}`;
      return null;
    }
  }

  /** The setup form exists for an app included with Cognis, or an instance app the person got. */
  function refreshDetail(): void {
    if (product && (product.source === 'bundled' || product.got)) void loadDetail();
    else { detailRequest += 1; detail = null; }
  }

  async function load(): Promise<void> {
    error = '';
    try {
      // The catalog only adds category names and the publisher's other apps: the page does not wait for it.
      void api.store.catalog().then((value) => { catalog = value; }).catch(() => undefined);
      product = await api.store.product(packageId);
      // The setup form follows the release the person has: an instance package has none until they got it.
      if (product.source !== 'bundled' || !detail) refreshDetail();
    } catch (caught) {
      error = `The app could not be loaded: ${planFailure(caught).message}`;
    }
  }

  /** Something changed: say what, and read the app again. */
  async function changed(text: string): Promise<void> {
    notice = text;
    await load();
  }

  /** The app is added. An app goes straight on to Set up; a skill is simply there for the person's agents. */
  async function got(updated: StoreProduct): Promise<void> {
    getOpen = false;
    product = updated;
    notice = setsUp(updated.kind) ? '' : `You have ${updated.name}. Your agents can use it now.`;
    if (setsUp(updated.kind) && $auth.user?.role !== 'viewer') await start('setup');
    else void loadDetail();
  }

  async function withdraw(): Promise<void> {
    if (withdrawBusy || !product || !withdrawVersion) return;
    const version = withdrawVersion;
    withdrawBusy = true; withdrawError = '';
    try {
      await api.store.withdraw(product.package_id, version);
      withdrawVersion = null;
      await changed(`Version ${version} is withdrawn.`);
    } catch (caught) {
      const failure = lifecycleFailure(caught, 'withdraw');
      withdrawError = failure.message;
      if (failure.refetch) void load();
    } finally {
      withdrawBusy = false;
    }
  }

  async function start(kind: 'setup' | 'adopt'): Promise<void> {
    // An instance app's form follows the release the person has now: read it again so the form is never an old one.
    if ((product?.source === 'instance' || product?.source === 'federated' || !detail) && !(await loadDetail())) return;
    flow = kind;
  }

  // The page can go away while an applied setup is read to find the app.
  let mounted = true;
  onMount(() => {
    void load();
    return () => { mounted = false; };
  });

  /**
   * A setup that was applied completely takes the person into the app: its dashboard, or its app page when it has
   * none. The Store page is replaced, so Back does not return to a finished setup. Anything else stays on the page
   * with the review that explains it.
   */
  async function applied(result: PackagePlanResult, version?: string): Promise<void> {
    if (result.status !== 'applied' || !result.configuration_id) { void load(); return; }
    let configuration: PackageConfigurationDetail;
    try {
      configuration = await api.packages.configuration(result.configuration_id);
      if (version && configuration.package_version !== version) {
        notice = 'The app is not on the expected version. Check the app before trying again.';
        return;
      }
    } catch {
      // The setup is done; the review below keeps its link to the app page.
      notice = 'The changes were applied, but the app could not be loaded.';
      void load();
      return;
    }
    if (!mounted) return;
    try {
      await goto(appLaunchHref(configuration), { replaceState: true });
    } catch {
      notice = 'The changes were applied, but the app could not be opened.';
      return;
    }
    addToast(`${configuration.title} is ready`, 'success');
  }

  // The project the setup is for decides which release describes the form: when it changes, the form and the project
  // are read again and a form already open for the old one is closed.
  $effect(() => {
    const id = projectId;
    untrack(() => {
      project = null; projectError = '';
      flow = null;
      if (id) {
        api.projects.detail(id).then((found) => { if (id === projectId) project = found; })
          .catch(() => { if (id === projectId) projectError = 'This project is no longer available to you.'; });
      }
      if (product) { detail = null; refreshDetail(); }
    });
  });
</script>

<svelte:head><title>{product?.name ?? 'App'} · Store · Cognis</title></svelte:head>
<section class="store-product mx-auto w-full max-w-5xl space-y-6 px-4 py-6 sm:px-7 sm:py-8">
  <a href={projectId ? `/store?project=${encodeURIComponent(projectId)}` : '/store'} class="text-sm font-medium text-accent hover:underline">Store</a>

  {#if error}
    <p class="text-sm text-danger" role="alert">{error}</p>
    <Button variant="secondary" size="sm" onclick={() => void load()}>Retry</Button>
  {:else if !product}
    <p class="text-sm text-muted" role="status">Loading…</p>
  {:else}
    <header class="flex min-w-0 items-start gap-4 sm:items-center sm:gap-7" data-testid="product-header">
      <AppIcon src={product.icon_url} class="store-icon h-24 w-24 sm:h-[8.25rem] sm:w-[8.25rem]" />
      <div class="min-w-0 flex-1 space-y-2">
        <h1 class="m-0 text-2xl font-semibold leading-tight tracking-tight text-strong [overflow-wrap:anywhere] sm:text-4xl">{product.name}</h1>
        <p class="m-0 text-base text-secondary [overflow-wrap:anywhere] sm:text-lg">{product.tagline}</p>
        <p class="m-0 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-sm text-muted" data-testid="product-publisher">
          <PublisherAvatar publisher={product.publisher} class="h-6 w-6 shrink-0 text-xs" />
          {#if product.remote}
            <!-- Takes the rest of the line, so a long handle breaks beside the avatar and not below it. -->
            <span class="min-w-0 flex-1"><RemotePublisher listing={product} /></span>
          {:else}
            <span class="min-w-0 [overflow-wrap:anywhere]">{product.publisher.name}</span>
            {#if product.publisher.verified}<BadgeCheck class="h-4 w-4 shrink-0 text-accent" aria-label="Verified publisher" />{/if}
            <span aria-hidden="true">·</span>
            <span class="min-w-0" data-testid="product-source">{product.information.source_label}</span>
          {/if}
        </p>
        {#if product.remote}
          <p class="m-0 text-sm text-muted" data-testid="product-remote">From another Cognis. Cognis Store has not reviewed it.</p>
          {#if remoteNote}<p class="m-0 text-sm text-secondary" role="status" data-testid="product-remote-note">{remoteNote}</p>{/if}
        {/if}
        {#if comesWith}<p class="m-0 pt-1 text-sm text-secondary" data-testid="comes-with">{comesWith}</p>{/if}
        {#if !flow && (canGet || canMakeAvailable || blocked)}
          <div class="flex flex-wrap items-center gap-2 pt-2" data-testid="product-lifecycle">
            {#if canGet}<Button class="rounded-full px-7 font-semibold" onclick={() => { notice = ''; getOpen = true; }}>Get</Button>{/if}
            {#if blocked}<Button variant="secondary" class="rounded-full" disabled>{blocked}</Button>{/if}
            {#if canMakeAvailable}<Button variant="secondary" class="rounded-full" onclick={() => { notice = ''; availableOpen = true; }}>Make available to…</Button>{/if}
          </div>
        {/if}
        {#if !flow && projectId}
          <div class="flex flex-wrap items-center gap-2 pt-2" data-testid="project-setup">
            {#if canSetUp && project && !projectBlocked}
              <Button class="rounded-full px-6 font-semibold" onclick={() => void start('setup')}>Set up in {project.name}</Button>
              {#if detail?.adopt_inputs}<Button variant="secondary" class="rounded-full" onclick={() => void start('adopt')}>Use existing</Button>{/if}
            {/if}
          </div>
          {#if projectBlocked}<p class="text-sm text-danger" role="alert">{projectBlocked}</p>{/if}
        {:else if !flow}
          <div class="flex flex-wrap items-center gap-2 pt-2">
            {#if configurations.length}
              <a href={configurations.length === 1 ? `/apps/${configurations[0].id}` : '/apps'} data-testid="product-open"
                class="store-pill strong px-7">Open</a>
              {#if canSetUp}<Button variant="secondary" class="rounded-full" onclick={() => void start('setup')}>Set up another</Button>{/if}
            {:else if canSetUp}
              <Button class="rounded-full px-7 font-semibold" onclick={() => void start('setup')}>Set up</Button>
            {/if}
            {#if canSetUp && detail?.adopt_inputs}<Button variant="secondary" class="rounded-full" onclick={() => void start('adopt')}>Use existing</Button>{/if}
          </div>
        {/if}
        {#if flowError}<p class="text-sm text-danger" role="alert">{flowError}</p>{/if}
        {#if notice}<p class="text-sm text-secondary" role="status" data-testid="store-notice">{notice}</p>{/if}
      </div>
    </header>

    <dl class="store-facts m-0" data-testid="product-facts">
      {#each facts as [label, value] (label)}
        <div class="flex flex-col-reverse"><dt class="text-xs text-muted">{label}</dt><dd class="m-0 truncate text-base font-semibold text-foreground sm:text-lg">{value}</dd></div>
      {/each}
    </dl>

    {#if $auth.user?.role !== 'viewer'}
      <UpdatePanel {product} onApplied={applied} onChanged={(text) => void changed(text)} />
    {/if}

    {#if flow && detail}
      <Panel title={flow === 'setup' ? `Set up ${product.name}` : `Adopt an existing ${product.name}`}>
        {#key flow}
          <PlanFlow kind={flow} {detail} {projectId} onClose={() => { flow = null; void load(); }} onApplied={(result) => void applied(result)} />
        {/key}
      </Panel>
    {/if}

    {#if configurations.length}
      <Panel title="Your apps">
        <ul class="divide-y divide-separator" aria-label="Your apps">
          {#each configurations as configuration (configuration.id)}
            <li class="flex items-center justify-between gap-3 py-2">
              <a href={`/apps/${configuration.id}`} class="min-w-0 truncate text-sm font-medium text-accent hover:underline">{configuration.title}</a>
              <HealthDot status={configuration.health_status} />
              {#if configuration.needs_owner_approval && configuration.can_manage && $auth.user?.role !== 'viewer'}
                <a href={`/apps/${configuration.id}?approve=1`} class="store-pill strong text-xs">Approve</a>
              {/if}
            </li>
          {/each}
        </ul>
      </Panel>
    {/if}

    {#if shots.length}
      <section aria-label="Screenshots" class="-mx-4 min-w-0 sm:-mx-7">
        <ul class="store-shots m-0 list-none px-4 sm:px-7" class:store-shots-wide-only={computerShots.length === shots.length} data-testid="screenshots">
          <!-- Unkeyed on purpose: when a measured shape reorders the strip, the slots stay in place instead of
               carrying the screenshot in view along, so the strip stays at its start. -->
          {#each shots as shot, index}
            <li data-shape={shapes[shot.url] ?? 'phone'}>
              <Button variant="ghost" size="inline" class={`store-shot ${shapes[shot.url] === 'wide' ? 'store-shot-wide' : 'store-shot-phone'}`}
                aria-label={`Open screenshot ${index + 1}${shot.caption ? `: ${shot.caption}` : ''}`} onclick={() => { lightbox = shot.url; }}>
                <img src={shot.url} alt={shot.caption || `Screenshot ${index + 1}`} loading="lazy" decoding="async"
                  style={shapes[shot.url] === 'wide' ? undefined : ratio(shot.url)}
                  onload={(event) => measure(event.currentTarget)} />
              </Button>
            </li>
          {/each}
        </ul>
        {#if computerShots.length}
          <!-- Shown below the strip on a narrow screen only (store.css), where the strip keeps the phone panels. -->
          <div class="store-shots-computer mt-4 space-y-4 px-4 sm:px-7" data-testid="screenshots-computer">
            {#each computerShots as shot (shot.url)}
              <figure class="m-0">
                <Button variant="ghost" size="inline" class="store-shot store-shot-computer"
                  aria-label={`Open screenshot ${shots.indexOf(shot) + 1}${shot.caption ? `: ${shot.caption}` : ''}`} onclick={() => { lightbox = shot.url; }}>
                  <img src={shot.url} alt={shot.caption || `Screenshot ${shots.indexOf(shot) + 1}`} loading="lazy" decoding="async" style={ratio(shot.url)} />
                </Button>
                <figcaption class="mt-2 text-sm text-muted"><span class="font-medium text-foreground">On a computer</span>{#if shot.caption}{' · '}{shot.caption}{/if}</figcaption>
              </figure>
            {/each}
          </div>
        {/if}
      </section>
    {/if}

    <div class="grid min-w-0 gap-8 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)] lg:gap-10">
      <div class="min-w-0 space-y-7">
        {#if readme.about}
          <section aria-labelledby="product-about" class="min-w-0">
            <h2 id="product-about" class="mb-2 text-xl font-semibold tracking-tight text-foreground">About</h2>
            <div class="chat-markdown prose max-w-none break-words [overflow-wrap:anywhere]" data-testid="product-description">
              {@html renderPackageMarkdown(readme.about, product.source)}
            </div>
          </section>
        {/if}
        {#if readme.whatYouGet}
          <section aria-labelledby="product-what-you-get" class="min-w-0">
            <h2 id="product-what-you-get" class="mb-3 text-xl font-semibold tracking-tight text-foreground">What you get</h2>
            <div class="store-what-you-get chat-markdown prose max-w-none break-words [overflow-wrap:anywhere]" data-testid="product-what-you-get">
              {@html renderPackageMarkdown(readme.whatYouGet, product.source)}
            </div>
          </section>
        {/if}
        {#if readme.more}
          <section aria-label="More about the app" class="min-w-0">
            <div class={`chat-markdown prose max-w-none break-words [overflow-wrap:anywhere] ${longMore && !expanded ? 'max-h-40 overflow-hidden [mask-image:linear-gradient(to_bottom,black_60%,transparent)]' : ''}`}
              data-testid="product-more" inert={longMore && !expanded}>
              {@html renderPackageMarkdown(readme.more, product.source)}
            </div>
            {#if longMore}
              <Button variant="link" size="inline" class="mt-1 text-sm" aria-expanded={expanded} onclick={() => { expanded = !expanded; }}>{expanded ? 'Less' : 'More'}</Button>
            {/if}
          </section>
        {/if}
      </div>

      <aside class="min-w-0 space-y-4" aria-label="Details">
        {#if product.versions.length}
          {@const latest = product.versions.find((entry) => !entry.withdrawn) ?? product.versions[0]}
          <Panel title="What’s New">
            {#snippet actions()}
              <Button variant="link" size="inline" class="text-sm" onclick={() => { historyOpen = true; }}>Version history</Button>
            {/snippet}
            <p class="mb-2 text-xs text-muted">{latest.version}{#if latest.released_at} · {day(latest.released_at)}{/if}</p>
            <div class="chat-markdown prose max-w-none break-words" data-testid="whats-new">{@html renderPackageMarkdown(latest.notes_md, product.source)}</div>
          </Panel>
        {/if}

        <Panel title="Information">
          {#if product.capabilities.length}
            <section aria-labelledby="product-capabilities" class="mb-4 border-b border-separator pb-4" data-testid="product-capabilities">
              <h3 id="product-capabilities" class="mb-2 text-sm font-semibold text-foreground">What it can do</h3>
              <CapabilityList capabilities={product.capabilities} label="What it can do" />
              {#if technical.length}
                <Button variant="link" size="inline" class="mt-3 text-sm" aria-expanded={technicalOpen} aria-controls="technical-details"
                  onclick={() => { technicalOpen = !technicalOpen; }}>Technical details</Button>
                <div id="technical-details" data-testid="technical-details">
                  {#if technicalOpen}
                    <dl class="mt-2 space-y-2 text-xs">
                      {#each technical as capability (capability.code)}
                        <div><dt class="text-muted">{capability.label}</dt><dd class="font-mono text-secondary [overflow-wrap:anywhere]">{capability.technical.join(', ')}</dd></div>
                      {/each}
                    </dl>
                  {/if}
                </div>
              {/if}
            </section>
          {/if}
          <dl class="grid grid-cols-[minmax(5.5rem,8rem)_1fr] gap-x-4 gap-y-2 text-sm" data-testid="product-information">
            <dt class="text-muted">Publisher</dt>
            <dd class="min-w-0 text-foreground">
              {product.information.publisher_name}
              {#if product.publisher.bio}<span class="mt-0.5 block text-secondary" data-testid="publisher-bio">{product.publisher.bio}</span>{/if}
            </dd>
            {#if product.publisher.github_url}
              <dt class="text-muted">GitHub</dt><dd class="min-w-0 [overflow-wrap:anywhere]"><a href={product.publisher.github_url} rel="noopener noreferrer" target="_blank" class="text-accent hover:underline" data-testid="publisher-github">{product.publisher.github_url}<ExternalLinkMark href={product.publisher.github_url} /></a></dd>
            {/if}
            <dt class="text-muted">Category</dt><dd class="text-foreground">{categoryLabel(catalog?.categories ?? [], product.category)}</dd>
            <dt class="text-muted">Source</dt><dd class="text-foreground">{product.information.source_label}</dd>
            <dt class="text-muted">Version</dt><dd class="font-mono text-foreground">{product.latest_version}</dd>
            <dt class="text-muted">Size</dt><dd class="text-foreground">{product.information.size_bytes === null ? '—' : formatBytes(product.information.size_bytes)}</dd>
            <dt class="text-muted">License</dt><dd class="text-foreground">{product.information.license}</dd>
            {#if product.information.languages.length}<dt class="text-muted">Languages</dt><dd class="text-foreground" data-testid="product-languages">{languageNames(product.information.languages)}</dd>{/if}
            {#if product.information.requires_cognis}<dt class="text-muted">Requires</dt><dd class="text-foreground">Cognis {product.information.requires_cognis}</dd>{/if}
            {#each [['Website', webUrl(product.information.homepage)], ['Support', webUrl(product.information.support)], ['Source code', webUrl(product.information.source_code)]] as [label, url] (label)}
              {#if url}<dt class="text-muted">{label}</dt><dd class="min-w-0 [overflow-wrap:anywhere]"><a href={url} rel="noopener noreferrer" target="_blank" class="text-accent hover:underline">{url}<ExternalLinkMark href={url} /></a></dd>{/if}
            {/each}
          </dl>
          <StoreAudiences {product} onChanged={(text) => void changed(text)} />
        </Panel>
      </aside>
    </div>

    {#if product.publisher_can_manage}
      <PublisherControls {product} onChanged={(text) => void changed(text)} />
      {#if product.offered_to_instances !== null}<InstanceOffer {product} onChanged={(text) => void changed(text)} />{/if}
    {/if}

    {#if catalog && sameName.length}
      <section aria-labelledby="more-from-publisher" class="min-w-0">
        <h2 id="more-from-publisher" class="mb-3 text-lg font-semibold text-foreground">More from {product.publisher.name}</h2>
        <ul class="store-card-row">
          {#each sameName as listing (listing.package_id)}<li class="min-w-0"><ListingCard {listing} categories={catalog.categories} {projectId} /></li>{/each}
        </ul>
      </section>
    {/if}

    <Sheet open={historyOpen} onClose={() => { historyOpen = false; }} side="center" label="Version history">
      {#snippet header()}<h2 class="m-0 text-base font-semibold text-foreground">Version history</h2>{/snippet}
      <ol class="space-y-5" aria-label="Versions">
        {#each product.versions as entry (entry.version)}
          <li>
            <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
              <p class="m-0 text-sm font-semibold text-foreground"><span class="font-mono">{entry.version}</span>{#if entry.released_at}<span class="font-normal text-muted"> · {day(entry.released_at)}</span>{/if}</p>
              {#if entry.withdrawn}<Badge>Withdrawn</Badge>{/if}
              {#if product.publisher_can_manage && !entry.withdrawn}
                <Button variant="link" size="inline" class="text-sm" aria-label={`Withdraw version ${entry.version}`}
                  onclick={() => { withdrawError = ''; withdrawVersion = entry.version; }}>Withdraw</Button>
              {/if}
            </div>
            {#if entry.withdrawn}<p class="m-0 mt-1 text-xs text-muted">Nobody can get this version any more.</p>{/if}
            <div class="chat-markdown prose mt-1 max-w-none break-words text-sm">{@html renderPackageMarkdown(entry.notes_md, product.source)}</div>
          </li>
        {/each}
      </ol>
      {#snippet footer()}<Button variant="secondary" onclick={() => { historyOpen = false; }}>Close</Button>{/snippet}
    </Sheet>

    <Sheet open={withdrawVersion !== null} onClose={() => { if (!withdrawBusy) withdrawVersion = null; }} side="center" label="Withdraw a version" dismissible={!withdrawBusy}>
      {#snippet header()}<h2 class="m-0 text-base font-semibold text-foreground">Withdraw version {withdrawVersion}?</h2>{/snippet}
      <div class="space-y-3 text-sm">
        <p class="m-0 text-secondary">Nobody will be able to get this version any more, and you cannot publish it again. People who already have it keep it until they update.</p>
        {#if withdrawError}<p class="m-0 text-danger" role="alert">{withdrawError}</p>{/if}
      </div>
      {#snippet footer()}
        <Button variant="secondary" onclick={() => { withdrawVersion = null; }} disabled={withdrawBusy}>Cancel</Button>
        <Button variant="danger" onclick={() => void withdraw()} aria-busy={withdrawBusy}>{withdrawBusy ? 'Withdrawing…' : 'Withdraw'}</Button>
      {/snippet}
    </Sheet>

    <GetSheet open={getOpen} {product} onClose={() => { getOpen = false; }} onGot={(updated) => void got(updated)} onStale={() => void changed('')} />
    <AvailableSheet open={availableOpen} {product} onClose={() => { availableOpen = false; }}
      onDone={(text) => { availableOpen = false; void changed(text); }} onStale={() => void changed('')} />

    {#if open >= 0}
      {#await import('$lib/components/ImageLightbox.svelte') then { default: ImageLightbox }}
        <ImageLightbox src={shots[open].url} alt={shots[open].caption || `Screenshot ${open + 1}`}
          images={shots.map((shot, index) => ({ src: shot.url, alt: shot.caption || `Screenshot ${index + 1}` }))}
          index={open} onIndexChange={(next: number) => { lightbox = shots[next]?.url ?? null; }} onClose={() => { lightbox = null; }} />
      {/await}
    {/if}
  {/if}
</section>
