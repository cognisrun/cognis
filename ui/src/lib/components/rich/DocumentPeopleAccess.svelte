<script lang="ts">
  import { api, ApiError } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import UserIdentity from '$lib/components/UserIdentity.svelte';
  import PeoplePicker from '$lib/components/federation/PeoplePicker.svelte';
  import RemoteIdentity from '$lib/components/federation/RemoteIdentity.svelte';
  import { userAvatarUrl } from '$lib/user-avatar';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import type { DocumentPeople, DocumentPersonGrant, RemotePersonGrant } from '$lib/document-people';
  import { federationAvailable, type PickedPerson } from '$lib/federation';
  import { captureSharingLease, getDocumentSharing, notifyDocumentAccessChanged } from '$lib/document-sharing-context';
  import { isPerson } from '$lib/user-identity';
  const sharing = getDocumentSharing();
  let { contentRef, onBusy = () => {} }: { contentRef: string; onBusy?: (busy: boolean) => void } = $props();
  let page = $state<DocumentPeople | null>(null);
  let picked = $state<PickedPerson | null>(null);
  let role = $state('viewer');
  let actions = $state(false);
  let busy = $state(false);
  let uncertain = $state(false);
  let error = $state('');
  let notice = $state('');
  let epoch = 0;
  const kind = $derived(contentRef.startsWith('dlv_') ? 'deliverable' : 'artifact');
  $effect(() => {
    void contentRef; void kind;
    page = null; error = ''; uncertain = false;
    void load();
    return () => { epoch++; onBusy(false); };
  });
  async function load() {
    const lease = ++epoch;
    busy = true; onBusy(true);
    try {
      const leaseGuard = captureSharingLease(sharing);
      await leaseGuard.validate();
      const result = await api.artifactDocuments.people(kind, contentRef);
      await leaseGuard.validate();
      if (lease !== epoch) return;
      page = result; error = ''; uncertain = false;
    } catch (caught) {
      if (lease === epoch) error = caught instanceof Error ? caught.message : 'Could not load document access.';
    } finally {
      if (lease === epoch) { busy = false; onBusy(false); }
    }
  }
  // Refusals that changed nothing. After any other failure the access may have changed.
  const REFUSED = new Set(['federation_unreachable', 'federation_inactive', 'already_shared']);
  const refused = (caught: unknown): caught is ApiError => caught instanceof ApiError && (caught.status === 422 || REFUSED.has(caught.code));
  /** `person` is an email or username here, or the `target_ref` of somebody on another instance. */
  async function save(person: string, allowComments: boolean, allowActions: boolean, revoked = false) {
    if (busy || uncertain || !page) return;
    const lease = ++epoch;
    const targetKind = kind;
    const targetRef = contentRef;
    // The server resolves the person; the list only says whose access was reviewed, at which version.
    const existing = page.items.find(item => item.principal_email === person)
      ?? page.items.find(item => isPerson(person, item.principal_email, item.principal_username));
    const remote = page.remote.find(item => item.status === 'active' && item.person.target_ref === person);
    busy = true; onBusy(true); error = ''; notice = '';
    try {
      const leaseGuard = captureSharingLease(sharing);
      await leaseGuard.validate();
      if (lease !== epoch || kind !== targetKind || contentRef !== targetRef) return;
      const result = await api.artifactDocuments.setPerson(targetKind, targetRef, {
        principal_email: person, expected_version: (existing ?? remote)?.version ?? 0,
        ...(existing ? { reviewed_email: existing.principal_email } : {}),
        allow_comments: allowComments, allow_actions: allowActions, revoked,
      });
      notifyDocumentAccessChanged();
      await leaseGuard.validate();
      if (lease !== epoch) return;
      page = result; notice = revoked ? 'Access removed.' : 'Document access saved.';
      if (person === picked?.ref) picked = null; // Now in the list below; the form is for the next one.
    } catch (caught) {
      if (lease === epoch) {
        if (refused(caught)) {
          error = caught.message;
        } else {
          uncertain = true;
          error = 'Access was not confirmed. Reload access before trying again; your input is preserved.';
        }
      }
    } finally {
      if (lease === epoch) { busy = false; onBusy(false); }
    }
  }
  function changeRole(item: DocumentPersonGrant, event: Event) {
    void save(item.principal_email, (event.currentTarget as HTMLSelectElement).value === 'commenter', item.allow_actions);
  }
  function changeRemoteRole(item: RemotePersonGrant, event: Event) {
    void save(item.person.target_ref, (event.currentTarget as HTMLSelectElement).value === 'commenter', item.capabilities.includes('act'));
  }
  const nobody = $derived(!!page && !page.items.some(item => !item.revoked) && !page.remote.length);
</script>

