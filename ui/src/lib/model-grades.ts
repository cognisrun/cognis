import type { ModelGrade } from '$lib/types/api';

export const GRADE_LABELS: Record<ModelGrade, string> = {
  fast: 'Fast',
  standard: 'Standard',
  smart: 'Smart',
  frontier: 'Frontier'
};

/** What each grade is for, in the words of the plan picker and Settings. */
export const GRADE_USES: Record<ModelGrade, string> = {
  fast: 'Titles, summaries, quick lookups',
  standard: 'Everyday work and coding',
  smart: 'Your agents and planning',
  frontier: 'The hardest problems'
};

/**
 * A readable name for a provider-neutral identity such as `anthropic/claude-opus@5.6`.
 * Short words become upper case (GPT, OSS), words with digits stay as they are.
 */
export function identityLabel(identity: string | null): string {
  if (!identity) return 'Not available';
  const [family, version] = identity.split('@');
  const words = family.slice(family.indexOf('/') + 1).split(/[-_]/).filter(Boolean)
    .map((word) => /\d/.test(word) ? word : word.length <= 3 ? word.toUpperCase() : word[0].toUpperCase() + word.slice(1));
  return version ? `${words.join(' ')} ${version}` : words.join(' ');
}
