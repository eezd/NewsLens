# NewsLens 开发指引

NewsLens 采集免费财经新闻，分开保存原文和 AI 分析，向公众提供日历、逐条阅读、日报和 RSS。单管理员维护来源、模型、SKILL 和任务，无注册或默认密码。

## 仓库与入口

- 先读根 `MEMORY.md` 和 `README.md` 相关章节。前端另遵守 `web/AGENTS.md` 的目录、类型、生成声明、认证和会话隔离规则，保留许可证与工具链。
- `backend/` 使用 Python 3.13 和 `uv.lock`。`app/main.py` 创建 FastAPI 应用，`app/api/` 处理请求，`app/worker.py` 独立调度与消费。API 启动不建表、不迁移、不运行 worker、不启动浏览器或访问新闻站和模型。
- `backend/app/` 下 `crawling/` 负责采集、登录、覆盖和入库，`ai/` 负责配置、分析与日报，`services/` 负责队列、认证和数据筛选。内置提示见 `backend/skills/`，固定输出契约见 `backend/app/ai/skills.py`。
- `web/` 使用 Vue 3、TypeScript、Pinia、Element Plus、Axios、Vite 和 `pnpm-lock.yaml`。`src/pages/` 下 `home`、`reading`、`rss` 为公开页，`admin` 和 `admin-*` 为管理区。页面通过同源 `/api/v1` 请求，JSON 成功码为 0，RSS 直接返回 XML。
- 日常开发用 `dev`，稳定交付后按授权将 `main` 同步回 `dev`。普通 push 不触发发布或部署。
- 主代理在每个阶段完成、关键决策变化或遇到重要阻塞时更新根 `MEMORY.md`。记忆仅留本机，未跟踪且未忽略，勿暂存或在模块内另建。

## 数据、认证与公开边界

- `backend/app/db/models.py` 与 `backend/alembic/versions/0001_initial.py` 定义六张业务表。保留主键、索引和唯一性，由应用维护引用与一致性，不加外键、ORM relationship、级联删除、触发器或跨表视图。
- PostgreSQL 只用显式 `postgresql+asyncpg` 专库 `newslens` 或测试库 `newslens_test`，禁止用查询参数覆盖库名。Redis 只用 DB14 和 `newslens:` 前缀，禁止 `FLUSHDB`、默认库迁移或自动重置。在线 Alembic 只接受显式 `DATABASE_URL`，不自动读 `.env`。
- `/docker/dev` 为共享服务，不默认读取凭据。建库、共享服务变更、在线迁移、手动回滚与业务清理须单独授权。默认查配置定义和 `.env.example`。正式配置、Profile 和秘密不得进入仓库、日志或公开响应。
- 管理端由后端逐请求鉴权。验证码单次使用，认证与限流在 Redis 故障时拒绝放行。Uvicorn 保持 `--no-proxy-headers`。仅当 `TRUSTED_PROXY_IP` 指定的回环代理覆写 `X-NewsLens-Client-IP` 时接受单个访客 IP，禁止信任任意 XFF。
- AI Key 和金十采集 Token 用 `AI_MASTER_KEY`（Base64 编码的 32 字节密钥）与 AES-GCM 加密存入 PostgreSQL，按用途隔离。金十使用 `app_settings` 键 `crawl:auth:jin10` 和 AAD `crawl:auth:jin10:v1`。不得明文回退、假恢复、保存完整 Cookie 或用户对象。日志限白名单字段和错误类型，不记录认证体、连接详情、验证码、会话、原文或模型全文。
- 新闻和模型输出均不可信，不授权执行工具或访问本机。`services/public.py` 和 `rss.py` 仅输出当前已发布、原文修订匹配的有效分析及完整日报，使用字段白名单和纯文本，原文链接仅允许无凭据 HTTP(S)。不公开正文、raw、任务或用量，不种演示内容。两份 RSS 各最多 100 条，允许合法空订阅。

## 调度与任务一致性

- PostgreSQL `jobs` 是唯一持久队列。`services/jobs.py` 以短事务、`SKIP LOCKED` 和 advisory lock 领取，网络等待不占事务。租约 60 秒，心跳 15 秒。数据、断点、后继、进度和终态写入均核对 owner、代次与有效期。
- 领取前按任务类型分流。每个 worker 的 general（采集和日报）、login 各一槽，逐条分析独立成池。分析全局并发为严格整数 1–32，默认 1，按有效运行租约在锁内计数，调低不取消在途任务。同源采集串行，只有金十登录与 HTTP 采集可以并行。
- `--once` 总共最多执行一项，不启动实时采集调度，但领取前仍会运行 `AIService.tick()`，可能入队。SIGTERM 或基础设施故障时取消并等待全部通道、分析及浏览器资源清理，避免重复取消父子任务。人工等待超时不自动恢复浏览器。
- 仅 `analyze_news` 和 `build_daily_report` 返回 `UPSTREAM_NETWORK_ERROR` 或 `UPSTREAM_REJECTED_REQUEST` 时将原任务重新排队，依次退避 15、60、120、360、900 秒，之后每 900 秒继续，不限次数。`available_at` 记录到期时间，等待不占槽。请求层只发一次，超时重发可能重复计费。单列的 401、403、429 及结构、引用错误和失租不适用。日报 `INCOMPLETE_RESPONSE` 按上述间隔从断点恢复，受任务总尝试上限约束（默认 3 次）。其他任务仅安全处理器有界重试，失败终态的 AI 任务可显式重试，取消不自动重建。

