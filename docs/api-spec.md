# V1.0 REST API 契约

V1.0 目标契约。所有路径以 `/api/v1` 开头，当前已注册接口以服务端 OpenAPI 为准。权限组见[权限矩阵](permissions.md)，页面映射见[三端路由](navigation.md)。待定操作默认拒绝，详见[待确认事项](open-questions.md)。

## 传输约定

- JSON 使用 snake_case。标识使用 UUID 字符串，时间点使用含偏移的 RFC 3339（服务端响应统一为 UTC），生日使用 YYYY-MM-DD。所有 BIGINT 积分值使用十进制字符串，数量、月限额和版本号使用 JSON 整数。商品图片返回可访问的展示地址，上传接口返回受控对象键。
- 成功返回 `{success:true,data,request_id}`，失败返回 `{success:false,error:{code,message,details},request_id}`。表单字段问题使用 details.fields，权限和凭证错误不得暴露他人资源信息。不返回手机号密文、检索摘要、内部请求摘要或密码哈希。
- 列表使用 `page`（默认 1）、`page_size`（默认 20，最大 100），返回 `{items,page,page_size,total}`。默认按记录业务时间倒序并以 id 打破并列。各列表的可用筛选在下文列出，权限过滤先于计数与分页。
- 受保护请求使用 Bearer 会话。角色来自已认证账号和当前身份，由服务端校验。刷新会话的摘要、角色和撤销状态使用 Redis 管理，停用及权限变更后服务端重新检查身份。登录、刷新、签发二维码凭证使用 `Cache-Control: no-store`。列表对手机号默认脱敏。无权读取其他人的对象详情时返回 404。
- 200 用于查询、更新及幂等重放，201 用于创建，400 用于错误格式、缺少必需幂等键，401 用于登录失效，403 用于功能无权限，404 用于未知或不可见资源，409 用于状态冲突，422 用于字段校验，429 用于限流。兑换首次成功用 201，完成后的同请求重试用 200。
- 订单创建、消费积分入账、退款扣回、人工积分调整和库存调整要求 `Idempotency-Key` 请求头。审计记录 request_id、操作人和结果，仅记录脱敏变更。

## 幂等键契约

`Idempotency-Key` 区分大小写，允许 1–128 个字符，字符集为 ASCII 字母、数字及 `.`、`_`、`:`、`-`。客户端可使用 UUID。缺失或格式不合法返回 400 `INVALID_IDEMPOTENCY_KEY`。请求体无需携带幂等键。

| 写操作 | 数据库唯一范围 | 请求摘要内容 |
|---|---|---|
| 兑换下单 | `exchange_orders` 内 `(member_id, idempotency_key)`，原样保存请求头 | `product_id`、`quantity` |
| 消费积分入账 | 按操作类型、认证账号及请求头区分 | `member_id`、`consumption_reference`、`amount_cents` |
| 消费退款扣回 | 按操作类型、认证账号及请求头区分 | 路径中的原入账 ID、`refund_reference`、`amount_cents` |
| 人工积分调整 | `points_records.idempotency_key` 全表唯一，服务端键按操作类型、认证账号及请求头派生 | `member_id`、`delta_points`、`reason` |
| 人工库存调整 | `product_stock_records.idempotency_key` 全表唯一，服务端键按操作类型、认证账号及请求头派生 | 路径中的 `product_id`、`quantity_delta`、`reason` |

