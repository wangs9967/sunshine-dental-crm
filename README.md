# Sunshine Dental CRM V1.0

阳光口腔单门店会员运营管理系统。

## 当前状态

已接入会员微信登录、注册、本人资料与积分余额查询，普通员工开通、微信绑定与登录，客户查询、归属转移、跟进、家访和人工回访任务。管理后台已接入账号密码登录及相关运营页面。

已接入积分流水、积分入账、商品与库存管理及会员商城浏览。会员可兑换商品并查看本人订单，待核销订单支持出示和刷新动态凭证。在职员工可通过工作台扫码核销，店长和管理员可在后台核销并查询全店订单和核销记录。

## 范围

- V1.0 只服务阳光口腔单门店。
- 会员与员工共用一个微信原生小程序，管理后台为独立 Web。
- 不开发预约挂号及预约管理，不接入支付，不保存临床病历、诊断、影像或治疗方案。

## 开发文档

从 [AGENTS.md](AGENTS.md) 查看工程原则、产品边界和技术栈约束，再按改动范围查阅对应文档。

- 业务范围与规则见 [业务规则](docs/business-rules.md)，数据范围与操作授权见 [权限矩阵](docs/permissions.md)。
- 服务端接口见 [API 契约](docs/api-spec.md)，兑换流程与事务见 [兑换详细设计](docs/exchange-detailed-design.md)。
- 数据结构与升级步骤见 [数据库设计](docs/database-schema.md)和 [Alembic 迁移说明](docs/database-migrations.md)。
- 启动、测试和构建见 [本地开发与验证](docs/local-development.md)，部署要求见 [部署说明](docs/deployment.md)。
- 页面与验收见 [三端导航](docs/navigation.md)、[视觉基线与 Figma 入口](docs/ui-freeze.md)和 [测试用例](docs/test-cases.md)。

早期项目材料见 [V1.0 历史交接包](docs/project-handoff/v1.0/README_先看.md)。
