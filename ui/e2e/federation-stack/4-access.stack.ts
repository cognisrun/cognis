import { expect, test } from '@playwright/test';
import { arrived, compose, handle, origin, python, setting, signIn, sql, unique, type Person } from './stack';

/** Let alice upload a file. Returns its ID. */
async function upload(alice: Person, name: string): Promise<string> {
  const answer = await alice.api.post(`${alice.home}/api/v1/artifacts/upload`, { multipart: { file: { name: `${name}.txt`, mimeType: 'text/plain', buffer: Buffer.from(`The text of ${name}`) } } });
  expect(answer.ok(), await answer.text()).toBe(true);
  return ((await answer.json()) as { artifact_id: string }).artifact_id;
}
interface People { remote: { grant_id: string; version: number; status: string }[] }
const share = (alice: Person, file: string, version = 0, revoked = false) =>
  alice.call<People>('PUT', `/library/items/artifact/${file}/people`, { principal_email: handle('bob'), expected_version: version, allow_comments: true, allow_actions: false, revoked });
interface Item { item_id: string; title: string; status: string; available: boolean }
const items = async (bob: Person) => (await bob.call<{ items: Item[] }>('GET', '/federation/items?limit=100')).items;
async function receive(bob: Person, title: string): Promise<string> {
  await expect.poll(async () => (await items(bob)).some(item => item.title.includes(title)), { timeout: 60_000 }).toBe(true);
  const item = (await items(bob)).find(one => one.title.includes(title))!;
  await bob.call('POST', `/federation/items/${item.item_id}/accept`);
  return item.item_id;
}

const unblock = async (bob: Person): Promise<void> => {
  for (const { block_id } of await bob.call<{ block_id: string }[]>('GET', '/federation/blocks')) await bob.call('DELETE', `/federation/blocks/${block_id}`);
};

test('everything that ends access works with the next request, and a pause is not an end', async ({ browser }) => {
  const [alice, bob, a, k] = await Promise.all([signIn(browser, 'alice'), signIn(browser, 'bob'), signIn(browser, 'admin', 'a'), signIn(browser, 'admin', 'k')]);
  await unblock(bob);
  const name = unique('notes').replace(' ', '-');
  const file = await upload(alice, name);
  const { remote: [grant] } = await share(alice, file);
  const item = await receive(bob, name);
  const read = () => bob.status('GET', `/federation/items/${item}/document/source`);
  expect(await read()).toBe(200);
  // Modes and blocks on either side. Nothing is lost.
  for (const [admin, other] of [[a, origin('k')], [k, origin('a')]] as const) {
    for (const [key, value, before] of [['federation.mode', 'off', 'open'], ['federation.mode', 'allowlist', 'open'], ['federation.blocked_instances', [other], []]] as const) {
      await setting(admin, key, value);
      const during = await read();
      const discovery = (await admin.api.get(`${admin.home}/.well-known/cognis-federation`)).status();
      await setting(admin, key, before);
      expect([during >= 400, discovery], `${key} ${JSON.stringify(value)} on ${admin.home}`).toEqual([true, value === 'off' ? 404 : 200]);
      expect(await read(), `after ${key} ${JSON.stringify(value)} on ${admin.home}`).toBe(200);
    }
  }
  // The owner stops sharing. Bob learns the end from the metadata, which he can still read.
  await share(alice, file, grant.version, true);
  expect(await read()).toBeGreaterThanOrEqual(400);
  await expect.poll(() => sql('k', `select status from federation_inbound_items where remote_id = '${grant.grant_id}'`), { timeout: 30_000 }).toEqual(['revoked']);

  // Bob declines, and later blocks. Alice sees both as declined.
  for (const how of ['decline', 'block'] as const) {
    const other = `${name}-${how}`, second = await upload(alice, other);
    const { remote: [given] } = await share(alice, second);
    const got = await receive(bob, other);
    const readSecond = () => bob.status('GET', `/federation/items/${got}/document/source`);
    expect(await readSecond()).toBe(200);
    if (how === 'decline') await bob.call('POST', `/federation/items/${got}/decline`, {});
    else await bob.call('POST', '/federation/blocks', { target: handle('alice') });
    expect(await readSecond()).toBeGreaterThanOrEqual(400);
    await expect.poll(async () => (await alice.call<People>('GET', `/library/items/artifact/${second}/people`)).remote[0].status, { timeout: 60_000 }).toBe('declined');
    expect(given.status).toBe('active');
  }
  await unblock(bob);
  await Promise.all([alice, bob, a, k].map(person => person.close()));
});

