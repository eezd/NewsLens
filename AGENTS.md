# NewsLens 开发约束

## 范围与结构

- 先读 `MEMORY.md`、`README.md` 及适用目录指引；`web/AGENTS.md` 继续适用于前端，不复制或替换其会话隔离/目录/类型规则。
- 已有二期采集、三期公开日历/阅读/RSS；第四阶段 AI 配置、请求、队列与管理页已在本地实现，线上部署状态按 `MEMORY.md` 区分。公开页面和 RSS 只输出真实当前已发布结果，不种演示内容。真实上游能力、限流、付费权益或人工操作未验证时明确标记，不用 mock 假装生产验证通过。
- 后端在 `backend/` 使用 Python 3.13、uv 锁文件；前端在 `web/` 使用现有 pnpm 锁文件，不无关升级。API 与 worker 分进程，不在 API lifespan 中调度采集。

## 数据与安全边界

- 六张业务表不建外键、ORM relationship、触发器、级联删除或数据库跨表视图；引用与一致性在应用层实现。保留必要主键/索引/唯一性。
- 只允许显式专用 `newslens` 或测试 `newslens_test` PostgreSQL 库；Redis 仅 DB14、业务键前缀 `newslens:`。禁止 FLUSHDB、默认库迁移和自动重置。
- `/docker/dev` 为共享服务。不得默认读取其凭据、修改配置、启停服务、创建业务库或执行在线迁移。启动/部署/迁移/回滚须另有明确授权；准备脚本不等于授权执行。
- 应用启动不建表、不迁移、不启动浏览器、不连接新闻站点或 AI。在线 Alembic 需要显式环境 URL，不自动读取 `.env`。
- `.env`、AI 主密钥、上游 Key、验证码、会话 Token/Cookie、浏览器 Profile 不进入 Git、日志或公开 API。AI Key 和金十采集 Token 必须以 AES-GCM 密文存 PostgreSQL；金十在既有 `app_settings` 使用 `crawl:auth:jin10` 和独立 AAD `crawl:auth:jin10:v1`，不保存完整 Cookie/用户对象。`AI_MASTER_KEY` 丢失不得假恢复/明文回退；请求日志不记录模型全文。日志使用字段白名单与错误类型，不输出原始异常连接信息、正文或认证请求体。
- 默认不信任客户端转发头，开发及生产启动保持 `--no-proxy-headers`。仅显式配置 `TRUSTED_PROXY_IP` 的回环代理可通过覆写的 `X-NewsLens-Client-IP` 提供单个访客 IP，禁止信任任意 XFF 或外部直达代理。认证与限流在 Redis 故障时失败关闭；后端始终验证管理员权限。
- 新闻/模型结果是不可信数据。公开字段白名单，渲染纯文本，原文链接仅 HTTP(S) 且不含凭据。正文不能授权模型执行工具或访问本机。思考关闭须由请求协议真实表达；模型名、隐藏思维标签或 mock 不能证明真实上游已关闭。Qwen 3.5 2B 量化实时配置须通过 Chat `reasoning_effort=none` 探测并取得 `reasoning_tokens=0` 才能启用。日报分批必须覆盖固定快照全部 ID；不能截断或静默漏项。

## 时间与队列

