import { apiOrigin } from '../../config/environment';
import { entryRoute } from '../../config/navigation';
import { errorMessage, loadCatalog, loadPoints, memberState } from '../../services/member-session';
import type { CatalogProduct } from '../../services/member-session';

const categories = [{ value: '', label: '推荐' }, { value: '护理用品', label: '护理用品' },
  { value: '儿童专区', label: '儿童专区' }];

Page({
  data: {
    categories, category: '', query: '', search: '', balance: '', permitted: false, items: [] as CatalogProduct[],
    page: 0, total: 0, loading: false, error: '', revision: 0, visibility: 0,
  },
  onShow() {
    const permitted = memberState() === 'member';
    const visibility = this.data.visibility + 1;
    this.setData({ permitted, balance: '', items: [], page: 0, total: 0, loading: false, error: '', visibility,
      revision: this.data.revision + 1 });
    if (permitted) {
      void loadPoints().then((balance) => {
        if (visibility === this.data.visibility && this.data.permitted) {
          this.setData({ balance: balance.replace(/\B(?=(\d{3})+(?!\d))/g, ',') });
        }
      }, () => undefined);
      return this.load(1);
    }
  },
  onHide() { this.setData({ revision: this.data.revision + 1, visibility: this.data.visibility + 1 }); },
  async load(page: number) {
    if (!this.data.permitted || this.data.loading) return;
    const { revision, query, category } = this.data;
    this.setData({ loading: true, error: '' });
    try {
      const { items, total } = await loadCatalog(page, query, category);
      if (this.data.revision !== revision) return;
      const rows = items.map((row) => ({ ...row, cover_url: row.cover_url ? apiOrigin() + row.cover_url : null }));
      this.setData({ items: page === 1 ? rows : [...this.data.items, ...rows], page, total });
    } catch (error) {
      if (this.data.revision === revision) {
        this.setData({ error: errorMessage(error), permitted: memberState() === 'member' });
      }
    } finally {
      if (this.data.revision === revision) this.setData({ loading: false });
    }
  },
  refresh(query: string, category: string) {
    this.setData({ query, category, items: [], page: 0, total: 0, loading: false, revision: this.data.revision + 1 });
    return this.load(1);
  },
  searchInput(event: WechatMiniprogram.Input) { this.setData({ search: event.detail.value }); },
  submitSearch() { return this.refresh(this.data.search.trim(), this.data.category); },
  filter(event: WechatMiniprogram.TouchEvent) {
    const category = event.currentTarget.dataset.category as string;
    if (category !== this.data.category) return this.refresh(this.data.query, category);
  },
  retry() { return this.load(this.data.page + 1); },
  onReachBottom() { if (this.data.items.length < this.data.total) return this.retry(); },
  login() { wx.reLaunch({ url: entryRoute }); },
});
