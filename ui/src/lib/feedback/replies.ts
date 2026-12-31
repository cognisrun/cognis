import type { FeedbackThread } from './types';

export type ReplyDrafts = Readonly<Record<string, string>>;

/** A reply that is refused for one of these was not stored by that request. */
const REFUSED = new Set<unknown>(['version_conflict', 'thread_closed']);
const codeOf = (caught: unknown) => caught && typeof caught === 'object' && 'code' in caught ? caught.code : undefined;

/**
 * The replies that a reader writes on the page of a document: a draft for each discussion, and the sending.
 * They belong to the page, because the input goes away whenever another list is shown. A draft goes only when it
 * was sent or discarded, also when its discussion was resolved or removed: the list then shows its text.
 */
export class Replies {
  private current: ReplyDrafts = {};
  // What was sent and not confirmed. It is repeated unchanged, so a lost answer stores nothing twice.
  private readonly pending = new Map<string, { key: string; thread: FeedbackThread; body: string }>();
  private sending = false;
  constructor(private readonly owner: {
    /** Store a reply to the discussion as it is given here. The same key again answers with the same reply. */
    post: (thread: FeedbackThread, creationKey: string, body: string) => Promise<unknown>;
    /** Read the discussions again. It reports a failure itself. */
    refresh: () => Promise<void>;
    changed: (drafts: ReplyDrafts) => void;
    /** Say something about a discussion that has left the list with its input. */
    fail: (message: string) => void;
  }) {}

  setDraft(threadId: string, body: string): void {
    const { [threadId]: _before, ...others } = this.current;
    this.current = body ? { ...others, [threadId]: body } : others;
    this.owner.changed(this.current);
  }

  async send(thread: FeedbackThread, body: string): Promise<void> {
    if (this.sending) throw new Error('Another reply is being sent. Try again.');
    this.sending = true;
    const id = thread.thread_id;
    try {
      const earlier = this.pending.get(id);
      // The discussion may have new comments by now. The server knows the reply by what was sent first.
      const again = earlier?.body === body ? earlier : null;
      const sent = again ?? { key: crypto.randomUUID(), thread, body };
      this.pending.set(id, sent);
      const post = () => this.owner.post(sent.thread, sent.key, sent.body);
      await post().catch(caught => {
        // The first request may have been stored just now, and this one refused because of it. Then the same request is answered.
        if (again && REFUSED.has(codeOf(caught))) return post();
        throw caught;
      });
      this.pending.delete(id);
      // Another view of the discussion may have a newer text by now.
      if (this.current[id]?.trim() === body) this.setDraft(id, '');
      await this.owner.refresh();
    } catch (caught) {
      const code = codeOf(caught);
      if (!REFUSED.has(code)) throw new Error(caught instanceof Error && caught.message ? caught.message : 'The reply was not saved. Your draft is kept.');
      // It is certain that this one was not stored, so the next one starts from what is there now.
      this.pending.delete(id);
      await this.owner.refresh();
      if (code === 'version_conflict') throw new Error('There is something new in this discussion. Read it, then press Reply again.');
      const message = 'This discussion was resolved before your reply arrived. Your draft is there, under Resolved.';
      this.owner.fail(message);
      throw new Error(message);
    } finally { this.sending = false; }
  }
}
