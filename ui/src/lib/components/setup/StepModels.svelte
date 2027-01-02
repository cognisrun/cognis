<script lang="ts">
  /**
   * "What do you have?": connect one subscription or key, choose the plan that fills the grades and
   * check each grade with a real call. Administrators connect for the instance; anyone else uses the
   * instance's models or adds their own, which serve only them.
   */
  import { onMount } from 'svelte';
  import Bot from 'lucide-svelte/icons/bot';
  import Sparkles from 'lucide-svelte/icons/sparkles';
  import Route from 'lucide-svelte/icons/route';
  import HardDrive from 'lucide-svelte/icons/hard-drive';
  import Ellipsis from 'lucide-svelte/icons/ellipsis';
  import Users from 'lucide-svelte/icons/users';
  import KeyRound from 'lucide-svelte/icons/key-round';

  import { api, asApiError } from '$lib/api/client';
  import { applyProviderPresetDefaults, createProviderForm, providerFormToPayload, providerFormToUpdatePayload, isChatModel, type ProviderPreset } from '$lib/providers';
  import { executorReady } from '$lib/onboarding';
  import { checkState, GRADE_USE } from '$lib/setup';
  import { auth } from '$lib/stores/auth';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import AuthorizationLink from '$lib/components/oauth/AuthorizationLink.svelte';
  import ClaudeCodeSignIn from '$lib/components/settings/ClaudeCodeSignIn.svelte';
  import ModelPlanPicker from '$lib/components/settings/ModelPlanPicker.svelte';
  import type { DoctorReport, LLMProvider, LLMProviderOAuthStatus, ModelPlansResponse } from '$lib/types/api';
  import ChoiceList, { type Choice } from './ChoiceList.svelte';
  import CheckRow from './CheckRow.svelte';
  import Group from './Group.svelte';
  import StepFooter from './StepFooter.svelte';

  let { isAdmin, onContinue, onNeedExecutor }: {
    isAdmin: boolean;
    onContinue: () => void;
    onNeedExecutor: () => void;
  } = $props();

  type Kind = 'claude' | 'chatgpt' | 'openrouter' | 'ollama' | 'advanced';
  const PRESET: Record<Exclude<Kind, 'advanced'>, ProviderPreset> = {
    claude: 'claude_code', chatgpt: 'chatgpt', openrouter: 'openrouter', ollama: 'ollama',
  };
  const NAMES: Record<Exclude<Kind, 'advanced'>, string> = {
    claude: 'Claude', chatgpt: 'ChatGPT', openrouter: 'OpenRouter', ollama: 'Ollama',
  };
  const CHOICES: Choice[] = [
    { id: 'claude', title: 'Claude subscription', detail: 'Pro or Max · sign in with Claude', icon: Sparkles, badge: 'Recommended' },
    { id: 'chatgpt', title: 'ChatGPT subscription', detail: 'Plus or Pro · sign in with ChatGPT', icon: Bot },
    { id: 'openrouter', title: 'OpenRouter', detail: 'API key · pay per use', icon: Route },
    { id: 'ollama', title: 'Ollama', detail: 'Models on your own computer · free', icon: HardDrive },
    { id: 'advanced', title: 'Advanced', detail: 'Other providers and manual routes', icon: Ellipsis },
  ];

  const scope = $derived(isAdmin ? 'global' : 'user');
  let loading = $state(true);
  let busy = $state(false);
  let checking = $state(false);
  let error = $state('');
  let plans = $state<ModelPlansResponse | null>(null);
  let providers = $state<LLMProvider[]>([]);
  let source = $state<'instance' | 'own'>('own');
  let kind = $state<Kind>('claude');
  let key = $state('');
  let baseUrl = $state('http://localhost:11434');
  let oauth = $state<LLMProviderOAuthStatus | null>(null);
  let claudeSignedIn = $state(false);
  let executorId = $state('');
  let report = $state<DoctorReport | null>(null);

  const instanceGrades = $derived((plans?.system_grades.length ?? 0) > 0);
  const configured = $derived(scope === 'global' ? instanceGrades
    : !!plans?.personal_current.length || (source === 'instance' && instanceGrades));
  const grades = $derived(report?.checks.filter((check) => check.group === 'models') ?? []);

  function mine(provider: LLMProvider): boolean {
    return isAdmin ? provider.owner_email === 'system@cognis.local' : provider.owner_email === auth.getSnapshot().user?.email;
  }
  const provider = $derived(kind === 'advanced' ? undefined
    : providers.find((entry) => mine(entry) && entry.config.preset === PRESET[kind as Exclude<Kind, 'advanced'>]));
  const connected = $derived(!!provider && provider.status === 'active' && provider.models.some(isChatModel)
    && (kind !== 'claude' || claudeSignedIn));

  async function load(): Promise<void> {
    const [list, data, executors] = await Promise.all([api.llmProviders.list(), api.modelPlans.list(), api.executor.list()]);
    providers = list.items;
    plans = data;
    executorId = executors.find(executorReady)?.executor_id ?? '';
  }

  async function run(action: () => Promise<void>): Promise<void> {
    busy = true; error = '';
    try { await action(); }
    catch (caught) { error = asApiError(caught).message; }
    finally { busy = false; }
  }

  function newForm(preset: ProviderPreset, name: string) {
    const form = createProviderForm();
    form.preset = preset;
    applyProviderPresetDefaults(form);
    form.display_name = name;
    form.owner_scope = isAdmin ? 'system' : 'user';
    return form;
  }

  /** Saves the models the provider offers, which the plans are computed from. */
  async function discover(target: LLMProvider): Promise<void> {
    const found = await api.llmProviders.discoverModels(target.provider_id);
    if (!found.models.some(isChatModel)) throw new Error('The account offers no chat models.');
    const form = createProviderForm(target);
    form.models = found.models;
    form.status = 'active';
    await api.llmProviders.update(target.provider_id, providerFormToUpdatePayload(form));
    await load();
  }

  const signInClaude = () => run(async () => {
    const form = newForm('claude_code', 'Claude');
    form.executor_id = executorId;
    form.auth_mode = 'secret';
    await api.llmProviders.create(providerFormToPayload(form));
    await load();
  });

  const connectChatgpt = () => run(async () => {
    let target = provider;
    if (!target) {
      const form = newForm('chatgpt', 'ChatGPT');
      form.auth_mode = 'oauth';
      target = await api.llmProviders.create(providerFormToPayload(form));
      await load();
    }
    oauth = await api.llmProviders.startChatgptOAuth(target.provider_id);
  });

  const checkChatgpt = () => run(async () => {
    if (!provider) return;
    const status = await api.llmProviders.chatgptOAuthStatus(provider.provider_id);
    oauth = status.status === 'authorized' || status.status === 'connected' ? null : { ...oauth, ...status };
    if (oauth === null) await discover(provider);
    else error = 'ChatGPT has not confirmed the sign-in yet.';
  });

  const connectKey = () => run(async () => {
    const form = newForm('openrouter', 'OpenRouter');
    form.auth_mode = 'secret';
    form.auth_secret_name = `openrouter_${crypto.randomUUID().replaceAll('-', '')}`;
    const found = await api.llmProviders.discoverModelsPreview({ preset: 'openrouter', base_url: form.base_url, api_key: key.trim() });
    if (!found.models.length) throw new Error('OpenRouter returned no models for this key.');
    form.models = found.models;
    await api.secrets.upsert({ name: form.auth_secret_name, value: key.trim(), scope: isAdmin ? 'system' : 'user' });
    await api.llmProviders.create(providerFormToPayload(form));
    key = '';
    await load();
  });

  const connectOllama = () => run(async () => {
    const form = newForm('ollama', 'Ollama');
    form.base_url = baseUrl.trim();
    const found = await api.llmProviders.discoverModelsPreview({ preset: 'ollama', base_url: form.base_url });
    if (!found.models.length) throw new Error('No models found. Pull a model in Ollama first.');
    form.models = found.models;
    await api.llmProviders.create(providerFormToPayload(form));
    await load();
  });

  const claudeChanged = () => run(async () => {
    if (!provider) return;
    const status = await api.llmProviders.anthropicOAuthStatus(provider.provider_id);
    claudeSignedIn = status.status === 'authorized';
    if (claudeSignedIn) await discover(provider);
  });

  async function check(): Promise<void> {
    checking = true; error = '';
    try { report = await api.doctor.run(); }
    catch (caught) { error = asApiError(caught).message; }
    finally { checking = false; }
  }

  async function applied(): Promise<void> {
    await load();
    await check();
  }

  // The sign-in component reports changes only; an existing token is read here.
  $effect(() => {
    const id = kind === 'claude' ? provider?.provider_id : undefined;
    claudeSignedIn = false;
    if (id) void api.llmProviders.anthropicOAuthStatus(id)
      .then((status) => { claudeSignedIn = status.status === 'authorized'; })
      .catch((caught) => { error = asApiError(caught).message; });
  });

  onMount(() => {
    void load().then(async () => {
      if (!isAdmin && instanceGrades && !plans?.personal_current.length) source = 'instance';
      const existing = (Object.keys(PRESET) as Exclude<Kind, 'advanced'>[])
        .find((id) => providers.some((entry) => mine(entry) && entry.config.preset === PRESET[id]));
      if (existing) kind = existing;
      report = await api.doctor.latest().catch(() => null);
    }).catch((caught) => { error = asApiError(caught).message; }).finally(() => { loading = false; });
  });
