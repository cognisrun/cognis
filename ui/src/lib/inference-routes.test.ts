import { describe, expect, it } from 'vitest';
import { routeTargetAccess, unknownRoutingModels } from './inference-routes';

describe('unknownRoutingModels', () => {
  it('accepts named routes and provider models, and reports the rest', () => {
    expect(
      unknownRoutingModels(
        ['cognis/vision-fast', 'acme/model-a', 'acme/gone', ''],
        ['acme/model-a'],
        [{ reference: 'cognis/vision-fast' }]
      )
    ).toEqual(['acme/gone']);
  });
});

describe('routeTargetAccess', () => {
  const providers = [
    { provider_id: 'shared', owner_email: 'system@cognis.local' },
    { provider_id: 'mine', owner_email: 'admin@example.com' }
  ];

  it('marks system providers as shared and personal providers as private', () => {
    expect(routeTargetAccess('shared', providers)).toBe('shared');
    expect(routeTargetAccess('mine', providers)).toBe('private');
  });

  it("marks providers the viewer cannot see as another user's", () => {
    expect(routeTargetAccess('someone-else', providers)).toBe('other');
  });
});
