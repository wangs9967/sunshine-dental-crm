const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

const root = path.resolve(__dirname, '..');
const realSession = {
  access_token: 'fixture-access', refresh_token: 'fixture-refresh',
  selected_role: 'member', registration_required: false,
};
const signup = { ...realSession, selected_role: null, registration_required: true };

function harness(responses, storage = new Map(), scanResult = '') {
  const routes = [];
  const requests = [];
  const modals = [];
  const cache = new Map();
  let definition;
  const context = vm.createContext({
    setInterval, clearInterval, setTimeout, clearTimeout,
    wx: {
      getAccountInfoSync: () => ({ miniProgram: { envVersion: 'develop' } }),
      login: (options) => options.success({ code: 'fixture-code' }),
      scanCode: (options) => options.success({ result: scanResult }),
      getStorageSync: (key) => storage.get(key),
      setStorageSync: (key, value) => storage.set(key, value),
      removeStorageSync: (key) => storage.delete(key),
      request: (request) => {
        requests.push(request);
        const result = responses.shift();
        assert.ok(result, 'Unexpected request: ' + request.url);
        if (typeof result === 'function') return result(request);
        if (result.offline) request.fail();
        else request.success({
          statusCode: result.status ?? 200,
          data: result.error ? { success: false, error: result.error } : { success: true, data: result.data },
        });
      },
      reLaunch: ({ url, success }) => { routes.push(url); success?.(); },
      redirectTo: ({ url }) => routes.push(url),
      showToast: () => {},
      showModal: ({ content, complete }) => { modals.push(content); complete(); },
    },
    Page: (page) => { definition = page; },
    Component: (component) => { definition = component; },
  });

  function load(file) {
    if (cache.has(file)) return cache.get(file);
    const module = { exports: {} };
    const source = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
      compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS },
    }).outputText;
    const run = vm.runInContext('(function(exports, require) {' + source + '\n})', context, { filename: file });
    run(module.exports, (specifier) => load(path.resolve(path.dirname(file), specifier + '.ts')));
    cache.set(file, module.exports);
    return module.exports;
  }

  function page(name) {
    load(path.join(root, name));
    const instance = { ...definition, ...definition.methods, data: { ...definition.data } };
    instance.setData = (data) => Object.assign(instance.data, data);
    return instance;
  }

  return { page, routes, requests, modals, storage, session: load(path.join(root, 'services/member-session.ts')),
    staff: load(path.join(root, 'services/staff-customers.ts')),
    employee: load(path.join(root, 'services/staff-session.ts')) };
}

const employeeSession = { ...realSession, selected_role: 'employee' };

test('employee binds from a scanned invitation then explicitly logs in, restores and logs out', async () => {
  const qr = 'sunshine-staff-bind:v1:11111111-1111-1111-1111-111111111111.' + 'A'.repeat(43);
  const env = harness([{ data: { wechat_bound: true } }, { data: employeeSession }], new Map(), qr);
  const entry = env.page('pages/auth/index.ts');
  await entry.staffBind();
  assert.match(env.requests[0].url, /\/auth\/wechat\/staff-bind$/);
  assert.equal(env.requests[0].data.invitation, qr);
  assert.equal(env.requests[0].data.code, 'fixture-code');
  assert.match(entry.data.notice, /已绑定/);
  assert.equal(env.storage.size, 0);
  await entry.staffLogin();
  assert.equal(env.requests[1].data.role, 'employee');
  assert.equal(env.routes.at(-1), '/pages/staff/dashboard');
  assert.deepEqual([...env.storage], [['sunshine-staff-restore', true]]);
  const restarted = harness([
    { data: employeeSession }, { data: { display_name: '验收员工', role: 'employee' } }, { data: { logged_out: true } },
  ], env.storage);
  restarted.page('pages/index/index.ts').onLoad();
  assert.equal(restarted.routes.at(-1), '/pages/auth/index?restore=employee');
  await restarted.page('pages/auth/index.ts').onLoad({ restore: 'employee' });
  assert.equal(restarted.requests[0].data.role, 'employee');
  assert.equal(restarted.routes.at(-1), '/pages/staff/dashboard');
  assert.equal((await restarted.employee.loadStaffProfile()).display_name, '验收员工');
  await restarted.employee.logoutEmployee();
  assert.match(restarted.requests.at(-1).url, /\/auth\/logout$/);
  assert.equal(restarted.storage.size, 0);
  assert.equal(restarted.employee.employeeSignedIn(), false);
});

