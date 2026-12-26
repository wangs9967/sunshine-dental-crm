import { afterEach, expect, test, vi } from 'vitest';
import { AdminSession } from './session';

afterEach(() => vi.unstubAllGlobals());

test('product image upload sends the issued ticket and product save keeps an exact point-price string', async () => {
  const success = (data: unknown) => Response.json({ success: true, data });
  const url = '/api/v1/admin/product-images/products/fixture.png';
  const fetch = vi.fn()
    .mockResolvedValueOnce(success({
      account_id: 'admin-fixture', selected_role: 'admin', access_token: 'fixture', refresh_token: 'refresh', expires_in: 600,
    }))
    .mockResolvedValueOnce(success({ upload_url: url, upload_token: 'fixture-ticket' }))
    .mockResolvedValueOnce(success({ object_key: 'products/fixture.png', url: '/api/v1/product-images/products/fixture.png' }))
    .mockResolvedValueOnce(success({ id: 'product' }));
  vi.stubGlobal('fetch', fetch);
  const admin = await AdminSession.login('test', 'test');
  const file = new File(['preview'], 'fixture.png', { type: 'image/png' });
  const image = await admin.uploadProductImage(file);
  await admin.saveProduct(undefined, {
    name: '护理礼包', cover_image_key: image.object_key, points_price: '9007199254740993', per_user_monthly_limit: null,
  });
  expect(fetch.mock.calls[1][0]).toBe('/api/v1/admin/product-images/upload-tickets');
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ content_type: 'image/png', size: file.size });
  expect(fetch.mock.calls[2]).toEqual([url, expect.objectContaining({
    method: 'PUT', body: file, headers: {
      Authorization: 'Bearer fixture', 'X-Upload-Token': 'fixture-ticket', 'Content-Type': 'image/png',
    },
  })]);
  expect(fetch.mock.calls[3][0]).toBe('/api/v1/admin/products');
  expect(JSON.parse(fetch.mock.calls[3][1].body)).toMatchObject({
    cover_image_key: image.object_key, points_price: '9007199254740993', per_user_monthly_limit: null,
  });
});
