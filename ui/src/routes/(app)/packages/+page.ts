import { redirect } from '@sveltejs/kit';

// The catalog moved to the Store.
export function load() {
  redirect(307, '/store');
}
