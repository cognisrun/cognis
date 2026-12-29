<script lang="ts">
  import { onMount } from 'svelte';
  import WorkspaceLayer from '../../src/lib/components/dashboard/WorkspaceLayer.svelte';
  import { WorkspaceManager, dashboardWorkspaceStorageKey } from '../../src/lib/dashboard/workspace';
  import { conversationWorkspace } from '../../src/lib/dashboard/conversation-workspace';
  import { registerDashboardLauncher } from '../../src/lib/dashboard/launcher';
  import { provideCognisRefElement } from '../../src/lib/cognis-ref';
  import WorkspaceWindow from '../../src/lib/components/dashboard/WorkspaceWindow.svelte';
  import ItemDetailSheet from '../../src/lib/components/items/ItemDetailSheet.svelte';
  import { itemCopy } from '../../src/lib/items/copy';
  import type { ItemView } from '../../src/lib/items/types';

  const params = new URLSearchParams(location.search);
  const device = params.get('device') === 'tablet' ? 'tablet' : 'desktop';
  // `focused`: a chat and a document opened one after the other, as a reader would, beside a 264 px app sidebar.
  // `dashboard`: the dashboard's retained chats, launched like the dashboard launches them and kept across reloads.
  const scenario = params.get('scenario');
  const OWNER = 'owner@cognis.test';
  const manager = new WorkspaceManager(device, { x: 0, y: 0, width: window.innerWidth, height: window.innerHeight - 56 });
  const detailItem: ItemView = {
    key: 'task-1', title: 'Koupit zahradní hadici a rukavice podle dlouhého seznamu nákupů pro víkend',
    kind: { value: 'reminder', label: 'Připomínka' }, due: { text: 'dnes 9:00', tone: 'today' }, source: { label: 'matrix', url: '', kind: '' },
    work: [], options: [], slots: ['done', 'snooze', 'delegate', 'edit', 'drop'],
  };
  if (scenario === 'item') manager.open({ kind: 'task', entityId: 'item-task', title: 'Můj den', canonicalHref: '/' });
  if (!scenario) {
    manager.open({ kind: 'artifact', entityId: 'art_notes', title: 'Notes', canonicalHref: '/library/artifact/art_notes' });
    // `status: 'buffered'` is the deliverable lifecycle value the palette hands to the launcher.
    manager.open({ kind: 'deliverable', entityId: 'dlv_kava', title: 'Káva', status: 'buffered', canonicalHref: '/library/deliverable/dlv_kava' });
  }
  (window as unknown as { __manager: WorkspaceManager }).__manager = manager;
  let ready = $state(false);
  onMount(() => {
    if (!scenario || scenario === 'item') return;
    let unbind: (() => void) | null = null;
    // Like a reader's clicks, the windows open once the dashboard has measured its text columns in loaded fonts.
    void (async () => {
      await document.fonts.load('400 16.5px Archivo');
      await document.fonts.ready;
      for (let frame = 0; frame < 3; frame += 1) await new Promise((resolve) => requestAnimationFrame(resolve));
      if (scenario === 'dashboard') {
        conversationWorkspace.setOwner(OWNER, localStorage);
        unbind = conversationWorkspace.bind(manager, null, dashboardWorkspaceStorageKey(OWNER));
        for (const [id, title] of [['conv_focus', 'Release notes'], ['conv_two', 'Planning']]) {
          await manager.requestOpen({ kind: 'conversation', entityId: id, title, canonicalHref: `/chat/${id}` });
        }
      } else {
        manager.open({ kind: 'conversation', entityId: 'conv_focus', title: 'Release notes', canonicalHref: '/chat/conv_focus' });
        const documentId = params.get('document') ?? 'dlv_focus';
        manager.open({ kind: 'deliverable', entityId: documentId, title: 'Quarterly report', canonicalHref: `/library/deliverable/${documentId}` });
      }
      ready = true;
    })();
    return () => unbind?.();
  });
  // ?launcher: links in windows open windows, as on the dashboard.
  if (params.has('launcher')) {
    // As the app layout does: IDs in Markdown become chips.
    provideCognisRefElement(() => import('../../src/lib/cognis-ref-element'));
    registerDashboardLauncher({
      projectId: null,
      async open(input) {
        manager.open({ kind: input.kind, entityId: input.id, title: input.title, canonicalHref: input.href });
      },
    });
  }
</script>

{#if scenario}
  <div data-app-content="true" data-fixture-ready={ready} style="position: fixed; inset: 0 0 0 264px;"></div>
{/if}
{#if scenario === 'item'}
  <!-- An item list's detail panel inside a dashboard window, the way an app document shows it. -->
  {#each $manager as itemWindow (itemWindow.key)}
    <WorkspaceWindow window={itemWindow} {manager}>
      <div style="height: 100%; padding: 1rem;">Můj den</div>
      <ItemDetailSheet open item={detailItem} copy={itemCopy('cs')} fields={[{ label: 'Od', value: '2026-12-20' }]}
        note={{ value: 'Seznam nákupů poslaný e-mailem.', editable: true }}
        history={[{ at: '21. 12. 9:58', actor: 'ty', text: 'upraveno' }]}
        onpick={() => {}} onsavenote={() => {}} onclose={() => {}} />
    </WorkspaceWindow>
  {/each}
{:else if scenario === 'item-phone'}
  <ItemDetailSheet open item={detailItem} copy={itemCopy('cs')} fields={[{ label: 'Od', value: '2026-12-20' }]}
    note={{ value: 'Seznam nákupů poslaný e-mailem.', editable: true }}
    history={[{ at: '21. 12. 9:58', actor: 'ty', text: 'upraveno' }]}
    onpick={() => {}} onsavenote={() => {}} onclose={() => {}} />
{:else}
  <WorkspaceLayer {manager} deviceClass={device} />
{/if}
