import { afterEach, expect, test, vi } from 'vitest';
import { consumptionError, pointsActor } from './pages/PointsPage';
import { AdminRequestError, AdminSession, consumptionRequest } from './session';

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

test('points records distinguish member exchanges from administrator operations', () => {
  expect(pointsActor({ source_type: 'exchange', operator_account_id: 'buyer' })).toBe('会员');
  expect(pointsActor({ source_type: 'manual_adjustment', operator_account_id: 'admin' })).toBe('管理员');
  expect(pointsActor({ source_type: 'consumption_credit', operator_account_id: 'admin' })).toBe('管理员');
  expect(pointsActor({ source_type: 'manual_adjustment', operator_account_id: null })).toBe('系统');
});

test('consumption validates integer cents and Unicode references without rounding', () => {
  const input = { memberId: 'm', reference: '  ' + '😀'.repeat(512) + ' ', cents: '9007199254740991' };
  expect(consumptionRequest(input).body).toEqual({
    member_id: 'm', amount_cents: Number.MAX_SAFE_INTEGER, consumption_reference: '😀'.repeat(512),
  });
  for (const cents of ['', '0', '-1', '1.00', '1e3', '9007199254740992']) {
    expect(() => consumptionRequest({ ...input, cents })).toThrow(RangeError);
  }
  for (const reference of ['  ', 'a\0b', 'x'.repeat(513), '\uD800']) {
    expect(() => consumptionRequest({ ...input, reference })).toThrow(RangeError);
  }
});

test('lost refund response reuses the same key after login only for the same credit and payload', async () => {
  const storage = tabStorage();
  const fetch = vi.fn().mockImplementation(async (path: string) => {
    if (path.endsWith('/login')) return success(tokens('access'));
    throw new TypeError('offline');
  });
  vi.stubGlobal('fetch', fetch);
  const input = { creditId: 'first', reference: ' R1 ', cents: '01' };
  const session = await AdminSession.login('a', 'b');
  for (const row of [input, { ...input, creditId: 'other' }, { ...input, cents: '2' }]) {
    await expect(session.postConsumption(row)).rejects.toThrow('offline');
  }
  const keys = fetch.mock.calls.slice(1).map(([, init]) => init.headers['Idempotency-Key']);
  expect(new Set(keys).size).toBe(3);
  expect([...storage.keys()].join()).not.toContain('R1');
  const again = await AdminSession.login('a', 'b');
  fetch.mockResolvedValueOnce(success({ id: 'event' }));
  await again.postConsumption({ ...input, cents: '1', reference: 'R1' });
  const [url, init] = fetch.mock.calls[5];
  expect(url).toBe('/api/v1/admin/points/consumption-credits/first/refunds');
  expect(init.headers['Idempotency-Key']).toBe(keys[0]);
  expect(JSON.parse(init.body)).toEqual({ refund_reference: 'R1', amount_cents: 1 });
  expect(storage.size).toBe(2);
});

test('manager cannot submit a credit or refund', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(success({ ...tokens('manager'), selected_role: 'manager' }));
  vi.stubGlobal('fetch', fetch);
  const session = await AdminSession.login('a', 'b');
  for (const target of [{ creditId: 'first' }, { memberId: 'm' }]) {
    await expect(session.postConsumption({ ...target, reference: 'x', cents: '1' })).rejects.toMatchObject({ status: 403 });
  }
  expect(fetch).toHaveBeenCalledTimes(1);
});

test('refund errors distinguish reconciliation, excess and conflicting references', () => {
  const failure = (code: string) => consumptionError(new AdminRequestError(409, code));
  expect(failure('POINTS_INSUFFICIENT')).toContain('人工协调。门诊实际退款照常办理');
  expect(failure('REFUND_AMOUNT_EXCEEDED')).toContain('累计退款');
  expect(failure('BUSINESS_REFERENCE_CONFLICT')).toContain('凭据号');
  expect(consumptionError(new AdminRequestError(403))).toContain('仅管理员');
  expect(consumptionError(new TypeError())).toContain('原内容重试');
});
