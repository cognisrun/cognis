/**
 * The standalone viewer is built without SvelteKit. It has no service worker, so no
 * build version to compare against an activated worker.
 */
export const browser = true;
export const dev = false;
export const building = false;
export const version = '';
