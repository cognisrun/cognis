import { redirect } from '@sveltejs/kit';

// Clean-URL deep link for the Setup tab.
export function load(): never {
  redirect(307, '/settings?tab=setup');
}