test('staff refresh coalesces and rejected staff refresh returns customer list to login', async () => {
  const unauthorized = { status: 401, error: { code: 'INVALID_SESSION', message: '登录失效' } };
  const env = harness([{ data: employeeSession }, unauthorized, unauthorized,
    { data: { ...employeeSession, access_token: 'rotated' } }, { data: {} }, { data: {} },
    unauthorized, unauthorized]);
  await env.page('pages/auth/index.ts').staffLogin();
  await Promise.all([env.employee.loadStaffProfile(), env.employee.loadStaffProfile()]);
  assert.equal(env.requests.filter(({ url }) => url.endsWith('/auth/refresh')).length, 1);
  assert.equal(env.requests[4].header.Authorization, 'Bearer rotated');
  await env.page('pages/staff/customers.ts').onShow();
  assert.equal(env.employee.employeeSignedIn(), false);
  assert.equal(env.routes.at(-1), '/pages/auth/index?employeeExpired=1');
  assert.equal(env.storage.size, 0);
});

test('staff list requires a staff session and sends searches and status filters to the API', async () => {
  const customer = {
    id: '11111111-1111-1111-1111-111111111111', name: '测试客户', phone_masked: '199****0000',
    visit_status: 'visited', consume_status: 'not_consumed', deal_status: 'not_dealt',
  };
  const pageResult = { items: [customer], page: 1, page_size: 20, total: 1 };
  const env = harness([{ data: pageResult }, { data: pageResult }, { data: customer }, {
    status: 404, error: { code: 'NOT_FOUND', message: '客户不存在' },
  }]);
  const list = env.page('pages/staff/customers.ts');
  await list.onShow();
  assert.equal(list.data.loginRequired, true);
  assert.equal(env.requests.length, 0);
  env.staff.setStaffCustomerSession({ selected_role: 'employee', access_token: 'test-staff-token' });
  await list.onShow();
  assert.equal(list.data.customers[0].phone_masked, '199****0000');
  list.changeKeyword({ detail: { value: ' 测试 ' } });
  await list.changeStatus({ currentTarget: { dataset: { index: 0 } }, detail: { value: '2' } });
  assert.match(env.requests[1].url, /\/staff\/me\/customers$/);
  assert.equal(env.requests[1].data.q, '测试');
  assert.equal(env.requests[1].data.visit_status, 'visited');
  assert.equal(env.requests[1].header.Authorization, 'Bearer test-staff-token');
  const detail = env.page('pages/staff/customer-detail.ts');
  detail.onLoad({ id: customer.id });
  await detail.onShow();
  assert.equal(detail.data.customer.statuses[0], '已到店');
  detail.onHide();
  await detail.onShow();
  assert.equal(detail.data.customer, null);
  assert.equal(detail.data.unavailable, true);
});

test('registered login sends only the wx.login code and opens member home', async () => {
  const env = harness([{ data: realSession }]);
  const entry = env.page('pages/auth/index.ts');
  await entry.login();
  assert.equal(env.requests[0].data.code, 'fixture-code');
  assert.equal('openid' in env.requests[0].data, false);
  assert.deepEqual(env.routes, ['/pages/member/home']);
});

test('new member is routed to registration and only a valid form submits', async () => {
  const env = harness([{ data: signup }, { status: 201, data: { source_status: 'bound', session: realSession } }]);
  env.session.rememberScene('example%2Dscene');
  await env.page('pages/auth/index.ts').login();
  assert.deepEqual(env.routes, ['/pages/member/register']);
  const registration = env.page('pages/member/register.ts');
  registration.onLoad();
  await registration.submit();
  assert.match(registration.data.error, /姓名/);
  registration.setData({ name: '测试甲', birthday: '2020-02-30', phone: '123' });
  await registration.submit();
  assert.match(registration.data.error, /出生日期/);
  registration.setData({ birthday: '2000-01-02' });
  await registration.submit();
  assert.match(registration.data.error, /手机号/);
  assert.equal(env.requests.length, 1);
  registration.setData({ phone: '19900000000' });
  await registration.submit();
  assert.equal(env.requests[1].data.scene_token, 'example-scene');
  assert.equal(env.requests[1].header.Authorization, 'Bearer fixture-access');
  assert.equal(env.routes.at(-1), '/pages/member/home');
  assert.equal(env.session.memberState(), 'member');
});

