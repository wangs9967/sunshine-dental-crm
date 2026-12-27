import { entryRoute } from '../../config/navigation';
import { RequestError, errorMessage } from '../../services/request';
import { customerStatuses, type Customer, loadCustomer, presentCustomer } from '../../services/staff-customers';
import { employeeSignedIn, staffRequest } from '../../services/staff-session';

const listUrl = '/pages/staff/customers';

Page({
  requestVersion: 0,
  data: {
    id: '',
    customer: null as ReturnType<typeof presentCustomer> | null,
    saving: false,
    options: customerStatuses.map(item => item.labels.slice(1)),
    loading: true,
    loginRequired: false,
    unavailable: false,
    error: '',
  },
  onLoad(options) {
    this.setData({ id: options.id ?? '' });
  },
  onShow() {
    return this.load();
  },
  onHide() {
    this.requestVersion++;
    this.setData({ customer: null, loading: true });
  },
  onUnload() {
    this.requestVersion++;
  },
  async load() {
    const version = ++this.requestVersion;
    const wasSignedIn = employeeSignedIn();
    const { id } = this.data;
    if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(id)) {
      this.setData({ loading: false, unavailable: true, error: '客户不存在。' });
      return;
    }
    this.setData({ loading: true, customer: null, loginRequired: false, unavailable: false, error: '' });
    try {
      const customer = await loadCustomer(id);
      if (version === this.requestVersion) this.setData({ customer: presentCustomer(customer) });
    } catch (error) {
      if (version !== this.requestVersion) return;
      const status = error instanceof RequestError ? error.status : 0;
      if (status === 401 && wasSignedIn && !employeeSignedIn()) {
        wx.reLaunch({ url: entryRoute + '?employeeExpired=1' });
      }
      this.setData({ error: errorMessage(error), loginRequired: status === 401, unavailable: status === 404 });
    } finally {
      if (version === this.requestVersion) this.setData({ loading: false });
    }
  },
  async changeStatus(event: WechatMiniprogram.PickerChange) {
    const { customer, id, saving } = this.data;
    if (!customer || saving) return;
    const option = customerStatuses[Number(event.currentTarget.dataset.index)];
    const value = option.values[Number(event.detail.value) + 1];
    if (!value || customer[option.field] === value) return;
    const version = this.requestVersion;
    this.setData({ saving: true });
    try {
      const result = await staffRequest<Customer>('/customers/' + id + '/status', 'PATCH', { [option.field]: value });
      if (version === this.requestVersion) this.setData({ customer: presentCustomer(result) });
    } catch (error) {
      if (version !== this.requestVersion) return;
      if (error instanceof RequestError && [401, 404].includes(error.status)) return this.load();
      wx.showToast({ title: errorMessage(error), icon: 'none' });
    } finally {
      this.setData({ saving: false });
    }
  },
  returnToList() {
    if (getCurrentPages().length > 1) {
      wx.navigateBack({ fail: () => wx.redirectTo({ url: listUrl }) });
    } else {
      wx.redirectTo({ url: listUrl });
    }
  },
  returnToLogin() {
    wx.reLaunch({ url: entryRoute });
  },
});
