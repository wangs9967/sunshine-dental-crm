管理后台使用 React、TypeScript、Vite 和 Ant Design 5。默认使用账号密码登录，已接入会员与员工管理、客户归属、跟进和人工回访，以及积分、商品和库存管理。兑换订单和核销管理仍为占位入口。安装、构建、类型检查和测试命令见[本地开发与验证](../docs/local-development.md#react-管理后台)。

## 演示后台

仅在 Vite 开发服务设置 `VITE_ADMIN_DEMO=true` 可启用店长或管理员演示身份。生产构建使用真实登录。部署静态包时将后台页面路径回退至 `index.html`，以支持刷新和直接打开页面。认证转发及日志要求见[部署说明](../docs/deployment.md#管理后台认证转发)。

基础导航与二级占位路径见[后台路由规范](../docs/navigation.md#管理后台)。共用组件包括 `PageHeader`、`PageContainer`、`SearchPanel`、`StatusTag`、`EmptyState`、`LoadingState`、`ErrorState`、`ConfirmDialog`。当前视觉以仓库记录的[视觉基线](../docs/ui-freeze.md)为参考，Figma 逐页对照待完成。

## 历史记录：2.3 依赖审计

以下为 2.3 阶段的检查结果。`npm audit --package-lock-only --omit=dev` 当时报告 0 项。全量审计涉及以下 5 个开发或测试依赖包。

| 包 | 审计相关风险与适用场景 |
|---|---|
| `vite` | 开发服务器资源访问、跨源脚本及 Windows 编辑器集成问题。风险与开发服务器可达性及编辑器集成功能相关。 |
| `esbuild` | 开发服务器响应可被第三方网页读取。本项目使用 Vite 构建静态产物，未单独启动 esbuild 服务。 |
| `@vitest/mocker` | 测试 mock 服务中的文件读取和代码注入风险，是否暴露取决于运行模式。本项目现有脚本使用单次 `vitest run`。 |
| `tinypool` | 工作线程运行参数相关的代码执行风险。与不可信测试配置、测试代码或可影响工作线程参数的输入有关。 |
| `vitest` | 自身及传递依赖涉及 mock 文件读取和工作线程风险。仅在受信任的代码和配置下运行测试。 |

该阶段使用绑定环回地址的生产构建预览验收。评估依赖升级时应重新检查当前锁文件。
