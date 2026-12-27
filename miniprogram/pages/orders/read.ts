import { entryRoute } from '../../config/navigation';
import { errorMessage, issueCredential, RequestError, loadOrder, memberState } from '../../services/member-session';
import type { Order } from '../../services/member-session';

export function orderPage() {
  Page({
    revision: 0,
    timer: undefined as number | undefined,
    data: { token: '', remaining: 0, issuing: false, notice: '', id: '', item: null as Order | null, loading: false, permitted: false, error: '' },
    onLoad(query) { this.setData({ id: query.id ?? '' }); },
    onShow() { return this.load(); },
    onHide() { this.clearCode(); },
    onUnload() { this.clearCode(); },
    clearCode() {
      this.revision++;
      if (this.timer !== undefined) clearInterval(this.timer);
      this.timer = undefined;
      this.setData({ token: '', remaining: 0, issuing: false, notice: '' });
    },
    async issue() {
      if (this.data.issuing || this.data.item?.status !== 'pending') return;
      this.clearCode();
      const revision = this.revision;
      const started = Date.now();
      this.setData({ issuing: true });
      try {
        const code = await issueCredential(this.data.id);
        if (revision !== this.revision) return;
        const end = started + Date.parse(code.expires_at) - Date.parse(code.issued_at);
        let checking = false;
        const tick = async () => {
          if (revision !== this.revision) return;
          const remaining = Math.ceil((end - Date.now()) / 1000);
          if (remaining <= 0) {
            await this.load();
            if (this.revision === revision + 1 && this.data.item?.status === 'pending') {
              this.setData({ notice: '凭证已过期，请重新获取。' });
            }
            return;
          }
          this.setData({ remaining });
          if (remaining % 5 || checking) return;
          checking = true;
          try {
            const item = await loadOrder(this.data.id);
            if (revision === this.revision && item.status === 'verified') {
              this.clearCode();
              this.setData({ item });
            }
          } catch {
            if (revision === this.revision && memberState() !== 'member') {
              this.clearCode();
              this.setData({ permitted: false, item: null });
            }
          } finally { checking = false; }
        };
        this.setData({ token: code.token, issuing: false });
        this.timer = setInterval(tick, 1000);
        void tick();
      } catch (e) {
        if (revision !== this.revision) return;
        if (e instanceof RequestError && e.code === 'ORDER_ALREADY_VERIFIED') return this.load();
        this.setData({ issuing: false, notice: errorMessage(e), permitted: memberState() === 'member' });
      }
    },
    async load() {
      this.clearCode();
      const revision = this.revision;
      const permitted = memberState() === 'member';
      this.setData({ permitted, loading: permitted, item: null, error: '' });
      if (!permitted) return;
      try {
        if (!this.data.id) throw new Error('订单不存在');
        const item = await loadOrder(this.data.id);
        if (revision === this.revision) this.setData({ item });
      } catch (e) {
        if (revision === this.revision) this.setData({ error: errorMessage(e), permitted: memberState() === 'member' });
      } finally { if (revision === this.revision) this.setData({ loading: false }); }
    },
    login() { wx.reLaunch({ url: entryRoute }); },
  });
}
