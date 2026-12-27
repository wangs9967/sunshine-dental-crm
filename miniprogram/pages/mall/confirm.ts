import { apiOrigin } from '../../config/environment';
import { entryRoute } from '../../config/navigation';
import { createOrder, errorMessage, loadCatalogProduct, loadPoints, memberState, RequestError } from '../../services/member-session';
import type { CatalogProduct } from '../../services/member-session';

function estimate(balance: string, price: string, quantity: number) {
  const cost = BigInt(price) * BigInt(quantity);
  const left = BigInt(balance) - cost;
  return { cost: cost.toString(), remaining: left.toString(), insufficient: left < 0 };
}

Page({
  data: {
    id: '', item: null as CatalogProduct | null, balance: '', cover: '', quantity: 1,
    loading: false, busy: false, error: '', permitted: false, unknown: false,
    cost: '', remaining: '', insufficient: false, done: '',
  },
  onLoad(query) { this.setData({ id: query.id ?? '' }); return this.load(); },
  async load() {
    const { id } = this.data;
    const permitted = memberState() === 'member';
    this.setData({ permitted, loading: permitted, error: '' });
    if (!permitted) return;
    try {
      if (!id) throw new Error('商品不存在');
      const [item, balance] = await Promise.all([loadCatalogProduct(id), loadPoints()]);
      this.setData({ item, balance, cover: item.cover_url ? apiOrigin() + item.cover_url : '',
        ...estimate(balance, item.points_price, this.data.quantity) });
    } catch (e) {
      this.setData({ error: e instanceof RequestError && e.status === 404 ? '商品已下架或不存在' : errorMessage(e),
        permitted: memberState() === 'member' });
    } finally { this.setData({ loading: false }); }
  },
  change(e: WechatMiniprogram.TouchEvent) {
    const { item, quantity, balance, busy, unknown, done } = this.data;
    const next = quantity + Number(e.currentTarget.dataset.step);
    if (!item || busy || unknown || done || next < 1 || next > 2147483647) return;
    this.setData({ quantity: next, error: '', ...estimate(balance, item.points_price, next) });
  },
  async submit() {
    const { id, item, quantity, busy, insufficient, done } = this.data;
    if (!item?.in_stock || busy || insufficient || done) return;
    this.setData({ busy: true, error: '' });
    try {
      const order = await createOrder(id, quantity);
      this.setData({ done: order.id, unknown: false });
      wx.redirectTo({ url: '/pages/mall/success?id=' + order.id });
    } catch (e) {
      const unknown = !(e instanceof RequestError) || e.status >= 500 || e.code === 'REQUEST_FAILED' ||
        (this.data.unknown && ![404, 409, 422].includes(e.status));
      this.setData({ unknown, permitted: memberState() === 'member',
        error: unknown ? '兑换结果暂未确认，请用原数量重试或先查看我的兑换。' : errorMessage(e) });
    } finally { this.setData({ busy: false }); }
  },
  login() { wx.reLaunch({ url: entryRoute }); },
});
