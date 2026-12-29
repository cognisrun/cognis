import type { TimelineScope } from '$lib/chat-v2/types';
import type { StepRun, TaskDeliverableFreshness } from '$lib/types/api';

/** Display data of a task step's transcript; the conversation itself comes from the controller. */
export interface SurfaceLogsContext {
  taskId?: string | null;
  stepRunId?: string | null;
  /** The step's name, shown as the timeline's label. */
  label?: string;
  stepRun?: StepRun | null;
  deliverableFreshness?: Record<string, TaskDeliverableFreshness>;
}

/**
 * Where a conversation is shown. Variants change placement only; the
 * conversation controller owns every piece of state they display.
 * - `window`: a workspace window or dialog that sizes itself.
 * - `panel`: an in-app side panel, a full sheet on a phone.
 * - `logs`: a task step's or session's read-only transcript.
 * - `mini`: a small chat over what it was opened from (a popover by its anchor, a sheet on a phone).
 */
export type SurfaceVariant = 'window' | 'panel' | 'logs' | 'mini';

export interface SurfaceFeatures {
  /** Composer with attachments, dictation, slash commands, the profile switcher, queue, Stop and drafts. */
  composer: boolean;
  /**
   * Where the composer sends: the conversation itself, its side thread, or the work item that controls it
   * (agent work started from a document, which only its owner writes to through the item).
   */
  composerTarget: 'conversation' | 'side_thread' | 'work_item' | null;
  /**
   * Approvals, questions, sign-in and credential requests: all of the conversation's, or, in a transcript,
   * those of the displayed session lineage (the session, its children and the step that ran it).
   */
  pendingInteractions: 'conversation' | 'lineage' | null;
  /** The Ongoing work drawer with todos. */
  ongoingWork: boolean;
  /**
   * Delegate, sub-session and managed navigation through cards and the work tree: `in-place` with parent
   * return, `window` opens the conversation as a window (or its page on a phone).
   */
  navigation: 'in-place' | 'window';
  /** Stop, send, close and take control of a selected managed conversation, also when it is opened from logs. */
  managedControls: boolean;
  /** `adaptive` docks the inspector beside the chat when it fits and overlays it otherwise; `overlay` always overlays it. */
  inspector: 'adaptive' | 'overlay' | null;
  /** A logs drawer is itself a dialog, so its inspector is a region inside it. */
  inspectorRole: 'dialog' | 'region';
}

/**
 * The one place that decides what a surface variant shows. `readOnly` is the
 * caller's access or a selected child session; `scopeKind` the displayed
 * timeline; `managed` a selected managed conversation; `sideThread` a side
 * thread's own transcript, which takes follow-ups; `workItem` the state of the
 * work item that controls the conversation. The server refuses its owner's
 * direct messages, so the item wins over the conversation, and closed work takes none.
 */
export function surfaceFeatures(
  variant: SurfaceVariant,
  context: {
    readOnly: boolean; scopeKind: TimelineScope['kind']; managed: boolean; sideThread?: boolean;
    workItem?: 'usable' | 'closed' | null;
  },
): SurfaceFeatures {
  const interactive = variant !== 'logs';
  const ownConversation = interactive && !context.readOnly && context.scopeKind === 'conversation';
  const conversation = ownConversation && !context.workItem;
  const sideThread = interactive && !context.readOnly && context.sideThread === true;
  const workItem = ownConversation && context.workItem === 'usable';
  return {
    composer: conversation || sideThread || workItem,
    composerTarget: sideThread ? 'side_thread' : conversation ? 'conversation' : workItem ? 'work_item' : null,
    pendingInteractions: ownConversation ? 'conversation' : variant === 'logs' ? 'lineage' : null,
    ongoingWork: variant !== 'mini',
    navigation: variant === 'mini' ? 'window' : 'in-place',
    managedControls: context.managed,
    inspector: variant === 'mini' ? null : variant === 'panel' ? 'overlay' : 'adaptive',
    inspectorRole: variant === 'logs' ? 'region' : 'dialog',
  };
}