服务端先验证当前身份与操作权限，并比较规范化请求摘要。在上表规定的唯一范围内，同键同请求返回首次成功写入的资源（HTTP 200），同键异请求返回 HTTP 409 `IDEMPOTENCY_CONFLICT`。同一后台账号在同一积分操作中换会员属于更改请求内容。事务回滚不占键，网络超时可用原键和原请求重试。键的派生与摘要见[兑换详细设计](exchange-detailed-design.md#兑换事务与流水)。

消费和退款另按[业务规则规定的凭据号范围](business-rules.md#积分与消费退款)防止换键或换操作者重复入账。已成功登记且业务内容一致时返回原事件（HTTP 200），同一业务凭据的内容不一致时返回 HTTP 409 `BUSINESS_REFERENCE_CONFLICT`。

## 通用视图

| 名称 | 响应字段 |
|---|---|
| Session | access_token、refresh_token、expires_in、account_id、selected_role、available_roles、registration_required |
| Member | id、member_no、name、birthday、phone_masked、status、registered_at；管理详情另含 source_employee_id、source_employee_name、current_staff_id、current_staff_name，以及 visit_status、consume_status、deal_status。无对应资料时相关字段为 null |
| Staff | id、employee_no、display_name、role、status；后台查询和写入结果另含 wechat_bound（布尔值） |
| Customer | Member 的运营视图，另含 visit_status、consume_status、deal_status、last_effective_contact_at、next_recall_at、current_staff_id |
| Followup | id、member_id、staff_id、contact_type、followup_at、content、customer_feedback、effective_contact、gift_given、gift_name、next_followup_at；后台列表另含 member_name、staff_name |
| Task | id、member_id、assigned_staff_id、task_type、status、title、scheduled_at、postponed_until、result、completed_at、member_name、staff_name、planned_at |
| PointsAccount / PointsRecord | 账户含 member_id、balance、total_earned、total_spent；流水含 id、member_id、delta_points、balance_before、balance_after、record_type、source_type、created_at；后台另含经授权的 reason、operator_account_id、exchange_order_id |
| ConsumptionPointsEvent | 后台业务事件含 id、member_id、event_type、amount_cents、delta_points、points_record_id、operator_account_id、created_at。消费事件含 consumption_reference，退款事件含 refund_reference 和原入账 ID。零积分事件的 points_record_id 为 null，积分值沿用十进制字符串格式 |
| Product | id、name、category、description、cover_url、image_urls、points_price、per_user_monthly_limit、in_stock；后台另含 stock、status、sort_order、version、图片对象键 |
| Order | id、order_no、product_id、product_snapshot、quantity、points_cost_total、status、created_at、verified_at；后台另含 member_id、verified_by_account_id |
| StockRecord | id、product_id、exchange_order_id、change_type、quantity_delta、stock_before、stock_after、operator_account_id、reason、created_at |

## 登录、门诊及会员

| 方法与路径 | 权限组 | 请求和响应 |
|---|---|---|
| POST /auth/wechat/login | 公开 | code 必填。role 缺省或为 member 时沿用会员流程，可携带 scene_token；role=employee 时仅为已绑定、账号启用且在职的普通员工返回 employee Session，资格不符返回 403 EMPLOYEE_ACCOUNT_UNAVAILABLE。服务端向微信换取 OpenID；凭据无效返回 400 WECHAT_CODE_INVALID，微信服务异常返回 502 WECHAT_UNAVAILABLE。 |
| POST /auth/wechat/staff-bind | 一次性邀请 | code、invitation（扫描到的完整字符串）必填。服务端向微信换取 OpenID 并原子消费绑定邀请；成功返回 wechat_bound=true，员工随后使用新的微信 code 登录。过期、重放、旧邀请返回 409 STAFF_INVITATION_INVALID，身份冲突返回 409 STAFF_BINDING_CONFLICT。 |
| POST /auth/admin/login | 公开 | username、password。验证启用账号及在职店长或管理员档案，通过后返回 Session。凭据或资格校验失败统一返回 401 INVALID_CREDENTIALS。限流返回 429 LOGIN_RATE_LIMITED 和 Retry-After。 |
| POST /auth/refresh | 持有效刷新会话 | refresh_token，轮换令牌并返回 Session。 |
| POST /auth/logout | 已认证 | 撤销当前会话，返回 logged_out。 |
| GET /auth/me | 已认证 | account_id、selected_role、available_roles、registration_required。会员与员工分别显式登录；每个会话只暴露该登录身份。 |
| POST /auth/select-role | 待开放 | 保留契约。本阶段使用会员、员工各自的登录入口。 |
| GET /clinic-profile | 公开 | 门诊名称、联系电话、地址、导航坐标、隐私协议和服务协议入口。仅返回公开配置 name、phone、address、latitude、longitude、privacy、terms，未提供的可选字段为 null，协议为纯文本。 |
| POST /members/register | R1 | name、birthday、phone 必填，可选 scene_token。返回 201，data 包含 Member 字段及 `session` 和 `source_status`。重复注册返回 409 MEMBER_ALREADY_REGISTERED。有效首次扫码建立首次归属。 |
| GET /members/me | R2 | 返回本人 Member。 |
| PATCH /members/me | R3 | 允许字段和手机号验证按业务确认开放。当前冻结为不可提交，开放后返回 Member。 |
| GET /members/me/points | R2 | 本人 PointsAccount。 |
| GET /members/me/points-records | R2 | 本人 PointsRecord 列表，筛选 record_type。可按 direction=increase 或 decrease 筛选积分增减，包含对应方向的人工调整。 |

### 会话基础设施

服务端生成 `X-Request-ID`，与 JSON 中的 `request_id` 一致。认证响应使用 `Cache-Control: no-store`。无效会话返回 `401 INVALID_SESSION`，认证依赖不可用返回 `503 AUTH_UNAVAILABLE`。

访问令牌和刷新令牌均为不透明随机值。访问令牌默认有效 600 秒，会话自初次签发起最多有效 604800 秒，刷新不延长会话总期限。刷新成功会同时替换两个令牌。已使用的刷新令牌再次提交会撤销整个会话，并写入脱敏审计。客户端应确保同一会话同时只有一个刷新请求。退出撤销整个会话。

授权依据为账号、当前档案、选定角色和会话渠道。注册前会话使用 `selected_role: null`、`available_roles: []`、`registration_required: true`。后续业务接口仍需单独声明所需权限或档案。

会员注册返回的新 `session` 替代注册会话，小程序接收后进入会员首页。员工来源码的状态为 `none`（未提供）、`bound`（已关联）或 `invalid`（所提供的来源码无效、过期、撤销或来源员工不可用）。`invalid` 时仍完成注册。手机号用于联系、允许共用、无需短信验证。积分账户初始余额为字符串 `"0"`。

后台登录限流使用 300 秒窗口，每来源最多 30 次，同一来源和用户名组合最多 5 次。后台认证审计保留渠道、结果和 Request ID，登录成功记录账号与角色，失败以匿名记录原因。

### 商城及兑换订单

| 方法与路径 | 权限组 | 请求和响应 |
|---|---|---|
| GET /members/me/exchange-orders | R2 | 本人 Order 列表，筛选 status。 |
| GET /products、GET /products/{id} | R2 | 已上架商品列表或详情，零库存返回 `in_stock=false`，列表筛选 category、q。未上架商品详情返回 404。列表按 sort_order 升序排列，以 id 打破并列。 |
| POST /exchange-orders | R4 | product_id、quantity 和幂等键；返回本人 Order。成本、库存、额度由服务端计算。 |
| GET /exchange-orders/{id} | R2 | 本人 Order；状态为 pending 时可请求动态凭证。 |
| POST /exchange-orders/{id}/credentials | R4 | 本人待核销订单，空请求体。返回本次 token（二维码仅编码该原值）、order_id、issued_at、expires_at，有效期见[业务规则](business-rules.md#商品与兑换履约)。响应不缓存。 |

## 员工与客户运营

跟进记录按 `followup_at` 倒序，任务按 `planned_at` 倒序。`planned_at` 优先取最新的 `postponed_until`，否则取 `scheduled_at`。时间筛选采用 `[from, to)`，任务使用 `planned_at`，跟进使用 `followup_at`。多次延期更新同一任务。填写 `next_followup_at` 不创建任务，完成任务也无需新增跟进记录。

| 方法与路径 | 权限组 | 请求和响应 |
|---|---|---|
| GET /staff/me | R5 | 当前 Staff。 |
| GET /staff/me/qr-code | R5 | 当前员工来源码 status（none、active、expired、revoked）、expires_at 及是否具备签发配置 can_rotate。查询不换码、不续期。服务端只保存摘要，已签发明文无法再次读取。 |
| POST /staff/me/qr-token/rotate | R5 | 串行作废旧码并返回本次微信小程序码 image（图片 data URI）及 expires_at，不缓存响应。自签发起 30 天（2592000 秒）内可多次邀请新会员，达到 expires_at 即失效。换码成功旧码立即失效，失败不撤销原码。微信未配置返回 503，微信生成失败返回 502。 |
| GET /staff/me/customers | R6 | 当前负责人为本人的 Customer 列表，筛选 q、visit_status、consume_status、deal_status。q 支持姓名、会员编号或完整手机号精确检索。 |
| GET /customers/{id} | R6 | 可见的 Customer 及当前归属。 |
| PATCH /customers/{id}/status | R6 | 三类运营状态独立更新，至少传一个字段，返回 Customer。微信原生 wx.request 兼容同路径 POST 携带 X-HTTP-Method-Override: PATCH，仅此接口支持。 |
| GET /customers/{id}/followups | R6 | Followup 列表，筛选 contact_type、from、to。 |
| POST /customers/{id}/followups | R6 | contact_type、content 必填，可传 followup_at、customer_feedback、effective_contact、gift_given、gift_name、next_followup_at。返回 Followup。家访用 home_visit。 |
| POST /customers/{id}/transfer | R7 | 首次分配与转移共用。to_staff_id、reason、expected_assignment_id 均必填，reason 去首尾空白后为 1–500 字。expected_assignment_id 显式传 null 表示无当前归属，传 UUID 表示操作者看到的当前归属记录。成功返回 200，data 含 current_assignment 和 previous_assignment_id（首次分配为 null）。 |
| GET /followup-tasks | R8 | Task 列表，筛选 status、task_type、assigned_staff_id、from、to，受角色范围限制。 |
| POST /followup-tasks | R9 | member_id、assigned_staff_id、title、scheduled_at，返回人工 Task。任务必须指派给客户当前负责人；归属不匹配返回 409 ASSIGNMENT_CHANGED。系统生成的复查和唤醒任务由后续阶段实现。 |
| POST /followup-tasks/{id}/complete、/postpone、/ignore | R8 | 完成或忽略提交 result，延期提交 postponed_until，可附 result。返回更新后的 Task；已完成或已忽略的任务返回 409 TASK_TERMINAL。 |
| POST /exchange-orders/{id}/verify | R10 | token 必填。服务端校验工作身份、订单与凭证绑定，返回 verified 和 verified_at。 |
| POST /exchange-orders/verify | R10 | 扫码入口，仅提交 token。服务端定位订单后执行与按订单核销相同的授权和事务。 |

员工新增客户入口使用本人来源码邀请客户完成注册。现有会员的重新扫码不会覆盖归属。人工代录及账号绑定方案待确认，当前契约保留邀请注册路径。

## 管理后台

| 方法与路径 | 权限组 | 请求和响应 |
|---|---|---|
| GET /admin/dashboard | R11 | 返回会员数 members、待跟进任务数 pending_tasks（pending 和 postponed）、上架商品数 published_products、待核销订单数 pending_orders，附 as_of。 |
| GET /admin/members、GET /admin/members/{id} | R11 | Member 列表或详情，列表按 q、status、staff_id 过滤。q 支持姓名、会员编号或完整手机号精确检索，staff_id 只匹配当前负责人。 |
| GET /admin/staff、GET /admin/staff/{id} | R12 | Staff 列表或详情，筛选 role、status、q（员工姓名或编号）。未分配员工编号时 employee_no 为 null。 |
| POST /admin/staff | R13 管理员 | display_name、employee_no 必填。只开通普通员工，服务端设置 role=employee、status=active。成功返回 201 和 Staff，重复工号返回 409 EMPLOYEE_NO_EXISTS。 |
| POST /admin/staff/{id}/wechat-invitation | R13 管理员 | 为未绑定且在职的普通员工生成二维码，返回 qr_payload、expires_at。有效期 600 秒，新签发覆盖旧邀请。二维码值仅供现场扫描，响应不缓存。目标不符合条件返回 409 STAFF_INVITATION_NOT_AVAILABLE。 |
| PATCH /admin/staff/{id} | R13 管理员 | 请求体仅允许 status（active 或 disabled），返回 Staff。仅可停用或重新启用普通员工。员工会话即时失效，会员会话保留。重新启用后须重新员工登录。 |
| GET /admin/assignments | R7 | 归属列表，含 id、member_id、staff_id、staff_name、is_current、bind_source、started_at、ended_at、change_reason、operator_account_id，筛选 member_id、staff_id、is_current。指定会员且 is_current=true 时，空列表表示当前无负责人。staff_name 为对应员工档案的姓名，转移响应的 current_assignment 同样包含该字段。 |
| GET /admin/assignments/candidates | R7 | 按姓名排序的在职候选列表，筛选账号启用的 employee 角色档案。每项仅含 id、display_name，支持 q 按姓名查询。 |
| GET /admin/followups | R11 | Followup 列表，筛选 member_id、staff_id、contact_type、from、to。客户操作复用 /customers 路径。 |
| GET /admin/points/accounts、GET /admin/points/records | R11 | PointsAccount 或 PointsRecord 列表，另含 member_name、member_no。筛选 member_id，流水另可筛选 record_type、from、to，时间采用左闭右开区间。 |
| POST /admin/points/adjustments | R14 | member_id、非零 delta_points、必填 reason 及幂等键。成功返回含变动前后余额的 PointsRecord。 |
| GET /admin/points/consumption-credits | R11 | 按 member_id 或 original_credit_id 查询消费及关联退款的业务事件，包含零积分事件。 |
| POST /admin/points/consumption-credits | R14 | member_id、consumption_reference、amount_cents 及幂等键。消费凭据号去首尾空白后须为 1–512 个字符。返回消费积分事件。 |
| POST /admin/points/consumption-credits/{id}/refunds | R14 | 路径 id 为原入账事件 ID。提交 refund_reference、amount_cents 及幂等键。退款凭据号去首尾空白后须为 1–512 个字符。返回含 original_credit_id 的退款积分事件。 |
| GET /admin/products、GET /admin/products/{id} | R11 | 商品后台列表或详情，列表按 q、status、category 筛选。 |
| POST /admin/products、PATCH /admin/products/{id} | R15 | 创建或编辑名称、分类、图片对象键、描述、points_price、per_user_monthly_limit、sort_order。创建时状态由服务端设为 `draft`，月限缺省或为 null 表示不限量。更新带 expected_version，可手动变更上下架状态。PATCH 省略月限保留原值，显式 null 清除限额。返回 Product，库存变动走库存调整契约。 |
| POST /admin/product-images/upload-tickets | R15 | content_type、size（字节数），支持 JPEG、PNG、WebP，单张最多 5 MiB，上传时校验实际格式和图片解码结果，像素数不得超过 Pillow 默认的 MAX_IMAGE_PIXELS。返回 object_key、upload_url、upload_token 和 expires_at。凭据与签发账号、图片类型及大小绑定，300 秒内仅能成功使用一次。 |
| PUT /admin/product-images/{object_key} | R15 | 使用 upload_url，传 Bearer 会话、`X-Upload-Token`、匹配的 Content-Type 和原始图片内容。返回 object_key、url。商品保存时只接受本项目已通过上传校验的对象键。返回的图片地址为 API 同源路径。 |
| GET /admin/products/{id}/stock-records | R11 | StockRecord 列表，筛选 change_type、from、to，时间采用左闭右开区间。 |
| POST /admin/products/{id}/stock-adjustments | R16 | quantity_delta、reason、幂等键，返回 StockRecord；库存不可为负。 |
| GET /admin/exchange-orders、GET /admin/exchange-orders/{id} | R11 | Order 列表或详情，筛选 order_no、member_id、product_id、status、from、to。 |
| GET /admin/verifications | R11 | 已核销 Order 列表，按 verified_at、id 倒序分页，筛选 verified_by_account_id、from、to（核销时间）。 |
| GET /admin/settings、PATCH /admin/settings/{key} | R17 | 读写经批准的配置项，更新传 value，返回 key、value、updated_at。BUSINESS_TIMEZONE 只读展示。 |
| GET /admin/roles | R18 | 四角色固定权限说明。目录只读，角色分配受员工管理权限约束。 |
| GET /admin/audit-logs | R18 | 脱敏日志分页，筛选 module、action、actor_account_id、from、to（左闭右开）。仅返回 id、created_at、actor_account_id、actor_role、module、action、target_type、target_id、request_id（服务端 UUID）、outcome（已知结果或错误码）。不能安全识别的请求编号和结果返回 null。 |

### 客户归属写入

服务端在同一事务内核对当前归属、写入新归属和操作审计。首次分配的 `bind_source` 为 `manual`；转移为 `admin_transfer`，原记录的结束时间等于新记录的开始时间。首次来源员工保持原值。

| HTTP | error.code | 条件 |
|---|---|---|
| 409 | ASSIGNMENT_CHANGED | 数据库当前归属与 expected_assignment_id 不同 |
| 409 | ASSIGNMENT_UNCHANGED | 目标员工已是当前负责人 |
| 422 | STAFF_NOT_ELIGIBLE | 目标并非在职且账号启用的员工 |

## 兑换与核销错误

| HTTP | error.code | 条件 |
|---|---|---|
| 409 | PRODUCT_NOT_AVAILABLE / STOCK_INSUFFICIENT / POINTS_INSUFFICIENT | 商品下架、库存不足或积分不足 |
| 409 | MONTHLY_LIMIT_EXCEEDED | 同会员同商品的已提交数量加本次数量超过上限；details 可含 remaining_quantity、next_month_start_utc |
| 409 | IDEMPOTENCY_CONFLICT / VERSION_CONFLICT | 同键异请求、商品版本不匹配 |
| 409 | ORDER_ALREADY_VERIFIED | 已核销，订单状态保持不变 |
| 409 | CREDENTIAL_INVALID / CREDENTIAL_EXPIRED | 凭证无效、已撤销、与订单不符或已过期 |
| 403 | FEATURE_NOT_AVAILABLE / FORBIDDEN | 业务决策尚未开放，或当前身份没有操作权限 |

月限的订单时间、查询边界和跨月重试见[兑换详细设计](exchange-detailed-design.md#订单时间和查询边界)。

## 消费积分错误

消费和退款的请求及响应均以 JSON 正整数传输 `amount_cents`，单位为分，范围为 1 至 9007199254740991（JavaScript 安全整数上界）。超出传输范围的请求返回 HTTP 422 `VALIDATION_ERROR`。积分由服务端按[记账规则](exchange-detailed-design.md#消费积分与退款记账)计算。首次成功写入返回 201。

| HTTP | error.code | 条件 |
|---|---|---|
| 404 | NOT_FOUND | 原入账不存在或不可见 |
| 409 | REFUND_AMOUNT_EXCEEDED | 累计退款金额超过原实付金额 |
| 409 | POINTS_INSUFFICIENT | 余额不足以完成整笔积分扣回或人工扣减 |
| 409 | POINTS_ACCOUNT_INCONSISTENT / POINTS_LIMIT_EXCEEDED | 账户余额与累计值不一致、退款累计积分记录不一致，或入账后的累计积分超出存储范围 |
| 409 | BUSINESS_REFERENCE_CONFLICT / IDEMPOTENCY_CONFLICT | 已登记的业务凭据内容不同，或同键异请求 |