test('a login error stays visible and an invalid source still opens home after registration', async () => {
  const env = harness([
    { status: 400, error: { code: 'WECHAT_CODE_INVALID', message: '微信登录凭据已失效' } },
    { data: signup }, { status: 201, data: { source_status: 'invalid', session: realSession } },
  ]);
  const entry = env.page('pages/auth/index.ts');
  await entry.login();
  assert.match(entry.data.error, /凭据已失效/);
  assert.deepEqual(env.routes, []);
  await entry.login();
  const registration = env.page('pages/member/register.ts');
  registration.setData({ name: '测试甲', birthday: '2000-01-02', phone: '19900000000' });
  await registration.submit();
  assert.match(env.modals[0], /来源码无效/);
  assert.equal(env.routes.at(-1), '/pages/member/home');
});

test('points come from the API and logout revokes the session before returning to entry', async () => {
  const env = harness([{ data: realSession }, { data: { balance: '0' } }, { data: { logged_out: true } }]);
  await env.page('pages/auth/index.ts').login();
  assert.equal(await env.session.loadPoints(), '0');
  const workspace = env.page('components/workspace/workspace.ts');
  workspace.setData({ realMember: true });
  await workspace.returnToEntry();
  assert.match(env.requests[2].url, /\/api\/v1\/auth\/logout$/);
  assert.equal(env.session.memberState(), undefined);
  assert.equal(env.routes.at(-1), '/pages/auth/index');
});

test('points detail loads current totals and filters actual ledger changes', async () => {
  const summary = { balance: '9007199254740993', total_earned: '9007199254741993', total_spent: '1000' };
  const adjustment = { id: 'record-1', delta_points: '-1000', source_type: 'manual_adjustment', created_at: '2026-11-09T03:10:00Z' };
  const env = harness([{ data: realSession }, { data: summary },
    { data: { items: [adjustment], total: 1 } }, { data: { items: [adjustment], total: 1 } }]);
  await env.session.loginWithWechat();
  const page = env.page('pages/points/index.ts');
  await page.onShow();
  assert.equal(page.data.summary.balance, '9,007,199,254,740,993');
  assert.equal(page.data.summary.total_earned, '9,007,199,254,741,993');
  assert.equal(page.data.summary.total_spent, '1,000');
  assert.equal(page.data.records[0].delta_points, '-1,000');
  assert.equal(page.data.records[0].title, '人工积分调整');
  assert.equal(page.data.records[0].gain, false);
  assert.equal(page.data.records[0].time, '2026-11-09 11:10');
  await page.changeDirection({ currentTarget: { dataset: { direction: 'decrease' } } });
  assert.equal(page.data.summary.balance, '9,007,199,254,740,993');
  assert.equal(env.requests.at(-1).data.direction, 'decrease');
  assert.equal(env.requests.at(-1).header.Authorization, 'Bearer fixture-access');
});

test('member catalog loads real-session filters, keeps sold-out items and handles an off-shelf detail', async () => {
  const soldOut = {
    id: 'catalog-1', name: '护理礼包', in_stock: false, points_price: '680',
    cover_url: '/api/v1/product-images/products/cover.png', image_urls: [], per_user_monthly_limit: 2,
  };
  const env = harness([{ data: realSession }, { data: { balance: '2680' } }, { data: { items: [soldOut], total: 1 } },
    { data: { items: [soldOut], total: 1 } }, { data: soldOut },
    { status: 404, error: { code: 'NOT_FOUND', message: '商品不存在' } }]);
  const catalog = env.page('pages/mall/index.ts');
  await catalog.onShow();
  assert.equal(env.requests.length, 0);
  await env.session.loginWithWechat();
  await catalog.onShow();
  assert.equal(catalog.data.balance, '2,680');
  assert.equal(catalog.data.items[0].in_stock, false);
  assert.match(catalog.data.items[0].cover_url, /^http:\/\/127\.0\.0\.1:18081\/api\/v1/);
  catalog.searchInput({ detail: { value: '护理' } });
  await catalog.submitSearch();
  assert.equal(env.requests.at(-1).data.q, '护理');
  assert.equal(env.requests.at(-1).header.Authorization, 'Bearer fixture-access');
  const detail = env.page('pages/mall/detail.ts');
  detail.onLoad({ id: soldOut.id });
  await detail.onShow();
  assert.equal(detail.data.item.per_user_monthly_limit, 2);
  await detail.onShow();
  assert.equal(detail.data.unavailable, true);
  assert.equal(detail.data.item, null);
});

