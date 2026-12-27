import { entryRoute } from '../../config/navigation';
import { errorMessage, loadOrders, memberState } from '../../services/member-session';
import type { Order } from '../../services/member-session';

Page({
  data: {
    filters: [{ value: '', label: '全部' }, { value: 'pending', label: '待核销' }, { value: 'verified', label: '已核销' }],
    status: '', items: [] as Order[], total: 0, page: 0, revision: 0, permitted: false, loading: false, error: '',
  },
  onShow() { return this.load(); },
  filter(e: WechatMiniprogram.TouchEvent) {
    this.setData({ status: e.currentTarget.dataset.status });
    return this.load();
  },
  load() {
    this.setData({ items: [], total: 0, page: 0 });
    return this.fetchNext();
  },
  more() {
    if (!this.data.loading) return this.fetchNext();
  },
  async fetchNext() {
    const { page, status } = this.data;
    const revision = this.data.revision + 1;
    const permitted = memberState() === 'member';
    this.setData({ permitted, revision, loading: permitted, error: '' });
    if (!permitted) return;
    try {
      const result = await loadOrders(page + 1, status);
      if (this.data.revision === revision) this.setData({
        items: [...this.data.items, ...result.items], page: page + 1, total: result.total,
      });
    } catch (e) {
      if (this.data.revision === revision) this.setData({ error: errorMessage(e), permitted: memberState() === 'member' });
    } finally {
      if (this.data.revision === revision) this.setData({ loading: false });
    }
  },
  login() { wx.reLaunch({ url: entryRoute }); },
});
