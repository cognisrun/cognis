/**
 * Standalone documents start no work and have no mini chat: vite.standalone.config.ts resolves
 * `./work-mini-chat` to this module.
 */
import type * as live from './work-mini-chat';

export type { WorkChatLabel } from './work-mini-chat';

export const workContextLine: typeof live.workContextLine = () => '';
export const openWorkMiniChat: typeof live.openWorkMiniChat = () => Promise.resolve();
