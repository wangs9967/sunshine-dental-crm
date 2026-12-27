import { apiOrigin } from '../config/environment';
import { memberRegistrationRoute, workspacePath } from '../config/navigation';
import { RequestError, request, wechatCode } from './request';

export { errorMessage, RequestError } from './request';

type Session = {
  access_token: string;
  refresh_token: string;
  selected_role: 'member' | null;
  registration_required: boolean;
};

type Registration = { name: string; birthday: string; phone: string };
type RegistrationResult = { session: Session; source_status: 'none' | 'bound' | 'invalid' };
type Points = { balance: string };
export type PointsSummary = Points & { total_earned: string; total_spent: string };
export type PointsRecord = { id: string; delta_points: string; source_type: string; created_at: string };
export type PointsDirection = '' | 'increase' | 'decrease';
export type CatalogProduct = {
  id: string; name: string; category: string | null; description: string | null;
  cover_url: string | null; image_urls: string[]; points_price: string;
  per_user_monthly_limit: number | null; in_stock: boolean;
};

export type MemberProfile = {
  id: string;
  member_no: string;
  name: string;
  birthday: string;
  phone_masked: string;
  status: string;
  registered_at: string;
};

let session: { tokens: Session; pending?: Map<string, string>; refresh?: Promise<void> } | undefined;
let sceneToken: string | undefined;
const restorePreference = 'sunshine-member-restore';

export function shouldRestoreMember(): boolean {
  try {
    return wx.getStorageSync(restorePreference) === true;
  } catch {
    return false;
  }
}

function rememberMemberLogin(enabled: boolean) {
  try {
    if (enabled) wx.setStorageSync(restorePreference, true);
    else wx.removeStorageSync(restorePreference);
  } catch {
    // Storage is optional. The current authenticated session remains in memory.
  }
}

function clearSession() {
  session = undefined;
  rememberMemberLogin(false);
}

export function rememberScene(value?: string) {
  if (!value || session?.tokens.selected_role === 'member') return;
  try {
    sceneToken = decodeURIComponent(value);
  } catch {
    sceneToken = value;
  }
  // Preserve the supplied-source indicator even if the input cannot be a valid source token.
  if (sceneToken.length > 256) sceneToken = '!';
}

export function memberState() {
  const tokens = session?.tokens;
  return tokens?.registration_required ? 'registration' : tokens?.selected_role;
}

export function forgetMemberSession() {
  clearSession();
  sceneToken = undefined;
}

function invalidSession() {
  return new RequestError(401, 'INVALID_SESSION', '请重新微信登录。');
}

async function authorized<T>(path: string, method: 'GET' | 'POST', data?: WechatMiniprogram.IAnyObject, key?: string): Promise<T> {
  const active = session;
  if (!active) throw invalidSession();
  const initial = active.tokens;
  let result: T;
  try {
    result = await request<T>(path, method, data, initial.access_token, key);
  } catch (error) {
    if (session !== active) throw invalidSession();
    if (!(error instanceof RequestError) || error.status !== 401) throw error;
    if (active.tokens === initial) {
      active.refresh ??= request<Session>('/auth/refresh', 'POST', { refresh_token: initial.refresh_token })
        .then((updated) => {
          active.tokens = updated;
        })
        .finally(() => { active.refresh = undefined; });
      try {
        await active.refresh;
      } catch (cause) {
        if (session !== active) throw invalidSession();
        if (cause instanceof RequestError && cause.status === 401) clearSession();
        throw cause;
      }
    }
    if (session !== active) throw invalidSession();
    const renewed = active.tokens;
    try {
      result = await request<T>(path, method, data, renewed.access_token, key);
    } catch (cause) {
      if (session !== active) throw invalidSession();
      if (cause instanceof RequestError && cause.status === 401 && active.tokens === renewed) clearSession();
      throw cause;
    }
  }
  if (session !== active) throw invalidSession();
  return result;
}

