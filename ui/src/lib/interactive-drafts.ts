export type QuestionDraftAnswer = {
  selected: string[];
  custom: string;
};

export type QuestionDraftAnswers = Record<string, QuestionDraftAnswer>;

const QUESTION_DRAFT_PREFIX = 'cognis.chat.question-draft.v1';
const QUESTION_DRAFT_TTL_MS = 24 * 60 * 60 * 1000;

function storage(): Storage | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function getItem(store: Storage, key: string): string | null {
  try {
    return store.getItem(key);
  } catch {
    return null;
  }
}

function setItem(store: Storage, key: string, value: string): void {
  try {
    store.setItem(key, value);
  } catch {
    // Draft persistence must never break chat/task interaction.
  }
}

function removeItem(store: Storage, key: string): void {
  try {
    store.removeItem(key);
  } catch {
    // Draft cleanup is best-effort only.
  }
}

export function questionDraftStorageKey(conversationId: string, notificationId: string): string {
  return `${QUESTION_DRAFT_PREFIX}:${conversationId}:${notificationId}`;
}

export function readQuestionDraft(
  conversationId: string | null | undefined,
  notificationId: string | null | undefined,
  store: Storage | null = storage(),
  now = Date.now(),
): QuestionDraftAnswers {
  if (!conversationId || !notificationId || !store) return {};
  const key = questionDraftStorageKey(conversationId, notificationId);
  const raw = getItem(store, key);
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return {};
    const draft = parsed as Record<string, unknown>;
    const createdAt = typeof draft.createdAt === 'number' ? draft.createdAt : now;
    if (now - createdAt > QUESTION_DRAFT_TTL_MS) {
      removeItem(store, key);
      return {};
    }
    const rawAnswers = draft.answers && typeof draft.answers === 'object'
      ? draft.answers
      : parsed;
    const answers: QuestionDraftAnswers = {};
    for (const [questionId, value] of Object.entries(rawAnswers as Record<string, unknown>)) {
      if (!value || typeof value !== 'object') continue;
      const record = value as Record<string, unknown>;
      answers[questionId] = {
        selected: Array.isArray(record.selected)
          ? record.selected.filter((item): item is string => typeof item === 'string')
          : [],
        custom: typeof record.custom === 'string' ? record.custom : '',
      };
    }
    return answers;
  } catch {
    return {};
  }
}

export function writeQuestionDraft(
  conversationId: string | null | undefined,
  notificationId: string | null | undefined,
  answers: QuestionDraftAnswers,
  store: Storage | null = storage(),
  now = Date.now(),
): void {
  if (!conversationId || !notificationId || !store) return;
  setItem(
    store,
    questionDraftStorageKey(conversationId, notificationId),
    JSON.stringify({ createdAt: now, answers }),
  );
}

export function clearQuestionDraft(
  conversationId: string | null | undefined,
  notificationId: string | null | undefined,
  store: Storage | null = storage(),
): void {
  if (!conversationId || !notificationId || !store) return;
  removeItem(store, questionDraftStorageKey(conversationId, notificationId));
}
