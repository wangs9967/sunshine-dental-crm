import { errorMessage, request } from './request';

type Clinic = { name: string; phone: string | null; address: string | null; latitude: number | null;
  longitude: number | null; privacy: string | null; terms: string | null };

export function clinicPage() {
  Page({
    data: { clinic: null as Clinic | null, error: '' },
    async onLoad() {
      this.setData({ error: '' });
      try {
        this.setData({ clinic: await request<Clinic>('/clinic-profile', 'GET') });
      } catch (error) {
        this.setData({ error: errorMessage(error) });
      }
    },
    call() {
      const phoneNumber = this.data.clinic?.phone;
      if (phoneNumber) wx.makePhoneCall({ phoneNumber });
    },
    copy() {
      const data = this.data.clinic?.address;
      if (data) wx.setClipboardData({ data });
    },
    map() {
      const clinic = this.data.clinic;
      if (clinic && clinic.latitude != null && clinic.longitude != null) {
        wx.openLocation({ latitude: clinic.latitude, longitude: clinic.longitude, name: clinic.name,
          address: clinic.address ?? '', fail: () => wx.showToast({ title: '地图打开失败', icon: 'none' }) });
      }
    },
  });
}