test('a balance request from a logged-out session cannot retry with a new login', async () => {
  let pendingRequest;
  const env = harness([
    { data: realSession },
    (request) => { pendingRequest = request; },
    { data: { logged_out: true } },
    { data: { ...realSession, access_token: 'new-access', refresh_token: 'new-refresh' } },
    { data: { balance: '42' } },
  ]);
  await env.session.loginWithWechat();
  const oldBalance = env.session.loadPoints();
  assert.match(pendingRequest.url, /\/members\/me\/points$/);
  assert.equal(pendingRequest.header.Authorization, 'Bearer fixture-access');
  await env.session.logoutMember();
  assert.match(env.requests[2].url, /\/auth\/logout$/);
  assert.equal(env.session.memberState(), undefined);
  await env.session.loginWithWechat();

  pendingRequest.success({ statusCode: 401, data: {
    success: false, error: { code: 'INVALID_SESSION', message: '旧会话已失效' },
  } });
  await assert.rejects(oldBalance, { status: 401, code: 'INVALID_SESSION' });
  assert.equal(env.requests.length, 4);
  assert.equal(env.session.memberState(), 'member');
  assert.equal(await env.session.loadPoints(), '42');
  assert.equal(env.requests.at(-1).header.Authorization, 'Bearer new-access');
});

test('concurrent member requests share a refresh and retry with the rotated token', async () => {
  const denied = { status: 401, error: { code: 'INVALID_SESSION', message: '会话已失效' } };
  const env = harness([
    { data: realSession }, denied, denied,
    { data: { ...realSession, access_token: 'rotated', refresh_token: 'rotated-refresh' } },
    { data: { balance: '10' } }, { data: { balance: '10' } },
  ]);
  await env.session.loginWithWechat();
  assert.deepEqual(await Promise.all([env.session.loadPoints(), env.session.loadPoints()]), ['10', '10']);
  const refreshes = env.requests.filter(({ url }) => url.endsWith('/auth/refresh'));
  assert.equal(refreshes.length, 1);
  assert.equal(refreshes[0].data.refresh_token, 'fixture-refresh');
  assert.deepEqual(env.requests.slice(4).map(({ header }) => header.Authorization), ['Bearer rotated', 'Bearer rotated']);
});

const memberProfile = {
  id: 'fixture-id', member_no: 'fixture-member-no', name: '测试会员',
  birthday: '2000-04-05', phone_masked: '199****0000', status: 'active',
  registered_at: '2026-11-23T01:00:00Z',
};

test('profile shows loading then reads the current member details with Bearer auth', async () => {
  const env = harness([{ data: realSession }, { data: memberProfile }]);
  await env.page('pages/auth/index.ts').login();
  const page = env.page('pages/member/profile-details.ts');
  const loading = page.onLoad();
  assert.equal(page.data.loading, true);
  await loading;
  assert.equal(page.data.loading, false);
  assert.deepEqual(page.data.profile, memberProfile);
  assert.match(env.requests[1].url, /\/api\/v1\/members\/me$/);
  assert.equal(env.requests[1].method, 'GET');
  assert.equal(env.requests[1].header.Authorization, 'Bearer fixture-access');
});

test('profile shows a network error, then recovers on retry', async () => {
  const env = harness([{ data: realSession }, { offline: true }, { data: memberProfile }]);
  await env.page('pages/auth/index.ts').login();
  const page = env.page('pages/member/profile-details.ts');
  await page.onLoad();
  assert.match(page.data.error, /网络连接失败/);
  assert.equal(page.data.profile, null);
  await page.loadProfile();
  assert.equal(page.data.error, '');
  assert.deepEqual(page.data.profile, memberProfile);
});

