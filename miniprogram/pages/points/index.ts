import { entryRoute } from '../../config/navigation';
import { errorMessage, loadPointsRecords, loadPointsSummary, memberState } from '../../services/member-session';
import type { PointsDirection, PointsRecord, PointsSummary } from '../../services/member-session';

const sources: Record<string, string> = {
  consumption_credit: '消费积分', consumption_refund: '消费退款扣回',
  manual_adjustment: '人工积分调整', exchange: '商品兑换',
};

function formatPoints(value: string) {
  return value.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

function displayRecord(row: PointsRecord) {
  return {
    ...row,
    delta_points: formatPoints(row.delta_points),
    title: sources[row.source_type] ?? '积分变动',
    time: new Date(new Date(row.created_at).getTime() + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' '),
    gain: !row.delta_points.startsWith('-'),
  };
}

Page({
  data: {
    summary: null as PointsSummary | null,
    records: [] as ReturnType<typeof displayRecord>[],
    direction: '' as PointsDirection,
    page: 1, more: false, loading: false, error: '', permitted: false, generation: 0,
  },
  onShow() {
    const permitted = memberState() === 'member';
    this.setData({
      permitted, summary: null, records: [], page: 1, more: false, error: '', loading: false,
      generation: this.data.generation + 1,
    });
    if (permitted) return this.load(1);
  },
  onHide() {
    this.setData({ generation: this.data.generation + 1 });
  },
  async load(page: number) {
    if (this.data.loading || !this.data.permitted) return;
    const { generation } = this.data;
    this.setData({ loading: true, error: '' });
    try {
      const [summary, result] = await Promise.all([
        this.data.summary ?? loadPointsSummary(), loadPointsRecords(page, this.data.direction),
      ]);
      if (this.data.generation !== generation) return;
      if (memberState() !== 'member') {
        this.setData({ permitted: false, summary: null, records: [] });
        return;
      }
      const records = [...(page === 1 ? [] : this.data.records), ...result.items.map(displayRecord)];
      this.setData({
        summary: this.data.summary ?? {
          balance: formatPoints(summary.balance),
          total_earned: formatPoints(summary.total_earned),
          total_spent: formatPoints(summary.total_spent),
        },
        records, page, more: records.length < result.total,
      });
    } catch (error) {
      if (this.data.generation === generation) {
        this.setData({ error: errorMessage(error), permitted: memberState() === 'member' });
      }
    } finally {
      if (this.data.generation === generation) this.setData({ loading: false });
    }
  },
  changeDirection(event: WechatMiniprogram.TouchEvent) {
    const direction = event.currentTarget.dataset.direction as PointsDirection;
    if (this.data.loading || direction === this.data.direction) return;
    this.setData({ direction, records: [], page: 1, more: false });
    return this.load(1);
  },
  retry() { return this.load(this.data.more ? this.data.page + 1 : 1); },
  onReachBottom() {
    if (this.data.more) return this.load(this.data.page + 1);
  },
  back() {
    wx.navigateBack({ fail: () => wx.reLaunch({ url: '/pages/member/home' }) });
  },
  login() { wx.reLaunch({ url: entryRoute }); },
});
