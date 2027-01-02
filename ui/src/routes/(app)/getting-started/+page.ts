import { redirect } from '@sveltejs/kit';

// The earlier setup guide address, kept for bookmarks and old notices.
export function load(): never {
  redirect(307, '/setup');
}
