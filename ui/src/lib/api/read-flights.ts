export class MetadataReadInvalidatedError extends Error {
  constructor() { super('Metadata changed while the read was pending.'); }
}

/**
 * 'refresh': the controller queues a trailing read on realtime hints, so hints do not restart
 * the transport. 'event': the same, and the controller also drops an answer that a later
 * server event overtook, so this client's own mutations need not restart it either.
 */
export type MetadataInvalidationOwner = 'transport' | 'refresh' | 'event';

/** In-flight metadata reads only: no settled values or authorization decisions. */
type Flight = {
  controller: AbortController; promise: Promise<unknown>; users: number;
  invalidationOwner: MetadataInvalidationOwner;
  /** Every consumer must read again once this request settles. */
  invalidated: boolean;
  /** Consumers that joined after this number must read again; earlier ones keep the answer. */
  sealedAfter: number | null;
  joined: number;
};

/**
 * Invalidation never aborts a pending request: its consumers are rejected with
 * `MetadataReadInvalidatedError` when it settles and read again. Readers that arrive
 * meanwhile wait for the same request, so any number of invalidations during one request
 * costs one trailing read per key instead of an aborted and restarted request each.
 */
export class ReadFlights {
  private flights = new Map<string, Flight>();
  private readonly changeListeners = new Set<() => void>();

  /** Called on every invalidation and seal: answers read before it may be out of date. */
  onChange(listener: () => void): () => void {
    this.changeListeners.add(listener);
    return () => this.changeListeners.delete(listener);
  }

  invalidate(options: { preserveRefreshOwned?: boolean; preserveEventOwned?: boolean } = {}): void {
    for (const listener of this.changeListeners) listener();
    for (const flight of this.flights.values()) {
      // Realtime hints queue one trailing refresh at the owning controller.
      // Data and account invalidation still uses the unconditional default.
      if (options.preserveRefreshOwned && flight.invalidationOwner !== 'transport') continue;
      if (options.preserveEventOwned && flight.invalidationOwner === 'event') continue;
      flight.invalidated = true;
    }
  }

  /**
   * Keeps pending reads running for their current consumers, but makes later
   * identical reads read again after them. A realtime hint means the server state
   * may have changed after those requests read it, so a refresh caused by the
   * hint must not take their answer. Refresh-owned flights keep their own
   * trailing read.
   */
  seal(): void {
    for (const listener of this.changeListeners) listener();
    for (const flight of this.flights.values()) {
      if (flight.invalidationOwner !== 'transport') continue;
      flight.sealedAfter ??= flight.joined;
    }
  }

  run<T>(
    key: string, load: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal | null,
    invalidationOwner: MetadataInvalidationOwner = 'transport',
  ): Promise<T> {
    if (signal?.aborted) return Promise.reject(signal.reason);
    let flight = this.flights.get(key);
    if (!flight) {
      const controller = new AbortController();
      flight = {
        controller, promise: Promise.resolve().then(() => load(controller.signal)), users: 0,
        invalidationOwner, invalidated: false, sealedAfter: null, joined: 0,
      };
      this.flights.set(key, flight);
      const current = flight;
      const remove = () => {
        if (this.flights.get(key) === current) this.flights.delete(key);
      };
      void flight.promise.then(remove, remove);
    }
    const current = flight;
    current.users++;
    const position = ++current.joined;
    const stale = () => current.invalidated
      || (current.sealedAfter !== null && position > current.sealedAfter);
    return new Promise<T>((resolve, reject) => {
      let settled = false;
      const finish = (error: unknown, value?: T) => {
        if (settled) return;
        settled = true;
        signal?.removeEventListener('abort', abort);
        current.users--;
        if (!current.users) {
          if (this.flights.get(key) === current) this.flights.delete(key);
          current.controller.abort();
        }
        if (error !== undefined) reject(error);
        else resolve(structuredClone(value as T));
      };
      const abort = () => finish(signal?.reason ?? new DOMException('Aborted', 'AbortError'));
      signal?.addEventListener('abort', abort, { once: true });
      void current.promise.then(
        value => finish(stale() ? new MetadataReadInvalidatedError() : undefined, value as T),
        error => finish(stale() ? new MetadataReadInvalidatedError() : error),
      );
    });
  }
}

export const metadataReadFlights = new ReadFlights();