test('profile prompts for login when the existing session and refresh are rejected', async () => {
  const denied = { status: 401, error: { code: 'INVALID_SESSION', message: '会话已失效' } };
  const env = harness([{ data: realSession }, denied, denied]);
  await env.page('pages/auth/index.ts').login();
  const page = env.page('pages/member/profile-details.ts');
  await page.onLoad();
  assert.equal(page.data.expired, true);
  assert.equal(page.data.profile, null);
  assert.equal(env.session.memberState(), undefined);
  assert.match(env.requests[2].url, /\/api\/v1\/auth\/refresh$/);
  page.returnToLogin();
  assert.equal(env.routes.at(-1), '/pages/auth/index');
});

test('profile does not request member data from a page opened without a member session', async () => {
  const env = harness([]);
  const page = env.page('pages/member/profile-details.ts');
  await page.onLoad();
  assert.equal(page.data.expired, true);
  assert.equal(env.requests.length, 0);
});

test('cold startup gets a fresh WeChat code without persisting session tokens', async () => {
  const initial = harness([{ data: realSession }]);
  await initial.page('pages/auth/index.ts').login();
  assert.deepEqual([...initial.storage.values()], [true]);

  const cold = harness([{ data: realSession }, { data: { logged_out: true } }], initial.storage);
  assert.equal(cold.session.memberState(), undefined);
  cold.page('pages/index/index.ts').onLoad();
  assert.equal(cold.routes.at(-1), '/pages/auth/index?restore=1');
  await cold.page('pages/auth/index.ts').onLoad({ restore: '1' });
  assert.equal(cold.requests[0].data.code, 'fixture-code');
  assert.equal(cold.requests[0].header.Authorization, undefined);
  assert.equal(cold.routes.at(-1), '/pages/member/home');
  await cold.session.logoutMember();
  const signedOut = harness([], cold.storage);
  signedOut.page('pages/index/index.ts').onLoad();
  await signedOut.page('pages/auth/index.ts').onLoad({ restore: '1' });
  assert.equal(signedOut.routes.at(-1), '/pages/auth/index');
  assert.equal(signedOut.requests.length, 0);
});

test('cold startup with an unavailable API remains on login and allows retry', async () => {
  const initial = harness([{ data: realSession }]);
  await initial.page('pages/auth/index.ts').login();
  const cold = harness([{ offline: true }, { data: realSession }], initial.storage);
  const entry = cold.page('pages/auth/index.ts');
  await entry.onLoad({ restore: '1' });
  assert.match(entry.data.error, /网络连接失败/);
  assert.equal(entry.data.opening, false);
  assert.equal(cold.session.memberState(), undefined);
  assert.deepEqual(cold.routes, []);
  await entry.login();
  assert.equal(cold.routes.at(-1), '/pages/member/home');
});

test('home visit submits the fixed type and refreshes the filtered history', async () => {
  const id = '11111111-1111-1111-1111-111111111111';
  const env = harness([{ data: employeeSession }, { status: 201, data: {} }, { data: {
    items: [{ id, contact_type: 'home_visit', content: '家访测试', followup_at: '2030-04-05T01:00:00Z' }], total: 1,
  } }]);
  await env.page('pages/auth/index.ts').staffLogin();
  const form = env.page('pages/staff/home-visit.ts');
  form.onLoad({ id });
  await form.submit();
  assert.match(form.data.error, /沟通内容/);
  form.changeContent({ detail: { value: ' 家访测试 ' } });
  await form.submit();
  assert.equal(env.requests[1].data.contact_type, 'home_visit');
  assert.equal(env.requests[1].data.content, '家访测试');
  assert.equal(env.routes.at(-1), '/pages/staff/followup-history?id=' + id + '&home=1');
  const history = env.page('pages/staff/followup-history.ts');
  history.onLoad({ id, home: '1' });
  await history.load(1);
  assert.equal(env.requests[2].data.contact_type, 'home_visit');
  assert.equal(history.data.items[0].time, '2030-04-05 09:00');
});

