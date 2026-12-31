import { beforeEach, expect, it, vi } from 'vitest';
import { ApiError } from '$lib/api/client';
import { SharedDocumentClient } from './shared-documents';

const request = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/client', async importOriginal => ({ ...await importOriginal<typeof import('$lib/api/client')>(), request }));
const uploadActionFile = vi.hoisted(() => vi.fn());
vi.mock('$lib/components/rich/action-upload', () => ({ uploadActionFile }));
beforeEach(() => { request.mockReset(); uploadActionFile.mockReset(); });

const failure = (status: number, code = 'x') => new ApiError('Failed', { status, code });
const keys = () => request.mock.calls.map(([, init]) => JSON.parse(init.body).idempotency_key as string);

it('repeats an unanswered run under its first key until it is answered, whatever else runs meanwhile', async () => {
  const actions = new SharedDocumentClient('fit_1').actions();
  const run = (key: string, inputs: Record<string, unknown>, action = 'harvest') =>
    actions.run('dlv_1', action, { inputs, params: {}, idempotency_key: key }).catch(() => null);
  request.mockRejectedValueOnce(failure(503));
  await run('k1', { grams: 5, bed: 'North' });
  // Another action, and other inputs of the same one, do not settle it.
  request.mockResolvedValueOnce({ run_id: 'other' });
  await run('k2', {}, 'water');
  request.mockResolvedValueOnce({ run_id: 'more' });
  await run('k3', { grams: 6, bed: 'North' });
  // Neither does a refusal, which may come before the key was looked at, or a lost connection.
  request.mockRejectedValueOnce(failure(429));
  await run('k4', { bed: 'North', grams: 5 });
  request.mockRejectedValueOnce(new TypeError('Failed to fetch'));
  await run('k5', { grams: 5, bed: 'North' });
  request.mockResolvedValueOnce({ run_id: 'first' });
  await run('k6', { bed: 'North', grams: 5 });
  // Answered: the next one is a new run.
  request.mockResolvedValueOnce({ run_id: 'second' });
  await run('k7', { grams: 5, bed: 'North' });
  expect(keys()).toEqual(['k1', 'k2', 'k3', 'k1', 'k1', 'k1', 'k7']);
});

it('joins the same request from another control while the first one is under way', async () => {
  const actions = new SharedDocumentClient('fit_1').actions();
  let answer: (run: unknown) => void = () => {};
  request.mockReturnValueOnce(new Promise(resolve => { answer = resolve; }));
  const wanted = (key: string) => ({ inputs: { grams: 5 }, params: {}, idempotency_key: key });
  const both = [actions.run('dlv_1', 'harvest', wanted('k1')), actions.run('dlv_1', 'harvest', wanted('k2'))];
  answer({ run_id: 'first' });
  expect(await Promise.all(both)).toEqual([{ run_id: 'first' }, { run_id: 'first' }]);
  expect(keys()).toEqual(['k1']);
});

it('repeats an unanswered run under its key when the document moved on to a newer revision', async () => {
  const actions = new SharedDocumentClient('fit_1').actions();
  request.mockRejectedValueOnce(failure(503)).mockResolvedValueOnce({ run_id: 'first' });
  const wanted = (key: string) => ({ inputs: { grams: 5 }, params: {}, idempotency_key: key });
  await actions.run('dlv_1', 'harvest', wanted('k1')).catch(() => null);
  await actions.run('dlv_2', 'harvest', wanted('k2'));
  expect(keys()).toEqual(['k1', 'k1']);
});

it('asks for the revision that the person saw, and starts over once the owner says that the action changed', async () => {
  const actions = new SharedDocumentClient('fit_1').actions();
  request.mockRejectedValueOnce(failure(503)).mockRejectedValueOnce(failure(409, 'action_changed')).mockResolvedValueOnce({ run_id: 'r' });
  for (const [id, key] of [['dlv_1', 'k1'], ['dlv_2', 'k2'], ['dlv_2', 'k3']]) {
    await actions.run(id, 'harvest', { inputs: { grams: 5 }, params: {}, idempotency_key: key }).catch(() => null);
  }
  expect(keys()).toEqual(['k1', 'k1', 'k3']);
  expect(request.mock.calls.map(([path]) => new URL(path, 'https://k.example.org').searchParams.get('deliverable_id'))).toEqual(['dlv_1', 'dlv_1', 'dlv_2']);
});

/** Choose files in a new form, which has its own key, and submit them. Each upload gets a new ID. */
function attaching() {
  const actions = new SharedDocumentClient('fit_1').actions();
  let uploads = 0;
  uploadActionFile.mockImplementation(async (_url: string, file: File) => ({ artifact_id: `art_${uploads += 1}`, filename: file.name }));
  return async (key: string, ...files: File[]) => {
    const photos = [];
    for (const [slot, file] of files.entries()) photos.push((await actions.upload('dlv_1', 'harvest', 'photos', key, slot, file, () => {})).artifact_id);
    return actions.run('dlv_1', 'harvest', { inputs: { photos }, params: {}, idempotency_key: key }).catch(() => null);
  };
}
const file = (name: string, content = 'x') => new File([content], name, { type: 'image/png', lastModified: 1 });
const sent = () => request.mock.calls.map(([, init]) => { const body = JSON.parse(init.body); return [body.idempotency_key, ...body.inputs.photos]; });

it('repeats an unanswered run with its first upload when the same file is chosen again', async () => {
  const submit = attaching();
  request.mockRejectedValueOnce(failure(503)).mockResolvedValue({ run_id: 'r' });
  await submit('k1', file('bed.png'));
  await submit('k2', file('bed.png'), file('more.png'));
  // Another file, although its name, type, size and time are the same.
  await submit('k3', file('bed.png', 'y'));
  await submit('k4', file('bed.png'));
  expect(sent()).toEqual([['k1', 'art_1'], ['k2', 'art_2', 'art_3'], ['k3', 'art_4'], ['k1', 'art_1']]);
});

it('starts over with the new upload once the first one is refused, for then nothing ran', async () => {
  const submit = attaching();
  request.mockRejectedValueOnce(failure(503)).mockRejectedValueOnce(failure(422, 'invalid_upload')).mockResolvedValue({ run_id: 'r' });
  await submit('k1', file('bed.png'));
  await submit('k2', file('bed.png'));
  await submit('k3', file('bed.png'));
  expect(sent()).toEqual([['k1', 'art_1'], ['k1', 'art_1'], ['k3', 'art_3']]);
});

it('starts a new run after one that was refused at once', async () => {
  const actions = new SharedDocumentClient('fit_1').actions();
  request.mockRejectedValueOnce(failure(422)).mockResolvedValueOnce({ run_id: 'r' });
  await actions.run('dlv_1', 'harvest', { inputs: {}, params: {}, idempotency_key: 'k1' }).catch(() => null);
  await actions.run('dlv_1', 'harvest', { inputs: {}, params: {}, idempotency_key: 'k2' });
  expect(keys()).toEqual(['k1', 'k2']);
});
