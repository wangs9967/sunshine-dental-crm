import { Alert, Button, Card, Col, Descriptions, Form, Input, Row, Space, Spin, Statistic, Table, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { menu } from '../routes';
import { NavigationIcon } from '../components/NavigationIcon';
import type { Navigate } from '../App';
import type { AdminSession } from '../session';
import { useAdminRead } from '../useAdminRead';

type Dashboard = { members: number; pending_tasks: number; published_products: number; pending_orders: number; as_of: string };
type Audit = { id: string; request_id: string | null; outcome: string | null; created_at: string; actor_account_id: string | null; actor_role: string;
  module: string; action: string; target_type: string | null; target_id: string | null };
const businessTime = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'medium' });
const roleNames: Record<string, string> = { member: '会员', employee: '员工', manager: '店长', admin: '管理员' };
const labels = ['注册', '本人资料、积分、订单及商城', '资料修改', '会员兑换', '员工资料及来源码', '客户状态、跟进及家访', '客户转移',
  '回访任务', '创建任务', '核销', '全店查询', '员工查询', '员工管理', '积分管理', '商品管理', '库存管理', '只读配置', '角色与审计'];

export default function WorkspacePage({ path, session, onExpired, navigate }: {
  path: string; session: AdminSession; onExpired: () => void; navigate: Navigate;
}) {
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const url = path === '/audit-logs' ? path + '?page=' + page + '&' + query : path;
  const { data, error, expired, retry } = useAdminRead<Dashboard | { BUSINESS_TIMEZONE: string }
    | { permissions: string[]; role: string }[] | { items: Audit[]; total: number }>(session, url);
  useEffect(() => { if (expired) onExpired(); }, [expired, onExpired]);
  const state = error ? <Alert type="error" message={error} action={<Button onClick={retry}>重试</Button>} /> : <Spin />;
  if (path === '/audit-logs') {
    const result = data && 'items' in data ? data : undefined;
    return <Card>
      <Form layout="inline" onFinish={values => {
        const params = new URLSearchParams();
        for (const [key, value] of Object.entries(values)) {
          if (typeof value === 'string' && value.trim()) {
            params.set(key, ['from', 'to'].includes(key) ? value + (value.length === 16 ? ':00' : '') + '+08:00' : value.trim());
          }
        }
        setPage(1);
        setQuery(params.toString());
      }}>
        <Form.Item name="module" label="模块"><Input allowClear maxLength={40} /></Form.Item>
        <Form.Item name="action" label="动作"><Input allowClear maxLength={80} /></Form.Item>
        <Form.Item name="actor_account_id" label="操作账号"><Input allowClear placeholder="账号 UUID" /></Form.Item>
        <Form.Item name="from" label="开始（北京时间）"><Input type="datetime-local" /></Form.Item>
        <Form.Item name="to" label="截止前"><Input type="datetime-local" /></Form.Item>
        <Button htmlType="submit" type="primary">查询</Button>
      </Form>
      {result ? <Table<Audit> rowKey="id" dataSource={result.items} scroll={{ x: 1520 }}
        pagination={{ current: page, pageSize: 20, total: result.total, showSizeChanger: false, onChange: setPage }}
        columns={[
          { title: '时间', dataIndex: 'created_at', render: value => businessTime.format(new Date(value)) },
          { title: '角色', dataIndex: 'actor_role', render: value => roleNames[value] ?? value },
          { title: '操作账号', dataIndex: 'actor_account_id' }, { title: '模块', dataIndex: 'module' },
          { title: '动作', dataIndex: 'action' }, { title: '对象类型', dataIndex: 'target_type' },
          { title: '对象编号', dataIndex: 'target_id' },
          { title: '结果', dataIndex: 'outcome', render: value => value === 'success' ? '成功' : value ?? '—' },
          { title: '请求编号', dataIndex: 'request_id', render: value => value ?? '—' },
        ]} /> : state}
    </Card>;
  }
  if (!data) return state;
  if (Array.isArray(data)) return <Card title="固定角色权限（只读）">
    <Descriptions column={1} bordered items={data.map(row => ({
      key: row.role, label: roleNames[row.role], children: <Space wrap>{row.role === 'employee' && <span>客户及任务仅限本人负责范围</span>}{row.permissions.map(code =>
        <Tag key={code}>{code} {labels[Number(code.slice(1)) - 1]}</Tag>)}</Space>,
    }))} />
  </Card>;
  if ('BUSINESS_TIMEZONE' in data) return <Card title="业务时区（只读）">{data.BUSINESS_TIMEZONE}</Card>;
  if ('as_of' in data) {
    const shortcuts = menu.filter(({ path }) => path === '/members' || path === '/followups' || path === '/mall/orders');
    return (
      <>
        <div className="dashboard-heading">
          <strong>运营概况</strong>
          <span>统计时间 {businessTime.format(new Date(data.as_of))}</span>
          <Button onClick={retry}>刷新</Button>
        </div>
        <Row gutter={[16, 16]} className="dashboard-metrics">
          {([
            ['会员数', data.members, 'members'], ['待跟进任务', data.pending_tasks, 'followup'],
            ['上架商品', data.published_products, 'product'], ['待核销订单', data.pending_orders, 'orders'],
          ] as const).map(([title, value, icon]) => (
            <Col xs={12} lg={6} key={title}>
              <Card><Statistic title={title} value={value} /><span className="shortcut-icon"><NavigationIcon name={icon} /></span></Card>
            </Col>
          ))}
        </Row>
        <Card className="shortcut-card" title="常用入口">
          <div className="shortcut-grid">
            {shortcuts.map(({ path, title, icon }) => (
              <a key={path} className="shortcut" href={path} onClick={(event) => navigate(path, event)}>
                <span className="shortcut-icon"><NavigationIcon name={icon} /></span>
                <strong>{title}</strong><span aria-hidden="true" className="shortcut-arrow">›</span>
              </a>
            ))}
          </div>
        </Card>
      </>
    );
  }
  return null;
}
