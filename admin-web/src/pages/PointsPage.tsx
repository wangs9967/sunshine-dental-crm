import { Alert, Button, Card, Input, Pagination, Select, Space, Typography } from 'antd';
import { useRef, useState } from 'react';
import { ConfirmDialog, EmptyState, LoadingState } from '../components/page';
import { AdminRequestError } from '../session';
import type { AdminSession } from '../session';
import { useAdminRead } from '../useAdminRead';

type Page<T> = { items: T[]; total: number };
type MemberLabel = { member_id: string; member_name: string; member_no: string };
type PointsAccount = MemberLabel & { balance: string; total_earned: string; total_spent: string };
type PointsRecord = MemberLabel & {
  id: string; delta_points: string; source_type: string; balance_after: string;
  reason?: string; operator_account_id?: string; created_at: string;
};
type ConsumptionEvent = {
  id: string; member_id: string; event_type: 'credit' | 'refund'; amount_cents: number;
  delta_points: string; consumption_reference?: string; refund_reference?: string;
  original_credit_id?: string; created_at: string;
};
type DirectoryMember = { id: string; name: string; member_no: string };
const sources: Record<string, string> = {
  consumption_credit: '消费积分', consumption_refund: '消费退款扣回',
  manual_adjustment: '人工积分调整', exchange: '商品兑换',
};
export function pointsActor(row: { source_type: string; operator_account_id?: string | null }) {
  if (row.source_type === 'exchange') return '会员';
  return row.operator_account_id ? '管理员' : '系统';
}

const formatDate = new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Shanghai',
});
const formatPoints = (value: string) => new Intl.NumberFormat('zh-CN').format(BigInt(value));

function MemberSelect({ session, value, disabled, onChange }: {
  session: AdminSession; disabled?: boolean; value?: string; onChange: (value?: string) => void;
}) {
  const [search, setSearch] = useState('');
  const results = useAdminRead<Page<DirectoryMember>>(session, '/members?' + new URLSearchParams({ q: search }));
  const [selected, setSelected] = useState<{ value: string; label: string }>();
  const options = results.data?.items.map((member) => ({
    value: member.id, label: `${member.name} / ${member.member_no}`,
  })) ?? [];
  if (selected && !options.some((option) => option.value === selected.value)) options.unshift(selected);
  return <Select
    disabled={disabled} aria-label="选择会员" placeholder="搜索会员姓名 / 编号" style={{ width: 'min(320px, 100%)' }}
    showSearch allowClear filterOption={false} onSearch={(query) => setSearch(query.trim().slice(0, 80))}
    loading={!results.data && !results.error} value={value} options={options}
    notFoundContent={results.error ?? '暂无会员'}
    onChange={(id: string | undefined) => {
      setSelected(options.find((option) => option.value === id));
      onChange(id);
    }}
  />;
}

export function consumptionError(error: unknown) {
  if (error instanceof RangeError) return error.message;
  if (!(error instanceof AdminRequestError) || error.status >= 500 || error.status === 408) {
    return '结果尚未确认，请按原内容重试，不要更换凭据号。';
  }
  if (error.status === 403) return '仅管理员可办理消费入账和退款扣回。';
  if (error.status === 404) return '会员或原入账记录不存在，请刷新后核对。';
  if (error.status === 422) return '请核对凭据号、金额和所选记录。';
  switch (error.code) {
    case 'POINTS_INSUFFICIENT': return '余额不足，积分扣回失败，请人工协调。门诊实际退款照常办理。';
    case 'REFUND_AMOUNT_EXCEEDED': return '累计退款金额超过原实付金额，请核对历史退款。';
    case 'BUSINESS_REFERENCE_CONFLICT': return '该凭据号已用于不同的业务内容，请核对原记录。';
    case 'IDEMPOTENCY_CONFLICT': return '请求与原提交内容不一致，请核对已记账事件。';
    case 'POINTS_ACCOUNT_INCONSISTENT': return '积分账户或退款记录不一致，请人工核对。';
    case 'POINTS_LIMIT_EXCEEDED': return '累计积分超出可存储范围。';
    default: return '提交未完成，请核对消费退款事件后再试。';
  }
}

