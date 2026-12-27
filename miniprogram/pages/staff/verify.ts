import { employeeSignedIn, writeEmployee } from '../../services/staff-session';
import { errorMessage } from '../../services/request';

Page({
  data: { allowed: false, busy: false, success: false, message: '' },
  onShow() { this.setData({ allowed: employeeSignedIn() }); },
  async scan() {
    if (this.data.busy || !employeeSignedIn()) return;
    this.setData({ busy: true, success: false, message: '' });
    try {
      const token = await new Promise<string>((resolve, reject) => wx.scanCode({
        onlyFromCamera: true, scanType: ['qrCode'],
        success: result => resolve(result.result),
        fail: error => error.errMsg.includes('cancel') ? resolve('') : reject(new Error('请检查相机权限后重试')),
      }));
      if (!token) return;
      if (!/^[A-Za-z0-9_-]{43}$/.test(token)) throw new Error('无效凭证，请扫描会员核销码');
      const result = await writeEmployee<{ verified_at: string }>('/exchange-orders/verify', { token });
      this.setData({ success: true, message: '核销成功 · ' + new Date(result.verified_at).toLocaleString() });
    } catch (e) {
      this.setData({ message: errorMessage(e), allowed: employeeSignedIn() });
    } finally { this.setData({ busy: false }); }
  },
});
