import { afterEach, expect, test, vi } from 'vitest';
import { AdminSession } from './session';

afterEach(() => vi.unstubAllGlobals());

test('verification submits the credential only in the body for both paths', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ success: true, data: {
    account_id: 'tester', selected_role: 'manager', access_token: 'a', refresh_token: 'b', expires_in: 600,
  } })).mockImplementation(() => Response.json({ success: true, data: { verified: true } }));
  vi.stubGlobal('fetch', fetch);
  const session = await AdminSession.login('test', 'test');
  for (const id of [undefined, 'order']) {
    expect((await session.verifyOrder('fixture', id)).verified).toBe(true);
    const [path, init] = fetch.mock.calls.at(-1)!;
    expect(path).toBe('/api/v1/exchange-orders' + (id ? '/order' : '') + '/verify');
    expect(init.method).toBe('POST');
    expect(init.cache).toBe('no-store');
    expect(JSON.parse(init.body)).toEqual({ token: 'fixture' });
  }
});
