import { Alert, Button, Card, Descriptions, Form, Input, Pagination, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { EmptyState, LoadingState } from '../components/page';
import { AdminRequestError, type AdminSession } from '../session';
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
  return <Tag color={row.status === 'pending' ? 'orange' : 'green'}>{labels[row.status]}</Tag>;
}

function Filters({ records, search }: { records: boolean; search: (value: string) => void }) {
  const [form] = Form.useForm();
  return <Form form={form} layout="inline" className="order-filters" onFinish={(values: Record<string, string>) => {
    const params = new URLSearchParams();
    for (const [name, value] of Object.entries(values)) {
      if (value?.trim()) params.set(name, name === 'from' || name === 'to' ? value + ':00+08:00' : value.trim());
    }
    search(params.toString());
  }}>
    {records ? <Form.Item name="verified_by_account_id"><Input allowClear placeholder="核销账号 ID" aria-label="核销账号 ID" /></Form.Item> : <>
    <Form.Item name="order_no"><Input allowClear placeholder="订单号" aria-label="订单号" maxLength={40} /></Form.Item>
    <Form.Item name="member_id"><Input allowClear placeholder="会员 ID" aria-label="会员 ID" /></Form.Item>
    <Form.Item name="product_id"><Input allowClear placeholder="商品 ID" aria-label="商品 ID" /></Form.Item>
    </>}
    <Form.Item name="from" label={records ? '核销时间（北京）' : '下单时间（北京）'}><Input type="datetime-local" aria-label="开始时间" /></Form.Item>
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

const recordsPath = '/mall/verifications';
const verifyPath = '/mall/verify';

function Verify({ session, navigate, onExpired, bound, refresh }: Pick<Props, 'session' | 'navigate' | 'onExpired'> & {
  bound?: string; refresh?: () => void;
}) {
  const [form] = Form.useForm();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string }>();
  async function submit({ token, order }: { token: string; order?: string }) {
    if (busy) return;
    form.resetFields(['token']);
    setBusy(true);
    setResult(undefined);
    try {
      const data = await session.verifyOrder(token.trim(), bound ?? order?.trim());
      form.resetFields();
      refresh?.();
      setResult({ ok: true, message: '核销成功 · ' + date(data.verified_at) });
    } catch (error) {
      let message = '核销结果未知，请先查看核销记录。';
      if (error instanceof AdminRequestError) {
        if (error.status === 401) return onExpired();
        if (error.status === 403) message = '当前身份没有核销权限。';
        if (error.status === 422) message = '请检查订单 ID 和凭证格式。';
        if (error.code === 'ORDER_ALREADY_VERIFIED') message = '订单已核销，请勿重复领取。';
        if (error.code === 'CREDENTIAL_INVALID') message = '凭证无效或与订单不匹配。';
        if (error.code === 'CREDENTIAL_EXPIRED') message = '凭证已过期，请会员刷新。';
      }
      setResult({ ok: false, message });
    } finally { setBusy(false); }
  }
  return <Card title="到店核销" extra={<Button onClick={() => navigate(recordsPath)}>核销记录</Button>}>
    <Form form={form} layout="vertical" autoComplete="off" onFinish={submit} disabled={busy} style={{ maxWidth: 480 }}>
      {!bound && <Form.Item name="order" label="订单 ID（可选）"><Input placeholder="留空时按凭证定位订单" /></Form.Item>}
      <Form.Item name="token" label="动态凭证" rules={[{ required: true, whitespace: true, message: '请扫描会员凭证' }]}>
        <Input type="password" autoComplete="off" placeholder="请使用扫码枪扫描会员出示的二维码" maxLength={128} />
      </Form.Item>
      <Form.Item><Button type="primary" htmlType="submit" loading={busy}>确认核销</Button></Form.Item>
    </Form>
    {result && <Alert showIcon type={result.ok ? 'success' : 'error'} message={result.message} />}
  </Card>;
}

export default function OrdersPage(props: Props) {
  return props.path === verifyPath ? <Verify {...props} /> : <Orders {...props} />;
}

function Orders({ path, session, navigate, onExpired }: Props) {
  const records = path === recordsPath;
  const [filter, setFilter] = useState('');
  const [page, setPage] = useState(1);
  const [tab, setTab] = useState<Tab>('all');
  const id = records ? undefined : path.slice(base.length + 1);
  function query(key: Tab) {
    if (id || (records && key !== 'all')) return undefined;
    const params = new URLSearchParams(filter);
    if (key !== 'all') params.set('status', key);
    params.set('page', String(tab === key ? page : 1));
    params.set('page_size', tab === key ? '20' : '1');
    return (records ? '/verifications?' : '/exchange-orders?') + params;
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
      <Filters records={records} search={(value) => { setFilter(value); setPage(1); }} />
      {!records && <Space wrap size={16}>
        {(Object.keys(labels) as Tab[]).map((key) =>
          <button key={key} className="order-summary" data-status={key} aria-pressed={tab === key}
                  onClick={() => { setPage(1); setTab(key); }}>
            {labels[key]}<strong>{results[key].data?.total ?? '—'}</strong>
          </button>)}
      </Space>}
    </>}
    {read.error ? <Alert showIcon type="error" message={read.error}
      action={<Button onClick={read.expired ? onExpired : read.retry}>{read.expired ? '重新登录' : '重试'}</Button>} />
      : !read.data ? <LoadingState />
      : detail.data ? <>
        <Detail row={detail.data} />
        {detail.data.status === 'pending' && <Verify session={session} navigate={navigate} onExpired={onExpired}
          bound={detail.data.id} refresh={detail.retry} />}
      </>
      : !result.data?.items.length ? <EmptyState description={records ? '暂无核销记录' : '暂无兑换订单'} />
      : <>
        {result.data.items.map((row) => <Card key={row.id} size="small">
          <div className="order-result">
            <div><Typography.Text type="secondary">订单号</Typography.Text><div>{row.order_no}</div>{date(row.created_at)}</div>
            <div><Typography.Text type="secondary">会员 ID</Typography.Text><div>{row.member_id}</div></div>
            <span>{row.product_snapshot.name} × {row.quantity}</span>
            <strong className="product-price">{row.points_cost_total} 积分</strong>
            {records && row.verified_at ? <div>核销时间 {date(row.verified_at)}<div>核销账号 {row.verified_by_account_id}</div></div> : status(row)}
            <Button type="link" onClick={() => navigate(base + '/' + row.id)}>查看</Button>
          </div>
        </Card>)}
        <Pagination current={page} total={result.data.total} onChange={setPage} pageSize={20} showSizeChanger={false} />
      </>}
  </Space>;
}
