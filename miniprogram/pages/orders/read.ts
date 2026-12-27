import { entryRoute } from '../../config/navigation';
import { errorMessage, loadOrder, memberState } from '../../services/member-session';
import type { Order } from '../../services/member-session';

export function orderPage() {
  Page({
    data: { id: '', item: null as Order | null, loading: false, permitted: false, error: '' },
    onLoad(query) { this.setData({ id: query.id ?? '' }); },
    onShow() { return this.load(); },
    async load() {
      const permitted = memberState() === 'member';
      this.setData({ permitted, loading: permitted, item: null, error: '' });
      if (!permitted) return;
      try {
        if (!this.data.id) throw new Error('订单不存在');
        this.setData({ item: await loadOrder(this.data.id) });
      } catch (e) {
        this.setData({ error: errorMessage(e), permitted: memberState() === 'member' });
      } finally { this.setData({ loading: false }); }
    },
    login() { wx.reLaunch({ url: entryRoute }); },
  });
}