</script>

<p class="text-xs text-muted">Step 1 of 5</p>
<h1 class="mt-1 text-2xl font-semibold text-strong" tabindex="-1">What do you have?</h1>
<p class="mt-2 text-sm text-secondary">Pick the subscription or key you already pay for. Cognis sets every model role from it and checks each one with a real call.</p>

{#if loading}
  <p class="mt-6 text-sm text-muted" role="status">Loading your providers…</p>
{:else}
  <div class="mt-6 space-y-6">
    {#if !isAdmin && instanceGrades}
      <ChoiceList label="Whose models" selected={[source]} onchange={([next]) => { source = next as 'instance' | 'own'; error = ''; }}
        choices={[
          { id: 'instance', title: 'Use this instance’s models', detail: 'Nothing to set up', icon: Users },
          { id: 'own', title: 'Add my own subscription', detail: 'Only your agents use it', icon: KeyRound },
        ]} />
    {/if}

    {#if isAdmin || source === 'own'}
      <ChoiceList label="Subscription or key" heading="Subscription or key" choices={CHOICES} selected={[kind]} disabled={busy}
        onchange={([next]) => { kind = next as Kind; error = ''; oauth = null; key = ''; }} />

      {#if kind === 'advanced'}
        <p class="text-sm text-secondary">Add providers under <a class="text-accent underline" href="/settings?tab=providers">Settings → Providers</a>, then choose a plan below.</p>
        <ModelPlanPicker {scope} ownOnly onapplied={applied} />
      {:else if connected}
        <Group heading={`${NAMES[kind]} is connected`}>
          <li class="px-4 py-4"><ModelPlanPicker {scope} ownOnly applyLabel="Use these models" onapplied={applied} /></li>
        </Group>
      {:else}
        <Group heading={`Connect ${NAMES[kind]}`}>
          <li class="space-y-3 px-4 py-4">
            {#if kind === 'claude'}
              {#if provider}
                <ClaudeCodeSignIn providerId={provider.provider_id} onchange={claudeChanged} />
              {:else if executorId}
                <p class="text-sm text-secondary">Claude Code runs on your executor, with your subscription.</p>
                <Button variant="secondary" disabled={busy} onclick={signInClaude}>Continue to sign-in</Button>
              {:else}
                <p class="text-sm text-secondary">Claude Code runs on your executor, so connect that first. You come back here afterwards.</p>
                <Button variant="secondary" onclick={onNeedExecutor}>Connect an executor</Button>
              {/if}
            {:else if kind === 'chatgpt'}
              {#if oauth?.verification_url && oauth.user_code}
                <p class="text-sm text-secondary">Enter this code on the sign-in page: <strong class="font-mono text-strong">{oauth.user_code}</strong></p>
                <AuthorizationLink url={oauth.verification_url} label="Open ChatGPT sign-in" />
                <Button variant="secondary" disabled={busy} onclick={checkChatgpt}>Check sign-in</Button>
              {:else}
                <Button variant="secondary" disabled={busy} onclick={connectChatgpt}>{busy ? 'Connecting…' : 'Sign in with ChatGPT'}</Button>
              {/if}
            {:else if kind === 'openrouter'}
              <label class="block space-y-1.5 text-sm text-foreground">API key
                <Input type="password" autocomplete="off" bind:value={key} disabled={busy} placeholder="Paste your key" />
              </label>
              <Button variant="secondary" disabled={busy || !key.trim()} onclick={connectKey}>{busy ? 'Connecting…' : 'Connect'}</Button>
            {:else}
              <label class="block space-y-1.5 text-sm text-foreground">Ollama address
                <Input bind:value={baseUrl} disabled={busy} />
              </label>
              <Button variant="secondary" disabled={busy || !baseUrl.trim()} onclick={connectOllama}>{busy ? 'Connecting…' : 'Connect'}</Button>
            {/if}
          </li>
        </Group>
      {/if}
    {/if}

    {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}

    {#if checking || grades.length}
      <Group heading="Check">
        {#if checking}
          <CheckRow title="Model grades" tone="running" status="Checking…" />
        {:else}
          {#each grades as grade (grade.check_id)}
            {@const state = checkState(grade)}
            <CheckRow title={grade.label} detail={[grade.model?.split('/').pop(), GRADE_USE[grade.check_id]].filter(Boolean).join(' · ')} tone={state.tone} status={state.text} />
          {/each}
        {/if}
      </Group>
    {/if}
    {#if configured && !checking}
      <Button variant="secondary" onclick={() => void check()}>{grades.length ? 'Check again' : 'Check models'}</Button>
    {/if}

    {#if isAdmin}
      <p class="px-4 text-xs text-muted">Pictures, voice and better search need their own provider. Add one any time in <a class="text-accent underline" href="/settings?tab=providers">Settings</a>; until then those features stay hidden.</p>
    {/if}
  </div>
{/if}

<StepFooter label="Continue" disabled={loading || busy || !configured} onprimary={onContinue} secondary="Skip for now" onsecondary={onContinue} />