test('postponing a staff task refreshes its displayed time', async () => {
  const item = { id: 'task', title: '回访', status: 'pending', planned_at: '2030-04-05T01:00:00Z' };
  const env = harness([{ data: employeeSession }, { data: { items: [item], total: 1 } }, { data: {} }, {
    data: { items: [{ ...item, status: 'postponed', planned_at: '2030-04-06T01:00:00Z' }], total: 1 },
  }]);
  await env.page('pages/auth/index.ts').staffLogin();
  const task = env.page('pages/staff/tasks.ts');
  await task.load(1);
  task.choose({ currentTarget: { dataset: { id: 'task', action: 'postpone' } } });
  task.setData({ date: '2030-04-06', time: '09:00' });
  await task.submit();
  assert.match(env.requests[2].url, /\/followup-tasks\/task\/postpone$/);
  assert.equal(env.requests[2].data.postponed_until, '2030-04-06T09:00:00+08:00');
  assert.equal(task.data.items[0].statusName, '已延期');
  assert.equal(task.data.items[0].planned, '2030-04-06 09:00');
});

const exchangeProduct = { id: 'p', in_stock: true, points_price: '9007199254740993', name: '护理礼包' };
const exchangeOrder = {
  id: 'o', product_id: 'p', order_no: 'O1', quantity: 2, points_cost_total: '18014398509481986',
  product_snapshot: { name: '护理礼包', points_price: exchangeProduct.points_price }, status: 'pending',
  created_at: '2026-11-30T16:00:00.000001Z', verified_at: null,
};

test('exchange uses exact points, blocks double taps and reuses the unknown request across refresh', async () => {
  const env = harness([{ data: realSession }, { data: exchangeProduct }, { data: { balance: '18014398509481987' } },
    { offline: true }, { status: 401, error: { code: 'INVALID_SESSION', message: '登录过期' } },
    { data: realSession }, { data: exchangeOrder }, { data: exchangeOrder }]);
  await env.session.loginWithWechat();
  const confirm = env.page('pages/mall/confirm.ts');
  await confirm.onLoad({ id: 'p' });
  confirm.change({ currentTarget: { dataset: { step: '1' } } });
  assert.equal(confirm.data.remaining, '1');
  assert.equal(confirm.data.cost, exchangeOrder.points_cost_total);
  await Promise.all([confirm.submit(), confirm.submit()]);
  assert.equal(env.requests.length, 4);
  assert.equal(confirm.data.unknown, true);
  for (const step of ['-1', '1']) {
    confirm.change({ currentTarget: { dataset: { step } } });
    assert.equal(confirm.data.quantity, 2);
    assert.equal(confirm.data.unknown, true);
  }
  assert.equal(env.routes.length, 0);
  await confirm.submit();
  const posts = env.requests.filter((r) => r.url.endsWith('/exchange-orders'));
  assert.equal(posts.length, 3);
  assert.ok(posts[0].header['Idempotency-Key']);
  for (const req of posts) {
    assert.equal(req.header['Idempotency-Key'], posts[0].header['Idempotency-Key']);
    assert.deepEqual({ ...req.data }, { product_id: 'p', quantity: 2 });
  }
  assert.equal(env.routes.at(-1), '/pages/mall/success?id=o');
  const success = env.page('pages/mall/success.ts');
  success.onLoad({ id: 'o' });
  await success.onShow();
  assert.equal(success.data.item.created, '2026-12-01 00:00');
  assert.equal(success.data.item.points_cost_total, exchangeOrder.points_cost_total);
});

test('only a confirmed rejection unlocks quantity and permits a new exchange key', async () => {
  const env = harness([{ data: realSession }, { data: exchangeProduct }, { data: { balance: '18014398509481986' } },
    { offline: true }, { status: 409, error: { code: 'MONTHLY_LIMIT_EXCEEDED', message: '本月剩余可兑换 1 件' } },
    { data: { ...exchangeOrder, quantity: 1, points_cost_total: exchangeProduct.points_price } }]);
  await env.session.loginWithWechat();
  const confirm = env.page('pages/mall/confirm.ts');
  await confirm.onLoad({ id: 'p' });
  const plus = { currentTarget: { dataset: { step: '1' } } };
  const minus = { currentTarget: { dataset: { step: '-1' } } };
  confirm.change(plus);
  confirm.change(plus);
  assert.equal(confirm.data.insufficient, true);
  await confirm.submit();
  assert.equal(env.requests.length, 3);
  confirm.change(minus);
  await confirm.submit();
  const first = env.requests.at(-1);
  confirm.change(minus);
  assert.equal(confirm.data.quantity, 2);
  await confirm.submit();
  assert.equal(env.requests.at(-1).header['Idempotency-Key'], first.header['Idempotency-Key']);
  assert.match(confirm.data.error, /本月剩余/);
  assert.equal(confirm.data.unknown, false);
  assert.equal(env.routes.length, 0);
  confirm.change(minus);
  await confirm.submit();
  assert.equal(env.requests.at(-1).data.quantity, 1);
  assert.notEqual(env.requests.at(-1).header['Idempotency-Key'], first.header['Idempotency-Key']);
  assert.equal(env.routes.at(-1), '/pages/mall/success?id=o');
});

