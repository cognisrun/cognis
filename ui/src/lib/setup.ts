import type { DoctorCheck, SetupStep, SystemDiagnostics } from '$lib/types/api';

/** The dashboard offers Setup until it was finished or closed, and while chat cannot work yet. */
export function shouldOfferOnboarding(diagnostics: SystemDiagnostics): boolean {
  return diagnostics.readiness.onboarding_pending === true && !diagnostics.readiness.chat_ready;
}

export const SETUP_STEPS: { id: SetupStep; label: string }[] = [
  { id: 'models', label: 'Models' },
  { id: 'executor', label: 'Executor' },
  { id: 'assistant', label: 'Your assistant' },
  { id: 'starters', label: 'What to start with' },
  { id: 'chat', label: 'First chat' },
];

export type CheckTone = 'success' | 'danger' | 'warning' | 'neutral' | 'running';

const CODE_TEXT: Record<string, string> = {
  not_configured: 'Not set up',
  browser_disabled: 'Turned off',
  model_failed: 'Did not answer',
  timeout: 'No answer in time',
  executor_offline: 'Offline',
  needs_update: 'Update the executor',
  self_test_timeout: 'No answer in time',
  browser_not_installed: 'Not installed',
  app_needs_attention: 'Needs attention',
  never_connected: 'Waiting for this computer to connect',
  guardrails_needs_update: 'Needs an update',
  guardrails_settings_refused: 'Answered with settings Cognis rejects',
  check_error: 'Could not be checked',
};

/** The state of one Doctor check in a few words. A browser check only says it is installed. */
export function checkState(check: DoctorCheck): { tone: CheckTone; text: string } {
  if (check.status === 'passed') {
    if (check.group === 'models' && check.latency_ms != null) {
      return { tone: 'success', text: `Answered in ${(check.latency_ms / 1000).toFixed(1)} s` };
    }
    return { tone: 'success', text: check.check_id.endsWith('.browser') ? 'Installed' : 'Passed' };
  }
  const reason = check.code ? CODE_TEXT[check.code] : undefined;
  if (check.status === 'failed') return { tone: 'danger', text: reason ?? 'Failed' };
  if (check.status === 'needs_update') return { tone: 'warning', text: 'Update the executor' };
  return { tone: 'neutral', text: reason ?? 'Skipped' };
}

export const GRADE_USE: Record<string, string> = {
  'model.fast': 'titles, quick tasks',
  'model.standard': 'routine work',
  'model.smart': 'your assistant',
  'model.frontier': 'hardest questions',
};

// The languages Setup offers, as BCP-47 tags. An agent can set any other tag.
const LANGUAGE_TAGS = [
  'ar', 'bg', 'cs', 'da', 'de', 'el', 'en', 'es', 'et', 'fi', 'fr', 'he', 'hi', 'hr', 'hu', 'id', 'it',
  'ja', 'ko', 'lt', 'lv', 'nb', 'nl', 'pl', 'pt', 'ro', 'ru', 'sk', 'sl', 'sr', 'sv', 'th', 'tr', 'uk',
  'vi', 'zh-Hans', 'zh-Hant',
];

/** Stored values can be older than the server's validation, and `Intl` throws on a non-tag. */
export function isLanguageTag(value: string): boolean {
  try { return Intl.getCanonicalLocales(value).length === 1; } catch { return false; }
}

/** The picker's choices; `selected` stays offered when it is not one of the usual ones. */
export function languageOptions(selected: string): { tag: string; name: string }[] {
  const names = new Intl.DisplayNames(['en'], { type: 'language' });
  return [...new Set([...LANGUAGE_TAGS, ...(isLanguageTag(selected) ? [selected] : [])])]
    .map((tag) => ({ tag, name: names.of(tag) ?? tag }))
    .sort((a, b) => a.name.localeCompare(b.name));
}