- 新闻按发布时间在 Asia/Shanghai 归日，默认回补 `2026-11-01T00:00:00+08:00`；设置向后调整不删除数据。
- 日报完整优先：来源覆盖、详情、受限内容和逐条分析未齐不发布。模型引用须属于并覆盖快照；禁止静默丢输入。08:00 是开始生成时间。
- 来源权重为管理员分配的严格整数1–10（默认5），仅作为 SKILL/AI 内容生成的侧重点参考；不得参与采集启停、回补、限流或任务优先级，不等同事实可信度。逐条分析输入携带权重，日报各层分批必须保留权重并纳入固定输入快照及设置版本，不能以低权重为由丢失新闻或引用；权重恢复为旧值也须识别新设置代次，同代次失败/取消任务不得自动重试；独立保存不得修改模型/Key/SKILL配置或测试状态。
- PostgreSQL jobs 是唯一持久队列。网络等待不占事务，短事务领取且数据/断点/进度/终态核对 owner、代次、租约。仅安全处理器有界重试，取消不自动重建，人工等待过期不自动恢复浏览器。
- HTTP 采集的每次真实来源请求（包括跳转及安全 GET 重试）经过 Redis 原子连续窗口/间隔/冷却，故障失败关闭；不绕上游限流、验证或付费权益。按操作者明确决定，Playwright 浏览器不注册 HTTP/WebSocket 网络拦截，使用 Chromium 原生网络和缓存，不做逐资源域名检查、Redis 计额或共享 429 冷却；`BrowserRuntime` 只接独立租约校验回调，不传入来源限流器，人工登录任务也不创建来源限流器；保留不可信详情 URL 的导航入口检查、任务租约和同页人工接管。列表覆盖和全文齐备分别判定，不用摘要、空页或登录页冒充成功。
- 金十 Playwright 仅负责人工登录，不用于列表/正文采集，也不作自动兜底。HTTP 采集固定目标为 `https://xnews.jin10.com/53` 热点头条（官网 API `nav_bar_id=53`），不得改用全站或其他栏目；其他栏目的页码、高水位与覆盖证明不能复用。Token 只发精确 HTTPS origin `reference-api.jin10.com`，跨 origin 剥离；无凭据/失效可采公开新闻，不以 `manual_recovery_required` 全局阻断。仅明确401对匹配代次失效并至多匿名读取一次，403/429不套用降级。按用户要求仅采免费内容：列表明确 VIP/PLUS（含 elite_vip/super_vip、access.products）时不请求正文；详情才发现付费也不保留新正文。可保留列表元数据用于分页与时间覆盖，明确付费记录不补抓、不分析、不计日报全文/分析缺口；兼容已存 products 标记，不删除已有记录或正文，未知受限及免费正文缺失仍阻止日报发布。
- worker 的 general/login 各1槽，逐条 AI 分析使用独立 analysis 池，管理员可设全局最大并发1–32（默认1）；领取前按 kind 分流，并用 PostgreSQL 短 advisory lock/有效分析租约计数约束多 worker 总量。调低上限不取消在途任务；调度设置独立于模型/SKILL快照及测试状态。只放开金十登录与 HTTP 采集互斥，两个采集、两个登录及其他同来源仍串行。`--once` 总体最多一个任务；SIGTERM/基础设施故障须取消并等待全部通道、分析任务及其资源清理，禁止重复取消父子清理链。
- 金十同一 persistent Profile/页面人工接管：Profile 0700/独占，只读由服务端限制，暂停确认后才输入，恢复先撤权再检查真实登录；断线不自动恢复。SDK 成功后仅提取必要 x-token，保存前按 Job→SourceState→AppSetting 复核租约并短事务提交；失败不覆盖旧凭据，不自动导出旧 Profile。票据单次且不进 URL，桥接固定回环目标并持续核验管理员会话/任务租约。

## 验证与交付

- 必须执行 README 的后端 Ruff/非集成 pytest/离线 Alembic 和前端 frozen install/lint/test/build；不得改弱测试掩盖失败。
- 集成测试仅在操作者明确提供 `NEWSLENS_TEST_DATABASE_URL` 与 `NEWSLENS_TEST_REDIS_URL` 后运行，只迁移随机测试 schema、清理自身 Redis 前缀，禁止触碰其他对象。缺配置要报告阻塞，不将单测视为集成验收。
- 无专用连接时可以完成独立静态/单测工作，但不得宣称全阶段验收完成。API/worker 实际启动也需获准测试环境。
- 代码托管于 `https://git.134333.xyz/eezd/NewsLens`，稳定分支 `main`、开发分支 `dev`；后续日常开发在 `dev` 进行，稳定交付后将 `main` 同步回 `dev`，不在 `main` 继续日常开发。Git commit/push 仍须明确授权。普通 push 不触发发布或部署，保留前端既有许可证和工具链。
- 端口以 `/docker/.env` 登记为准：API 15040、Web 15041、只读 VNC 15042、接管 VNC 15043、15044 预留；均仅回环。VNC 仅经服务端鉴权 WebSocket 暴露，禁止直接对公网开放。
- 本机部署入口为根 `start.sh/stop.sh/status.sh`，只管理 `newslens-api.service` / `newslens-worker.service`；生产 Nginx 直接读取 `runtime/current/web/dist`，15041 留开发/预览。`--systemd` 只前台运行，不重建/不取部署锁/不调用 systemctl。配置与 Profile 不复制到构建，不因切换失败自动回退数据库。
- 修改部署脚本执行 `python3 deploy/test_deployment.py -v`（隔离替身），渲染 unit 用 `systemd-analyze verify`；实际启停/切换/Nginx reload 仍需授权，不能把隔离通过写成线上验证通过。
- 主代理维护根 `MEMORY.md`，记录真实检查结果、阻塞及后续入口，不在子目录复制同一份记忆。
