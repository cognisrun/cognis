/** Keep in Dock / Remove from Dock for one chat: the `conversation:<id>` dock pin, with an undo bar. */
import { asApiError } from '$lib/api/client';
import { setDockPinned } from '$lib/stores/userPreferences';
import { addToast, addUndoBar } from '$lib/stores/toasts';
import { dockChatKey } from './dock';

export const isChatKeptInDock = (pins: readonly string[], conversationId: string): boolean =>
  pins.includes(dockChatKey(conversationId));

/** Keeps the chat in the dock or takes it out; tells the person when the change was not saved. */
export async function setChatKeptInDock(conversationId: string, keep: boolean, title?: string | null): Promise<boolean> {
  const key = dockChatKey(conversationId);
  const name = title?.trim() || 'the chat';
  try {
    await setDockPinned(key, keep);
  } catch (failure) {
    addToast(asApiError(failure).message || 'Could not change the dock.', 'error');
    return false;
  }
  addUndoBar(keep ? `Kept ${name} in the dock` : `Removed ${name} from the dock`, {
    action: { label: 'Undo', run: () => void setDockPinned(key, !keep).catch(() => undefined) },
  });
  return true;
}
