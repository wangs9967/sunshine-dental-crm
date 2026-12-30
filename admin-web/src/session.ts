const sessionKey = 'sunshine-admin-demo-role';
export const roles = { manager: '店长', admin: '管理员' } as const;
export type AdminRole = keyof typeof roles;
export const demoEnabled = import.meta.env.DEV && import.meta.env.VITE_ADMIN_DEMO === 'true';

export function isAdminRole(value: unknown): value is AdminRole {
  return value === 'manager' || value === 'admin';
}

export function readDemoRole(): AdminRole | undefined {
  if (!demoEnabled || typeof window === 'undefined') return undefined;
  const stored = window.sessionStorage.getItem(sessionKey);
  return isAdminRole(stored) ? stored : undefined;
}

export function writeDemoRole(role?: AdminRole) {
  if (!demoEnabled) return;
  if (role) window.sessionStorage.setItem(sessionKey, role);
  else window.sessionStorage.removeItem(sessionKey);
}

type SessionData = {
  account_id: string;
  access_token: string;
  refresh_token: string;
  expires_in: number;
  selected_role: AdminRole;
};

class AuthError extends Error {
  constructor(readonly status: number) {
    super(status === 401 ? '用户名或密码错误。'
      : status === 429 ? '登录尝试过于频繁，请稍后再试。'
      : '认证服务暂时不可用，请重试。');
  }
}