export async function loginWithWechat(): Promise<string> {
  const code = await wechatCode();
  const tokens = await request<Session>('/auth/wechat/login', 'POST', { code, scene_token: sceneToken });
  session = { tokens };
  rememberMemberLogin(tokens.selected_role === 'member' && !tokens.registration_required);
  if (!tokens.registration_required) sceneToken = undefined;
  return tokens.registration_required ? memberRegistrationRoute : workspacePath('member');
}

export async function submitRegistration(form: Registration): Promise<RegistrationResult['source_status']> {
  const active = session;
  const result = await authorized<RegistrationResult>('/members/register', 'POST', { ...form, scene_token: sceneToken });
  if (session !== active) throw invalidSession();
  session = { tokens: result.session };
  rememberMemberLogin(true);
  sceneToken = undefined;
  return result.source_status;
}

export async function loadPoints(): Promise<string> {
  return (await authorized<Points>('/members/me/points', 'GET')).balance;
}

export function loadPointsSummary(): Promise<PointsSummary> {
  return authorized<PointsSummary>('/members/me/points', 'GET');
}

export function loadPointsRecords(page: number, direction: PointsDirection) {
  return authorized<{ items: PointsRecord[]; total: number }>('/members/me/points-records', 'GET',
    direction ? { page, direction } : { page });
}

export function loadMemberProfile(): Promise<MemberProfile> {
  return authorized<MemberProfile>('/members/me', 'GET');
}

export function loadCatalog(page: number, q: string, category: string) {
  return authorized<{ items: CatalogProduct[]; total: number }>('/products', 'GET', {
    page, ...(q && { q }), ...(category && { category }),
  });
}

export function loadCatalogProduct(id: string) {
  return authorized<CatalogProduct>('/products/' + encodeURIComponent(id), 'GET');
}

export async function logoutMember(): Promise<void> {
  const active = session;
  try {
    await authorized('/auth/logout', 'POST');
  } catch (error) {
    if (!(error instanceof RequestError) || error.status !== 401) throw error;
  }
  if (!session || session === active) forgetMemberSession();
}

export type Order = {
  id: string; order_no: string; product_id: string; quantity: number; points_cost_total: string;
  status: 'pending' | 'verified'; created_at: string; verified_at: string | null;
  product_snapshot: { name: string; cover_image_key: string | null; category: string | null; points_price: string };
  cover: string; created: string; verified: string;
};

type OrderRow = Omit<Order, 'cover' | 'created' | 'verified'>;

function displayOrder(row: OrderRow): Order {
  const key = row.product_snapshot.cover_image_key;
  const time = (value: string) => new Date(Date.parse(value) + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' ');
  return { ...row, cover: key ? apiOrigin() + '/api/v1/product-images/' + key : '',
    created: time(row.created_at), verified: row.verified_at ? time(row.verified_at) : '' };
}

export function issueCredential(id: string) {
  return authorized<{ token: string; issued_at: string; expires_at: string }>(
    '/exchange-orders/' + encodeURIComponent(id) + '/credentials', 'POST');
}

export async function loadOrder(id: string) {
  return displayOrder(await authorized<OrderRow>('/exchange-orders/' + encodeURIComponent(id), 'GET'));
}

export async function loadOrders(page: number, status: string) {
  const data = await authorized<{ items: OrderRow[]; total: number }>('/members/me/exchange-orders', 'GET',
    status ? { page, status } : { page });
  return { items: data.items.map(displayOrder), total: data.total };
}

export async function createOrder(product_id: string, quantity: number) {
  if (!session) throw invalidSession();
  const pending = session.pending ??= new Map<string, string>();
  const signature = product_id + ':' + quantity;
  const key = pending.get(signature) ?? Date.now() + '-' + Math.random().toString(36).slice(2);
  pending.set(signature, key);
  const order = await authorized<OrderRow>('/exchange-orders', 'POST', { product_id, quantity }, key);
  pending.delete(signature);
  return order;
}