test('orders use member APIs for pagination, status filters and inaccessible details', async () => {
  const env = harness([{ data: realSession }, { data: { items: [exchangeOrder], total: 2 } },
    { data: { items: [{ ...exchangeOrder, id: 'o2' }], total: 2 } }, { data: { items: [], total: 0 } },
    { status: 404, error: { code: 'NOT_FOUND', message: '订单不存在' } }]);
  await env.session.loginWithWechat();
  const list = env.page('pages/orders/index.ts');
  await list.onShow();
  await list.more();
  assert.equal(list.data.items.length, 2);
  assert.equal(env.requests.at(-1).data.page, 2);
  await list.filter({ currentTarget: { dataset: { status: 'verified' } } });
  assert.match(env.requests.at(-1).url, /members\/me\/exchange-orders$/);
  assert.deepEqual({ ...env.requests.at(-1).data }, { page: 1, status: 'verified' });
  assert.equal(list.data.items.length, 0);
  const detail = env.page('pages/orders/detail.ts');
  detail.onLoad({ id: 'other' });
  await detail.onShow();
  assert.equal(detail.data.item, null);
  assert.equal(detail.data.error, '订单不存在');
});

test('a late credential response cannot restore a hidden order or restart its timer', async () => {
  let pending;
  const env = harness([{ data: realSession }, { data: exchangeOrder }, request => { pending = request; }]);
  await env.session.loginWithWechat();
  const detail = env.page('pages/orders/detail.ts');
  detail.onLoad({ id: 'o' });
  await detail.onShow();
  const issuing = detail.issue();
  assert.match(pending.url, /exchange-orders\/o\/credentials$/);
  detail.onHide();
  pending.success({ statusCode: 200, data: { success: true, data: {
    token: 'fixture-only', issued_at: '2026-01-01T00:00:00Z', expires_at: '2026-01-01T00:05:00Z',
  } } });
  await issuing;
  try {
    assert.equal(detail.data.token, '');
    assert.equal(detail.data.remaining, 0);
    assert.equal(detail.data.issuing, false);
    assert.equal(detail.timer, undefined);
  } finally { detail.onUnload(); }
});

test('credential rotates in memory, clears on hide and scan posts only a token', async () => {
  const code = { issued_at: '2026-01-01T00:00:00Z', expires_at: '2026-01-01T00:05:00Z' };
  const token = 'b'.repeat(43);
  const env = harness([{ data: realSession }, { data: exchangeOrder },
    { data: { ...code, token: 'a'.repeat(43) } }, { data: exchangeOrder },
    { data: { ...code, token } }, { data: exchangeOrder }]);
  await env.session.loginWithWechat();
  const detail = env.page('pages/orders/detail.ts');
  detail.onLoad({ id: 'o' });
  await detail.onShow();
  try {
    await detail.issue();
    assert.equal(detail.data.token, 'a'.repeat(43));
    await detail.issue();
    assert.equal(detail.data.token, token);
    assert.equal(env.requests.filter(r => r.url.endsWith('/o/credentials')).length, 2);
    assert.ok(!JSON.stringify([...env.storage]).includes(token));
  } finally { detail.onHide(); }
  assert.equal(detail.data.token, '');
  const staff = harness([{ data: employeeSession }, { data: { verified_at: code.issued_at } }], new Map(), token);
  await staff.employee.loginEmployee();
  const verify = staff.page('pages/staff/verify.ts');
  verify.onShow();
  await verify.scan();
  assert.equal(verify.data.success, true);
  assert.match(staff.requests.at(-1).url, /exchange-orders\/verify$/);
  assert.deepEqual({ ...staff.requests.at(-1).data }, { token });
  assert.ok(!JSON.stringify(verify.data).includes(token));
});

