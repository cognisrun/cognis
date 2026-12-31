import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import ActionIntakeInput from './ActionIntakeInput.svelte';
import type { IntakeDraft } from './actions';

/** The instance that the document around the field comes from, empty for a local one. */
let origin = '';
vi.mock('./viewer-context', async importOriginal => ({
  ...await importOriginal<typeof import('./viewer-context')>(), getRichViewerContext: () => ({ foreignInstance: () => origin }),
}));

class Recorder {
  static isTypeSupported() { return true; }
  state = 'inactive';
  mimeType = 'audio/webm';
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  start() { this.state = 'recording'; }
  stop() {
    this.state = 'inactive';
    this.ondataavailable?.({ data: new Blob(['voice'], { type: this.mimeType }) });
    this.onstop?.();
  }
}

const calls: string[] = [];
let draft: IntakeDraft | '' = '';

function mount(value: IntakeDraft | '' = '') {
  draft = value;
  const view = render(ActionIntakeInput, { props: {
    action: 'add', label: 'Request', input: { type: 'intake', max_files: 3, max_bytes: 1_000_000 },
    value: draft, onchange: (next: IntakeDraft) => { draft = next; void view.rerender({ value: next }); },
    onsubmit: () => {},
  } });
  return view;
}

beforeEach(() => {
  calls.length = 0;
  vi.stubGlobal('MediaRecorder', Recorder);
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: vi.fn(async () => {
      const track = { stop: vi.fn(), enabled: true, readyState: 'live' };
      return { getTracks: () => [track], getAudioTracks: () => [track] };
    }) },
  });
  // The HTTP boundary: the recorder's upload and the speech-to-text call.
  vi.stubGlobal('fetch', vi.fn(async (url: string | URL | Request) => {
    const path = String(url instanceof Request ? url.url : url);
    calls.push(path);
    if (path.endsWith('/api/v1/artifacts/upload')) {
      return Response.json({ artifact_id: 'art_' + 'a'.repeat(32), mime_type: 'audio/webm', filename: 'voice.webm', size_bytes: 5 });
    }
    if (path.endsWith('/api/v1/stt/transcribe')) return Response.json({ text: 'Call the supplier on Monday.' });
    return Response.json({ items: [] });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('offers recordings of this instance only to a document of this instance', async () => {
  mount();
  expect(await screen.findByRole('button', { name: 'Add a recording from Library' })).toBeTruthy();
  cleanup();
  origin = 'a.example.org';
  mount();
  expect(await screen.findByRole('textbox', { name: 'Request' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Add a recording from Library' })).toBeNull();
  origin = '';
});

it('turns a pasted link into a chip and keeps the text around it', async () => {
  mount();
  const box = await screen.findByRole('textbox', { name: 'Request' });
  const clipboardData = { files: [], getData: (type: string) => type === 'text/plain' ? 'see https://example.org/spec.' : '' };
  await fireEvent.paste(box, { clipboardData });
  await waitFor(() => expect(draft && draft.links).toEqual(['https://example.org/spec']));
  expect(await screen.findByRole('button', { name: 'Remove link https://example.org/spec' })).toBeTruthy();
});

it('transcribes a voice clip and merges it into the text before submit', async () => {
  mount({ text: 'Order paper.', links: [], files: [], recordings: [], voice_text: '' });
  await fireEvent.click(await screen.findByRole('button', { name: /Record voice message/ }));
  await fireEvent.click(await screen.findByRole('button', { name: 'Stop recording' }));
  await waitFor(() => expect(draft && draft.text).toBe('Order paper.\n\nCall the supplier on Monday.'));
  expect(draft && draft.voice_text).toBe('Call the supplier on Monday.');
  expect(calls.filter(path => path.includes('/api/v1/'))).toEqual(['/api/v1/artifacts/upload', '/api/v1/stt/transcribe']);
  // The clip itself is not an attachment of the request: only its words are.
  expect(draft && draft.files).toEqual([]);
});
