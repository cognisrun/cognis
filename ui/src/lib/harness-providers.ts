import { executorUnavailable } from '$lib/executors';
import type { ExecutorConfig, HarnessHostReport, HarnessKind } from '$lib/types/api';
import { statusPresentation, type StatusPresentation } from '$lib/status';
import { parseExecutorSelector, type ProviderFormState, type ProviderPreset } from '$lib/providers';

export type HarnessCredentialKind = 'api_key' | 'subscription_token';

interface HarnessText {
  name: string;
  /** Where the program comes from; Cognis does not ship it. */
  program: string;
  subscription: string;
  /** What the vendor's terms mean for a subscription and for an API key everyone uses. */
  sharedSubscription: string;
  sharedApiKey: string;
  /** What they mean for other programs that use the provider through the Cognis API. */
  apiUse: string;
}

export const HARNESS_TEXT: Record<HarnessKind, HarnessText> = {
  claude_code: {
    name: 'Claude Code',
    program: "Cognis downloads Claude Code from Anthropic's package. Anthropic's terms apply.",
    subscription: 'Claude subscription',
    sharedSubscription: "Everyone on this instance will use this Claude subscription. Anthropic's terms don't cover sharing a subscription, and Anthropic may act on it without notice. We recommend that everyone adds their own provider.",
    sharedApiKey: "Usage by everyone on this instance is billed to this key. People outside your organization need their own key under Anthropic's terms.",
    apiUse: "Anthropic's terms don't clearly cover using this subscription for other programs through the Cognis API."
  },
  codex_cli: {
    name: 'Codex',
    program: "Cognis downloads Codex from OpenAI's release. OpenAI's terms apply.",
    subscription: 'ChatGPT subscription',
    sharedSubscription: 'Everyone on this instance will use this ChatGPT subscription. We recommend that everyone adds their own provider.',
    sharedApiKey: 'Usage by everyone on this instance is billed to this key.',
    apiUse: "OpenAI's terms don't clearly cover using this subscription for other programs through the Cognis API."
  }
};

export function harnessForPreset(preset: string): HarnessKind | null {
  return preset === 'claude_code' || preset === 'codex_cli' ? preset : null;
}

export function harnessReport(executor: ExecutorConfig, harness: HarnessKind, sharedProvider = false): HarnessHostReport | null {
  const report = executor.harnesses?.find((item) => item.harness === harness) ?? null;
  if (!sharedProvider || !report?.shared_provider_message) return report;
  return { ...report, state: 'unusable', version: null, code: 'executor_not_shared', message: report.shared_provider_message, can_retry: false };
}

/** Codex is offered once an executor can run it; a saved provider always keeps its type. */
export function offeredPresets(presets: ProviderPreset[], executors: ExecutorConfig[], current: ProviderPreset): ProviderPreset[] {
  return presets.filter((preset) => preset !== 'codex_cli' || preset === current
    || executors.some((executor) => harnessReport(executor, 'codex_cli')?.supported));
}

/** The executors the form selects, usable or not. */
export function selectedHarnessExecutors(executors: ExecutorConfig[], form: ProviderFormState): ExecutorConfig[] {
  const id = form.executor_id.trim();
  const labels = parseExecutorSelector(form.executor_selector);
  if (!id && !labels) return [];
  return executors.filter((executor) => !executorUnavailable(executor) && (id
    ? executor.executor_id === id
    : executor.executor_type === 'websocket'
      && Object.entries(labels ?? {}).every(([key, value]) => executor.labels?.[key] === value)));
}

export function harnessStatus(report: HarnessHostReport): StatusPresentation {
  const labels: Record<HarnessHostReport['state'], [string, string]> = {
    ready: ['ready', report.version ? `Ready · ${report.version}` : 'Ready'],
    installing: ['running', 'Installing'],
    configuring: ['running', 'Applying settings'],
    not_installed: ['idle', 'Not installed'],
    install_failed: ['failed', 'Installation failed'],
    unusable: ['blocked', "Can't be used"]
  };
  const [status, label] = labels[report.state];
  return { ...statusPresentation(status), label };
}
