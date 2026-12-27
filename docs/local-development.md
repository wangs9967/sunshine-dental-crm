# 本地开发与验证

从仓库根目录开始。以下命令使用 PowerShell。准备 Docker Compose v2、Python 3.12、uv、Node.js 22 和微信开发者工具。

## PostgreSQL 16 和 Redis 7

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose --env-file .env -f deploy/docker-compose.dev.yml config --quiet
docker compose --env-file .env -f deploy/docker-compose.dev.yml up -d --wait
docker compose --env-file .env -f deploy/docker-compose.dev.yml ps
```

Compose 和后端共用根目录 `.env` 中的 `POSTGRES_DB`、`POSTGRES_USER` 和 `POSTGRES_PASSWORD`。后端用这组值和 `POSTGRES_HOST`、`POSTGRES_PORT` 组装 PostgreSQL 连接。Redis 使用 `REDIS_HOST`、`REDIS_PORT` 和 `REDIS_DB`。默认数据库和缓存端口仅绑定 `127.0.0.1`。端口冲突时在 `.env` 修改对应端口即可。示例密码只用于本地环境。PostgreSQL 容器的库名和账号在数据卷首次初始化时生效。

## FastAPI

```powershell
Set-Location backend
uv sync --locked --python 3.12 --extra dev
uv run --locked --extra dev python -m app.check_dependencies
uv run --locked --extra dev pytest
uv run --locked --extra dev mypy
uv build --out-dir dist
uv run --locked uvicorn app.main:app --reload --host 127.0.0.1 --port 18081
```

`uv sync` 在 `backend/.venv` 安装锁定依赖。连接检查通过实际 SQL 查询和 Redis `PING` 验证依赖服务。另开终端访问 `http://127.0.0.1:18081/health`，预期返回 `{"status":"ok"}`。该端点验证 FastAPI 进程，外部依赖使用前述连接命令检查。空白本地库的初始化、后续升级与回滚见[数据库迁移说明](database-migrations.md)。

验收商品图片上传时，在 `.env` 设置 `PRODUCT_IMAGE_DIRECTORY` 为仓库外的可写绝对路径。部署时将该目录置于持久化卷，多实例应共享该卷并纳入备份。Redis 用于短时上传授权，图片由 API 同源提供。未配置目录时上传接口返回 503。

认证集成测试使用 Docker 启动临时 PostgreSQL 16 和 Redis 7。测试在 backend 目录执行，结束后容器自动清理。

```powershell
$env:SUNSHINE_TEST_AUTH = "1"
uv run --locked --extra dev pytest
Remove-Item Env:SUNSHINE_TEST_AUTH
```

管理后台默认使用账号密码登录。Vite 开发服务与生产构建预览将同源 `/api` 请求转发至本地 FastAPI，默认目标为 `http://127.0.0.1:18081`，可在启动前通过 `ADMIN_API_PROXY_TARGET` 指定。仅在 Vite 开发服务中设置 `VITE_ADMIN_DEMO=true` 可启用演示，生产构建始终使用真实登录。

后台的访问与刷新令牌只保存在当前页面内存，重新加载页面后需重新登录。首次管理员开通流程待业务确认，认证集成测试使用隔离数据库内的临时账号。

已完成微信登录的会员再次从小程序首页启动时，小程序会重新调用微信登录接口恢复会话。设备只保存是否尝试恢复的标记，令牌继续留在进程内存。主动退出或服务端拒绝续期后清除该标记。手动验收可在微信开发者工具重新编译或在微信中结束小程序后再次打开，分别检查自动恢复、退出后停留在登录页和网络失败后手动重试。

## React 管理后台

从仓库根目录打开另一终端。

```powershell
Set-Location admin-web
npm.cmd ci
npm.cmd run typecheck
npm.cmd test
npm.cmd run build
npm.cmd run dev
```

Vite 默认开发地址为 `http://localhost:5173`，生产构建输出到 `admin-web/dist`。

## 微信原生小程序

```powershell
Set-Location miniprogram
npm.cmd ci
npm.cmd run typecheck
if (-not (Test-Path project.config.json)) {
    Copy-Item project.config.example.json project.config.json
}
```

在 [微信开发者工具](https://developers.weixin.qq.com/miniprogram/dev/devtools/download.html) 导入 `miniprogram/`。项目配置已启用 TypeScript 编译。使用已获授权的测试 AppID 验证微信登录及预览。在手机上访问开发服务前，须配置手机可达的隔离 API 地址并验证 /health，127.0.0.1 仅指向当前设备。使用 TDesign 组件的页面需要先执行开发者工具的「工具 → 构建 npm」。真机预览需要满足微信平台的账号、AppID 和开发权限要求。

公开门诊信息从 CLINIC_PHONE、CLINIC_ADDRESS、CLINIC_LATITUDE、CLINIC_LONGITUDE、CLINIC_PRIVACY_TEXT、CLINIC_TERMS_TEXT 读取。协议使用经批准的纯文本。缺项不显示虚构数据。

员工邀请来源码有效期 EMPLOYEE_QR_TTL_SECONDS 默认 2592000 秒（30 天），无需额外配置。此项仅用于新会员来源码，不影响 10 分钟员工绑定码和 5 分钟订单核销码。签发需已授权的微信小程序服务配置。通过微信稳定令牌接口及 getwxacodeunlimit 生成指向 pages/auth/index 的小程序码。EMPLOYEE_QR_ENV_VERSION 默认 release 并检查已发布路径。仅在隔离环境明确设为 develop 或 trial 时，打开对应开发版或体验版并关闭已发布路径检查，需确保对应版本已包含该页面且扫码账号有权限。未配置或微信生成失败时不作废旧码。开发预览成功不能证明线上页面已发布或来源码可用。

## 停止本地依赖

在运行 FastAPI、Vite 的终端按 `Ctrl+C`。回到仓库根目录后执行以下命令，开发数据库数据卷会保留。

```powershell
docker compose --env-file .env -f deploy/docker-compose.dev.yml down
```
