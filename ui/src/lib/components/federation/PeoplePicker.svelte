<script lang="ts">
  import { tick, untrack } from 'svelte';
  import X from 'lucide-svelte/icons/x';

  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import { apiUrl } from '$lib/config';
  import { ensureFederationState, federationAvailable, type LocalPerson, type PickedPerson } from '$lib/federation';
  import type { RemotePeopleResult, RemotePerson } from '$lib/types/api';
  import RemoteIdentity from './RemoteIdentity.svelte';

  /**
   * One person to share with: people here first, then people on other instances.
   *
   * A local person is what was typed (email or username), which the share call resolves,
   * or one of `localPeople`. With `remote`, people on other instances are offered while
   * federation is active; a complete `@user@host` asks that instance.
   */
  interface Props {
    value?: PickedPerson | null;
    /** Whether what is being shared can be shared with people on other instances. */
    remote: boolean;
    /** People here whom the host already knows about; matches are offered first. */
    localPeople?: LocalPerson[];
    disabled?: boolean;
    label?: string;
    onchange?: (value: PickedPerson | null) => void;
  }

  interface Option {
    id: string;
    picked: PickedPerson;
    detail: string;
  }

  interface Search {
    query: string;
    state: 'searching' | 'done' | 'failed';
    result?: RemotePeopleResult;
  }

  let { value = $bindable(null), remote, localPeople = [], disabled = false, label = 'Person', onchange }: Props = $props();

  // A finished handle: a username, and a host with a top-level domain.
  const HANDLE = /^@([a-z0-9](?:[a-z0-9._-]*[a-z0-9])?)@((?:[^\s@/:.]+\.)+[^\s@/:.]{2,}(?::\d{1,5})?)$/i;
  const USERNAME = /^@?[a-z0-9][a-z0-9._-]*$/i;
  const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  // Long enough after the last key that a half typed host is not asked for.
  const HANDLE_PAUSE = 1000;
  const NAME_PAUSE = 300;
  const uid = $props.id();

  let query = $state('');
  let open = $state(false);
  let active = $state(0);
  let search = $state<Search | null>(null);
  let root = $state<HTMLElement>();
  let input = $state<HTMLInputElement | null>(null);
  let timer: ReturnType<typeof setTimeout> | undefined;
  let generation = 0;

  const federated = $derived(remote && $federationAvailable);
  const text = $derived(query.trim());
  const handle = $derived.by(() => {
    const match = federated ? HANDLE.exec(text) : null;
    return match ? { username: match[1].toLowerCase(), host: match[2].toLowerCase() } : null;
  });
  // Someone's full handle on this very instance is a person here. A native app is not
  // served from its instance, so the address is the one of the API.
  const isOwnHost = (host: string): boolean => host === new URL(apiUrl('/'), window.location.href).host;
  const ownHandle = $derived(handle && isOwnHost(handle.host) ? handle : null);

  /** What to send, if anything: a finished handle, or a part of a name. Never an email. */
  const remoteQuery = (typed: string): string | null => {
    const match = HANDLE.exec(typed);
    if (match) return isOwnHost(match[2].toLowerCase()) ? null : typed;
    return !typed.includes('@') && typed.length >= 3 ? typed : null;
  };

  const localOptions = $derived.by((): Option[] => {
    // A short handle on another domain can belong to somebody here.
    const here = answer?.result?.local_username;
    if (here) {
      const known = localPeople.find((person) => person.username === here);
      return [{ id: 'local:short', picked: { scope: 'local', ref: here, name: known?.name || `@${here}` }, detail: text }];
    }
    if (!text || (handle && !ownHandle)) return [];
    const needle = (ownHandle?.username ?? text.replace(/^@/, '')).toLowerCase();
    const matches = localPeople.filter((person) =>
      [person.name, person.email, person.username].some((field) => field?.toLowerCase().includes(needle)));
    const found: Option[] = matches.slice(0, 6).map((person) => ({
      id: `local:${person.email}`,
      picked: { scope: 'local', ref: person.email, name: person.name || person.username || person.email },
      detail: person.email
    }));
    const typed = ownHandle?.username ?? text;
    const exact = matches.some((person) => [person.email, person.username, person.username && `@${person.username}`]
      .some((field) => field?.toLowerCase() === typed.toLowerCase()));
    if (!exact && (ownHandle || USERNAME.test(text) || EMAIL.test(text))) {
      found.push({ id: 'local:typed', picked: { scope: 'local', ref: typed, name: typed }, detail: 'Email or username' });
    }
    return found;
  });

  const wanted = $derived(federated ? remoteQuery(text) : null);
  const answer = $derived(federated && search?.query === text ? search : null);
  const people = $derived<RemotePerson[]>(answer?.result?.people ?? []);
  const remoteOptions = $derived<Option[]>(people.map((person) => ({
    id: `remote:${person.target_ref}`,
    picked: { scope: 'remote', ref: person.target_ref, person },
    detail: person.handle
  })));
  const options = $derived([...localOptions, ...remoteOptions]);
  const expanded = $derived(open && options.length > 0);
  const current = $derived(Math.min(active, options.length - 1));
  const optionId = (index: number) => `${uid}-option-${index}`;

  const unreachable = $derived(answer?.result?.lookup === 'unreachable');
  const failed = $derived(answer?.state === 'failed' || unreachable);

  /** What a screen reader hears and, except for plain counts, what everyone reads. */
  const message = $derived.by((): { text: string; quiet?: boolean; danger?: boolean } => {
    const count = { text: options.length === 1 ? '1 suggestion' : `${options.length} suggestions`, quiet: true };
    if (!text) return { text: '' };
    if (federated && !handle && /^@[^@\s]+@/.test(text)) return { text: 'Finish the handle, like @alice@cognis.example.org.' };
    if (handle && !ownHandle) {
      const host = handle.host;
      if (!answer) return { text: '' };
      if (answer.state === 'searching') return { text: `Asking ${host}…` };
      if (answer.state === 'failed') return { text: 'The search did not work.', danger: true };
      const known = people.length > 0;
      switch (answer.result?.lookup) {
        case 'found':
          return count;
        case 'not_found':
          return { text: known
            ? `${host} no longer lists this person. You know them from before.`
            : `Nobody found. There is no @${handle.username} on ${host}, or they have chosen to stay hidden.` };
        case 'unreachable':
          return { text: known
            ? `${host} cannot be reached right now. Shown is what was known before.`
            : `${host} cannot be reached right now. Try again later.`, danger: true };
        default:
          return { text: `Sharing with ${host} is off on this Cognis.` };
      }
    }
    if (answer?.state === 'failed') return { text: 'Could not search other instances.', danger: true };
    if (options.length) return count;
    if (answer?.state === 'searching') return { text: 'Searching…' };
    if (federated) return answer?.state === 'done'
      ? { text: 'Nobody found.' }
      : { text: '' };
    return { text: 'Type an email or username.' };
  });

  async function run(wanted: string): Promise<void> {
    const request = ++generation;
    search = { query: wanted, state: 'searching' };
    try {
      const result = await api.federation.searchPeople(wanted);
      if (request === generation) search = { query: wanted, state: 'done', result };
    } catch {
      if (request === generation) search = { query: wanted, state: 'failed' };
    }
  }

  const stop = (): void => clearTimeout(timer);

  /** Ask once the person pauses. */
  function schedule(next: string | null): void {
    // The answer for this very query is here, or on its way.
    if (next !== null && search?.query === next && search.state !== 'failed') return;
    generation += 1;
    search = null;
    if (next !== null) timer = setTimeout(() => void run(next), HANDLE.test(next) ? HANDLE_PAUSE : NAME_PAUSE);
  }

  // Follows what is to be asked, not the keys: the federation state can arrive after the typing.
  $effect(() => {
    const next = wanted;
    untrack(() => schedule(next));
    return stop;
  });

  function typed(event: Event): void {
    open = true;
    active = 0;
    query = (event.target as HTMLInputElement).value;
  }

  function retry(): void {
    stop();
    open = true;
    input?.focus();
    void run(text);
  }

  async function pick(option: Option): Promise<void> {
    stop();
    generation += 1;
    value = option.picked;
    query = '';
    search = null;
    open = false;
    onchange?.(value);
    await tick();
    root?.querySelector<HTMLElement>('[data-clear]')?.focus();
  }

  async function clear(): Promise<void> {
    value = null;
    onchange?.(null);
    await tick();
    input?.focus();
  }

  /** Move the highlight and keep it in sight: focus stays in the input, so nothing scrolls by itself. */
  async function highlight(index: number): Promise<void> {
    active = index;
    await tick();
    document.getElementById(optionId(index))?.scrollIntoView?.({ block: 'nearest' });
  }

  function keydown(event: KeyboardEvent): void {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!options.length) return;
      event.preventDefault();
      if (!open) { open = true; return; }
      void highlight((current + (event.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length);
    } else if (event.key === 'Enter') {
      if (event.isComposing || !text) return;
      // Choosing a person never submits the form around the picker.
      event.preventDefault();
      // Submitting a finished handle asks at once instead of after the pause.
      if (handle && wanted !== null && !answer) { stop(); open = true; void run(wanted); }
      else if (expanded) void pick(options[current]);
    } else if (event.key === 'Escape' && expanded) {
      // Only the suggestions close; a dialog around the picker stays.
      event.preventDefault();
      event.stopPropagation();
      open = false;
    }
  }

  $effect(() => {
    if (remote) ensureFederationState();
    return () => { generation += 1; };
  });
