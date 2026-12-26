import { Alert, Button, Card, Descriptions, Form, Image, Input, Pagination, Space, Tag, Typography } from 'antd';
import { useRef, useState } from 'react';
import { EmptyState, LoadingState } from '../components/page';
import { AdminRequestError } from '../session';
import type { AdminSession } from '../session';
import { useAdminRead } from '../useAdminRead';

type Status = 'draft' | 'published' | 'off_shelf';
type Product = {
  id: string; name: string; category: string | null; description: string | null; points_price: string;
  stock: number; per_user_monthly_limit: number | null; status: Status; sort_order: number; version: number;
  cover_url: string | null; image_urls: string[]; cover_image_key: string | null; image_keys: string[];
};
type Record = {
  id: string; change_type: 'initial' | 'adjustment' | 'exchange'; quantity_delta: number;
  stock_before: number; stock_after: number; created_at: string; reason: string | null;
};
type Page<T> = { items: T[]; total: number };
type Props = { session: AdminSession; navigate: (path: string) => void; onExpired: () => void };
type Editor = {
  name: string; category?: string; description?: string; points_price: string;
  sort_order: string; limit?: string;
};
const base = '/mall/products';
const statuses: { [K in Status]: string } = { draft: '下架（草稿）', published: '上架', off_shelf: '下架' };
const categories = ['护理用品', '儿童专区'];
const points = (value: string) => new Intl.NumberFormat('zh-CN').format(BigInt(value));
const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Shanghai' });

function WriteMessage(error: unknown, onExpired: () => void): string {
  if (error instanceof AdminRequestError) {
    if (error.status === 401) onExpired();
    if (error.code === 'VERSION_CONFLICT') return '商品已被编辑，请刷新后核对再提交。';
    if (error.code === 'STOCK_INSUFFICIENT') return '库存不足，无法扣减。';
    if (error.code === 'STOCK_LIMIT_EXCEEDED') return '库存超出可存储范围。';
    if (error.code === 'INVALID_IMAGE') return '图片无效，请重新上传 JPEG、PNG 或 WebP。';
    if (error.code === 'IMAGE_STORAGE_UNAVAILABLE') return '商品图片存储暂不可用。';
    if (error.status === 422) return '请检查输入的格式和范围。';
    if (error.status === 403) return '当前身份无权执行此操作。';
  }
  return '操作未确认，请核对后重试。';
}

