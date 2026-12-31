<script lang="ts">
  import '$lib/theme/primitives.css';
  import Button from '$lib/components/ui/Button.svelte';
  import ActionInputField from './ActionInputField.svelte';
  import Play from 'lucide-svelte/icons/play';
  import MessageSquare from 'lucide-svelte/icons/message-square';
  import ActionConversationLink from './ActionConversationLink.svelte';
  import Check from 'lucide-svelte/icons/check';
  import Star from 'lucide-svelte/icons/star';
  import BlockingDialog from '$lib/components/ui/BlockingDialog.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { anchoredMenu } from '$lib/actions/anchored-menu';
  import { isCompactViewport } from '$lib/stores/viewport';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { statusPresentation } from '$lib/status';
  import { getContext, onDestroy, onMount, tick, type ComponentType } from 'svelte';
  import { claimActionFocus } from './action-focus';
  import {
    ACTION_OVERLAY_TARGET, ACTIVE_PENDING_PHASES, DOCUMENT_ACTION_CLIENT, FAILED_RUN_STATUSES, actionChoice, actionRunFinished, actionInputFilled, actionInputLabel,
    actionRunCaption, actionRunHistory, failedOn, chatActionSubtitle, getActionsContext, repeatQuestion, unmetRequireAny,
  } from './actions';
  import { resolveNumberFormat } from '$lib/rich-value-format';
  import { getLiveContext } from './live-data';
  import ActionFilePicker from './ActionFilePicker.svelte';
  import type { ActionFileRef, ActionInput, ActionRun, DocumentActionClient, ImageCropPrefill, IntakeDraft } from './actions';
  import { getRichViewerContext } from './viewer-context';
  import { richMediaDisplayUrl } from '$lib/rich-deliverable';
  import { cropRegion, type Crop } from './image-crop';
  import { openTaskDetails } from '$lib/stores/taskDetails';
  import TriangleAlert from 'lucide-svelte/icons/triangle-alert';
  import ActionOutcomeDetail from './ActionOutcomeDetail.svelte';
  import AgentFixActions from '$lib/components/agent-fix/AgentFixActions.svelte';
  import { agentFixLine, fixRequestText, loadActionFix, sendActionFix, type ActionFix } from '$lib/agent-fix';
  import { conversationOpener, elementAnchor } from '$lib/feedback/conversation-opener';

  export let name: string;
  export let checklist: { label: string; done: boolean } | undefined = undefined;
  let confirmedDone: boolean | undefined;
  export let fixedInputs: Record<string, unknown> = {};
  export let rowLabel = '';
  export let compact = false;
  export let iconOnly = false;
  export let rowValues: Record<string, unknown> = {};
  /** Row-action trigger overrides; the form keeps the action's own label. */
  export let icon: ComponentType | undefined = undefined;
  export let triggerLabel = '';
  /** A launcher button opens the form in a dialog (desktop) or sheet (phone). */
  export let launcher = false;
  /** A launcher whose form opens on mount without a trigger button (map add and move). */
  export let autoOpen = false;
  /** Called once an auto-opened form closes, with the admitted run's ID or '' when nothing ran. */
  export let onclose: ((runId: string) => void) | undefined = undefined;
  const actions = getActionsContext();
  const overlayTarget = getContext<(() => HTMLElement | null) | undefined>(ACTION_OVERLAY_TARGET);
  const state = actions?.state;
  const liveContext = getLiveContext();
  const live = liveContext?.state;
  const viewer = getRichViewerContext();
  // The document's declared language first, then its number format's locale (as ActionHistoryBlock).
  const cs = () => (viewer?.language()
    ?? (resolveNumberFormat(viewer?.numberFormat(), undefined).locale?.toLowerCase().startsWith('cs') ? 'cs' : 'en')) === 'cs';
  let values: Record<string, unknown> = {};
  let form: HTMLFormElement;
  let declaration = '', requestKey = '', error = '', resultId = '', pendingId = '';
  let busy = false, confirming = false;
  let files: Record<string, File[]> = {};
  let uploaded: Record<string, ActionFileRef[]> = {};
  let progress: number | null = null;
  let expanded = autoOpen;
  let launcherWrap: HTMLElement | undefined;
  // A link to this action (a failed action's row or notification) also opens its detail once there is one.
  let openDetailOnFocus = false;
  // A link that names this action (a failed action's notification) lands on its button.
  onMount(() => {
    // /share opens the chosen app with `?share=<action>&share_id=…`; the intake input takes that share.
    if (new URLSearchParams(location.search).get('share') === name) expanded = true;
    const claimed = claimActionFocus(name);
    if (!claimed) return;
    openDetailOnFocus = claimed === 'detail';
    void tick().then(() => (form ?? launcherWrap)?.scrollIntoView?.({ block: 'center' }));
  });
  let menu: HTMLDetailsElement;
  let advancedOpen = false;
  let advancedSection: HTMLDetailsElement | undefined;
  // Inputs the person edited; later data refreshes never replace their values.
  let touched = new Set<string>();
  // Changed since the last submission: the form's button submits it instead of showing how that one ended.
  let dirty = false;
  // The failed run whose data the form was opened with, and the files that run still holds.
  let retryOf = '';
  let kept: Record<string, ActionFileRef[]> = {};
  let question = '';
  // The form asked whether to repeat what may already be done; pressing its button again means yes.
  let repeatAsked = false;
  $: definition = $state?.definitions[name];
  $: isChat = typeof definition?.chat === 'string';
  $: subtitle = isChat ? chatActionSubtitle($state?.agentName ?? null) : '';
  $: starInput = Object.values(definition?.inputs ?? {}).some(input => input.type === 'number' && input.display === 'stars');
  // Compact row buttons always need a glyph; a document button shows one only when it means something.
  $: triggerIcon = icon ?? (isChat ? MessageSquare : starInput ? Star : Play);
  $: grouped = !!definition?.group;
  $: buttonIcon = icon ?? (isChat && !grouped ? MessageSquare : starInput ? Star : undefined);
  const outcomeId = `action-outcome-${crypto.randomUUID().slice(0, 8)}`;
  $: hasFileInput = Object.values(definition?.inputs ?? {}).some(input => input.type === 'file');
  // An image_crop input edits the photo its row action mapped it to; without one there is nothing to crop.
  $: cropImages = Object.fromEntries(Object.entries(definition?.inputs ?? {}).flatMap(([key, input]) => {
    const prefill = input.type === 'image_crop' ? rowValues[key] as ImageCropPrefill | undefined : undefined;
    const src = prefill?.image ? viewer?.mediaUrl(`media_${prefill.image.slice(4)}`) ?? '' : '';
    return src ? [[key, richMediaDisplayUrl(src, 1280)]] : [];
  })) as Record<string, string>;
  // The photo each crop was chosen on: a crop is dropped once its photo is no longer the one shown.
  let cropShown: Record<string, string> = {};
  $: clearStaleCrops(cropImages);
  function clearStaleCrops(images: Record<string, string>) {
    const stale = Object.keys(cropShown).filter(key => cropShown[key] !== images[key]);
    if (!stale.length) return;
    cropShown = Object.fromEntries(Object.entries(cropShown).filter(([key]) => !stale.includes(key)));
    values = { ...values, ...Object.fromEntries(stale.map(key => [key, null])) };
  }
  $: hasExtraInputs = Object.keys(definition?.inputs ?? {}).some(key => !Object.hasOwn(fixedInputs, key));
  $: triggerText = triggerLabel || definition?.label || '';
  $: formLabel = rowLabel ? `${triggerText} · ${rowLabel}` : triggerText;
  $: visibleInputs = Object.entries(definition?.inputs ?? {}).filter(([key]) => !Object.hasOwn(fixedInputs, key));
  $: basicInputs = visibleInputs.filter(([, input]) => !input.advanced);
  $: advancedInputs = visibleInputs.filter(([, input]) => input.advanced);
  $: boundDefaults = $live?.result?.action_defaults?.[name];
  $: if ($live?.result) applyBoundDefaults(boundDefaults ?? {});
  $: result = $state?.items.find(run => run.run_id === resultId);
  $: mine = $state?.pending.find(item => item.id === pendingId);
  $: working = !!mine && ACTIVE_PENDING_PHASES.includes(mine.phase);
  $: if (checklist && mine?.phase === 'saved') confirmedDone = mine.inputs.done !== false;
  $: checked = confirmedDone ?? checklist?.done ?? false;
  $: runFailed = FAILED_RUN_STATUSES.has(result?.status ?? '') || mine?.phase === 'failed';
  // Chat actions answer in their own conversation and never wait for data; the rest are done once the
  // saved value is shown, so a completed run whose data is still loading stays in progress.
  $: runActive = busy || working
    || (!!resultId && !runFailed && !(result?.status === 'completed' && (!mine || mine.phase === 'saved')))
    // The recorded run is the source after a reload and on another device: a second press waits for its end,
    // whichever run this view started before.
    || recordedActive;
  $: recordedActive = recorded && !!history?.latest && !actionRunFinished(history.latest.status)
    && (!viewer || history.latest.deliverable_id === viewer.revision());
  // A button that stands for the whole action (not a row's or a checklist item's) shows its recorded runs,
  // so the outcome survives a reload, another device and the inline chat copy of the document.
  $: recorded = !checklist && !autoOpen && !Object.keys(fixedInputs).length;
  $: history = recorded && $state ? actionRunHistory($state.items, name) : null;
  $: choice = recorded && $state ? actionChoice($state.definitions, $state.items, name) : null;
  $: chosen = choice?.action === name;
  $: notChosen = !!choice && !chosen;
  $: shownRun = result ?? history?.latest ?? null;
  // This view's own submission knows more (data still syncing, a failed reload) than the record does.
  $: runPhase = resultId ? (runFailed ? 'failed' : runActive ? 'running' : 'completed') : shownRun?.status ?? null;
  // A recorded run of an older revision of the document is history: the action may have been fixed or
  // changed since. A past failure shows nothing; a past success shows as one quiet line, not as a state.
  // This view's own submission (`resultId`) is always current.
  $: staleRun = !!shownRun && !resultId && !!viewer && shownRun.deliverable_id !== viewer.revision();
  $: lastDone = staleRun && shownRun?.status === 'completed' ? shownRun : null;
  $: runCaption = shownRun && runPhase && !staleRun ? actionRunCaption({ ...shownRun, status: runPhase }, cs()) : null;
  $: runStatus = runCaption ? {
    ...statusPresentation(runCaption.state === 'done' ? 'completed' : runCaption.state),
    label: runCaption.text,
  } : null;
  // A failed run never opens its task: the outcome detail is the only way to its log.
  $: runLink = shownRun?.task_id && $state?.canInspect && !staleRun && runPhase !== 'failed'
    ? `/tasks/${encodeURIComponent(shownRun.task_id)}` : '';
  // A completed run whose data could not be reloaded is not a failed run; Refresh covers it.
  // Two kinds of unsuccessful run. A refusal is the document's own check answering "not now"; anything else
  // is a failure. Both change the button itself (a warning glyph and a short line) and neither locks the
  // choice group (`actionChoice`). Tapping the button then opens the detail rather than running again.
  // Only a press made against the document as shown now counts: an outcome from an older revision
  // is history (the action may have been fixed since), and the button looks normal.
  $: unsuccessful = !runActive && shownRun && FAILED_RUN_STATUSES.has(shownRun.status)
    && (!viewer || shownRun.deliverable_id === viewer.revision()) ? shownRun : null;
  $: refusedRun = recorded && unsuccessful?.error_source === 'document' && unsuccessful.error ? unsuccessful : null;
  $: failedRun = recorded && unsuccessful && !refusedRun ? unsuccessful : null;
  $: outcome = (refusedRun ? 'refusal' : failedRun ? 'failure' : null) as 'refusal' | 'failure' | null;
  // A failure can go to the document's agent: the request's progress replaces the button's line, and the
  // next successful run (a newer `shownRun`) clears the failure together with it.
  $: agentName = $state?.agentName || (cs() ? 'agent' : 'the agent');
  let fix: ActionFix | null = null, fixRun = '', fixBusy = false, fixError = '';
  let fixPoll: ReturnType<typeof setInterval> | undefined;
  $: void watchFix(failedRun?.run_id ?? '', failedRun?.deliverable_id ?? '');
  async function watchFix(runId: string, deliverableId: string) {
    if (runId === fixRun) return;
    fixRun = runId; fix = null; fixError = '';
    clearInterval(fixPoll); fixPoll = undefined;
    // Only the signed-in app (which opens conversations) asks agents; public views never do.
    if (!runId || !$state?.interactive || !openConversation) return;
    await refreshFix(runId, deliverableId);
    fixPoll = setInterval(() => { if (fix?.state === 'working') void refreshFix(runId, deliverableId); }, 5000);
  }
  async function refreshFix(runId: string, deliverableId: string) {
    try {
      const next = await (fixClient ? fixClient.load(runId) : loadActionFix(deliverableId, runId));
      if (fixRun === runId) fix = next;
    } catch {
      // A view that cannot ask (a public link) shows no agent action.
      if (fixRun === runId) fix = null;
    }
  }
  onDestroy(() => clearInterval(fixPoll));
  async function askAgent() {
    if (!failedRun || fixBusy) return;
    fixBusy = true; fixError = '';
    const { deliverable_id, run_id } = failedRun, text = fixRequestText(cs());
    try { fix = await (fixClient ? fixClient.send(run_id, text) : sendActionFix(deliverable_id, run_id, text)); }
    catch (value) { fixError = value instanceof Error ? value.message : 'Could not send.'; }
    finally { fixBusy = false; }
  }
  const openConversation = conversationOpener();
  const fixClient = getContext<DocumentActionClient | undefined>(DOCUMENT_ACTION_CLIENT)?.fix;
  function discuss() {
    if (!fix?.conversation_id || !definition || !openConversation) return;
    detailOpen = false;
    openConversation({
      conversationId: fix.conversation_id,
      anchor: elementAnchor(() => launcherWrap ?? form, overlayTarget),
      title: cs() ? 'Oprava akce' : 'Fix request',
      context: `${definition.label}: ${fixRequestText(cs())}`,
    });
  }
  $: fixLine = outcome === 'failure' && fix ? agentFixLine(fix.state, agentName, cs()) : '';
  $: outcomeLine = outcome === 'refusal' ? (cs() ? 'Teď to nejde' : 'Not now')
    : fixLine || (outcome === 'failure' ? (cs() ? 'Nepovedlo se' : "Didn't go through") : '');
  let detailOpen = false;
  $: if (!outcome) detailOpen = false;
  $: if (!detailOpen) question = '';
  // Opening the detail shows where the request is now (the person may have answered the agent elsewhere).
  $: if (detailOpen) refreshOnOpen();
  function refreshOnOpen() {
    if (failedRun && fix) void refreshFix(failedRun.run_id, failedRun.deliverable_id);
  }
  $: if (openDetailOnFocus && outcome) { detailOpen = true; openDetailOnFocus = false; }
  // A run that met a newer revision of the document: the person refreshes, rather than retries blindly.
  $: changed = failedRun?.error_source === 'revision';
  $: canShowDetails = !!failedRun?.task_id && !!$state?.canInspect;
  function showDetails() {
    if (failedRun?.task_id) openTaskDetails({ taskId: failedRun.task_id, title: definition?.label, reason: failedRun.error ?? '', portalTarget: overlayTarget?.() });
  }
  $: choiceText = choice ? `${cs() ? 'Vybráno' : 'Chosen'}: ${choice.label}` : '';
  $: statusText = runStatus?.label ?? (busy ? 'Starting…' : '');
  $: failure = error || (mine?.phase === 'failed' ? mine.error : '');
  $: if (autoOpen && !expanded) onclose?.(resultId);
  $: {
    const next = JSON.stringify([name, definition, fixedInputs]);
    if (next !== declaration) {
      declaration = next;
      values = initialValues();
      files = {}; uploaded = {}; touched = new Set(); advancedOpen = false; dirty = false; kept = {}; retryOf = '';
      requestKey = ''; error = ''; resultId = ''; confirming = false;
    }
  }
  $: dataUnavailable = Boolean($live?.error || $live?.loading || $live?.invalid.length
    || Object.values($live?.result?.blocks ?? {}).some(block => !['fresh', 'empty'].includes(block.status)));
  $: invalidFixedInput = Object.values(fixedInputs).some(value =>
    typeof value !== 'string' && !(typeof value === 'number' && Number.isFinite(value)));
  // An intake still turning a voice clip into text: submitting now would drop the words.
  let intakeBusy = false;
  $: disabled = busy || intakeBusy || !$state?.canAct || !definition || dataUnavailable || invalidFixedInput || notChosen;
  function initialDefault(key: string, input: ActionInput) {
    if (input.type === 'datetime' && input.default === 'now') return new Date().toISOString();
    if (!('default' in input)) return undefined;
    const value = input.default;
    // A bound default prefills only after the server evaluated it successfully.
    return value && typeof value === 'object' && 'bind' in value ? boundDefaults?.[key] : value;
  }
  function initialValues() {
    return {
      ...Object.fromEntries(Object.entries(definition?.inputs ?? {}).map(([key, input]) => [
        // A crop exists only once the editor showed it on a loaded photo; the row's crop only seeds it.
        key, input.type === 'image_crop' ? null
          : input.type !== 'file' && Object.hasOwn(rowValues, key) ? rowValues[key]
          : initialDefault(key, input)
            ?? (input.type === 'boolean' ? false : input.type === 'number' ? null : ''),
      ])),
      ...fixedInputs,
    };
  }
  // Untouched bound fields follow each evaluation; a binding that no longer
  // evaluates clears its field instead of keeping a stale prefill.
  function applyBoundDefaults(defaults: Record<string, unknown>) {
    let next = values;
    for (const [key, input] of Object.entries(definition?.inputs ?? {})) {
      if (!('default' in input) || !input.default || typeof input.default !== 'object' || !('bind' in input.default)) continue;
      if (touched.has(key) || Object.hasOwn(fixedInputs, key) || Object.hasOwn(rowValues, key)) continue;
      const value = defaults[key] ?? (input.type === 'number' ? null : '');
      if (next[key] !== value) next = { ...next, [key]: value };
    }
    if (next !== values) values = next;
  }
  function prepareOpen() {
    // Reopening during an active run keeps it, so its status and duplicate guard survive;
    // reopening after a failed one keeps what the person entered.
    if (busy || runActive || runFailed || retryOf) return;
    const next = initialValues();
    if (JSON.stringify(next) !== JSON.stringify(values)) {
      values = next; requestKey = ''; uploaded = {}; files = {}; touched = new Set(); dirty = false; kept = {}; retryOf = '';
      resultId = ''; error = ''; confirming = false;
    }
  }
  // Trying again runs what the server recorded, files included. The form opens, filled in, only when
  // the person asks to change something or the document no longer takes the same data.
  async function tryAgain() {
    const run = unsuccessful, confirmed = !!question;
    if (!run || !actions || busy) return;
    if (!run.can_retry) {
      detailOpen = false;
      if (launcher) { prepareOpen(); dirty = true; expanded = true; } else void submit();
      return;
    }
    busy = true; error = '';
    const attempt = isChat ? undefined : actions.runtime!.begin(name, fixedInputs, {});
    let asked = '';
    try {
      const started = await actions.runtime!.run(name, {}, {}, `retry:${run.run_id}`, attempt,
        { retry_of: run.run_id, confirm_repeat: confirmed });
      pendingId = attempt ?? ''; resultId = started.run_id; dirty = false; kept = {}; retryOf = '';
    } catch (value) {
      if (attempt) actions.runtime?.discard(attempt);
      asked = repeatQuestion(value);
      if (!asked) startEdit(run, value instanceof Error ? value.message : 'Could not run action.');
    } finally { busy = false; }
    // Being busy closed the detail; it opens again to ask.
    if (asked) { await tick(); detailOpen = true; await tick(); question = asked; }
  }
  function startEdit(run: ActionRun, reason = '') {
    const entered: Record<string, unknown> = {}, held: Record<string, ActionFileRef[]> = {};
    for (const [key, input] of Object.entries(definition?.inputs ?? {})) {
      const value = run.inputs[key];
      if (value === undefined) continue;
      if (input.type === 'file') held[key] = value as ActionFileRef[];
      else if (input.type === 'intake') {
        const intake = value as { text?: string; links?: string[]; voice_text?: string; files?: ActionFileRef[]; recordings?: { recording_id: string; title: string }[] };
        held[key] = intake.files ?? [];
        entered[key] = {
          text: intake.text ?? '', links: intake.links ?? [], files: [], voice_text: intake.voice_text ?? '',
          recordings: (intake.recordings ?? []).map(item => ({ id: item.recording_id, title: item.title })),
        } satisfies IntakeDraft;
      } else entered[key] = value;
    }
    detailOpen = false;
    values = { ...initialValues(), ...entered }; touched = new Set(Object.keys(entered));
    files = {}; uploaded = {}; requestKey = ''; confirming = false;
    kept = held; retryOf = run.run_id; repeatAsked = false; dirty = true; error = reason;
    if (launcher || (compact && hasExtraInputs)) expanded = true;
    else void tick().then(() => form?.scrollIntoView?.({ block: 'center' }));
  }
  // A row's control takes the data of its own row only.
  $: if ($state?.edit && !checklist && !autoOpen && $state.edit.run.action === name
    && (!rowLabel || Object.values($state.edit.run.inputs).some(value => String(value) === rowLabel))
    && Object.entries(fixedInputs).every(([key, value]) => $state!.edit!.run.inputs[key] === value)) takeEdit($state.edit);
  function takeEdit(edit: { run: ActionRun; reason: string }) {
    state!.update(value => ({ ...value, edit: null }));
    startEdit(edit.run, edit.reason);
  }
  function dropKept(key: string) { kept = { ...kept, [key]: [] }; dirty = true; requestKey = ''; }
  // One filled primary action per button or form; the options of a decision, a launcher and a refused option are secondary.
  function tone(inDialog: boolean): 'primary' | 'secondary' {
    return inDialog || (!notChosen && !grouped && !launcher) ? 'primary' : 'secondary';
  }
  function closeMenu(event: KeyboardEvent) {
    if (event.key !== 'Escape' || !expanded || confirming) return;
    event.preventDefault(); event.stopPropagation();
    expanded = false;
    menu?.querySelector('summary')?.focus();
  }
  function outsideMenu(event: PointerEvent) {
    if (menu?.open && event.target instanceof Node && !menu.contains(event.target)) expanded = false;
  }
  function change(key: string, value: unknown) {
    values = { ...values, [key]: value }; requestKey = ''; resultId = ''; confirming = false; dirty = true;
    uploaded = {}; touched = new Set(touched).add(key);
    if (error && !unmetRequireAny(definition!, currentValues())) error = '';
  }
  function currentValues(): Record<string, unknown> {
    const held = Object.entries(kept).filter(([, refs]) => refs.length);
    return { ...values, ...Object.fromEntries(held), ...Object.fromEntries(Object.entries(files).filter(([key, selected]) => selected.length || !kept[key]?.length)) };
  }
  async function validate(): Promise<boolean> {
    if (!form.checkValidity()) {
      // Reveal a collapsed field before the browser points at it.
      if (advancedSection?.querySelector(':invalid')) { advancedOpen = true; await tick(); }
      form.reportValidity();
      return false;
    }
    const uncropped = Object.entries(definition!.inputs ?? {}).find(([key, input]) =>
      input.type === 'image_crop' && input.required !== false && !cropRegion(values[key]));
    if (uncropped) {
      error = `${actionInputLabel(uncropped[0], uncropped[1])} needs a photo to crop.`;
      return false;
    }
    const missing = unmetRequireAny(definition!, currentValues());
    if (missing) {
      error = missing;
      if (definition!.require_any?.some(group => group.some(key => definition!.inputs?.[key]?.advanced))) advancedOpen = true;
      return false;
    }
    return true;
  }
  function cancelConfirmation() {
    confirming = false;
    if (menu) expanded = true;
  }
  async function submit(confirmed = false) {
    // Enter in an input reaches here too, so an active run blocks a second one like the disabled button.
    if (disabled || runActive || !actions || !definition || !(await validate())) return;
    if (definition.confirm && !confirmed) { confirming = true; return; }
    // A finished run is never replayed: submitting again starts a new run.
    if (resultId) { resultId = ''; requestKey = ''; uploaded = {}; }
    busy = true; error = ''; requestKey ||= crypto.randomUUID();
    if (checklist && definition.inputs?.done) values = { ...values, done: !checked };
    if (!isChat) pendingId = actions.runtime!.begin(name, fixedInputs, values);
    try {
      const inputs = { ...values };
      for (const [key, input] of Object.entries(definition.inputs ?? {})) {
        // An empty optional number reaches the workflow as null, never as zero.
        if (input.type === 'number' && !actionInputFilled(inputs[key])) inputs[key] = null;
        if (input.type === 'intake') {
          const held = kept[key] ?? [];
          const intake = await (await import('./intake')).submitIntake(values[key] as IntakeDraft, held.length ? { ...input, required: false } : input, actionInputLabel(key, input),
            uploaded[key] ??= [], (index, file) => actions.runtime!.upload(name, key, requestKey, index, file, value => progress = value));
          inputs[key] = held.length ? { ...intake, files: [...held.map(file => file.artifact_id), ...(intake.files ?? [])] } : intake;
          continue;
        }
        if (input.type !== 'file') continue;
        if (!files[key]?.length && kept[key]?.length) { inputs[key] = kept[key].map(file => file.artifact_id); continue; }
        if (!files[key]?.length) {
          if (input.required === false) { inputs[key] = []; continue; }
          throw new Error(`Choose a file for ${actionInputLabel(key, input)}.`);
        }
        uploaded[key] ??= [];
        for (let index = uploaded[key].length; index < files[key].length; index++) {
          progress = 0;
          uploaded[key].push(await actions.runtime!.upload(name, key, requestKey, index, files[key][index], value => progress = value));
        }
        inputs[key] = uploaded[key].map(file => file.artifact_id);
      }
      progress = null;
      const result = await actions.runtime!.run(name, inputs, $live?.params ?? {}, requestKey, isChat ? undefined : pendingId,
        // Named, the failed run's files count as uploaded and the server asks before repeating a write.
        retryOf ? { retry_of: retryOf, confirm_repeat: repeatAsked } : {});
      resultId = result.run_id; confirming = false; dirty = false; kept = {}; retryOf = '';
      // The launcher's badge reports the admitted run; the form is done.
      if (launcher) expanded = false;
    } catch (value) {
      actions.runtime?.discard(pendingId); pendingId = '';
      error = value instanceof Error ? value.message : 'Could not run action.';
      if (repeatQuestion(value)) repeatAsked = true;
      if (value && typeof value === 'object' && 'details' in value && value.details
        && typeof value.details === 'object' && 'latest_deliverable_id' in value.details) {
        error += ` Latest revision: ${String(value.details.latest_deliverable_id)}.`;
      }
      if (value && typeof value === 'object' && 'retryAfter' in value && value.retryAfter) error += ` Retry after ${value.retryAfter} seconds.`;
    } finally { busy = false; progress = null; }
  }
  function inputKeydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      void submit();
    }
  }
