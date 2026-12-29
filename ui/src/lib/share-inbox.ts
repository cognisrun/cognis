/**
 * What another app shared to Cognis (PWA share target), kept on this device until an app's intake takes it.
 * The service worker writes it from the POST /share form; /share claims it for the signed-in account and
 * lists the apps; the chosen app's intake input takes exactly that share once. Nothing leaves the device
 * until the person submits the intake.
 */
const DB = 'cognis-share-inbox';
const STORE = 'shares';
const KEY = 'latest';
/** A share nobody picked an app for is dropped after this. */
export const SHARE_TTL_MS = 60 * 60 * 1000;

export interface SharedContent {
  id: string;
  title: string;
  text: string;
  url: string;
  files: File[];
  received_at: number;
  /** The account that first saw it on /share; no other account on this device gets it. */
  owner: string | null;
}

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB, 1);
    request.onupgradeneeded = () => { request.result.createObjectStore(STORE); };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

/** Read and possibly replace or delete the pending share in one transaction. */
async function update<T>(decide: (share: SharedContent | undefined) => { next?: SharedContent | null; result: T }): Promise<T> {
  const db = await open();
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = db.transaction(STORE, 'readwrite');
      const store = transaction.objectStore(STORE);
      let result: T;
      const read = store.get(KEY);
      read.onsuccess = () => {
        const decision = decide(read.result as SharedContent | undefined);
        result = decision.result;
        if (decision.next === null) store.delete(KEY);
        else if (decision.next) store.put(decision.next, KEY);
      };
      transaction.oncomplete = () => resolve(result);
      transaction.onerror = () => reject(transaction.error);
      transaction.onabort = () => reject(transaction.error ?? new Error('Share inbox transaction aborted'));
    });
  } finally {
    db.close();
  }
}

const same = (left: string, right: string) => left.trim().toLowerCase() === right.trim().toLowerCase();

/** Keep one share: a newer share replaces one not yet taken. */
export async function putShare(form: FormData, now = Date.now()): Promise<void> {
  const text = (name: string) => String(form.get(name) ?? '').slice(0, 8000);
  const share: SharedContent = {
    id: crypto.randomUUID(),
    title: text('title'), text: text('text'), url: text('url'),
    files: form.getAll('files').filter((item): item is File => item instanceof File && item.size > 0),
    received_at: now,
    owner: null,
  };
  await update(() => ({ next: share, result: undefined }));
}

/** The pending share for this account, claiming an unclaimed one; another account's share is dropped. */
export function claimShare(email: string, now = Date.now()): Promise<SharedContent | null> {
  return update(share => {
    if (!share || now - share.received_at > SHARE_TTL_MS || (share.owner && !same(share.owner, email))) {
      return { next: share ? null : undefined, result: null };
    }
    const claimed = { ...share, owner: share.owner ?? email };
    return { next: share.owner ? undefined : claimed, result: claimed };
  });
}

/** Hand exactly the share /share showed to one intake; it is gone afterwards. */
export function takeShare(id: string, email: string, now = Date.now()): Promise<SharedContent | null> {
  return update(share => {
    const fits = !!share && share.id === id && !!share.owner && same(share.owner, email)
      && now - share.received_at <= SHARE_TTL_MS;
    return fits ? { next: null, result: share! } : { result: null };
  });
}

/** Drop the pending share (the person chose not to share it). */
export function discardShare(id: string): Promise<void> {
  return update(share => ({ next: share?.id === id ? null : undefined, result: undefined }));
}
