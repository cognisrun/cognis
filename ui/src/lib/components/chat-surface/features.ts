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
 */
export type SurfaceVariant = 'window' | 'panel' | 'logs';

export interface SurfaceFeatures {
  /** Composer with attachments, dictation, slash commands, the profile switcher, queue, Stop and drafts. */
  composer: boolean;
  /**
   * Approvals, questions, sign-in and credential requests: all of the conversation's, or, in a transcript,
   * those of the displayed session lineage (the session, its children and the step that ran it).
   */
  pendingInteractions: 'conversation' | 'lineage' | null;
  /** The Ongoing work drawer with todos. */
  ongoingWork: boolean;
  /** Delegate, sub-session and managed navigation through cards and the work tree, with parent return. */
  navigation: boolean;
  /** Stop, send, close and take control of a selected managed conversation, also when it is opened from logs. */
  managedControls: boolean;
  /** `adaptive` docks the inspector beside the chat when it fits and overlays it otherwise; `overlay` always overlays it. */
  inspector: 'adaptive' | 'overlay';
  /** A logs drawer is itself a dialog, so its inspector is a region inside it. */
  inspectorRole: 'dialog' | 'region';
}

/**
 * The one place that decides what a surface variant shows. `readOnly` is the
 * caller's access or a selected child session; `scopeKind` the displayed
 * timeline; `managed` a selected managed conversation.
 */
export function surfaceFeatures(
  variant: SurfaceVariant,
  context: { readOnly: boolean; scopeKind: TimelineScope['kind']; managed: boolean },
): SurfaceFeatures {
  const interactive = variant !== 'logs';
  const editable = interactive && !context.readOnly && context.scopeKind === 'conversation';
  return {
    composer: editable,
    pendingInteractions: editable ? 'conversation' : variant === 'logs' ? 'lineage' : null,
    ongoingWork: true,
    navigation: true,
    managedControls: context.managed,
    inspector: variant === 'panel' ? 'overlay' : 'adaptive',
    inspectorRole: variant === 'logs' ? 'region' : 'dialog',
  };
}
