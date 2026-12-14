<script lang="ts">
  import { onDestroy } from 'svelte';

  import { api } from '$lib/api/client';
  import SkillShareSheet from '$lib/components/skills/SkillShareSheet.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import { shareFailure, shareText } from '$lib/skill-sharing';
  import { auth } from '$lib/stores/auth';
  import { formatRelativeTime } from '$lib/time';
  import type { SkillShare } from '$lib/types/api';

  /** Who a skill is shared with, for the person who owns it: the list, Remove, and Share. */
  let { skillId, skillName }: { skillId: string; skillName: string } = $props();

  let shares = $state<SkillShare[] | null>(null);
  let error = $state('');
  let removingId = $state<string | null>(null);
  let sheetOpen = $state(false);
  let epoch = 0;
  let alive = true;
  onDestroy(() => { alive = false; });

  const me = $derived($auth.user?.email ?? null);

  async function load(): Promise<void> {
    const mine = ++epoch;
    error = '';
    try {
      const loaded = await api.skills.shares(skillId);
      if (mine === epoch) shares = loaded;
    } catch (caught) {
      if (mine === epoch) error = shareFailure(caught, 'load');
    }
  }

  // Another skill in the same sheet starts from its own list.
  $effect(() => {
    void skillId;
    shares = null;
    sheetOpen = false;
    void load();
    return () => { epoch += 1; };
  });

  async function remove(share: SkillShare): Promise<void> {
    if (removingId) return;
    const mine = epoch;
    removingId = share.share_id; error = '';
    try {
      await api.skills.removeShare(skillId, share.share_id);
      if (mine === epoch) shares = (shares ?? []).filter((item) => item.share_id !== share.share_id);
    } catch (caught) {
      if (mine === epoch) error = shareFailure(caught, 'remove');
    } finally {
      if (mine === epoch) removingId = null;
    }
  }

  function addedBy(share: SkillShare): string {
    const when = formatRelativeTime(share.granted_at);
    return `Added by ${share.granted_by === me ? 'you' : share.granted_by}${when ? ` · ${when}` : ''}`;
  }

  function added(share: SkillShare): void {
    // The answer of a save can arrive late: it belongs to the skill it was made for, and only to a list still on screen.
    if (!alive || share.skill_id !== skillId) return;
    // Without a list to add to, the list is read again: earlier shares are still active.
    if (shares === null) { void load(); return; }
    shares = [...shares.filter((item) => item.share_id !== share.share_id), share];
  }
</script>

<Panel title="Sharing">
  {#snippet actions()}
    <Button size="sm" variant="secondary" onclick={() => { sheetOpen = true; }} disabled={shares === null && !error}>Share</Button>
  {/snippet}

  {#if shares === null && !error}
    <p class="m-0 text-xs text-quiet" role="status">Loading…</p>
  {:else if shares && shares.length === 0}
    <p class="m-0 text-xs text-quiet">Only you can use this skill.</p>
  {:else if shares}
    <ul class="divide-y divide-separator" aria-label="Shared with">
      {#each shares as share (share.share_id)}
        <li class="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 py-2" data-testid="skill-share">
          <div class="min-w-0">
            <p class="m-0 text-sm font-medium text-foreground [overflow-wrap:anywhere]">{shareText(share)}</p>
            <p class="m-0 text-xs text-muted">{addedBy(share)}</p>
          </div>
          <Button size="sm" variant="ghost" aria-label={`Remove: ${shareText(share)}`} disabled={removingId !== null} onclick={() => void remove(share)}>
            {removingId === share.share_id ? 'Removing…' : 'Remove'}
          </Button>
        </li>
      {/each}
    </ul>
  {/if}

  {#if error}
    <p class="m-0 mt-2 text-xs text-danger" role="alert">{error}</p>
    {#if shares === null}<Button size="sm" variant="secondary" class="mt-2" onclick={() => void load()}>Retry</Button>{/if}
  {/if}
</Panel>

<SkillShareSheet open={sheetOpen} {skillId} {skillName} onClose={() => { sheetOpen = false; }} onShared={added} />