test('public clinic and privacy pages do not require or send a session', async () => {
  for (const name of ['clinic', 'privacy']) {
    const env = harness([{ data: { name: 'test', phone: null, privacy: null } }]);
    const page = env.page('pages/member/' + name + '.ts');
    await page.onLoad();
    assert.equal(page.data.clinic.phone, null);
    assert.equal(env.requests[0].header.Authorization, undefined);
    assert.match(env.requests[0].url, /clinic-profile$/);
  }
});

test('status picker changes one field through the native transport', async () => {
  const id = '00000000-0000-0000-0000-000000000001';
  const initial = { id, visit_status: 'visited', consume_status: 'not_consumed', deal_status: 'not_dealt' };
  const env = harness([{ data: initial }, { data: { ...initial, deal_status: 'dealt' } }]);
  env.staff.setStaffCustomerSession(employeeSession);
  const page = env.page('pages/staff/customer-detail.ts');
  page.onLoad({ id });
  await page.onShow();
  await page.changeStatus({ currentTarget: { dataset: { index: 2 } }, detail: { value: '1' } });
  assert.equal(env.requests[1].method, 'POST');
  assert.equal(env.requests[1].header['X-HTTP-Method-Override'], 'PATCH');
  assert.equal(JSON.stringify(env.requests[1].data), '{"deal_status":"dealt"}');
  assert.equal(page.data.customer.consume_status, 'not_consumed');
  assert.equal(page.data.customer.deal_status, 'dealt');
});

test('source code status never reissues on open and the image clears on hide', async () => {
  const env = harness([{ data: { status: 'none', can_rotate: true } },
    { data: { image: 'fixture', expires_at: new Date(Date.now() + 60000).toISOString() } }]);
  env.staff.setStaffCustomerSession(employeeSession);
  const page = env.page('pages/staff/qrcode.ts');
  await page.onShow();
  assert.equal(env.requests.length, 1);
  assert.equal(env.requests[0].method, 'GET');
  await page.load(true);
  assert.equal(page.data.image, 'fixture');
  page.onHide();
  assert.equal(page.data.image, '');
});

test('home and profile only render the current member summary, with retry and zero points', async () => {
  const profile = { name: 'Test', member_no: 'M0001', phone_masked: 'not-rendered' };
  const env = harness([{ data: realSession }, { offline: true }, { data: profile },
    { data: { balance: '0' } }, { data: profile }]);
  await env.session.loginWithWechat();
  const workspace = env.page('components/workspace/workspace.ts');
  workspace.setData({ permitted: true, realMember: true, path: '/pages/member/home' });
  await workspace.fetchMember();
  assert.ok(workspace.data.memberError);
  await workspace.fetchMember();
  assert.equal(workspace.data.memberName, 'Test');
  assert.equal(workspace.data.points, '0');
  assert.equal(workspace.data.memberError, '');
  workspace.pageLifetimes.hide.call(workspace);
  assert.equal(workspace.data.memberNumber, '');
  workspace.setData({ permitted: true, path: '/pages/member/profile' });
  await workspace.fetchMember();
  assert.equal(workspace.data.memberNumber, 'M0001');
  assert.equal(workspace.data.points, '');
  assert.equal(env.requests.length, 5);
});

test('hidden member summary ignores a delayed response', async () => {
  let delayed;
  const env = harness([{ data: realSession }, request => { delayed = request; }]);
  await env.session.loginWithWechat();
  const workspace = env.page('components/workspace/workspace.ts');
  workspace.setData({ permitted: true, realMember: true, path: '/pages/member/home' });
  const pending = workspace.fetchMember();
  workspace.pageLifetimes.hide.call(workspace);
  delayed.success({ statusCode: 200, data: { success: true, data: { name: 'stale', member_no: 'M1' } } });
  await pending;
  assert.equal(workspace.data.memberName, '');
  assert.equal(env.requests.length, 2);
});