function ConsumptionDialog({ session, credit, initialMember, onClose, onSaved, onExpired }: {
  session: AdminSession; credit?: ConsumptionEvent; initialMember?: string;
  onClose: () => void; onSaved: () => void; onExpired: () => void;
}) {
  const [memberId, setMemberId] = useState(initialMember);
  const [reference, setReference] = useState('');
  const [cents, setCents] = useState('');
  const [busy, setBusy] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [error, setError] = useState('');
  const sending = useRef(false);
  const locked = busy || uncertain;
  const label = credit ? '退款' : '消费';

  async function submit() {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    setError('');
    try {
      const target = credit ? { creditId: credit.id } : { memberId: memberId ?? '' };
      await session.postConsumption({ ...target, reference, cents });
      onSaved();
    } catch (cause) {
      if (cause instanceof AdminRequestError && cause.status === 401) return onExpired();
      setUncertain(!(cause instanceof RangeError) && (!(cause instanceof AdminRequestError)
        || cause.status >= 500 || cause.status === 408));
      setError(consumptionError(cause));
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  return <ConfirmDialog title={credit ? '退款扣回' : '消费入账'} loading={busy} open
    onCancel={() => { if (!sending.current) onClose(); }} onConfirm={() => void submit()}>
    <Space direction="vertical" style={{ width: '100%', overflowWrap: 'anywhere' }}>
      {credit ? <div>原消费凭据号 {credit.consumption_reference}<br />
        原实付 {credit.amount_cents} 分 · 会员 {credit.member_id}</div>
        : <MemberSelect session={session} value={memberId} disabled={locked} onChange={setMemberId} />}
      <label>{label}凭据号<Input.TextArea rows={2} disabled={locked} value={reference}
        onChange={e => setReference(e.target.value)} /></label>
      <label>{credit ? '本次退款金额（分）' : '实际支付金额（分）'}
        <Input inputMode="numeric" disabled={locked} value={cents} placeholder="1 元 = 100 分"
          onChange={e => setCents(e.target.value)} /></label>
      {credit && <Typography.Text type="secondary">仅扣回对应积分，门诊实际退款另行办理。</Typography.Text>}
      {error && <Alert type="error" showIcon message={error} />}
    </Space>
  </ConfirmDialog>;
}

export default function PointsPage({ session, records, onExpired }: {
  session: AdminSession; records: boolean; onExpired: () => void;
}) {
  const [member, setMember] = useState<string>();
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [entry, setEntry] = useState<{ credit?: ConsumptionEvent }>();
  const [eventMode, setEventMode] = useState(false);
  const params = new URLSearchParams({ page: String(page) });
  if (member) params.set('member_id', member);
  const result = useAdminRead<Page<PointsAccount | PointsRecord>>(
    session, eventMode ? undefined : `/points/${records ? 'records' : 'accounts'}?${params}`, revision,
  );
  const events = useAdminRead<Page<ConsumptionEvent>>(
    session, eventMode ? `/points/consumption-credits?${params}` : undefined, revision,
  );
  const [open, setOpen] = useState(false);
  const [adjustMember, setAdjustMember] = useState<string>();
  const [delta, setDelta] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const inFlight = useRef(false);

  async function submitAdjustment() {
    const points = delta.trim();
    if (inFlight.current) return;
    if (!adjustMember) { setError('请选择会员。'); return; }
    if (!/^-?[0-9]{1,19}$/.test(points) || BigInt(points) === 0n || !reason.trim()) {
      setError('请输入非零整数积分和调整原因。');
      return;
    }
    const payload = { member_id: adjustMember, delta_points: BigInt(points).toString(), reason: reason.trim() };
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      await session.adjustPoints(payload);
      setOpen(false);
      setNotice('积分调整已入账。');
      setRevision((current) => current + 1);
    } catch (cause) {
      if (cause instanceof AdminRequestError) {
        if (cause.status === 401) onExpired();
        else if (cause.code === 'POINTS_INSUFFICIENT') setError('积分余额不足，无法完成扣减。');
        else if (cause.code === 'POINTS_ACCOUNT_INCONSISTENT') setError('积分账户需核对后再调整。');
        else if (cause.code === 'POINTS_LIMIT_EXCEEDED') setError('累计积分超出可存储范围。');
        else if (cause.status === 422) setError('积分或调整原因格式无效。');
        else setError(cause.status === 403 ? '当前身份无权调整积分。' : '调整失败，请重试。');
      } else setError('调整结果暂不可用，请用原内容重试。');
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  return <Space direction="vertical" size={20} style={{ width: '100%' }}>
    <Typography.Text type="secondary">查看积分账户、流水与人工调整记录</Typography.Text>
    <div className="points-toolbar">
      <MemberSelect session={session} value={member} onChange={(id) => { setMember(id); setPage(1); }} />
      {records && <Button onClick={() => { setEventMode((show) => !show); setPage(1); }}>
        {eventMode ? '查看积分流水' : '查看消费退款事件'}
      </Button>}
      {session.role === 'admin' && <Button onClick={() => { setNotice(''); setEntry({}); }}>消费入账</Button>}
      {session.role === 'admin' && <Button type="primary" onClick={() => {
        setAdjustMember(member); setDelta(''); setReason(''); setError(''); setNotice(''); setOpen(true);
      }}>＋ 人工调整积分</Button>}
    </div>
    {notice && <Alert type="success" showIcon message={notice} />}
    {eventMode ? (events.error ? <Alert type="error" showIcon message={events.error} action={<Button
      onClick={events.expired ? onExpired : events.retry}>{events.expired ? '重新登录' : '重试'}</Button>} />
      : !events.data ? <LoadingState />
      : !events.data.items.length ? <EmptyState description="暂无消费退款事件" />
      : <Space direction="vertical" size={12} style={{ width: '100%' }}>
        {events.data.items.map((row) => <Card key={row.id} size="small">
          <div className="points-ledger-row">
            <span>{row.event_type === 'credit' ? '消费积分' : '消费退款扣回'}</span>
            <span>{row.consumption_reference ?? row.refund_reference}</span>
            <span>金额 {row.amount_cents} 分</span>
            <span>积分 {formatPoints(row.delta_points)}</span>
            <Typography.Text type="secondary">{formatDate.format(new Date(row.created_at))}</Typography.Text>
            <Typography.Text type="secondary">会员 {row.member_id}</Typography.Text>
            {session.role === 'admin' && row.event_type === 'credit' &&
              <Button onClick={() => { setNotice(''); setEntry({ credit: row }); }}>退款扣回</Button>}
          </div>
        </Card>)}
        <Pagination current={page} pageSize={20} total={events.data.total} onChange={setPage} showSizeChanger={false} />
      </Space>) : result.error ? <Alert type="error" showIcon message={result.error} action={<Button
      onClick={result.expired ? onExpired : result.retry}>{result.expired ? '重新登录' : '重试'}</Button>} />
      : !result.data ? <LoadingState />
      : !result.data.items.length ? <EmptyState description={records ? '暂无积分流水' : '暂无积分账户'} />
      : <Space direction="vertical" size={12} style={{ width: '100%' }}>
        {result.data.items.map((row) => <Card key={'id' in row ? row.id : row.member_id} size="small">
          <div className="points-ledger-row">
            <div><strong>{row.member_name}</strong><div><Typography.Text type="secondary">{row.member_no}</Typography.Text></div></div>
            {'delta_points' in row ? <>
              <Typography.Text strong style={{ color: row.delta_points.startsWith('-') ? '#e56b6f' : '#27a783' }}>
                {row.delta_points.startsWith('-') ? '' : '+'}{formatPoints(row.delta_points)}
              </Typography.Text>
              <span>{sources[row.source_type] ?? '积分变动'}{row.reason && <div>{row.reason}</div>}</span>
              <span>余额 {formatPoints(row.balance_after)}</span>
              <span>{pointsActor(row)}</span>
              <Typography.Text type="secondary">{formatDate.format(new Date(row.created_at))}</Typography.Text>
            </> : <>
              <span>余额 {formatPoints(row.balance)}</span>
              <span>累计获得 {formatPoints(row.total_earned)}</span>
              <span>累计使用 {formatPoints(row.total_spent)}</span>
            </>}
          </div>
        </Card>)}
        <Pagination current={page} pageSize={20} total={result.data.total} onChange={setPage} showSizeChanger={false} />
      </Space>}
    {session.role === 'admin' && entry && <ConsumptionDialog session={session} credit={entry.credit}
      initialMember={member} onExpired={onExpired} onClose={() => setEntry(undefined)}
      onSaved={() => {
        setNotice(entry.credit ? '退款扣回事件已确认，请核对积分流水。' : '消费入账事件已确认，请核对积分流水。');
        setEntry(undefined);
        setPage(1);
        setRevision(current => current + 1);
      }} />}
    <ConfirmDialog title="人工调整积分" open={open} loading={busy}
                   onCancel={() => { if (!busy) setOpen(false); }} onConfirm={() => void submitAdjustment()}>
      <Space direction="vertical" style={{ width: '100%' }}>
        <MemberSelect session={session} value={adjustMember} onChange={setAdjustMember} />
        <Input aria-label="积分变动" value={delta} onChange={(event) => setDelta(event.target.value)}
               placeholder="输入积分变动，负数表示扣减" disabled={busy} />
        <Input.TextArea aria-label="调整原因" value={reason} onChange={(event) => setReason(event.target.value)}
                        placeholder="填写调整原因" disabled={busy} />
        {error && <Alert type="error" showIcon message={error} />}
      </Space>
    </ConfirmDialog>
  </Space>;
}
