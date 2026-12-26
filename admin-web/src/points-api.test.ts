import { afterEach, expect, test, vi } from 'vitest';
import { AdminSession } from './session';

afterEach(() => vi.unstubAllGlobals());

const success = (data: unknown, status = 200) => Response.json({ success: true, data }, { status });
const tokens = (access_token: string, account_id = 'fixture-admin') => ({
  account_id, selected_role: 'admin', access_token, refresh_token: 'fixture-refresh', expires_in: 600,
});

function tabStorage() {
  const values = new Map<string, string>();
  vi.stubGlobal('window', { sessionStorage: {
    getItem: (name: string) => values.get(name) ?? null,
    setItem: (name: string, value: string) => values.set(name, value),
    removeItem: (name: string) => values.delete(name),
  } });
  return values;
}

test('points adjustment keeps its idempotency key through token refresh and preserves signed integer strings', async () => {
  tabStorage();
  const fetch = vi.fn()
    .mockResolvedValueOnce(success(tokens('old-access')))
    .mockResolvedValueOnce(Response.json({ success: false }, { status: 401 }))
    .mockResolvedValueOnce(success(tokens('new-access')))
    .mockResolvedValueOnce(success({ id: 'record' }));
  vi.stubGlobal('fetch', fetch);
  const session = await AdminSession.login('test', 'test');
  const input = { member_id: 'fixture-member', delta_points: '-9007199254740993', reason: '调整' };
  await session.adjustPoints(input);
  const key = fetch.mock.calls[1][1].headers['Idempotency-Key'];
  expect(key).toBeTruthy();
  for (const index of [1, 3]) {
    const [path, init] = fetch.mock.calls[index];
    expect(path).toBe('/api/v1/admin/points/adjustments');
    expect(init.headers['Idempotency-Key']).toBe(key);
    expect(JSON.parse(init.body)).toEqual(input);
  }
  expect(fetch.mock.calls[3][1].headers.Authorization).toBe('Bearer new-access');
});

test('a committed adjustment with a lost response replays after reload only for the same account', async () => {
  const pending = tabStorage();
  const ledger = new Set<string>();
  const keys: string[] = [];
  const fetch = vi.fn(async (path: string, init: { headers: Record<string, string>; body: string }) => {
    if (path.endsWith('/login')) {
      const { username } = JSON.parse(init.body);
      return success(tokens('token-' + username, username === 'alice-reloaded' ? 'alice' : username));
    }
    const key = init.headers['Idempotency-Key'];
    keys.push(key);
    const account = init.headers.Authorization.endsWith('bob') ? 'bob' : 'alice';
    const entry = account + ':' + key;
    if (ledger.has(entry)) return success({ id: 'original' });
    ledger.add(entry);
    if (keys.length === 1) throw new TypeError('Response lost after commit');
    return success({ id: 'new' }, 201);
  });
  vi.stubGlobal('fetch', fetch);
  const input = { member_id: 'fixture-member', delta_points: '15', reason: '人工调整原因' };

  await expect((await AdminSession.login('alice', 'test')).adjustPoints(input)).rejects.toThrow('Response lost');
  expect(ledger.size).toBe(1);
  expect([...pending.values()]).toEqual([keys[0]]);
  expect([...pending.keys()][0]).not.toContain(input.reason);

  await (await AdminSession.login('bob', 'test')).adjustPoints(input);
  expect(keys[1]).not.toBe(keys[0]);
  expect(ledger.size).toBe(2);
  expect([...pending.values()]).toEqual([keys[0]]);

  const reloaded = await AdminSession.login('alice-reloaded', 'test');
  await reloaded.adjustPoints(input);
  expect(keys[2]).toBe(keys[0]);
  expect(ledger.size).toBe(2);
  expect(pending.size).toBe(0);

  await reloaded.adjustPoints(input);
  expect(keys[3]).not.toBe(keys[0]);
  expect(ledger.size).toBe(3);
});
