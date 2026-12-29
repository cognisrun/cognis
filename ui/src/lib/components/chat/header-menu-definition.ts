import { deferredDefinition } from '../ui/deferred-definition';
export interface ChatHeaderMenuItem {
  label: string;
  icon: 'comment' | 'comments' | 'resume' | 'search' | 'rename' | 'end' | 'block' | 'keep' | 'release' | 'task' | 'parent' | 'external' | 'layout';
  run: () => void;
  disabled?: boolean;
  checked?: boolean;
  /** The host's own chrome (a window's layout and full page), listed after the chat's items behind a divider. */
  host?: boolean;
}
export const headerMenu = deferredDefinition(() => import('./ChatHeaderMenuPanel.svelte'));
