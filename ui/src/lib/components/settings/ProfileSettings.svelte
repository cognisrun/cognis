<script lang="ts">
  import { onMount } from 'svelte';

  import { api, asApiError } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import FederationBlocks from '$lib/components/federation/FederationBlocks.svelte';
  import { ensureFederationState, federationAvailable } from '$lib/federation';
  import { auth } from '$lib/stores/auth';
  import type { UserProfile, UserProfileUpdate } from '$lib/types/api';
  import ShortHandleStatus from './ShortHandleStatus.svelte';

  /** The signed-in person's own name, username and bio, saved together. */
  let { dirty = $bindable(false) }: { dirty?: boolean } = $props();

  const BIO_LIMIT = 280;

  let profile = $state<UserProfile | null>(null);
  let form = $state({ name: '', username: '', bio: '', discoverable: true, listed: false, shortHandle: '' });
  let busy = $state(false);
  let error = $state('');
  let notice = $state('');

  // Only what differs is sent, so an untouched field never overwrites a change made elsewhere.
  const changes = $derived.by((): UserProfileUpdate => {
    if (!profile) return {};
    const next: UserProfileUpdate = {};
    if (form.name !== (profile.name ?? '')) next.name = form.name;
    if (form.username.trim().toLowerCase() !== (profile.username ?? '')) next.username = form.username.trim();
    if (form.bio.trim() !== (profile.bio ?? '')) next.bio = form.bio.trim() || null;
    if (form.discoverable !== profile.federation_discoverable) next.federation_discoverable = form.discoverable;
    if (form.listed !== profile.federation_listed) next.federation_listed = form.listed;
    if (form.shortHandle.trim().toLowerCase() !== (profile.short_handle ?? '')) next.short_handle = form.shortHandle.trim() || null;
    return next;
  });
  const locked = $derived(!!profile?.username_locked_at);

  $effect(() => { dirty = Object.keys(changes).length > 0; });

  function show(next: UserProfile): void {
    profile = next;
    form = {
      name: next.name ?? '', username: next.username ?? '', bio: next.bio ?? '',
      discoverable: next.federation_discoverable, listed: next.federation_listed, shortHandle: next.short_handle ?? ''
    };
  }

  async function load(): Promise<void> {
    error = '';
    try {
      show(await api.auth.me());
    } catch (caught) {
      error = asApiError(caught).message;
    }
  }

  async function save(): Promise<void> {
    if (busy || !dirty) return;
    busy = true; error = ''; notice = '';
    try {
      const updated = await api.auth.updateProfile(changes);
      show(updated);
      auth.updateUser(updated);
      notice = 'Profile saved.';
    } catch (caught) {
      error = asApiError(caught).message;
    } finally {
      busy = false;
    }
  }

  onMount(() => {
    void load();
    ensureFederationState();
  });
</script>

{#if profile}
  <form class="space-y-4" aria-label="Profile" onsubmit={(event) => { event.preventDefault(); void save(); }} oninput={() => { notice = ''; }}>
    <label class="block space-y-2 text-sm font-medium text-foreground">
      <span>Display name</span>
      <Input bind:value={form.name} disabled={busy} autocomplete="name" placeholder="Your name" />
    </label>
    <div class="space-y-2">
      <label class="block text-sm font-medium text-foreground" for="profile-username">Username</label>
      <Input id="profile-username" bind:value={form.username} disabled={busy || locked} required={!!profile.username} maxlength={32}
        autocomplete="off" autocapitalize="none" spellcheck="false" aria-describedby="profile-username-help" />
      <p id="profile-username-help" class="text-xs text-muted">
        {locked
          ? 'Your username can no longer be changed, because other servers know you by it.'
          : 'People here can find you and share with you by this name.'}
      </p>
    </div>
    <div class="space-y-2">
      <label class="block text-sm font-medium text-foreground" for="profile-bio">Bio</label>
      <textarea id="profile-bio" bind:value={form.bio} disabled={busy} maxlength={BIO_LIMIT} rows="3" placeholder="A short line about you"
        class="w-full rounded-xl border border-control-border bg-inset px-3 py-2.5 text-base text-foreground placeholder:text-quiet focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent md:text-sm"></textarea>
    </div>
    {#if $federationAvailable}
      <label class="flex min-h-11 items-center gap-3 text-sm text-foreground">
        <input type="checkbox" bind:checked={form.discoverable} disabled={busy} />
        People on other Cognis servers can find me
      </label>
      <div>
        <label class="flex min-h-11 items-center gap-3 text-sm text-foreground">
          <input type="checkbox" bind:checked={form.listed} disabled={busy} aria-describedby="profile-listed-help" />
          List me on servers that this one trusts
        </label>
        <p id="profile-listed-help" class="text-xs text-muted">People there can find you by a part of your name, and see your name and bio.</p>
      </div>
      <div class="space-y-2">
        <label class="block text-sm font-medium text-foreground" for="profile-short-handle">Short handle</label>
        <Input id="profile-short-handle" bind:value={form.shortHandle} disabled={busy} maxlength={400} placeholder="@name@example.org"
          autocomplete="off" autocapitalize="none" autocorrect="off" spellcheck="false" aria-describedby="profile-short-handle-help" />
        <p id="profile-short-handle-help" class="text-xs text-muted">
          A shorter name on your own domain that leads to you.{locked ? '' : ' Your username can no longer change once you save one.'}
        </p>
        {#if profile.short_handle && !('short_handle' in changes)}
          <!-- Another check after each save: being hidden matters too. -->
          {#key profile}<ShortHandleStatus handle={profile.short_handle} />{/key}
        {/if}
      </div>
    {/if}
    {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
    {#if notice}<p role="status" class="text-sm text-secondary">{notice}</p>{/if}
    {#if dirty}<Button type="submit" disabled={busy || (!!profile.username && !form.username.trim())}>{busy ? 'Saving…' : 'Save profile'}</Button>{/if}
  </form>
  {#if $federationAvailable}{#key profile.email}<FederationBlocks />{/key}{/if}
{:else if error}
  <p role="alert" class="text-sm text-danger">{error}</p>
  <Button variant="secondary" onclick={load}>Try again</Button>
{:else}
  <p role="status" class="text-sm text-muted">Loading your profile…</p>
{/if}