<section class="space-y-4" aria-label="Share with people">
  <p class="text-sm leading-6 text-secondary">Share the whole document, including future revisions, with another person{$federationAvailable ? ', on this Cognis or another one. They open it in their own' : ' on this'} Cognis.</p>
  {#if busy && !page}<p role="status" class="text-sm text-muted">Loading access…</p>{/if}
  <form class="space-y-3" onsubmit={event => { event.preventDefault(); if (picked) void save(picked.ref, role === 'commenter', actions); }}>
    <PeoplePicker bind:value={picked} remote disabled={busy || uncertain || !page}
      localPeople={page?.items.map(item => ({ email: item.principal_email, username: item.principal_username })) ?? []} />
    <!-- WebKit ignores the minimum height of a select, so each has a fixed one. -->
    <div class="flex flex-wrap items-end gap-2">
      <label class="min-w-0 flex-1 space-y-1 text-sm text-secondary">Permission
        <select aria-label="New recipient permission" bind:value={role} disabled={busy || uncertain || !page}
          class="h-11 w-full rounded-lg border border-control-border bg-surface px-3 text-foreground">
          <option value="viewer">Can view</option><option value="commenter">Can view and comment</option>
        </select>
      </label>
      <Button type="submit" disabled={busy || uncertain || !page || !picked}>Share with person</Button>
    </div>
    <label class="flex min-h-11 items-center gap-2 text-sm"><input type="checkbox" bind:checked={actions} disabled={busy || uncertain || !page} />Allow actions</label>
  </form>
  {#if page}
    <h3 class="border-t border-separator pt-4 text-sm font-medium">People with access</h3>
    {#each page.items.filter(item => !item.revoked) as item (item.principal_email)}
      <div class="space-y-2 rounded-lg border border-separator p-3">
       <div class="flex items-center gap-2">
        <span aria-hidden="true"><AgentAvatar name={item.principal_email} avatarUrl={userAvatarUrl(item.principal_email)} draggable={false} class="h-6 w-6 rounded-full text-xs" /></span>
        <UserIdentity class="min-w-0 flex-1 break-all text-sm" label={item.principal_email} username={item.principal_username} disabled={item.principal_disabled} />
        <Button variant="secondary" size="icon-mobile" aria-label={`Remove access for ${item.principal_email}`}
          onclick={() => save(item.principal_email, item.allow_comments, item.allow_actions, true)} disabled={busy || uncertain}><Trash2 size={16} /></Button>
       </div>
       <div class="flex flex-wrap items-center gap-x-3 gap-y-2 pl-8">
        <select aria-label={`Permission for ${item.principal_email}`} value={item.allow_comments ? 'commenter' : 'viewer'}
          onchange={event => changeRole(item, event)} disabled={busy || uncertain}
          class="h-10 max-w-full rounded-lg border border-control-border bg-surface px-2 text-sm">
          <option value="viewer">Can view</option><option value="commenter">Can view and comment</option>
        </select>
        <label class="flex min-h-10 items-center gap-2 text-sm"><input type="checkbox" aria-label={`Allow actions for ${item.principal_email}`} checked={item.allow_actions}
          onchange={event => void save(item.principal_email, item.allow_comments, event.currentTarget.checked)} disabled={busy || uncertain} />Allow actions</label>
       </div>
      </div>
    {/each}
    {#each page.remote as item (item.grant_id)}
      {@const handle = item.person.handle}
      <div class="space-y-2 rounded-lg border border-separator p-3" data-testid="remote-person">
       <div class="flex items-center gap-2">
        <div class="min-w-0 flex-1"><RemoteIdentity person={item.person} /></div>
        {#if item.status === 'active'}
          <Button variant="secondary" size="icon-mobile" aria-label={`Remove access for ${handle}`}
            onclick={() => save(item.person.target_ref, false, false, true)} disabled={busy || uncertain}><Trash2 size={16} /></Button>
        {:else}<span class="text-sm text-muted">Declined</span>{/if}
       </div>
       {#if item.status === 'active'}
        <div class="flex flex-wrap items-center gap-x-3 gap-y-2 pl-[2.625rem]">
          <select aria-label={`Permission for ${handle}`} value={item.capabilities.includes('comment') ? 'commenter' : 'viewer'}
            onchange={event => changeRemoteRole(item, event)} disabled={busy || uncertain}
            class="h-10 max-w-full rounded-lg border border-control-border bg-surface px-2 text-sm">
            <option value="viewer">Can view</option><option value="commenter">Can view and comment</option>
          </select>
          <label class="flex min-h-10 items-center gap-2 text-sm"><input type="checkbox" aria-label={`Allow actions for ${handle}`} checked={item.capabilities.includes('act')}
            onchange={event => void save(item.person.target_ref, item.capabilities.includes('comment'), event.currentTarget.checked)} disabled={busy || uncertain} />Allow actions</label>
        </div>
       {/if}
      </div>
    {/each}
    {#if nobody}<p class="text-sm text-muted">No one has been added directly. Existing project access is unchanged.</p>{/if}
  {/if}
  {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
  {#if notice}<p role="status" class="text-sm text-secondary">{notice}</p>{/if}
  {#if error || uncertain}<Button variant="secondary" onclick={load} disabled={busy}>Reload access</Button>{/if}
</section>
