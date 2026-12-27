import { readEmployee, writeEmployee } from '../../services/staff-session';
import { errorMessage, RequestError } from '../../services/request';
import { entryRoute } from '../../config/navigation';

type Source = { status: 'active' | 'expired' | 'revoked' | 'none'; expires_at: string | null; can_rotate: boolean };
type Code = { image: string; expires_at: string };
const states = { active: '已有有效来源码，重新生成将使旧码失效', expired: '来源码已过期', revoked: '来源码已撤销', none: '尚未生成来源码' };

Page({
  version: 0,
  timer: 0,
  data: { loading: true, image: '', error: '', message: '', expiry: '', enabled: false },
  onShow() { return this.load(false); },
  onHide() {
    this.version++;
    clearTimeout(this.timer);
    this.setData({ image: '', enabled: false, expiry: '' });
  },
  onUnload() { this.version++; clearTimeout(this.timer); },
  rotate() {
    if (this.data.loading || !this.data.enabled) return;
    wx.showModal({ title: '生成邀请小程序码', content: '生成后原来的来源码将失效。', success: result => {
      if (result.confirm && !this.data.loading && this.data.enabled) this.load(true);
    } });
  },
  async load(rotate: boolean) {
    const version = ++this.version;
    clearTimeout(this.timer);
    this.setData({ loading: true, error: '', image: '', message: '', expiry: '', enabled: false });
    try {
      const row = rotate ? await writeEmployee<Code>('/staff/me/qr-token/rotate', {})
        : await readEmployee<Source>('/staff/me/qr-code');
      if (version !== this.version) return;
      const expiry = row.expires_at ? new Date(row.expires_at).toLocaleString() : '';
      if ('image' in row) {
        this.setData({ image: row.image, message: '请新会员使用微信扫一扫', enabled: true, expiry });
      } else {
        this.setData({ message: states[row.status] + (row.can_rotate ? '' : '。门诊暂未配置签发服务'), enabled: row.can_rotate, expiry });
      }
      if (row.expires_at && ('image' in row || row.status === 'active')) {
        const end = Date.parse(row.expires_at);
        const expire = () => {
          if (version !== this.version) return;
          const delay = end - Date.now();
          if (delay > 0) this.timer = setTimeout(expire, Math.min(delay, 2147483647));
          else this.setData({ image: '', message: '来源码已过期，请重新生成' });
        };
        expire();
      }
    } catch (error) {
      if (version !== this.version) return;
      if (error instanceof RequestError && error.status === 401) wx.reLaunch({ url: entryRoute + '?employeeExpired=1' });
      this.setData({ error: errorMessage(error) });
    } finally {
      if (version === this.version) this.setData({ loading: false });
    }
  },
});