function ProductList({ session, navigate, onExpired }: Props) {
  const [q, setQ] = useState('');
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const query = new URLSearchParams({ q, page: String(page) });
  const result = useAdminRead<Page<Product>>(session, '/products?' + query, revision);
  const total = useAdminRead<Page<Product>>(session, q ? '/products?page_size=1' : undefined, revision);
  const published = useAdminRead<Page<Product>>(session, '/products?status=published&page_size=1', revision);
  const admin = session.role === 'admin';

  async function publish(row: Product) {
    if (busy) return;
    setError('');
    setBusy(row.id);
    try {
      await session.saveProduct(row.id, {
        expected_version: row.version, status: row.status === 'published' ? 'off_shelf' : 'published',
      });
      setRevision((current) => current + 1);
    } catch (cause) {
      setError(WriteMessage(cause, onExpired));
    } finally {
      setBusy('');
    }
  }

  return <Space direction="vertical" size={16} style={{ width: '100%' }}>
    <Typography.Text type="secondary">管理积分商品、库存、上下架与兑换规则</Typography.Text>
    <div className="points-toolbar">
      <Input.Search style={{ width: 320 }} aria-label="搜索商品名称" placeholder="搜索商品名称"
                    maxLength={80} allowClear onSearch={(value) => { setQ(value.trim()); setPage(1); }} />
      {admin && <Button type="primary" onClick={() => navigate(base + '/new')}>＋ 新增商品</Button>}
    </div>
    <Space wrap size={16}>
      <Card size="small" className="product-summary">
        <Typography.Text type="secondary">商品总数</Typography.Text>
        <strong>{(q ? total.data?.total : result.data?.total) ?? '—'}</strong>
      </Card>
      <Card size="small" className="product-summary">
        <Typography.Text type="secondary">上架商品</Typography.Text>
        <strong>{published.data?.total ?? '—'}</strong>
      </Card>
    </Space>
    {error && <Alert type="error" showIcon message={error} action={<Button onClick={() => {
      setError(''); result.retry();
    }}>刷新</Button>} />}
    {result.error ? <Alert type="error" showIcon message={result.error}
      action={<Button onClick={result.expired ? onExpired : result.retry}>{result.expired ? '重新登录' : '重试'}</Button>} />
      : !result.data ? <LoadingState />
      : !result.data.items.length ? <EmptyState description="暂无商品" />
      : <>
        {result.data.items.map((row, index) => <Card key={row.id} size="small">
          <div className="product-list-row">
            <Space>
              {row.cover_url ? <Image src={row.cover_url} alt={row.name} width={48} height={48}
                                     preview={false} className="product-thumb" /> :
                <span className={index % 2 ? 'product-thumb alternate' : 'product-thumb'} />}
              <Button type="link" className="product-name" onClick={() => navigate(base + '/' + row.id)}>{row.name}</Button>
            </Space>
            <span className="product-price">{points(row.points_price)} 积分</span>
            <span>库存 {row.stock}</span>
            <div><Tag color={row.status === 'published' ? 'green' : 'default'}>{statuses[row.status]}</Tag></div>
            {admin && <Space wrap>
              <Button type="link" onClick={() => navigate(base + '/' + row.id + '/edit')}>编辑</Button>
              <Button type="link" onClick={() => navigate(base + '/' + row.id + '/stock')}>库存调整</Button>
              <Button type="link" loading={busy === row.id} onClick={() => void publish(row)}>
                {row.status === 'published' ? '下架' : '上架'}
              </Button>
            </Space>}
          </div>
        </Card>)}
        <Pagination current={page} pageSize={20} total={result.data.total} onChange={setPage} showSizeChanger={false} />
      </>}
  </Space>;
}

