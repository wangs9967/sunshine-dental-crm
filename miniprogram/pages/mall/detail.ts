import { apiOrigin } from '../../config/environment';
import { entryRoute } from '../../config/navigation';
import { RequestError, errorMessage, loadCatalogProduct, memberState } from '../../services/member-session';
import type { CatalogProduct } from '../../services/member-session';

Page({
  data: {
    id: '', permitted: false, item: null as CatalogProduct | null, images: [] as string[],
    loading: false, error: '', unavailable: false, revision: 0,
  },
  onLoad(query) { this.setData({ id: query.id ?? '' }); },
  onShow() { return this.load(); },
  onHide() { this.setData({ revision: this.data.revision + 1 }); },
  async load() {
    const permitted = memberState() === 'member';
    const { id } = this.data;
    const revision = this.data.revision + 1;
    this.setData({ permitted, item: null, images: [], loading: permitted && Boolean(id), error: '',
      unavailable: !id, revision });
    if (!permitted || !id) return;
    try {
      const item = await loadCatalogProduct(id);
      if (this.data.revision !== revision) return;
      const images = [...new Set([...(item.cover_url ? [item.cover_url] : []), ...item.image_urls])];
      this.setData({ item, images: images.map((url) => apiOrigin() + url) });
    } catch (error) {
      if (this.data.revision === revision) this.setData({
        error: errorMessage(error), unavailable: error instanceof RequestError && error.status === 404,
        permitted: memberState() === 'member',
      });
    } finally {
      if (this.data.revision === revision) this.setData({ loading: false });
    }
  },
  back() { wx.navigateBack({ fail: () => wx.reLaunch({ url: '/pages/mall/index' }) }); },
  login() { wx.reLaunch({ url: entryRoute }); },
});