test('a share that is taken back before it arrived leaves nothing', async ({ browser }) => {
  const [alice, bob] = await Promise.all([signIn(browser, 'alice'), signIn(browser, 'bob')]);
  const name = unique('race').replace(' ', '-');
  const [kept, taken] = [await upload(alice, `${name}-kept`), await upload(alice, `${name}-taken`)];
  compose('stop', 'k1');
  let grants: string[] = [];
  try {
    const { remote: [first] } = await share(alice, kept);
    const { remote: [second] } = await share(alice, taken);
    await share(alice, taken, second.version, true);
    grants = [first.grant_id, second.grant_id];
    // One event for each resource, and each names its recipient.
    expect(sql('a', `select recipient, count(*) from federation_outbox where resource_id in ('${grants.join("','")}') group by recipient`)).toEqual(['bob|2']);
  } finally { compose('up', '-d', '--no-deps', '--wait', 'k1'); }
  await expect.poll(async () => (await items(bob)).filter(item => item.title.includes(name)).map(item => item.title), { timeout: 200_000 }).toEqual([expect.stringContaining('-kept')]);
  await expect.poll(() => sql('a', `select count(*) from federation_outbox where resource_id in ('${grants.join("','")}')`), { timeout: 60_000 }).toEqual(['0']);
  expect(sql('k', `select count(*) from federation_inbound_items where remote_id = '${grants[1]}'`)).toEqual(['0']);

  // Without a pause between them, whichever comes first.
  const quick = await Promise.all(Array.from({ length: 6 }, (_, index) => upload(alice, `${name}-quick-${index}`)));
  for (const file of quick) {
    const { remote: [grant] } = await share(alice, file);
    await share(alice, file, grant.version, true);
  }
  await expect.poll(() => sql('a', 'select count(*) from federation_outbox'), { timeout: 60_000 }).toEqual(['0']);
  await expect.poll(() => sql('k', 'select count(*) from federation_inbound_sync'), { timeout: 60_000 }).toEqual(['0']);
  expect((await items(bob)).filter(item => item.title.includes('-quick-') && ['pending', 'accepted'].includes(item.status))).toEqual([]);
  await Promise.all([alice, bob].map(person => person.close()));
});

test('an instance believes only what another one signed for this request', () => {
  const before = arrived('c.example.test', '/.well-known/cognis-federation');
  const answers = python<Record<string, [number, string]>>('c1', `import base64, hashlib, secrets, time, httpx, ssl
from jose import jwt
from cognis.core.federation.keys import FederationKeySet
own = FederationKeySet.from_json(open('/data/keys/federation.json', 'rb').read())
hashed = lambda body: base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b'=').decode()
path, now = '/federation/v1/profiles/alice', int(time.time())
from cryptography.hazmat.primitives import serialization as s
pem = own.active_private_key.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()).decode()
http = httpx.Client(verify=ssl.create_default_context(cafile='/run/stack/ca.pem'))
def ask(method='GET', url=path, body=b'', headers={}, **claims):
    token = dict(iss='https://c.example.test', aud='https://a.example.test', sub='instance', iat=now, exp=now + 60, jti=secrets.token_urlsafe(24), htm='GET', htu=path, bsh=hashed(b''))
    token.update(claims)
    signed = jwt.encode(token, pem, algorithm='ES256', headers={'typ': 'cognis-federation+jwt', 'kid': own.active_kid, **headers})
    answer = http.request(method, 'https://a.example.test' + url, content=body, headers={'authorization': 'Bearer ' + signed})
    return answer.status_code, answer.text[:200]
events = '/federation/v1/events'
cases = {
  'right': ask(),
  'issuer of somebody else': ask(iss='https://k.example.test'),
  'person of another instance': ask(url='/federation/v1/resources/grant/x', htu='/federation/v1/resources/grant/x', sub='@bob@k.example.test'),
  'for another instance': ask(aud='https://k.example.test'),
  'another method': ask(method='POST', url=events, htu=events),
  'another path': ask(url='/federation/v1/profiles/dora'),
  'another query': ask(url=path + '?x=1'),
  'another body': ask(method='POST', url=events, htu=events, htm='POST', body=b'{}'),
  'expired': ask(iat=now - 200, exp=now - 140),
  'too long': ask(exp=now + 120),
  'another type': ask(headers={'typ': 'JWT'}),
  **{f'unknown key {n}': ask(headers={'kid': 'f1-' + secrets.token_hex(8)}) for n in range(8)},
}
print(json.dumps(cases))`);
  console.log(JSON.stringify(answers));
  const { right, ...wrong } = answers;
  expect(right[0]).toBe(200);
  expect(new Set(Object.values(wrong).map(answer => JSON.stringify(answer))).size, 'all refusals are the same').toBe(1);
  expect(Object.values(wrong)[0][0]).toBe(401);
  // Unknown keys make each of the two controllers ask at most once in a minute.
  expect(arrived('c.example.test', '/.well-known/cognis-federation') - before).toBeLessThanOrEqual(4);
});

test('nobody can make an instance call an address inside that its operator did not allow', async ({ browser }) => {
  const bob = await signIn(browser, 'bob');
  // n has a private address, and k's operator does not list it. a has the same address and is listed.
  const before = arrived('n.example.test', '');
  const nobody = await bob.call<{ items?: unknown[] }>('GET', `/federation/people?query=${encodeURIComponent('@nina@n.example.test')}`);
  const somebody = await bob.call<{ items?: unknown[] }>('GET', `/federation/people?query=${encodeURIComponent(handle('alice'))}`);
  console.log(JSON.stringify({ nobody, somebody }).slice(0, 700));
  expect(JSON.stringify(somebody)).toContain(handle('alice'));
  expect(JSON.stringify(nobody)).not.toContain('Nina');
  expect(arrived('n.example.test', '')).toBe(before);
  await bob.close();
});
