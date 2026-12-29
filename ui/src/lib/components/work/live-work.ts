/**
 * Whether this build shows and starts live agent work. The standalone viewer (hosted and offline
 * publications) does not, also for a signed-in owner: vite.standalone.config.ts resolves this module
 * to live-work-disabled.ts.
 */
export const liveWork: boolean = true;
