import { Alert, Button, Card, Descriptions, Form, Input, Pagination, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { EmptyState, LoadingState } from '../components/page';
import type { AdminSession } from '../session';
import { useAdminRead } from '../useAdminRead';

type Order = {
  id: string; order_no: string; member_id: string; product_id: string; quantity: number;
  product_snapshot: { name: string; points_price: string; category: string | null };
  points_cost_total: string; status: 'pending' | 'verified'; created_at: string;
  verified_at: string | null; verified_by_account_id: string | null;
};
type Page = { items: Order[]; total: number };
type Props = { path: string; session: AdminSession; navigate: (path: string) => void; onExpired: () => void };
const base = '/mall/orders';
const labels = { all: '全部', pending: '待核销', verified: '已核销' };
type Tab = keyof typeof labels;
const date = (iso: string) => new Date(iso).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' });

function status(row: Order) {
  return <Tag color={row.status === 'pending' ? 'blue' : 'green'}>{labels[row.status]}</Tag>;
}

function Filters({ search }: { search: (value: string) => void }) {
  const [form] = Form.useForm();
  return <Form form={form} layout="inline" className="order-filters" onFinish={(values: Record<string, string>) => {
    const params = new URLSearchParams();
    for (const [name, value] of Object.entries(values)) {
      if (value?.trim()) params.set(name, name === 'from' || name === 'to' ? value + ':00+08:00' : value.trim());
    }
    search(params.toString());
  }}>
    <Form.Item name="order_no"><Input allowClear placeholder="订单号" aria-label="订单号" maxLength={40} /></Form.Item>
    <Form.Item name="member_id"><Input allowClear placeholder="会员 ID" aria-label="会员 ID" /></Form.Item>
    <Form.Item name="product_id"><Input allowClear placeholder="商品 ID" aria-label="商品 ID" /></Form.Item>
    <Form.Item name="from" label="下单时间（北京）"><Input type="datetime-local" aria-label="开始时间" /></Form.Item>
    <Form.Item name="to" label="至"><Input type="datetime-local" aria-label="结束时间（不含）" /></Form.Item>
    <Button type="primary" htmlType="submit">查询</Button>
    <Button onClick={() => { form.resetFields(); search(''); }}>重置</Button>
  </Form>;
}

function Detail({ row }: { row: Order }) {
  const item = row.product_snapshot;
  return <Card>
    <Descriptions title={item.name} column={1} bordered>
      <Descriptions.Item label="订单号">{row.order_no}</Descriptions.Item>
      <Descriptions.Item label="状态">{status(row)}</Descriptions.Item>
      <Descriptions.Item label="会员 ID">{row.member_id}</Descriptions.Item>
      <Descriptions.Item label="商品 ID">{row.product_id}</Descriptions.Item>
      <Descriptions.Item label="分类">{item.category || '—'}</Descriptions.Item>
      <Descriptions.Item label="兑换明细">{item.points_price} 积分 × {row.quantity} 件</Descriptions.Item>
      <Descriptions.Item label="消耗积分">{row.points_cost_total}</Descriptions.Item>
      <Descriptions.Item label="下单时间">{date(row.created_at)}</Descriptions.Item>
      {row.verified_at && <Descriptions.Item label="核销时间">{date(row.verified_at)}</Descriptions.Item>}
      {row.verified_by_account_id && <Descriptions.Item label="核销账号 ID">{row.verified_by_account_id}</Descriptions.Item>}
    </Descriptions>
  </Card>;
}

export default function OrdersPage({ path, session, navigate, onExpired }: Props) {
  const [filter, setFilter] = useState('');
  const [page, setPage] = useState(1);
  const [tab, setTab] = useState<Tab>('all');
  const id = path.slice(base.length + 1);
  function query(key: Tab) {
    if (id) return undefined;
    const params = new URLSearchParams(filter);
    if (key !== 'all') params.set('status', key);
    params.set('page', String(tab === key ? page : 1));
    params.set('page_size', tab === key ? '20' : '1');
    return '/exchange-orders?' + params;
  }
  const results = {
    all: useAdminRead<Page>(session, query('all')),
    pending: useAdminRead<Page>(session, query('pending')),
    verified: useAdminRead<Page>(session, query('verified')),
  };
  const detail = useAdminRead<Order>(session, id ? '/exchange-orders/' + encodeURIComponent(id) : undefined);
  const result = results[tab];
  const read = id ? detail : result;
  return <Space direction="vertical" size={16} style={{ width: '100%' }}>
    {id ? <Button onClick={() => navigate(base)}>返回订单列表</Button> : <>
      <Filters search={(value) => { setFilter(value); setPage(1); }} />
      <Space wrap size={16}>
        {(Object.keys(labels) as Tab[]).map((key) =>
          <button key={key} className="order-summary" aria-pressed={tab === key}
                  onClick={() => { setPage(1); setTab(key); }}>
            {labels[key]}<strong>{results[key].data?.total ?? '—'}</strong>
          </button>)}
      </Space>
    </>}
    {read.error ? <Alert showIcon type="error" message={read.error}
      action={<Button onClick={read.expired ? onExpired : read.retry}>{read.expired ? '重新登录' : '重试'}</Button>} />
      : !read.data ? <LoadingState />
      : detail.data ? <Detail row={detail.data} />
      : !result.data?.items.length ? <EmptyState description="暂无兑换订单" />
      : <>
        {result.data.items.map((row) => <Card key={row.id} size="small">
          <div className="order-result">
            <div><Typography.Text type="secondary">订单号</Typography.Text><div>{row.order_no}</div>{date(row.created_at)}</div>
            <div><Typography.Text type="secondary">会员 ID</Typography.Text><div>{row.member_id}</div></div>
            <span>{row.product_snapshot.name} × {row.quantity}</span>
            <strong className="product-price">{row.points_cost_total} 积分</strong>
            {status(row)}
            <Button type="link" onClick={() => navigate(base + '/' + row.id)}>查看</Button>
          </div>
        </Card>)}
        <Pagination current={page} total={result.data.total} onChange={setPage} pageSize={20} showSizeChanger={false} />
      </>}
  </Space>;
}
