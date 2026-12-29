import { expect, it } from 'vitest';
import { intakeLinks, sharedDraft, submitIntake } from './intake';

const input = { type: 'intake' as const, max_files: 2, max_bytes: 10 };

it('finds distinct links and drops trailing punctuation', () => {
  expect(intakeLinks('a https://example.org/x, and (https://example.org/y) https://example.org/x'))
    .toEqual(['https://example.org/x', 'https://example.org/y']);
});

it('opens shared content as a draft: link chips, title and text, files within the limits', () => {
  const files = [new File(['abc'], 'a.txt'), new File(['0123456789ab'], 'big.txt'), new File(['x'], 'b.txt'), new File(['y'], 'c.txt')];
  const draft = sharedDraft({ title: 'Spec', text: 'Look at this https://example.org/a', url: 'https://example.org/a', files, received_at: 0, id: 'share-1', owner: 'alice@example.com' }, input);
  expect(draft.links).toEqual(['https://example.org/a']);
  expect(draft.text).toBe('Spec\n\nLook at this');
  expect(draft.files.map(file => file.name)).toEqual(['a.txt', 'b.txt']);
});

it('uploads files once and submits their artifact IDs with the rest', async () => {
  const uploaded: { artifact_id: string }[] = [];
  const value = await submitIntake(
    { text: ' Hi ', links: ['https://example.org/a'], files: [new File(['a'], 'a.txt')], recordings: [{ id: 'art_' + 'r'.repeat(32), title: 'Call' }], voice_text: '' },
    input, 'Request', uploaded as never, async index => ({ artifact_id: `art_${index}` }) as never,
  );
  expect(value).toEqual({ text: 'Hi', links: ['https://example.org/a'], files: ['art_0'], recordings: ['art_' + 'r'.repeat(32)] });
});

it('refuses an empty required intake and submits an empty optional one as nothing', async () => {
  const upload = async () => { throw new Error('no upload'); };
  await expect(submitIntake('', input, 'Request', [], upload)).rejects.toThrow('Request is empty.');
  expect(await submitIntake('', { ...input, required: false }, 'Request', [], upload)).toEqual({});
});