</script>

<div bind:this={root} class="space-y-1.5" data-testid="people-picker"
  onfocusout={(event) => { if (!(event.relatedTarget instanceof Node && root?.contains(event.relatedTarget))) open = false; }}>
  {#if value}
    <p id={`${uid}-label`} class="text-sm text-secondary">{label}</p>
    <div role="group" aria-labelledby={`${uid}-label`} class="flex items-center gap-2 rounded-xl border border-control-border py-1.5 pl-3 pr-1">
      <div id={`${uid}-picked`} class="min-w-0 flex-1">
        {#if value.scope === 'remote'}
          <RemoteIdentity person={value.person} />
        {:else}
          <span class="block text-sm font-medium text-foreground [overflow-wrap:anywhere]">{value.name}</span>
          <span class="block text-xs text-muted">On this instance</span>
        {/if}
      </div>
      <Button variant="ghost" size="icon-mobile" data-clear {disabled} aria-label="Choose someone else" aria-describedby={`${uid}-picked`} title="Choose someone else" onclick={() => void clear()}>
        <X size={18} aria-hidden="true" />
      </Button>
    </div>
  {:else}
    <label class="block text-sm text-secondary" for={`${uid}-input`}>{label}</label>
    <Input id={`${uid}-input`} bind:value={query} bind:element={input} {disabled} role="combobox" aria-expanded={expanded}
      aria-controls={`${uid}-list`} aria-autocomplete="list" aria-activedescendant={expanded ? optionId(current) : undefined}
      aria-describedby={federated ? `${uid}-hint` : undefined} autocomplete="off" autocapitalize="none" autocorrect="off" spellcheck="false"
      placeholder={federated ? 'Name, email or @user@host' : 'Email or username'}
      oninput={typed} onkeydown={keydown} onfocus={() => { open = true; }} />
    {#if federated}
      <p id={`${uid}-hint`} class="text-xs text-muted">For someone on another instance, type their full @user@host.</p>
    {/if}
  {/if}

  <!-- Always present, so that aria-controls and the announcements have their targets. -->
  <div id={`${uid}-list`} role="listbox" aria-label="People" hidden={!!value || !expanded}
    class="max-h-72 overflow-y-auto rounded-xl border border-separator py-1">
    {#if !value}
      {#each [{ key: 'local', title: 'On this instance', entries: localOptions, first: 0 }, { key: 'remote', title: 'On other instances', entries: remoteOptions, first: localOptions.length }] as group (group.key)}
        {#if group.entries.length}
          <div role="group" aria-labelledby={`${uid}-${group.key}`}>
            <div id={`${uid}-${group.key}`} role="presentation" class="px-3 pb-1 pt-2 text-xs font-semibold text-muted">{group.title}</div>
            {#each group.entries as option, position (option.id)}
              {@const index = group.first + position}
              <!-- The input keeps focus and handles the keys (aria-activedescendant). -->
              <!-- svelte-ignore a11y_click_events_have_key_events -->
              <div id={optionId(index)} role="option" tabindex="-1" aria-selected={index === current}
                class="flex min-h-11 cursor-pointer flex-col justify-center px-3 py-1.5 {index === current ? 'bg-inset' : ''}"
                onmousedown={(event) => event.preventDefault()} onmousemove={() => { active = index; }} onclick={() => void pick(option)}>
                {#if option.picked.scope === 'remote'}
                  <RemoteIdentity person={option.picked.person} />
                {:else}
                  <span class="text-sm font-medium text-foreground [overflow-wrap:anywhere]">{option.picked.name}</span>
                  {#if option.detail !== option.picked.name}<span class="text-xs text-muted [overflow-wrap:anywhere]">{option.detail}</span>{/if}
                {/if}
              </div>
            {/each}
          </div>
        {/if}
      {/each}
    {/if}
  </div>

  <div class="flex flex-wrap items-center gap-2" class:sr-only={!!value || !message.text || message.quiet}>
    <p role="status" class="text-sm {message.danger ? 'text-danger' : 'text-secondary'} [overflow-wrap:anywhere]">{value ? '' : message.text}</p>
    {#if failed && !value}<Button variant="secondary" size="sm" {disabled} onclick={retry}>Try again</Button>{/if}
  </div>
</div>
