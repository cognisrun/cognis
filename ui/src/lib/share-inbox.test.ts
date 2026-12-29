import 'fake-indexeddb/auto';
import { expect, it } from 'vitest';
import { claimShare, discardShare, putShare, SHARE_TTL_MS, takeShare } from './share-inbox';

function form(url: string): FormData {
  const data = new FormData();
  data.set('title', 'Spec');
  data.set('url', url);
  data.append('files', new File(['a'], 'a.txt'));
  return data;
}

it('hands a share only to the account that claimed it, exactly once', async () => {
  await putShare(form('https://example.org/a'), 1000);
  const claimed = await claimShare('alice@example.com', 1000);
  expect(claimed?.url).toBe('https://example.org/a');
  // jsdom's structured clone keeps the file but not its File identity; browsers keep both.
  expect(claimed?.files).toHaveLength(1);
  expect(await takeShare(claimed!.id, 'bob@example.com', 1000)).toBeNull();
  expect((await takeShare(claimed!.id, 'alice@example.com', 1000))?.url).toBe('https://example.org/a');
  expect(await takeShare(claimed!.id, 'alice@example.com', 1000)).toBeNull();
});

it('drops a share another account claimed instead of showing it', async () => {
  await putShare(form('https://example.org/b'), 1000);
  await claimShare('alice@example.com', 1000);
  expect(await claimShare('bob@example.com', 1000)).toBeNull();
  expect(await claimShare('alice@example.com', 1000)).toBeNull();
});

it('does not give an intake a newer share than the one chosen', async () => {
  await putShare(form('https://example.org/first'), 1000);
  const first = await claimShare('alice@example.com', 1000);
  await putShare(form('https://example.org/second'), 2000);
  expect(await takeShare(first!.id, 'alice@example.com', 2000)).toBeNull();
  const second = await claimShare('alice@example.com', 2000);
  expect(second?.url).toBe('https://example.org/second');
  await discardShare(second!.id);
  expect(await claimShare('alice@example.com', 2000)).toBeNull();
});

it('forgets a share nobody chose an app for', async () => {
  await putShare(form('https://example.org/c'), 0);
  expect(await claimShare('alice@example.com', SHARE_TTL_MS + 1)).toBeNull();
});