## 采集与人工登录

- 仅华尔街见闻、财联社和金十。按新闻发布时间在 `Asia/Shanghai` 归日，默认回补起点 `2026-11-01T00:00:00+08:00`。改起点仅重置历史断点，保留实时高水位、覆盖和已有新闻。采集中允许单独停用来源，阻止后续入队和提交。
- 常驻 worker 为启用来源约每 60 秒安排实时周期。首轮只建首页基线，后续严格跨过旧高水位才证明衔接。手动历史回补低优先级，每三页让出通道，释放浏览器后原子保存末页与后继。仅合并相接或重叠的已证区间。窗口耗尽记缺口，空页、重复页不证明覆盖。抽样限首页三篇，不推进断点。
- 列表覆盖与全文齐备分开判断。实时及历史扫描遇单篇详情 500 留 `pending` 并继续，网络故障或 429 仍中止当前段。摘要和登录页不能充当全文。新闻修订同事务失效旧分析和相关日报。只有管理员确认并填写原因才能作废，保留原文、元数据及审计原因，排除补抓、AI、日报和公开结果，重扫及旧任务不可复活废稿。
- 三源只采免费新闻。明确付费（含金十 VIP、PLUS、`elite_vip`、`super_vip`、`access.products`）仅用列表时间分页，能预判时不请求详情。确认付费后按来源和文章 ID 哈希记入 `crawl:paid:`，删除对应原文及分析，保留任务历史，不自动恢复或补抓。未知受限与 `EMPTY_DETAIL` 保留并隐藏，不影响日报。启用来源的空正文每篇最多自动补抓 3 次，间隔至少 15 分钟，每批最多 20 篇，不推进列表断点。
- HTTP 采集只访问允许的 HTTPS 目标。每次请求、跳转及安全 GET 重试均核租约并经过 Redis 原子连续窗口、最短间隔和 429 冷却，故障时停止。每来源 1–600000 次/分钟、间隔 0–60000 毫秒，默认 30 次和 1000 毫秒。不得绕过上游验证、限流或权益。
- Playwright 使用 Chromium 原生网络与缓存，不拦截 HTTP/WebSocket，不逐资源检查域名、计额或共享 HTTP 冷却。`BrowserRuntime` 只接独立租约回调，登录任务不创建来源限流器。保留不可信详情 URL 的导航入口检查。财联社使用官网页面，金十浏览器只用于人工登录，不兜底采集。
- 金十固定 [热点头条 /53](https://xnews.jin10.com/53)，HTTP 列表 `nav_bar_id=53`。断点版本 `jin10_hot53_v1`，不复用其他栏目页码、高水位或覆盖。免费详情须 `more=false` 且正文非空。Token 只发往 `https://reference-api.jin10.com`，跨 origin 剥离。仅实际带 Token 的明确 401 使匹配代次失效并至多匿名再读一次，403/429 不降级。无有效凭据仍可匿名采公开新闻。
- 金十同一持久 Profile（0700、独占）同页接管，服务端强制只读，暂停确认后才允许输入，恢复先撤权再经官网 SDK 验证。断线不自动恢复，人工等待最长 15 分钟。只导出必要的 `x-token`，按 Job → SourceState → AppSetting 锁序复核租约后提交，失败不覆盖旧凭据，不自动导出旧 Profile。VNC 只走固定回环目标的鉴权 WebSocket，校验 Origin 和单次子协议票据，持续复核管理员会话与任务租约，票据不进 URL。

## 分析与日报

- 实时和日报配置独立，测试通过后显式启用。关闭思考须在协议中表达并检查响应。Qwen 3.5 2B 量化实时配置仅允许 Chat `reasoning_effort=none`，探测须明确返回 `reasoning_tokens=0`。模型名、隐藏标签和模拟响应均不能证明真实能力。
- 入队固定配置与 SKILL 快照。SKILL 读取不写库，保存或回滚创建新版本，逻辑删除仅限非当前、非内置版本。保留旧任务和历史结构。并发、来源权重独立保存，不改变模型、Key、SKILL 或测试状态。
- 实时 AI 启用后，自动为最近 48 小时发布且已有全文的新闻补齐分析。先排除当前有效分析及相同新闻修订、配置和 SKILL 的任意状态任务，再从新到旧每轮最多入队 100 篇。手动范围回补可更早，结束固定为提交时刻，分批读取不限总量。共用去重身份并兼容旧键，`historical` 仅影响优先级。回补只入队，不重采或在 API 调用模型。范围统计不写快照，刷新隔离会话与离页响应，不覆盖 Key 或配置。
- 来源权重为严格整数 1–10，默认 5，仅用于 AI 生成，不代表可信度，不影响采集、回补、限流或队列优先级。v4 要求 3–6 个关键词、具体事件、主事件阶段和金融内容分。程序重算 `importance = round((4 * content_importance + source_weight) / 5)`，按权重和星级控制摘要篇幅。仅 v4 逐条结构失败可在复核租约后用原输入和受信校验信息纠正一次，不回送失败输出。
- 最终星级 ≤4 不进公开列表、日历、RSS 或日报。日报额外排除内容分 ≤4 的包。低分保留后台，历史缺分不补造。按来源 `published_at` 的北京时间自然日选取已有有效分析，跳过缺正文、受限和未分析的新闻。来源全关或无入选包不发布。列表覆盖仅供诊断，旧版日报按原规则读取。
- 日报分批前按具体事件聚合，保留独有事实、分歧与归属。不能仅凭话题合并，不把非确认阶段当作已发生，去重保留单位大小写、符号及内部空格。快照含权重及设置版本，恢复旧权重也产生新代次，各层保留权重与全部入选 ID。逐层校验引用属于且覆盖输入，不截断或漏项。仅终稿结构合法且只漏引时，可把缺项的已发布逐条摘要与自身引用列为补充简讯并重新全量校验，不给无关句子补挂引用。
- 北京时间次日 08:00 起自动检查最近两个到期日和已发布日期，其他日期按需手动生成。日报和补抓到期等待 60 秒后与实时采集同级。入队固定输入哈希，重试复用已完成批次，输入变化则停止。请求使用批内短编号，持久化前还原原始 ID，结构或引用错误每批最多纠正一次。锁内复核快照后自动发布，不需人工审核。新增入选新闻时保留旧日报直至原子替换。恢复旧日报要求原任务成功、原版本已发布、配置和 SKILL 匹配、引用完整且无其他当前日报。同代次失败或取消不自动重试。

## 开发与强制验证

配置示例、启动命令和接口详见 `README.md` 的“配置与端口”“管理操作与 API”“验证”。API 和 worker 实际启动需获准环境。浏览器测试依赖锁定版 Playwright Chromium，人工登录和 VNC 集成另需 Xvfb、x11vnc。

| 工作目录 | 代码交付必跑检查 | 验收要求 |
| --- | --- | --- |
| `backend/` | `uv sync --locked`、`uv run ruff check .`、`uv run ruff format --check .`、`uv run pytest -q -m 'not integration'` | 检查静态规则、格式和普通测试 |
| `backend/` | `uv run alembic upgrade head --sql` | 仅离线生成 SQL，核对六张业务表及版本表、三源种子，无外键和破坏性语句 |
| `web/` | `pnpm install --frozen-lockfile`、`pnpm lint:check`、`pnpm test --run`、`pnpm build` | Vitest、vue-tsc 和 Vite 构建均须通过。`pnpm lint` 会自动修复 |
| 根目录 | 修改部署脚本时运行 `python3 deploy/test_deployment.py -v`，渲染的 unit 用 `systemd-analyze verify` | 隔离替身检查不代表已上线 |

隔离集成从 `backend/` 运行 `uv run pytest -q -m integration`。须由操作者显式提供 `NEWSLENS_TEST_DATABASE_URL` 和 `NEWSLENS_TEST_REDIS_URL`，仅迁移与清理 `newslens_test` 随机 schema 和 DB14 自有测试前缀。VNC 测试不能与业务浏览器并行。真实外站探测另需明确授权并设 `NEWSLENS_LIVE_SOURCE_TESTS=1`。缺连接报告阻塞，收集、单测或模拟上游均不能代替真实验收。

## 本机部署边界

- 端口沿用 `/docker/.env` 登记，仅回环。API 15040、Web 开发或预览 15041、只读 VNC 15042、接管 VNC 15043、15044 预留。生产 Nginx 直接读取 `runtime/current/web/dist`，不开放 VNC。`PUBLIC_BASE_URL` 须匹配实际 Origin。
- 按用户授权，本项目修复或修改代码后默认自动部署生产，用户当次另有要求时从其要求。纯文档整理不触发部署。先核对工作区范围、在途任务和人工接管，再由根 `./start.sh` 检查并切换本地构建。核验进程构建身份、API 就绪、worker 新心跳和公网，复查切换期间在途任务，交付时附可查看的页面链接。
- `start.sh`、`stop.sh`、`status.sh` 仅管理 `newslens-api.service` 和 `newslens-worker.service`。`--systemd` 只前台运行，不重建、不取部署锁、不调用 systemctl。配置与 Profile 不复制到构建。授权仅涵盖上述部署与脚本自带的失败恢复，不回退数据库，不含独立停机、Nginx reload、共享服务、业务清理或 Git 提交推送。