function ProductEditor({ product, session, navigate, onExpired, refresh }: Props & {
  product?: Product; refresh: () => void;
}) {
  const [cover, setCover] = useState(product?.cover_image_key && product.cover_url
    ? { object_key: product.cover_image_key, url: product.cover_url } : null);
  const [gallery, setGallery] = useState(product?.image_keys.map((object_key, index) => ({
    object_key, url: product.image_urls[index],
  })) ?? []);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);

  async function upload(files: FileList, coverImage: boolean) {
    if (inFlight.current) return;
    inFlight.current = true;
    setError('');
    setBusy(true);
    try {
      for (const file of Array.from(files)) {
        const result = await session.uploadProductImage(file);
        if (coverImage) setCover(result);
        else setGallery((images) => [...images, result]);
      }
    } catch (cause) {
      setError(WriteMessage(cause, onExpired));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  async function save(values: Editor) {
    if (inFlight.current) return;
    inFlight.current = true;
    setError('');
    setConflict(false);
    setBusy(true);
    try {
      const saved = await session.saveProduct<Product>(product?.id, {
        ...(product && { expected_version: product.version }),
        name: values.name.trim(), category: values.category?.trim() || null, description: values.description?.trim() || null,
        points_price: values.points_price.trim(), sort_order: Number(values.sort_order),
        per_user_monthly_limit: values.limit?.trim() ? Number(values.limit) : null,
        cover_image_key: cover?.object_key ?? null, image_keys: gallery.map((image) => image.object_key),
      });
      navigate(base + '/' + saved.id);
    } catch (cause) {
      setConflict(cause instanceof AdminRequestError && cause.code === 'VERSION_CONFLICT');
      setError(WriteMessage(cause, onExpired));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  return <Card style={{ maxWidth: 800 }}>
    {error && <Alert type="error" showIcon message={error}
      action={conflict && <Button onClick={refresh}>刷新并查看最新商品</Button>} />}
    <Form<Editor> disabled={busy} layout="vertical" onFinish={(values) => void save(values)} initialValues={{
      name: product?.name ?? '', category: product?.category ?? '', description: product?.description ?? '',
      points_price: product?.points_price ?? '', sort_order: String(product?.sort_order ?? 0),
      limit: product?.per_user_monthly_limit?.toString() ?? '',
    }}>
      <Form.Item name="name" label="商品名称" rules={[{ required: true, whitespace: true }]}><Input maxLength={120} /></Form.Item>
      <Form.Item name="category" label="商品分类">
        <Input maxLength={40} list="product-categories" />
      </Form.Item>
      <datalist id="product-categories">{categories.map((name) => <option key={name} value={name} />)}</datalist>
      <Form.Item name="description" label="商品说明"><Input.TextArea rows={4} /></Form.Item>
      <Form.Item name="points_price" label="积分价格" rules={[{ required: true, pattern: /^[1-9][0-9]{0,18}$/ }]}>
        <Input inputMode="numeric" maxLength={19} />
      </Form.Item>
      <Form.Item name="limit" label="每位会员每月限兑" rules={[{ pattern: /^[1-9][0-9]{0,9}$/ }]}>
        <Input inputMode="numeric" placeholder="留空表示不限量" maxLength={10} />
      </Form.Item>
      <Form.Item name="sort_order" label="排序" rules={[{ required: true, pattern: /^-?[0-9]{1,10}$/ }]}>
        <Input inputMode="numeric" maxLength={11} />
      </Form.Item>
      <Form.Item label="封面">
        <Space wrap>{cover && <>
          <Image width={80} src={cover.url} alt="商品封面" />
          <Button onClick={() => setCover(null)}>移除封面</Button>
        </>}
        <input aria-label="上传封面" type="file" disabled={busy} accept="image/jpeg,image/png,image/webp" onChange={(e) => {
          if (e.target.files?.length) void upload(e.target.files, true);
          e.target.value = '';
        }} /></Space>
      </Form.Item>
      <Form.Item label="商品图片">
        <Space wrap>{gallery.map((image, index) => <Space key={image.object_key}>
          <Image width={80} src={image.url} alt="商品图片" />
          <Button onClick={() => setGallery((images) => images.filter((_, i) => i !== index))}>移除</Button>
        </Space>)}
        <input aria-label="上传商品图片" type="file" disabled={busy} multiple accept="image/jpeg,image/png,image/webp" onChange={(e) => {
          if (e.target.files?.length) void upload(e.target.files, false);
          e.target.value = '';
        }} /></Space>
      </Form.Item>
      <Space><Button type="primary" htmlType="submit" loading={busy}>保存</Button>
        <Button onClick={() => navigate(product ? base + '/' + product.id : base)}>取消</Button></Space>
    </Form>
  </Card>;
}

function ProductDetails({ product, session, navigate, onExpired, adjust }: Props & { product: Product; adjust: boolean }) {
  const [page, setPage] = useState(1);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const location = '/' + product.id;
  const records = useAdminRead<Page<Record>>(session, adjust ? undefined : `/products${location}/stock-records?page=${page}`);
  async function save({ delta, reason }: { delta: string; reason: string }) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      await session.adjustStock(product.id, Number(delta), reason.trim());
      navigate(base + location);
    } catch (cause) {
      setError(WriteMessage(cause, onExpired));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  return <Space direction="vertical" size={16} style={{ width: '100%' }}>
    <Card title={product.name} extra={session.role === 'admin' && !adjust && <Space>
      <Button onClick={() => navigate(base + location + '/edit')}>编辑商品</Button>
      <Button type="primary" onClick={() => navigate(base + location + '/stock')}>库存调整</Button>
    </Space>}>
      <Descriptions column={{ xs: 1, sm: 2 }} items={[
        { key: 'category', label: '分类', children: product.category ?? '未分类' },
        { key: 'status', label: '状态', children: statuses[product.status] },
        { key: 'price', label: '积分价格', children: points(product.points_price) },
        { key: 'stock', label: '当前库存', children: product.stock },
        { key: 'limit', label: '每月限兑', children: product.per_user_monthly_limit ?? '不限量' },
        { key: 'description', label: '商品说明', children: product.description ?? '—' },
      ]} />
      <Space wrap>{[...new Set([product.cover_url, ...product.image_urls])].map((url) => url &&
        <Image key={url} src={url} width={100} alt={product.name} />)}</Space>
    </Card>
    {adjust ? <Card>
      {error && <Alert type="error" showIcon message={error} />}
      <Form layout="vertical" disabled={busy} onFinish={(values: { delta: string; reason: string }) => void save(values)}>
        <Form.Item name="delta" label="库存变动" rules={[{ required: true, pattern: /^-?[1-9][0-9]{0,9}$/ }]}>
          <Input inputMode="numeric" placeholder="负数表示扣减" />
        </Form.Item>
        <Form.Item name="reason" label="调整原因" rules={[{ required: true, whitespace: true }]}><Input.TextArea /></Form.Item>
        <Space><Button type="primary" htmlType="submit" loading={busy}>确认调整</Button>
          <Button onClick={() => navigate(base + location)}>取消</Button></Space>
      </Form>
    </Card> : <Card title="库存流水">
      {records.error ? <Alert type="error" showIcon message={records.error}
        action={<Button onClick={records.expired ? onExpired : records.retry}>重试</Button>} />
        : !records.data ? <LoadingState />
        : !records.data.items.length ? <EmptyState description="暂无库存流水" />
        : <Space direction="vertical" size={12} style={{ width: '100%' }}>
          {records.data.items.map((record) => <Card key={record.id} size="small">
            <Space wrap>
              <strong>{record.quantity_delta > 0 ? '+' : ''}{record.quantity_delta}</strong>
              <span>{record.stock_before} → {record.stock_after}</span>
              <span>{{ initial: '初始入库', adjustment: '人工调整', exchange: '兑换扣减' }[record.change_type]}</span>
              {record.reason && <span>{record.reason}</span>}
              <Typography.Text type="secondary">{date.format(new Date(record.created_at))}</Typography.Text>
            </Space>
          </Card>)}
          <Pagination current={page} pageSize={20} total={records.data.total} onChange={setPage} showSizeChanger={false} />
        </Space>}
    </Card>}
  </Space>;
}

export default function ProductsPage({ path, ...props }: Props & { path: string }) {
  const parts = path.split('/');
  const id = parts[3];
  const edit = parts[4] === 'edit';
  const adjust = parts[4] === 'stock';
  const admin = props.session.role === 'admin';
  const detail = useAdminRead<Product>(props.session, id && id !== 'new' ? '/products/' + encodeURIComponent(id) : undefined);
  if (!id) return <ProductList {...props} />;
  if ((id === 'new' || edit || adjust) && !admin) return <Alert type="warning" message="当前身份仅可查询商品和库存。" />;
  if (id === 'new') return <ProductEditor {...props} refresh={detail.retry} />;
  if (detail.error) return <Alert type="error" message={detail.error}
    action={<Button onClick={detail.expired ? props.onExpired : detail.retry}>重试</Button>} />;
  if (!detail.data) return <LoadingState />;
  if (edit) return <ProductEditor key={detail.data.version} {...props} product={detail.data} refresh={detail.retry} />;
  return <ProductDetails {...props} product={detail.data} adjust={adjust} />;
}
