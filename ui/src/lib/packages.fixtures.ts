/**
 * The packages API as the real services answer it (synthetic data), shared with the
 * Playwright spec. tests/unit/test_package_ui_fixtures.py validates every entry against
 * cognis/api/package_models.py, so these cannot drift from the backend.
 */
import raw from '../../e2e/fixtures/packages-api.json';
import storeRecording from '../../e2e/fixtures/store-api.json';
import type {
  PackageAdoptCandidate,
  PackageConfigurationDetail,
  PackageConfigurationSummary,
  PackageDetail,
  PackageMakeAppPreview,
  PackageMakeAppResult,
  PackagePlan,
  PackagePlanResult,
  PackageSummary,
} from '$lib/types/api';
import type { FixtureSource } from '$lib/store.fixtures';

interface ApiErrorFixture {
  status: number;
  body: { error: { code: string; message: string; details: Record<string, unknown> | null } };
}

interface PackagesFixtures {
  catalog: PackageSummary[];
  package: PackageDetail;
  configurations: PackageConfigurationSummary[];
  configuration: PackageConfigurationDetail;
  configuration_failed: PackageConfigurationDetail;
  plans: Record<'new' | 'applied' | 'update' | 'remove' | 'adopt' | 'stale' | 'failed', PackagePlan>;
  apply: Record<'done' | 'failed', PackagePlanResult>;
  errors: Record<
    'invalid_config' | 'invalid_config_required' | 'plan_not_pending' | 'adopt_ambiguous' | 'adopt_invalid'
    | 'plan_stale' | 'plan_not_pending_stale' | 'forbidden',
    ApiErrorFixture
  >;
  adopt_input: Record<string, string>;
  adopt_selection: Record<string, string>;
  /** "Make this an app" for a synthetic legacy app document: what it adopts, then the made app and its plan. */
  make_app: { preview: PackageMakeAppPreview; result: PackageMakeAppResult };
}

const source = raw as unknown as PackagesFixtures;

/** A fresh copy, so a test may change what it gets. */
export function fixture<T>(pick: (all: PackagesFixtures) => T): T {
  return JSON.parse(JSON.stringify(pick(source))) as T;
}

/** What the client throws for an API error body of the fixtures. */
export function apiError(entry: ApiErrorFixture): Error {
  const { code, message, details } = entry.body.error;
  return Object.assign(new Error(message), { code, status: entry.status, details });
}

export type { PackageAdoptCandidate };

/** What the store fixtures build on. */
export const packagesSource = () => ({
  recorded: JSON.parse(JSON.stringify(storeRecording)) as FixtureSource['recorded'],
  configuration: fixture((all) => all.configuration),
});
