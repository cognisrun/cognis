import { deferredDefinition } from '../ui/deferred-definition';

export const packagePlanCard = deferredDefinition(() => import('./PackagePlanCard.svelte'));