async function authRequest(path: string, body?: object, accessToken?: string): Promise<unknown> {
  const response = await fetch(`/api/v1/auth/${path}`, {
    method: 'POST',
    cache: 'no-store',
    credentials: 'omit',
    redirect: 'error',
    headers: {
      ...(body ? { 'Content-Type': 'application/json' } : {}),
      ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) throw new AuthError(response.status);
  const result = await response.json();
  if (result?.success !== true) throw new AuthError(503);
  return result.data;
}

function sessionData(data: unknown): SessionData {
  const value = data as Partial<SessionData> | undefined;
  if (!isAdminRole(value?.selected_role) || typeof value.access_token !== 'string' || !value.access_token
    || typeof value.account_id !== 'string' || !value.account_id
    || typeof value.refresh_token !== 'string' || !value.refresh_token
    || typeof value.expires_in !== 'number' || !Number.isFinite(value.expires_in) || value.expires_in <= 0) {
    throw new AuthError(503);
  }
  return value as SessionData;
}

export function loginErrorMessage(error: unknown): string {
  return error instanceof AuthError ? error.message : '认证服务暂时不可用，请重试。';
}

export class AdminRequestError extends Error {
  constructor(readonly status: number, readonly code?: string) {
    super(status === 401 ? '当前会话已结束，请重新登录。'
      : status === 403 ? '当前身份没有查看权限。'
      : status === 404 ? '该资料不存在。'
      : status === 422 ? '查询条件无效。' : '读取失败，请重试。');
  }
}

export type ConsumptionInput = {
  reference: string; cents: string;
} & ({ memberId: string; creditId?: never } | { creditId: string; memberId?: never });

export function consumptionRequest(input: ConsumptionInput) {
  const reference = input.reference.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, '');
  if (!reference || [...reference].length > 512 || /[\0\uD800-\uDFFF]/u.test(reference)) {
    throw new RangeError('凭据号去除首尾空白后须为 1–512 个有效字符，不能含空字符。');
  }
  const cents = input.cents.trim();
  const amount_cents = Number(cents);
  if (!/^[0-9]+$/.test(cents) || !Number.isSafeInteger(amount_cents) || amount_cents < 1) {
    throw new RangeError('金额请按分输入 1 至 9007199254740991 的整数。');
  }
  const path = '/admin/points/consumption-credits';
  if (input.creditId) return {
    path: path + '/' + encodeURIComponent(input.creditId) + '/refunds',
    body: { refund_reference: reference, amount_cents },
  };
  if (!input.memberId) throw new RangeError('请选择会员。');
  return { path, body: { member_id: input.memberId, consumption_reference: reference, amount_cents } };
}

export class AdminSession {
  #session: SessionData;
  #refreshAt: number;
  #refresh?: Promise<void>;
  #loggingOut = false;

  private constructor(data: SessionData) {
    this.#session = data;
    this.#refreshAt = this.refreshTime(data);
  }

  static async login(username: string, password: string): Promise<AdminSession> {
    return new AdminSession(sessionData(await authRequest('admin/login', { username, password })));
  }

  get role(): AdminRole {
    return this.#session.selected_role;
  }

  get refreshInMs(): number {
    return Math.max(250, this.#refreshAt - Date.now());
  }

  private refreshTime(data: SessionData): number {
    return Date.now() + data.expires_in * 1000 - Math.min(5000, data.expires_in * 100);
  }

  private rotate(): Promise<void> {
    this.#refresh ??= authRequest('refresh', { refresh_token: this.#session.refresh_token })
      .then((data) => {
        const renewed = sessionData(data);
        if (renewed.account_id !== this.#session.account_id) throw new AuthError(401);
        this.#session = renewed;
        this.#refreshAt = this.refreshTime(this.#session);
      })
      .finally(() => { this.#refresh = undefined; });
    return this.#refresh;
  }

  async refresh(): Promise<void> {
    if (!this.#loggingOut) await this.rotate();
  }

  async read<T>(path: string, signal: AbortSignal): Promise<T> {
    return this.request<T>('/admin' + path, { signal });
  }

  async postConsumption(input: ConsumptionInput): Promise<void> {
    if (this.role !== 'admin') throw new AdminRequestError(403);
    const { path, body } = consumptionRequest(input);
    const payload = JSON.stringify(body);
    await this.writeIdempotent(path, 'points-consumption', path + '\n' + payload, payload);
  }

  async adjustPoints({ member_id, delta_points, reason }: {
    member_id: string; delta_points: string; reason: string;
  }): Promise<void> {
    await this.writeIdempotent('/admin/points/adjustments', 'points-adjust',
      JSON.stringify({ member_id, delta_points, reason }));
  }

  async saveProduct<T>(id: string | undefined, data: object): Promise<T> {
    return this.request<T>('/admin/products' + (id ? '/' + encodeURIComponent(id) : ''),
      { method: id ? 'PATCH' : 'POST', body: JSON.stringify(data) });
  }

  async uploadProductImage(file: File): Promise<{ object_key: string; url: string }> {
    const ticket = await this.request<{ upload_url: string; upload_token: string }>('/admin/product-images/upload-tickets', {
      method: 'POST', body: JSON.stringify({ content_type: file.type, size: file.size }),
    });
    return this.request(ticket.upload_url.slice('/api/v1'.length), {
      method: 'PUT', body: file, headers: { 'Content-Type': file.type, 'X-Upload-Token': ticket.upload_token },
    });
  }

  async adjustStock(id: string, quantity_delta: number, reason: string): Promise<void> {
    await this.writeIdempotent('/admin/products/' + encodeURIComponent(id) + '/stock-adjustments', 'stock-adjust',
      JSON.stringify({ product_id: id, quantity_delta, reason }), JSON.stringify({ quantity_delta, reason }));
  }

  private async writeIdempotent(path: string, operation: string, fingerprintContent: string,
                                body = fingerprintContent): Promise<void> {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(fingerprintContent));
    const fingerprint = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
    const storage = window.sessionStorage;
    const pending = `sunshine-${operation}:${this.#session.account_id}:${fingerprint}`;
    const stored = storage.getItem(pending);
    const key = stored ?? crypto.randomUUID();
    if (!stored) storage.setItem(pending, key);
    await this.request(path, { method: 'POST', body }, key);
    if (storage.getItem(pending) === key) storage.removeItem(pending);
  }

  async followupTasks<T>(query: string, signal: AbortSignal): Promise<T> {
    return this.request<T>('/followup-tasks?' + query, { signal });
  }

  async writeFollowupTask(path: '' | `/${string}/ignore`, body: object): Promise<void> {
    await this.request('/followup-tasks' + path, { method: 'POST', body: JSON.stringify(body) });
  }

  async writeStaff<T>(path: string, method: 'POST' | 'PATCH', body?: object): Promise<T> {
    return this.request<T>('/admin/staff' + path, { method, body: body && JSON.stringify(body) });
  }

  verifyOrder(token: string, orderId?: string) {
    const suffix = orderId ? '/' + encodeURIComponent(orderId) : '';
    return this.request<{ verified: boolean; verified_at: string }>('/exchange-orders' + suffix + '/verify', {
      method: 'POST', body: JSON.stringify({ token }),
    });
  }

  async updateCustomerStatus(memberId: string, field: 'visit_status' | 'consume_status' | 'deal_status', value: string) {
    await this.request('/customers/' + encodeURIComponent(memberId) + '/status', {
      method: 'PATCH', body: JSON.stringify({ [field]: value }),
    });
  }

  async transferCustomer(memberId: string, data: {
    to_staff_id: string;
    expected_assignment_id: string | null;
    reason: string;
  }): Promise<void> {
    await this.request('/customers/' + encodeURIComponent(memberId) + '/transfer', {
      method: 'POST', body: JSON.stringify(data),
    });
  }

  private async request<T>(path: string, init: RequestInit & { headers?: Record<string, string> },
                           idempotencyKey?: string): Promise<T> {
    const send = (token: string) => fetch('/api/v1' + path, {
      cache: 'no-store', credentials: 'omit', redirect: 'error',
      ...init,
      headers: {
        Authorization: `Bearer ${token}`,
        ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}),
        ...init.headers,
      },
    });
    const firstToken = this.#session.access_token;
    let response = await send(firstToken);
    if (response.status === 401 && !this.#loggingOut && !init.signal?.aborted) {
      try {
        if (this.#session.access_token === firstToken) await this.rotate();
      } catch (error) {
        if (error instanceof AuthError) throw new AdminRequestError(error.status);
        throw error;
      }
      response = await send(this.#session.access_token);
    }
    const result = await response.json().catch(() => undefined);
    if (!response.ok) throw new AdminRequestError(response.status, result?.error?.code);
    if (result?.success !== true) throw new AdminRequestError(503);
    return result.data as T;
  }

  async logout(): Promise<void> {
    this.#loggingOut = true;
    try {
      try {
        await this.#refresh;
        await authRequest('logout', undefined, this.#session.access_token);
      } catch (error) {
        if (!(error instanceof AuthError && error.status === 401)) throw error;
        await this.rotate();
        await authRequest('logout', undefined, this.#session.access_token);
      }
    } catch (error) {
      if (!(error instanceof AuthError && error.status === 401)) throw error;
    } finally {
      this.#loggingOut = false;
    }
  }
}