</script>

<svelte:window on:pointerdown={outsideMenu} />

{#if definition && $state?.interactive && (!hasFileInput || $state.canAct)}
  {#snippet actionForm(inSheet = false)}
  <form bind:this={form} data-action-name={name} class="rich-action-form" class:direct-row-action={compact && !hasExtraInputs} class:mt-3={!compact} on:submit|preventDefault={() => submit()} aria-label={formLabel}>
    {#if subtitle && !compact}<p class="action-chat-subtitle text-xs text-muted">{subtitle}</p>{/if}
    {#if definition.description && !compact}<p class="text-sm text-secondary">{definition.description}</p>{/if}
    {#each basicInputs as [key, input] (key)}{@render actionInput(key, input)}{/each}
    {#if advancedInputs.length}
      <details class="action-advanced" bind:this={advancedSection} bind:open={advancedOpen}>
        <summary>More options</summary>
        <div class="action-advanced-fields">
          {#each advancedInputs as [key, input] (key)}{@render actionInput(key, input)}{/each}
        </div>
      </details>
    {/if}
    {#if progress !== null}<label class="text-sm flex flex-col gap-1">Uploading… {Math.round(progress * 100)}%<progress max="1" value={progress}></progress></label>{/if}
    {#if !inSheet}{@render actionSubmit()}{/if}
    {#if failure && (!outcome || dirty)}<p class="text-sm text-danger" role="alert">{failure}</p>
      {#if mine?.phase === 'failed' && liveContext?.refresh}<Button variant="secondary" size="sm" onclick={() => liveContext?.refresh?.()}>Refresh</Button>{/if}
    {:else if !compact || hasExtraInputs}
    {#if invalidFixedInput}<p class="text-sm text-muted">This row has no valid action key.</p>
    {:else if dataUnavailable}
      <p class="text-sm text-muted" role="status">{$live?.loading ? 'Loading data…' : $live?.invalid.length ? 'Check the selected filters before running.' : 'Data is unavailable. Refresh to try again.'}</p>
      {#if !$live?.loading && !$live?.invalid.length && liveContext?.refresh}
        <Button variant="secondary" size="sm" onclick={() => liveContext?.refresh?.()}>Refresh</Button>
      {/if}
    {:else if !$state?.canAct}
      {#if $state?.error}
        <p class="text-sm text-muted" role="status">Could not check whether this view can run actions: {$state.error}</p>
        <Button variant="secondary" size="sm" onclick={() => void actions?.runtime?.reload()}>Try again</Button>
      {:else}<p class="text-sm text-muted">Running actions is not permitted for this view.</p>{/if}
    {/if}{/if}
  </form>
  {/snippet}
  {#snippet actionInput(key: string, input: ActionInput)}
    {@const label = actionInputLabel(key, input)}
    {#if input.type === 'image_crop'}
      {#if cropImages[key]}
        <!-- A new photo gets a new editor, which hands over a crop only once that photo loaded. -->
        {#key cropImages[key]}
        {#await import('./ImageCropEditor.svelte') then editor}
          <editor.default {label} description={input.description ?? ''} src={cropImages[key]} value={cropRegion(values[key])}
            seed={(rowValues[key] as ImageCropPrefill | undefined)?.crop ?? null}
            disabled={busy || !$state?.canAct} onchange={(crop: Crop) => change(key, crop)}
            oninit={(crop: Crop) => { cropShown = { ...cropShown, [key]: cropImages[key] }; values = { ...values, [key]: crop }; }}
            onerror={() => { cropShown = Object.fromEntries(Object.entries(cropShown).filter(([shown]) => shown !== key)); values = { ...values, [key]: null }; }} />
        {/await}
        {/key}
      {:else}
        <p class="text-sm text-muted">{label}: there is no photo to crop.</p>
      {/if}
    {:else if input.type === 'intake'}
      {#await import('./ActionIntakeInput.svelte') then intake}
        <intake.default action={name} {label} description={input.description ?? ''} {input} value={values[key] as IntakeDraft}
          disabled={busy || !$state?.canAct} onchange={(draft: IntakeDraft) => change(key, draft)} onsubmit={() => void submit()} onbusy={(value: boolean) => intakeBusy = value} />
      {/await}
      {@render keptFiles(key)}
    {:else if input.type === 'file'}
      <ActionFilePicker {label} description={input.description ?? ''} {input} disabled={busy || !$state?.canAct}
        onchange={selected => { change(key, []); files = { ...files, [key]: selected }; if (selected.length) dropKept(key); }} />
      {@render keptFiles(key)}
    {:else}
      <ActionInputField {label} description={input.description ?? ''} {input} value={values[key]} disabled={busy || !$state?.canAct}
        choices={$live?.result?.action_options?.[name]?.[key] ?? (input.type === 'enum' && Array.isArray(input.options) ? input.options : [])}
        choiceLabels={$live?.result?.action_option_labels?.[name]?.[key] ?? []}
        choicesFailed={Boolean($live?.result?.action_option_errors?.[name]?.[key])}
        onkeydown={inputKeydown} onchange={value => change(key, value)} />
    {/if}
  {/snippet}
  {#snippet keptFiles(key: string)}
    {#if kept[key]?.length}
      <div class="flex flex-wrap items-center gap-2 text-sm" data-testid="action-kept-files">
        <span class="break-all">{cs() ? 'Už odesláno' : 'Already sent'}: {kept[key].map(file => file.filename).join(', ')}</span>
        <Button variant="ghost" size="sm" disabled={busy} onclick={() => dropKept(key)}>{cs() ? 'Odebrat' : 'Remove'}</Button>
      </div>
    {/if}
  {/snippet}
  {#snippet outcomeNote()}
    {#if outcome}<span id={outcomeId} class="action-outcome-line" data-outcome-kind={outcome} data-testid="action-outcome"><TriangleAlert size={14} aria-hidden="true" />{outcomeLine}</span>{/if}
  {/snippet}
  {#snippet actionSubmit(inDialog = false)}
    {#if compact && !hasExtraInputs}
    <div class="flex flex-wrap items-center gap-2">
      <Button class={`row-action-submit gap-1.5${iconOnly ? ' row-action-icon' : ''}`} variant={iconOnly ? 'ghost' : 'secondary'} size={iconOnly ? 'icon' : 'sm'}
        aria-label={iconOnly ? formLabel : undefined}
        title={notChosen ? choiceText : subtitle || undefined}
        aria-haspopup={outcome || definition.confirm ? 'dialog' : undefined}
        aria-busy={runActive}
        data-outcome={outcome ?? undefined}
        disabled={disabled || runActive}
        onclick={() => outcome && !dirty ? (detailOpen = true) : void submit()}>
        {#if chosen || (resultId && !runActive && !runFailed)}<Check size={16} aria-hidden="true" />{:else}<svelte:component this={triggerIcon} size={16} aria-hidden="true" />{/if}
        <span class="flex flex-col items-start leading-tight" class:sr-only={iconOnly}>
          <span>{busy ? 'Starting…' : triggerText}</span>
          {#if outcome}<span class="action-outcome-line action-outcome-inline" data-testid="action-outcome"><TriangleAlert size={12} aria-hidden="true" /><span class="sr-only">{outcomeLine}</span></span>{/if}
        </span>
      </Button>
      <span role="status" class="sr-only">{statusText}</span>
    </div>
    {:else}
    <div class="action-stack" class:grouped={grouped && !inDialog}>
      <Button class="text-base" variant={tone(inDialog)} data-chosen={chosen || undefined}
        title={notChosen ? choiceText : undefined}
        aria-haspopup={outcome || definition.confirm ? 'dialog' : undefined}
        aria-busy={runActive}
        aria-describedby={outcome ? outcomeId : undefined}
        data-outcome={outcome ?? undefined}
        disabled={disabled || runActive}
        onclick={() => outcome && !dirty ? (detailOpen = true) : void submit()}>
        {#if chosen}<Check size={18} aria-hidden="true" />{:else if buttonIcon}<svelte:component this={buttonIcon} size={18} aria-hidden="true" />{/if}
        <span>{busy ? 'Starting…' : definition.label}</span>
      </Button>
      <div class="action-meta">{@render outcomeNote()}{@render runBadge()}</div>
    </div>
    {/if}
  {/snippet}
  {#snippet runBadge()}
    <!-- The disabled button is the only progress indicator; the badge reports and opens the run. -->
    {#if chosen}<span class="action-chosen">{choiceText}</span>{/if}
    {#if lastDone}<span data-testid="action-last-done">{cs() ? 'Naposledy hotovo' : 'Last done'} {failedOn(lastDone.completed_at ?? lastDone.created_at, cs())}</span>{/if}
    <span role="status">{#if runStatus && shownRun && !outcome}<Button class="action-run-status" variant="ghost" size="inline" aria-haspopup="dialog"
      aria-label={`${runStatus.label} · View run`} onclick={() => actions?.runtime?.open(true, shownRun.run_id)}><StatusBadge status="" presentation={runStatus} /></Button>{/if}</span>
    {#if runLink && !outcome}<a class="action-run-link text-sm text-accent hover:underline" href={runLink}>{cs() ? 'Výsledek' : 'Result'} <span aria-hidden="true">↗</span></a>{/if}
    {#if shownRun?.conversation_id}<ActionConversationLink conversationId={shownRun.conversation_id} />{/if}
  {/snippet}
  {#snippet formHeader()}
    <div class="flex items-center justify-between gap-3">
      <h2 class="text-lg font-semibold">{definition.label}</h2>
      <Button variant="ghost" size="sm" onclick={() => expanded = false}>Close</Button>
    </div>
  {/snippet}
  {#if checklist}
    <form class="check-action" bind:this={form} on:submit|preventDefault>
      <input type="checkbox" aria-label={checklist.label} {checked}
        disabled={disabled || runActive || (checked && !definition.inputs?.done)}
        on:click|preventDefault={() => void submit()} />
      {#if failure && !outcome}<small role="alert">{failure}</small>
      {:else if runActive}<small role="status">{mine?.verb ?? 'Running…'}</small>
      {:else if mine?.phase === 'saved'}<small role="status">{mine.done}</small>{/if}
    </form>
  {:else if launcher}
    {#if !autoOpen}
    <span class="action-launcher action-stack" bind:this={launcherWrap} data-action-launcher={name}>
      <Button class="text-base" variant="secondary" data-chosen={chosen || undefined} aria-haspopup="dialog" disabled={runActive || notChosen}
        title={notChosen ? choiceText : subtitle || undefined} data-outcome={outcome ?? undefined} aria-describedby={outcome ? outcomeId : undefined}
        onclick={() => { if (outcome) { detailOpen = true; return; } prepareOpen(); expanded = true; }}>
        {#if chosen}<Check size={18} aria-hidden="true" />{:else if buttonIcon}<svelte:component this={buttonIcon} size={18} aria-hidden="true" />{/if}
        <span>{triggerText}</span>
      </Button>
      <div class="action-meta">{@render outcomeNote()}{@render runBadge()}</div>
    </span>
    {/if}
    {#if expanded && $isCompactViewport}
      <Sheet open label={definition.label} portalTarget={overlayTarget?.() ?? undefined} onClose={() => expanded = false}>
        {#snippet header()}{@render formHeader()}{/snippet}
        {#snippet children()}{@render actionForm(true)}{/snippet}
        {#snippet footer()}{@render actionSubmit(true)}{/snippet}
      </Sheet>
    {:else if expanded}
      <BlockingDialog label={definition.label} portalTarget={overlayTarget?.() ?? undefined} returnFocus={launcherWrap?.querySelector('button') ?? undefined}
        onClose={() => expanded = false}>
        {#snippet header()}{@render formHeader()}{/snippet}
        {#snippet children()}{@render actionForm(true)}{/snippet}
        {#snippet footer()}{@render actionSubmit(true)}{/snippet}
      </BlockingDialog>
    {/if}
  {:else if compact && hasExtraInputs}
    {#if $isCompactViewport}
      <Button class={`row-action-trigger${iconOnly ? ' row-action-icon' : ''}`} variant={iconOnly ? 'ghost' : 'link'} size={iconOnly ? 'icon' : 'inline'} aria-label={formLabel} aria-haspopup="dialog"
        title={subtitle ? `${formLabel} · ${subtitle}` : formLabel}
        onclick={() => { prepareOpen(); expanded = true; }}>{#if iconOnly}<svelte:component this={triggerIcon} size={16} aria-hidden="true" />{/if}<span class:sr-only={iconOnly}>{triggerText}</span></Button>
      <Sheet open={expanded} label={formLabel} portalTarget={overlayTarget?.() ?? undefined} onClose={() => expanded = false}>
        {#snippet header()}{@render formHeader()}{/snippet}
        {#snippet children()}{@render actionForm(true)}{/snippet}
        {#snippet footer()}{@render actionSubmit(true)}{/snippet}
      </Sheet>
    {:else}
      <details class="row-action-menu" bind:this={menu} bind:open={expanded}>
        <summary class:row-action-icon={iconOnly} aria-label={formLabel} title={subtitle ? `${formLabel} · ${subtitle}` : formLabel} aria-haspopup="dialog" on:keydown={closeMenu} on:click={prepareOpen}>{#if iconOnly}<svelte:component this={triggerIcon} size={16} aria-hidden="true" />{/if}<span class:sr-only={iconOnly}>{triggerText}</span></summary>
        <div class="row-action-panel"
          role="dialog" tabindex="-1" aria-label={formLabel} on:keydown={closeMenu} use:anchoredMenu>
          {#if expanded || confirming}<Card class="p-4 shadow-overlay">{@render actionForm()}</Card>{/if}
        </div>
      </details>
    {/if}
  {:else}
    {@render actionForm()}
  {/if}
  {#if detailOpen && outcome}
    <ActionOutcomeDetail kind={outcome} label={definition.label} message={changed ? null : failedRun?.error ?? refusedRun?.error ?? null} {changed}
      when={failedRun ? failedOn(failedRun.completed_at ?? failedRun.created_at, cs()) : null} czech={cs()}
      canInspect={canShowDetails} busy={busy} portalTarget={overlayTarget?.() ?? undefined} onClose={() => detailOpen = false}
      onRefresh={() => { detailOpen = false; void (liveContext?.refresh ? liveContext.refresh() : actions?.runtime?.reload()); }}
      {question} onTry={() => void tryAgain()}
      onEdit={unsuccessful?.can_retry && hasExtraInputs ? () => startEdit(unsuccessful!) : undefined}
      onTechnical={canShowDetails ? () => { detailOpen = false; showDetails(); } : undefined}>
      {#snippet agentAction()}
        {#if fix}
          <AgentFixActions agent={agentName} state={fix.state} canSend={fix.can_send} czech={cs()} busy={fixBusy}
            error={fixError} onFix={() => void askAgent()} onDiscuss={fix.conversation_id && openConversation ? discuss : undefined} />
        {/if}
      {/snippet}
    </ActionOutcomeDetail>
  {/if}
  {#if confirming}
    <BlockingDialog label="Confirm action" portalTarget={overlayTarget?.() ?? undefined}
      returnFocus={menu?.querySelector<HTMLElement>('summary') ?? undefined} onClose={cancelConfirmation}>
      {#snippet header()}<h2 class="text-lg font-semibold">Run {definition.label}?</h2>{/snippet}
      {#snippet children()}<p class="text-sm text-secondary">Run this action with the selected values?</p>{/snippet}
      {#snippet footer()}
        <Button variant="secondary" onclick={cancelConfirmation}>Cancel</Button>
        <Button onclick={() => { confirming = false; void submit(true); }}>Confirm and run</Button>
      {/snippet}
    </BlockingDialog>
  {/if}
{:else if definition && hasFileInput && $state?.interactive && !$state.canAct}
  <p class="text-sm text-muted">Running actions is not permitted for this view.</p>
{:else if !definition}
  <Button disabled>Action unavailable</Button>
{/if}

<style>
  .check-action { display: grid; justify-items: start; max-width: 10rem; overflow-wrap: anywhere; }
  .check-action input { accent-color: var(--rich-accent); margin: 0; }
  @media (max-width: 639.98px), (pointer: coarse) {
    .check-action input { width: 44px; height: 44px; }
  }
  .rich-action-form { display: flex; flex-direction: column; gap: .9rem; min-width: 0; text-align: start; }
  .direct-row-action { flex-direction: row; align-items: center; gap: .5rem; }
  .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; }
  summary { display: inline-flex; list-style: none; cursor: pointer; color: var(--rich-accent); }
  summary::-webkit-details-marker { display: none; }
  summary:focus-visible { outline: 2px solid var(--rich-accent); outline-offset: 2px; }
  .action-advanced > summary { color: var(--rich-text-secondary, inherit); font-size: .875rem; font-weight: 600; }
  .action-advanced-fields { display: flex; flex-direction: column; gap: .9rem; margin-top: .75rem; }
  /* A button and what is known about it. Every state line (outcome, run, choice) sits under the
     button on the page surface, never inside the button's own fill. */
  .action-stack { display: flex; flex-direction: column; align-items: flex-start; min-width: 0; max-width: 100%; }
  .action-launcher { display: inline-flex; }
  .action-stack > :global(.primitive-button) { max-width: 100%; text-align: start; }
  .action-stack.grouped { align-self: stretch; }
  .action-stack.grouped > :global(.primitive-button) { width: 100%; justify-content: flex-start; }
  @media (min-width: 640px) {
    .action-stack.grouped { max-width: 26rem; }
  }
  .action-meta { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .75rem; min-width: 0; font-size: .8125rem; line-height: 1.3; color: var(--rich-text-secondary, inherit); }
  .action-meta:has(> :not([role='status']:empty)) { margin-top: .4rem; }
  .action-outcome-line { display: inline-flex; align-items: center; gap: .35rem; font-size: .8125rem; font-weight: 500; color: var(--rich-text, inherit); }
  /* The icon keeps its tone but leans toward the text colour, so it reads (3:1) on every theme surface. */
  .action-outcome-line :global(svg) { flex: none; color: color-mix(in srgb, var(--rich-tone-warning-fg, rgb(var(--color-warning))), var(--rich-text, currentColor) 30%); }
  .action-outcome-line[data-outcome-kind='failure'] :global(svg) { color: color-mix(in srgb, var(--rich-tone-danger-fg, rgb(var(--color-danger))), var(--rich-text, currentColor) 30%); }
  .action-outcome-inline { color: inherit; font-size: inherit; }
  .action-outcome-inline :global(svg) { color: inherit; }
  .action-chosen { font-weight: 600; color: var(--rich-text, inherit); }
  .row-action-panel { --primitive-card-bg: var(--rich-surface-solid); --primitive-card-border: var(--rich-line); width: min(20rem, calc(100vw - 1rem)); border: 0; padding: 0; background: transparent; white-space: normal; color: var(--rich-text); }
</style>
