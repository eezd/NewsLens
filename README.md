# NewsLens

公开阅读的财经新闻分析与日报项目。原始新闻与 AI 分析分开保存，公众阅读分析结果而非转载全文。路线：**框架 → 采集 → 阅读页面/RSS → AI 接入与自动闭环**。

## 日报自动发布（2026-12-19）

- `/#/admin/reports` 按采集源的发布时间选择北京时间当天的新闻，含当天零点，不含次日零点。采集、入库和分析时间不改变归属。次日 08:00 起按已有有效分析汇总，引用校验通过即公开展示，无需审核。此前记录中的全天列表覆盖、正文和分析全部齐备要求已取消。
- 常驻 worker 优先检查最近两个到期日和已经发布过的日期。更早且未发布的日期可在管理页按日生成，避免首次启用时批量计费。没有开启来源、没有入选分析、未启用日报 AI 或尚未到期时不生成。日报和详情补抓在可领取后等满 60 秒，与实时增量按入队顺序领取。
- 空正文和访问受限记录从新闻列表隐藏，缺少有效分析的新闻跳过。`ACCESS_RESTRICTED` 不能单独证明付费。启用来源的 `EMPTY_DETAIL` 在回补范围内自动补抓，每批最多 20 篇，每篇最多 3 次，间隔至少 15 分钟。仍为空时继续隐藏，可从来源管理手动补抓。恢复全文后按已有配置进入分析。
- 模型只接收本批的短引用编号。服务端还原真实 ID 并验证每一批的引用全集。若终稿格式正确、没有未知引用，只漏掉部分新闻，程序将这些新闻的已发布逐条摘要及各自引用列为“补充简讯”，再核对全部引用。其余结构或引用校验失败后复核租约并用原输入纠正一次，不传回失败输出。新增入选分析时保留已发布版本，到新版发布时原子替换。已引用原文修订、作废或确认付费仍会使相关日报失效。

## 免费新闻采集及分析纠错（2026-12-16）

- 本规则替代此前保留付费列表元数据的策略。华尔街见闻、财联社和金十的明确付费条目只参与列表时间覆盖，列表能判定时不请求详情。详情首次判定后删除对应原文和分析，保留任务历史，在 `app_settings` 保存 `crawl:paid:` 加来源和文章 ID 的哈希。后续采集跳过该标识，即使文章后来转免费也不会自动恢复。未知受限、正文为空及网络错误不按付费删除，仍需核查覆盖缺口。
- 切换版本后须复核旧 worker 在清理与切换之间重新写入的付费记录。新代码在业务查询中排除明确付费的旧记录，不在启动时批量删除数据。
- v4 逐篇分析遇到结构校验失败时，在同一任务中校验租约后最多再请求一次。仅使用原输入、原规则、受信字段名与校验类型重新生成，不传回失败输出。成功时合计两次用量，再次失败仍须显式重试。旧版分析不做结构纠正。网络错误和上游拒绝请求按任务退避，日报纠错规则见上文。

## 代码托管

- 公开仓库：<https://git.134333.xyz/eezd/NewsLens>；稳定分支 `main`、开发分支 `dev`。后续日常开发在 `dev` 进行，稳定交付后将 `main` 同步回 `dev`；commit、push、部署仍分别需要明确授权。
- GitHub 分发目标为 [eezd/NewsLens](https://github.com/eezd/NewsLens)。普通 push 不运行 CI、发布、GitHub 同步或本机部署。手动同步从 Gitea 读取 `main` 和 `dev`，分别写入 GitHub 同名分支，保留两条分支各自的历史。未提交或未推送的代码不在同步范围内。
- `.env`、浏览器 Profile、`var/`、`runtime/`、依赖目录和构建产物不上传。`MEMORY.md` 是本机交接记录，保留在本地；下文对它的引用用于本机运维历史，不属于新克隆仓库必需的运行文件。

### 从 Gitea 手动发布

将 `.gitea/workflows/release.yml`、`scripts/` 中的发布与同步控制器、启动器、安装说明和 `deploy/Dockerfile.release*` 一并安装到可信 `main` 后，在 [Gitea Actions](https://git.134333.xyz/eezd/NewsLens/actions) 选择 `Manual release (NewsLens)`。控制分支固定为 `main`，填写远端来源分支（默认 `main`），可选填该分支历史中的完整小写 SHA。实际开始执行时冻结提交，版本取提交者 UTC 日期和 SHA 前八位。发布只写 Gitea，GitHub 同步需另行手动执行。

- `docker` Runner 需要 DIND、支持 Linux amd64 和 arm64 的 Buildx、能单独复制 OCI 索引的 Skopeo，以及读取源码、写入 TAG、Release 和 Registry 的 `RELEASE_TOKEN`。未完成版恢复还需原任务日志和版本级包权限。两个手动工作流共用 `newslens-delivery` 并发组。被平台取消的等待请求需重新发起。
- 联网阶段只按可信控制提交预装锁定依赖。候选项目在独立、断网、非 root 的容器中运行后端普通测试、离线 SQL 核验、前端检查、测试、构建和交叉编译。后端依赖清单与锁文件必须与控制提交一致，前端离线缓存必须包含候选依赖。新依赖需先在可信控制代码中准备好。
- Linux、macOS、Windows 各提供 amd64 和 arm64 包，含 Go 启动器、静态网页和 [安装说明](scripts/INSTALL.md)。需 Docker 运行同版 Linux 后端，数据库及 Redis 另备。包名为 `NewsLens_<版本>_<系统>_<架构>`，Windows 用 ZIP，其余用 tar.gz。单份附件上限 32 MiB。`build.json` 记录实际验证范围，交叉编译不代表六种原生环境均已运行。
- `git.134333.xyz/eezd/newslens` 先上传 `<版本>-amd64` 和 `<版本>-arm64`，再复制 `<版本>` 索引。为满足代理单次请求 100 MiB 上限，超过 64 MiB 的镜像层通过 Registry 分块上传，每块核对偏移，提交整层时核对摘要。逐件下载并校验附件、认证及匿名双架构清单后才转正式，最后写入并读回 `release-complete.json`。只有已验收的 `main` 版本可按提交祖先顺序推进 `latest`。没有 Git `latest` 标签。
- 同版已完成时复用原件。未完成时新建一次运行，填写原分支和原完整 SHA。控制器先核对旧任务终态、可信解析日志、TAG、附件和镜像归属，替代构建通过后再复核并清理该版本。证据不足、内容冲突或删除结果不明时停止，保留现场。不要直接重跑原任务来清理同一 run 的产物。

本地控制器回归可用 Python 3.13 和 PyYAML 执行 `python3 -B -m unittest discover -s scripts -p 'test_*.py'`。测试使用临时 Git 仓库和模拟服务，不触发远端发布。

### 从 Gitea 手动同步 GitHub

1. 首次接入时，将 `.gitea/workflows/sync-github.yml` 和 `scripts/sync-github.py` 安装到 Gitea 可信 `main`。在 GitHub 目标仓库关闭 Actions，避免两端重复运行。Gitea 需要在线的 `docker` Runner 和可用的 `RELEASE_TOKEN`、`MIRROR_TOKEN` 两个 Actions Secret。前者用于读取 Gitea 源码、草稿与原件及维护已验收镜像的 `latest`，后者使用 GitHub classic PAT，需能核对仓库与 Actions 设置、快进推送和读写 GHCR。不要把本机登录凭据写入项目。
2. 在 [Gitea Actions](https://git.134333.xyz/eezd/NewsLens/actions) 选择 `Manual GitHub sync (NewsLens)`，从 `main` 手动运行，无需填写参数。控制器仅补齐缺失或可快进的分支及可达的合规 TAG，遇到分叉或同名冲突停止。不会合并 `dev` 到 `main`，也不会构建新版本。
3. 正式版本需要 Gitea 的六个平台包、`SHA256SUMS`、`build.json`、`release-complete.json` 和已核验的双架构镜像。同步保留原始附件字节，完成证明只留在 Gitea。创建 GitHub 草稿前将正文中本仓库链接转换为 GitHub 链接，源码文件和目录按 Git 快照区分，保留提交、比较区间、查询参数、锚点及其他仓库链接。重跑复核既有内容，不覆盖冲突的正文。
4. 首次创建 `ghcr.io/eezd/newslens` 时，包默认私有。确认公开范围后在包设置中单独调整为 Public，再重跑工作流验证匿名读取。核对运行结果中的分支、Release 附件和双架构镜像验收状态。无正式版本时仅同步合规 Git 引用，仍会检查两端是否存在未识别的 `latest`。

本地离线回归使用 `python3 -B scripts/test_sync_github.py -v`，通过临时 Git 仓库和模拟 API 检查同步行为，不访问远端。

## 当前状态（2026-12-13）

**历史版本已部署：AI 分析进度与时间范围回补。** AI页新增新闻标题、发布时间、真实执行阶段、每5秒可见页刷新及范围统计。常驻worker在实时AI启用时自动补齐按发布时间计算的最近48小时缺失分析；管理员可选择更早起点，手动回补至点击时刻。仅入队已有全文的合规新闻，跳过当前已分析、废稿、明确付费及同代次已尝试任务，失败/取消不自动重建。不修改模型/Key、并发或来源开关。

**历史线上构建（2026-12-13）**：`20261213T153038Z-d2a531bb`（SHA256 `b79177429324f073423bd69f79ee025d524d16f505c747256436d3b2a0840189`）。两项目systemd unit已安装、active/running/enabled，候选身份/API就绪/worker新心跳和unit验证通过。公网首页入口JS/CSS及含回补的新AI页chunk与候选一致，月历/两份RSS200、匿名管理队列和进度接口401。流水线345非集成测试（56 deselected）、129前端测试、locked/frozen依赖、Ruff101文件/lint/type/build1811和离线Alembic通过；56集成仍缺专用连接未执行。宿主原缺unit、Playwright Chromium及系统库，本轮补齐既有运行依赖后上线；未改Nginx或执行在线迁移。

三来源和实时AI保持启用、日报AI停用；新worker已自动补分析，部署后只读快照为1256原文、171当前分析，分析任务181成功/10排队/4执行中（是动态历史快照，不代表全部完成）。未手动提交回补或发布样本。该部署是本地工作区构建，不把产物清单冒充Git绑定证明。2026-12-13已在Gitea重新建立公开仓库 `eezd/NewsLens`，沿用本地既有完整历史及 `main`/`dev` 分支，本轮增强仅提交到 `dev`，`main` 保留原稳定提交、不自动提升；未重建PostgreSQL。前一基础队列构建为 `20261212T075420Z-b9047dbb`。

**前轮收尾版本已部署（2026-12-12）**：自动实时采集、手动回补分离、管理员废稿、80/20评分、事件聚合和两份v4 SKILL已在 `dev` 以 `512c3ef` 提交、推送并上线，`main` 未变。构建 **`20261212T050330Z-806a0053`**，产物 SHA256 **`40d2d7a32df20faf19ad2610e6fe6da79b6c296c3e4479902864eb8850f06e83`**。现有构建清单不自动写Git SHA，部署后已逐文件核对后端/SKILL与提交源码，不能将清单空字段当作Git绑定证明。下文旧构建及“未部署”均为当时历史。

两服务active/enabled，实际进程身份、API就绪、worker新心跳、渲染unit检查通过；本机HTTPS首页与候选字节一致，公网首页应用资源引用及入口JS/CSS与候选一致（Cloudflare另注入统计脚本，不宣称公网整页字节一致），月历及两份合法RSS返回200，匿名管理接口401。三来源保持启用，自动实时周期已有成功任务；未手工创建采集/历史回补任务、未启用AI、未发布评估样本、未执行在线迁移。部署后只读快照1131原文、0分析/日报，两AI仍关闭；该数值随自动采集变化，不代表完整历史已验收。

本轮部署流水线实际通过：locked依赖、Ruff check/format（99文件）、后端337项非集成测试、前端frozen install/lint及119项测试、vue-tsc/build（1807模块，仅既有PURE警告）、离线Alembic。55项PG/Redis集成测试仅collect，缺少显式专用连接，尚未执行，不能宣称全链路验收。

**新版v4真实模型评估**：以12月10日固定194篇原文重新分析，194篇通过结构校验，187篇入选并聚合为177组，分三批64/63/60篇。模型 `gpt-6.1-sol`，实时Chat/low、日报Responses/high；本轮预算下真实调用成功，最终汇总184.35秒。总用量1,152,550 tokens（含思考输出）。最终模型原稿只引用180/187，已被校验拒收；本地人工校订样本覆盖187个ID、正文6235字符，不作为无人值守生成成功或正式发布。仍有自行推算数字、篇幅和引用归属问题；保留完整性失败关闭，不在本次收尾追加新功能。财联社2篇正文待补、部分来源无全天覆盖证明，因此这只是固定样本评估。正式库未写入评估分析或日报。

### 前轮本地实现及评估记录（以下“未部署”描述为当时状态）

**最新工作区（2026-12-12，未部署）：新分析星级按金融内容分80%、来源权重20%四舍五入。** 最终星级不超过4不公开；日报额外排除金融内容分不超过4的分析，避免高来源权重让无实质财经影响的内容入选。过滤不删除分析，不修改历史评分。公开页仍按上海发稿日和严格事件标识归组，日报在分批前另做事件聚合。来源权重不代表事实可信度。

新分析包 v4 要求标注主事件阶段和 3–6 个关键词。日报支持恢复因晚到新闻失效、筛选后输入未变的已发布版本；后台分列原文、已分析、入选和过滤数量。实时、日报中间批次和最终汇总分别使用独立请求预算；后续v4真实评估结果见上方当前状态，不能据一个模型推断所有上游均支持。

**12月10日离线回放**：用上轮194篇分析的原内容分和来源权重8重算，恰好排除募款、科协任职和无经济影响依据的气候预测。相同191篇入选包按原严格匹配得187组，现为177组，四批58/57/58/18个ID无重复、无遗漏。未重新调用模型；以下旧样本日报不是新规则的生成结果，不能据此判断实际篇幅、耗时或token节省。

**历史评估：12月10日扩围结果（旧评分及聚合规则，北京时间）**：按只读固定快照分析华尔街见闻100篇、财联社82篇、金十12篇，共194篇，最多4并发；三源现有权重均为8。194次首次结构通过，6篇要点过长，经SKILL加强单事实/20–30字目标后重生成，最终无单要点超过45字、无整包正文超过500字。原文409633字符压为包正文58685字符（约减少85.67%，不含JSON/引用等协议字段，不是token对照）；保守预归为190组，未保证所有同义事件均归并。日报分四批覆盖全部194个ID，再生成8栏目52条的本地报告；最终194个引用无遗漏或未知ID。中途发现无依据黄金价格，已加强逐数字依据规则，重做问题批及最终日报；最终数字候选检查无新候选，不等于逐字事实零误差或外部核真。

本次大日报暴露SSE累计传输超2MiB的问题，已改为逐事件读取、单事件/结果2MiB与总传输16MiB分开限额。最终汇总178.71秒，接近180秒超时；条目正文4726字符仍超2500字提示目标，尚不能宣称大规模生成稳定或硬长度达标。三源权重8使194包最终均8星，其中3包内容分<=4仍按既定权重下限保留，没有擅改评分规则。**财联社另有2篇待补正文，华尔街见闻与财联社无全天覆盖证明，1篇金十明确付费内容排除，因此本次不是完整正式日报，未发布。** 后端302普通测试、前端119测试及构建通过；55项集成仅collect，缺显式连接未执行。产物位于本机 `/tmp/newslens-day-20261210/`，最终报告 `daily-v4/daily-report.md`、完整包 `analyses.md`；两份SKILL及请求处理改进仍未提交、推送或部署，未写正式分析/日报或代改配置。

前轮小样本历史：此前Qwen 2B样本未能稳定返回结构化且准确的分析，用户后改用 `gpt-6.1-sol`：实时Chat/low、日报Responses/high。本轮强化条目与主体计数区分、整包篇幅、估算归属及事件标识一致性。同一批8个请求（最多4并发）全部结构通过，包正文从4955减至2467字符；会议多角度及权重对照从分散的4组归为1组。后续真实财联社/华尔街见闻会议解读也成功归组，仅“昨日”且无明确日期的文章仍单独保留。评级样本不再把11条评级写成11家机构，末轮要点最长37字符；字数为提示词目标，程序不截断事实，不能据小样本保证所有输出。日报非流式请求曾HTTP400，改用标准Responses SSE后，最终9个去重原文分析包预归为7组，39.29秒返回完整样本日报并通过全部9个ID引用校验；多角度会议段仍超过260字提示目标，尚无硬长度保证。后端295普通测试、前端119测试/构建通过；55项集成仅collect，缺显式测试连接未执行。两份SKILL在 `backend/skills/`，实现和前轮采集改造均未提交、推送或部署；测试不写正式分析/日报、不代改配置，不代表全日覆盖或生产发布验收。

**前一项工作区变更：自动实时采集、手动回补分离及管理员废稿已本地实现，尚未提交、推送或部署。** 常驻 worker 为启用来源约每60秒安排新实时周期，首轮只取最新窗口建立基线；历史回补只手动入队、每三页让出通道，实时优先。财联社超出官网可见窗口的历史不再尝试寻找未验证入口，扫描无法衔接时记录缺口、不冒充完整。华尔街见闻正文改用官方 `articles/{id}?extract=1`；网页500不等于废稿，单篇500保留 pending 但继续列表。管理员可填写原因确认废稿，保留原文/元数据，排除AI、日报和公开结果；列表重扫不能恢复废稿。网络故障和429仍停止当前段，不能绕限流。**线上仍是下述旧构建，没有因本次本地开发开启自动采集或修改任务。** 本轮后端269普通测试、前端118测试与构建通过；54项PG/Redis集成仅收集，缺显式测试连接未执行，详见验证节。

一期框架及三来源抽样已通过；**第三阶段公开日历、阅读页面和 RSS，以及第四阶段 AI 配置/请求与管理页已部署于 https://news.134333.xyz/**，并已上线 Stitch 界面与完整业务接入版本，当前构建 `20261211T065813Z-bc2ba5ab`，产物 SHA256 为 `b343409b3b721c16f4b4055556ec966d4ffc1f8e9c24dc9c186b0195c5d10e39`。该次上线核对两服务active/enabled、实际候选进程身份、API就绪和worker新心跳，公网HTTPS首页字节与候选一致，月历及两份合法RSS200，匿名管理接口401；手机布局与阅读交互另有历史真实验证及隔离页面测试。该次部署未执行在线迁移、创建采集任务或调用AI，不能宣称三来源完整历史覆盖。部署后当时的只读快照：财联社98、华尔街见闻521、金十2333原文，0分析/日报/活动任务、两AI关闭；来源权重默认5，实时最大并发保留现有配置4。

- **日报权重回退去重修复已部署（2026-12-11）**：日报快照同时包含来源权重及既有 `AppSetting.version`（无配置为0），因此 **5→10→5** 的最后一次设置不再复用第一次的已完成任务。自动调度和手工生成均按新版本入队；同一版本下已失败或取消的任务仍不自动重试，不删除历史任务或放开永久去重。新增三种终态回归及快照版本检查；本轮后端locked/Ruff/格式检查、**244普通测试 /52 deselected**、离线Alembic七表无FK/破坏语句通过，前端frozen/lint/**113测试**/type/build1807通过，仅既有PURE警告。部署预检另暴露认证守卫测试的NProgress真实退出定时器跨DOM销毁运行，现已在该测试中使用可控定时器并完整执行退出清理，新增真实进度条无残留回归，不跳过守卫或削弱异常检查。52项集成因缺显式测试连接未执行。代码已在当前 `dev` 提交、推送，并与来源权重及金十栏目纠错一并部署；构建身份和真实检查见上方当前状态。

- **来源权重已部署（2026-12-11）**：在“新闻来源”卡片显示权重并独立编辑整数 **1–10，默认5**。仅作为AI按SKILL生成逐条分析和日报时的侧重点参考，权重越高越应关注；不代表事实可信度。该已上线版本保留全部分析输入；本地新v3增加<=4质量门，规则见上方当前工作区说明。既有 `app_settings` 以 `ai:source-weight:{source}` 独立保存，不改变采集启停、回补断点、请求限流、任务优先级、模型/Key或测试状态，采集中也可保存。逐条分析使用生成时读取的权重，不自动重做已有单条结果；日报把权重及设置版本纳入快照，在每层分批保留权重，并在发布前复核，拒绝混用。当前验证计数见上项；52项集成缺显式测试连接未执行，也未调用真实AI验证生成效果。

- **金十栏目纠错代码已部署，旧栏目数据已另行清理（2026-12-11）**：目标为 [热点头条 `/53`](https://xnews.jin10.com/53)，此前 `nav_bar_id=28` 是错误栏目。官网脚本和限流匿名API两页已核实 `nav_bar_id=53`，首页20条ID与目标页面逐条一致。先清理过2326条；代码上线前旧版又采入的2333条，也已在用户另行授权后清理，其他来源、凭据/Profile及历史任务不变。金十保持启用，随后通过真实 `/53` sample 任务保存3篇ready并使适配器就绪；不把抽样当作全历史验收。新代码使用 `nav_bar_id=53` 和 `jin10_hot53_v1`，不混用其他栏目的页码、高水位和覆盖证明；免费与VIP/PLUS排除规则保持。

- **实时逐条分析最大并发及清理修复已部署（2026-12-11）**：管理页“实时逐条分析”可独立设置1–32（默认1），保存在既有 `app_settings` 的 `ai:realtime:concurrency`，不修改模型/Key/SKILL快照或测试/启停状态。独立分析池动态读取设置，调低不取消在途任务；PostgreSQL短事务锁和有效租约计数限制多worker的分析总量。采集/日报general与登录login通道仍各一槽，`--once`仍总体最多一个任务。审查发现“配置故障先开始清理，随后SIGTERM/其他通道故障”会重复取消子任务，现以shield保护清理且等待全部子任务退出；两个交错回归先红后绿。已用既有 `./start.sh` 上线 **20261211T053424Z-134dad42**：后端locked/Ruff/格式检查85文件、**225普通测试 /51 deselected（12.99s）**、离线Alembic七表无FK/破坏语句通过；前端frozen/lint/**108测试**/type/build1804通过。两服务active/enabled，候选身份/API就绪/worker新心跳、HTTPS首页及新AI页面资源一致，月历/RSS200与匿名并发/任务/浏览器接口401通过。正式只读核对最大并发仍为默认1、两AI关闭、0活动任务/无浏览器、2945原文/0分析日报；未更改正式配置、启用AI、触发采集或提交推送。**51项集成仅收集，缺显式专库/Redis连接未执行**，真实PG多worker领取上限及已认证管理保存仍未作生产验收。

- **worker退出清理修复已部署（2026-12-11）**：SIGTERM只通知退出，统一取消general/login通道并等待真实execute与浏览器清理完成，不再重复取消父子任务。新增真实退出链回归，覆盖重复SIGTERM、队列故障和心跳故障，确认context/Profile先于共享资源关闭。构建 `20261211T044206Z-88127eed` 已上线，两unitactive/enabled，候选身份/API就绪/worker新心跳、HTTPS首页/月历/RSS和匿名管理401通过。后端 **212普通测试 /49 deselected（5.48s）**、前端 **106测试**及静态检查/构建通过；49项集成仍缺显式测试连接未执行。未新建采集或AI任务，未在线迁移或导出Token。

- **仅采免费金十及浏览器独立租约已部署（2026-12-11）**：用户明确允许停止重复回补后，取消当时运行的金十回补段，等待 worker 退出清理，再使用既有 `./start.sh` 切换构建 `20261211T041653Z-48c71d37`。VIP/PLUS跳过正文请求、补抓、AI和日报缺口；Playwright只接独立租约回调，不持有来源限流器，HTTP采集限流不变。两服务active/enabled，候选身份/就绪/新worker心跳和HTTPS首页、月历、RSS、匿名管理401通过；核心9模块与候选一致。流水线后端 **209普通测试 /49 deselected（5.46s）**、前端 **106测试**及lint/type/build通过。49项集成缺显式测试连接未执行。部署后0活动任务、无浏览器会话、两AI关闭；金十2326条列表记录=1262ready/592pending/472明确付费，472条从业务范围排除但未删除。首次列表扫描已覆盖11月1日起点，592条免费正文缺口仍在，不能宣称全文回补完成。未自动重建采集、导出Token、调用AI、在线迁移或提交推送。

- **金十登录/采集解耦及401上下文修复已部署（2026-12-10）**：Playwright 仅人工登录及官方 SDK 验证；列表、分页和正文改为官网 HTTP API，不启动采集 Chromium、无浏览器兜底。Token 以独立 AAD 的 AES-GCM 密文保存在现有 `app_settings`，复用 `AI_MASTER_KEY`；worker 普通/登录各一槽。仅实际携带 Token 的 API 请求返回 HTTP/JSON 401 才允许作废对应凭据；跨 origin 剥离 Token、跳回原站或安全重试后无 Token 的401只标记访问受限。新增10项回归覆盖这些路径。未新增依赖、表或迁移，真实账号 Token API、会员全文和正式回补仍未验收；部署后 HTTP 凭据状态为 `missing`，不自动导出旧 Profile，也未自动采集。

- **此前八项全功能审查修复已一并部署（2026-12-10）**：包括专库 URL 校验、AI 队头阻塞、连续采集覆盖、PNG 验证码、反代访客独立限流、AI 超时、RSS SQL 限量及首页 hash 链接。本站 Nginx 已安装专用访客头覆盖与200秒读取超时，正式 `TRUSTED_PROXY_IP=127.0.0.1` 配套加载。API/worker active/enabled，HTTPS 首页与新管理资源和候选一致；ready/月历/两份 RSS、PNG 验证码、匿名管理接口401及1440/390页面登录保护通过。部署后仍622原文（金十3）、0分析/日报、0活动任务，两AI关闭；未在线迁移、创建登录或触发采集/AI，未提交/推送。后端 **189普通测试**、前端 **106测试**及构建、部署替身 **5项**通过；缺显式测试连接，48项集成仍未执行。

- **金十登录校验修复已上线（2026-12-10）**：官方 SDK 缺失、请求拒绝/失败、30秒超时、页面执行错误分别显示，不再全部冒充未登录。只把 SDK 认证成功作为放行依据；明确的未登录/过期提示才打开官网扫码框，其他异常保留同页等待，管理员可显式再次验证，不自动刷新/跳转或重试。管理员浏览器状态仅新增白名单 `login_check`，不返回原始错误、用户资料或认证数据。新部署代码在正式同一 Profile 上实测返回 `authenticated`，证明登录已保存；原会话错误已被旧代码吞掉，无法追溯其具体原因。部署前无活动任务，locked/Ruff/**114普通测试**/离线Alembic、前端frozen/lint/**99测试**/类型检查/build通过，API/worker与公网资源一致性检查通过；缺显式测试连接，未重跑数据库/Redis/VNC集成。诊断任务已明确结束，不伪造正常登录任务成功；来源的人工恢复标记仍须通过正常登录任务显式验证清除。金十回补超时仍是独立问题，本次不自动重新采集。
- **金十手动登录会话保留修复已上线（2026-12-10）**：已有登录不再立即结束任务，仍进入最长15分钟的人工等待；只有管理员点击“撤销输入并验证恢复”且认证成功后才正常结束，超时/取消/租约失效仍退出。未登录仍打开官网扫码框。部署前无活动任务，使用既有 `./start.sh` 仅切换API/worker；locked/Ruff/100普通测试、离线Alembic、前端frozen/lint/92测试/类型检查/build通过。公网首页/ready/月历/RSS及1440/390登录保护通过；未创建正式登录任务或请求新闻/AI，缺显式测试连接未重跑数据库/Redis/VNC集成。此修复不代表金十回补超时已经解决。
- **CoinDesk 已于2026-12-10按用户要求彻底移除**：来源枚举、适配器、域名白名单、页面选项及初始化种子已清除，正式库的专属来源配置已删除，三个限流键无残留；当前只支持华尔街见闻、财联社、金十。其他来源数据及任务未被清理，历史设计包和旧构建作为历史保留。
- 已有真实管理员认证、六张无外键表、独立 worker、两份 SKILL、最小公开阅读与管理入口。
- 已接入三来源适配器、自动实时增量（本地新实现）、手动历史/待补全文任务、任务取消、同源排斥、租约 fencing、新闻版本幂等及原子分页断点。实时首轮只取最新窗口，后续与高水位衔接；每批最多三页，未达边界时原子生成同周期后继任务，历史回补优先级较低。详情补抓每次最多20条。另有固定首页最多3篇的 `sample` 抽样，不推进断点或证明历史覆盖。
- **浏览器原生网络已上线**：取消浏览器全部 HTTP/WebSocket 网络拦截与逐资源节流，使用 Chromium 原生加载与缓存。仅 HTTP 采集仍保留连续窗口、最短间隔、429 冷却及故障失败关闭，详见下节。登录 POST 不自动重试。
- 金十登录使用独占的 persistent Playwright Profile + Xvfb + x11vnc + 鉴权 WebSocket + noVNC；HTTP 采集链路不使用该 Profile。官网真实 APP 扫码框已生成；2026-12-09 正式登录任务经官方 SDK 强刷认证成功，并验证保留 Profile 可复用登录。**会员权益与会员全文仍未验收**，不把预览当全文。旧 Profile 不自动导出凭据，需管理员显式创建登录任务。
- 三期公开月历可选日/切月，展示当日分析分页和日报入口；分析/日报阅读页分别呈现事实、影响、不确定性与逐条引用，支持手机布局及独立故障重试。阅读日期/页码保存在 URL 查询中，快速切换拒绝旧响应覆盖。
- 提供分析与日报两份 RSS 2.0，每份最多100条当前已发布结果，稳定 GUID、绝对站内阅读链接与 XML/HTML 双层文本转义；修订替换同一新闻/日期的条目，不输出原始新闻或内部元数据。分析订阅在数据库查询中限取最新100条有效当前结果，不先读取全历史或生成全历史 ID 参数列表。
- 第四阶段 AI 配置/请求与管理页已完成本地隔离验证并部署到线上，首次四期构建为 **20261209T084348Z-1d5c0c56**（历史）。当时后端全量 **80 passed / 5 skipped**，前端 **64 tests** 及 lint/type/build 通过；不作为本轮 Stitch 集成验收。**当前两条 AI 链路均未启用；`AI_MASTER_KEY` 现已设置、格式校验通过，并重启 API/worker 加载，可在管理页保存上游 Key。尚未请求真实 SUB2API 或处理正式新闻。** Qwen 3.5 2B 量化模型仅允许 Chat + off，必须由探测响应证明 `reasoning_tokens=0` 才能启用；本地 mock 通过不代表真实模型能力。

### 浏览器原生网络与 HTTP 限流（2026-12-10，首次部署记录）

按用户明确要求，`backend/app/crawling/browser.py` 不再注册 HTTP/WebSocket 路由，也不禁用 Service Worker。页面、JS/CSS、图片、字体、接口、重定向和 WebSocket 均由 Chromium 原生处理，缓存遵循浏览器及上游响应规则；已移除先前的 `static_cache.py` 应用层缓存，不再手工取源或替换响应。

**2026-12-11 金十采集范围调整（已部署）**：按用户要求只采免费新闻，VIP/PLUS（含 elite_vip/super_vip，以及 `access.products` 指明的付费产品）不采正文。列表已有付费标记时跳过正文请求；详情才识别为付费则仅记排除标记，不保存本次正文。保留最小列表元数据用于时间覆盖，避免全付费列表页被误判为空页；既有记录及已保存正文不删除，旧 `products` 标记也会直接排除。明确付费内容不再补抓、不入 AI/管理新闻列表/公开分析/RSS，也不计入日报正文缺口、受限计数或输入快照；当时未知受限、免费正文缺失和来源覆盖不全会阻止日报发布，现已取消这一要求。回补起点仍是 **2026-11-01 00:00（UTC+8）**，不会因跳过付费条目而改变。

**2026-12-11 浏览器边界强化（已部署）**：所有 `BrowserRuntime` 调用仅传独立 `lease_guard` 回调，不再持有 HTTP 来源限流器；金十人工登录任务不再创建 `SourceLimiter`。此前浏览器虽然不扣额度，但租约校验仍借用 `limiter.guard`；现在租约与请求限流彻底分离。扫码框、SDK 验证、Token 导出和其他 Playwright 页面均不读取来源额度/最短间隔/冷却；HTTP 采集 API 的请求、跳转和安全重试仍按原规则限流。管理员认证防暴力限制、浏览器权限和任务租约保持有效，不能取消上游官网自身限制。本项首次本地验证后端192普通测试、前端106测试及静态检查/构建通过；随后与仅采免费规则一起部署，流水线后端209普通测试、前端106测试通过。49项集成缺显式专库连接未执行，浏览器解耦首次上线构建为 `20261211T041653Z-48c71d37`，后续worker清理修复已升级至上方当前构建。

**浏览器不再逐资源执行来源域名检查、Redis 计额、最短间隔或共享 429 冷却，也不阻断媒体/字体/图片。** 任务操作边界仍核对租约与心跳，不可信详情 URL 仍在导航入口检查；保留管理员认证、Profile 0700/独占、同页暂停/人工接管/先撤权再恢复、断线不自动恢复与数据提交 fencing。原生网络也意味着页面脚本可以建立网络连接（包括本机连接），不再承诺原先的逐请求网络隔离。上游登录、限流及付费权益仍须遵守。

来源卡片的“请求限流”已明确标为**仅 HTTP 采集**。每分钟请求数 **1–600000（60万）**、最短间隔0–60000毫秒、默认30次/分钟和1000毫秒不变；连续60秒窗口固定，0毫秒不关闭窗口或上游429冷却。HTTP 采集的每次实际请求、跳转与安全 GET 重试计额，不是新闻篇数；此设置不再节流浏览器页面或子资源。

管理员 `GET/PUT /api/v1/admin/sources/{source}/rate-limit` 仍复用 `app_settings` 的 `crawl:rate:{source}`，不增加表或迁移。HTTP 限流器每次占额前读取已提交配置，等待时每秒重读；短数据库会话在网络等待前释放。保存不清空Redis窗口/冷却、不重置断点、不自动入队；HTTP 请求在数据库/配置/Redis错误时仍失败关闭。

本轮实际验证：后端 locked sync、Ruff check/format（67文件）、**96普通测试通过 / 43 deselected**、离线Alembic七表无FK/DROP/TRUNCATE；前端 frozen install/lint、**91 tests（7 files）**、vue-tsc/build1804模块通过，仅既有 `@vueuse/core` PURE 警告。新增本机真实Chromium测试以临时Profile和回环服务验证两次导航JS/CSS仅取源一次，重定向/Fetch/WebSocket正常、不占Redis请求额度且租约检查保留；未访问真实新闻或AI。旧缓存/拦截专测随功能删除，以原生网络、租约和输入边界回归替代。VNC集成中旧“页面WebSocket被阻断”预期同步改为原生可连接，其余只读、暂停和撤权断言保留；**本轮缺显式测试连接，未执行数据库/Redis/VNC集成**，不以普通测试替代。

用户随后明确授权部署，已在活动任务0、无人接管、两AI链路disabled后用既有 `./start.sh` 切换 `20261210T083910Z-a48af5bf`。流水线重新通过上述检查（后端96 passed / 43 deselected，2.45s）；API/worker active/enabled、候选身份/API就绪/新worker心跳通过。公网HTTPS首页与候选字节一致，ready/月历/两份合法RSS200，匿名限流接口401；真实Chromium1440/390首页、RSS与来源管理深链跳登录，无整页溢出/pageerror/外部资源请求。部署后只读快照622原文、0分析/日报、0活动任务，两AI disabled。仅切换本项目两服务，未在线迁移、改正式限流配置、重试回补或请求真实新闻/AI；**不能声称金十超时已解决或真实提速已验证**。旧全拦截/应用缓存构建 `20261210T072851Z-e7af7352` 及此前验证仅为历史，见 `MEMORY.md`。

### 管理页空筛选422修复与来源清理（2026-12-10 已部署）

日报页首次打开把未选日期发送成空字符串，触发后端日期校验422；新闻、任务页的空枚举筛选存在同类问题。已在三个业务API入口省略空筛选参数，保留有效筛选和分页，不放宽后端验证。新增回归使用Axios真实序列化URL验证初开、选择及清空；另验证只显示三来源，旧来源链接不再发送已移除筛选。已在活动任务归零后按既有授权运行 `./start.sh`，将修复及CoinDesk移除一起上线：Ruff/63文件格式、**74普通测试**、离线SQL七表及三来源种子、前端 frozen install/lint、**87 tests（7 files）**、vue-tsc/build1801模块通过。API/worker active/enabled，构建身份/API就绪/worker新心跳及公网检查通过，真实Chromium1440/390确认来源选项与登录保护正常。正式数据只读快照为622原文、0分析/日报、0活动任务；本轮未主动采集或请求AI。未配置显式测试连接，本轮没有重跑数据库集成；之前37项结果仅为历史。详见 `MEMORY.md`。

### Stitch 界面与完整业务接入（已部署）

已按 `stitch_newslens_web.zip` 重构公开阅读、登录和六个独立管理业务页，并补齐 SKILL 版本、评分分类及每来源设置。用户另行授权后已用既有 `./start.sh` 成功切换构建 **20261209T131701Z-d8e0e5d3**；本项目两服务 active/enabled，真实构建身份/API就绪/worker新心跳及公网/匿名鉴权检查通过。未在线迁移、主动采集或调用真实 AI。后端73项普通测试、前端80项测试及类型/构建通过；受控浏览器输出133张截图（含参考），无页面异常/未匹配请求/全页溢出，已人工核对主要布局，但不宣称像素相等。新增数据库集成已于2026-12-10在另行授权的隔离环境补验通过（新增4项、全量37项；5个可选真实外站用例未启用），不以历史结果替代；真实部署与验收记录见 `MEMORY.md`。

### 字号与可读性调整（2026-12-10 已部署）

按可读性而非原稿像素一致性统一公开页面、登录、六个管理页及弹窗；移除业务样式中的9–12px小字和移动端缩字。统一尺度位于 `web/src/common/assets/styles/stitch.scss`：

| 用途 | 字号 |
| --- | --- |
| 时间、状态、标签、哈希、辅助说明、紧凑操作 | 至少14px |
| 正文、新闻摘要、SKILL阅读/编辑、输入控件 | 16px |
| 卡片标题与分区标题 | 18–20px |
| 页面主标题 | 28px为基准，重点阅读标题按页面层级调整 |

移动端通过换行、重排与表格局部滚动适配，不缩小文字。已针对 Element Plus 进度条内联计算出的13.6px字号在任务页局部修正。浏览器脚本按实际 computed style 检查可见文字至少14px、输入控件至少16px；覆盖1440/768/390及弹窗、编辑、空/错态，109个实际场景、7797次可见文字/控件检查，违规0；连同参考共145张截图，无页面异常、未匹配请求或整页溢出。材料：`/tmp/newslens-typography-visual/{report.json,index.html}`。该结果为隔离夹具验证，不替代数据库集成。用户随后授权部署，已通过既有 `./start.sh` 切换 **20261210T050447Z-8a3a1b1d**：部署流水线后端73普通测试、前端80测试/lint/type/build通过；API/worker active/enabled、构建身份/API就绪/worker新心跳通过。公网HTTPS首页与候选一致，ready/月历/RSS200、匿名SKILL401；真实Chromium1440/390验证首页/RSS/登录回跳、body16px与辅助14px，无整页溢出/pageerror/外部资源。未在线迁移、采集或调用真实AI；数据库隔离集成随后已补验通过，详见验证节。

### 来源实测及限制

| 来源 | 已验证 | 当前限制 |
| --- | --- | --- |
| 华尔街见闻 | 公开 information-flow API；文章3787213网页500，但官方正文API加 `extract=1` 返回完整内容、付费标记均false | 本地已改官方正文适配，尚未部署；未知业务错误不当作删除，付费内容仍restricted |
| 财联社 | 官方页面与SSR正文；真实分页返回31/30/30/9/0条 | 官网当前只暴露最近约100条，未证明11月1日覆盖；不逆向签名，不用搜索冒充完整历史；后续实时积累 |
| 金十热点头条 `/53` | 脚本及匿名两页API核实栏目；已授权清除旧数据，真实sample保存3篇ready | 栏目代码已部署；只采免费，不能由小样本宣称历史和全文齐备 |

早期真实来源探测在隔离环境运行；随后经授权的正式小批抽样已保存9篇原始新闻，最新结果见 `MEMORY.md`。不能用少量样本或单张二维码替代三来源完整验收。

## 技术与目录

后端 Python 3.13、uv、FastAPI、Pydantic 2、SQLAlchemy asyncio、asyncpg、Alembic、redis-py、aiohttp、lxml、Playwright。前端沿用 Vue 3/TypeScript/Element Plus/Pinia/Axios/Vite/pnpm，新增 `@novnc/novnc` 及对应开发类型。首版不引入 Scrapy、Celery 或微服务；保留模板许可证和原有会话隔离机制。

```text
backend/app/main.py          API 工厂；不自动迁移、调度或开浏览器
backend/app/crawling/        HTTP transport/适配器/浏览器登录/存储/任务处理器
backend/app/crawling/jin10.py      金十官网 API 客户端；不启动采集浏览器
backend/app/crawling/jin10_auth.py 金十 Token 加密、代次失效和状态白名单
backend/app/api/crawling.py  采集操作、一次性票据与固定 VNC 桥接
backend/app/services/        认证、PG 队列、公开读取、RSS、日报发布条件
backend/app/db/              六表模型与异步资源
backend/app/crawling/realtime.py  实时周期调度、首轮基线、区间覆盖与缺口
backend/app/services/discard.py   管理员确认废稿与当前结果失效
backend/app/worker.py        独立 worker；实时采集调度与已启用 AI 补漏，历史仅手动
backend/app/ai/config.py     AES-GCM Key、配置/密钥快照与显式启用
backend/app/ai/client.py     OpenAI/Anthropic 请求、模型列表及思考输出校验
backend/app/ai/service.py    实时分析、完整日报与启用后的调度
backend/app/ai/skills.py     SKILL 加载、哈希和输出契约
backend/skills/              news-analysis / daily-report
backend/alembic/             冻结初始迁移，二期未新增业务表
backend/tests/              单测、隔离 PG/Redis/VNC 集成、显式站点探测
backend/app/ai/skill_store.py 不可变 SKILL 版本、对比、回滚与逻辑删除
web/src/pages/admin/        管理业务壳与子路由
web/src/pages/admin-*/      来源、AI、新闻、日报、任务、SKILL 六个管理模块
web/src/pages/home/         公开月历、选日列表/分页、日报与 RSS 入口
web/src/pages/reading/      分析/日报阅读、时间与来源、关联分析链接
web/src/pages/rss/          两份订阅链接与复制
web/tests/visual/verify-stitch.py 隔离浏览器交互、响应式截图与设计参考渲染
AGENTS.md / MEMORY.md        稳定约束 / 真实状态与接续入口
```

业务表为 `news_articles/news_analyses/daily_reports/source_states/jobs/app_settings`。无 FK、relationship、级联、触发器或跨表视图；保留必要主键、索引、唯一性，关联由程序负责。新增/修订新闻在同事务中失效对应旧分析和旧日报，不删除历史版本。

## 配置与端口

`/docker/.env` 已登记外部项目五对齐区块：

| 用途 | 本机回环端口 |
| --- | --- |
| API | 15040 |
| Web 开发/预览（二者不同时运行） | 15041 |
| x11vnc 只读 | 15042 |
| x11vnc 暂停确认后的接管 | 15043 |
| 预留，不监听 | 15044 |

项目不读取整个 `/docker/.env`；登记与本地配置保持一致，不变更其他服务。VNC 不对公网发布；只通过 API 的管理员鉴权 WebSocket 转发，桥接地址由服务器固定，客户端不能指定目标。

在 `backend/` 运行，要求 Python `>=3.13,<3.14`：

```bash
cd /srv/NewsLens/backend
uv sync --locked
# 仅 .env 不存在时复制；保留已有配置。
test -e .env || cp .env.example .env
uv run python -m app.cli hash-password
uv run playwright install chromium
```

密码命令使用隐藏交互；将哈希填入 `ADMIN_PASSWORD_HASH`，不要提交或粘贴配置。系统需已安装 `Xvfb`、`x11vnc`；本机已安装，不应由应用启动时自动安装。

| 配置 | 要求 |
| --- | --- |
| `DATABASE_URL` | `postgresql+asyncpg://.../newslens`，测试只用 `/newslens_test`；应用与在线 Alembic 共用专库校验，禁止 query `database=` 覆盖目标库 |
| `TRUSTED_PROXY_IP` | 默认不设置；仅允许 `127.0.0.1` 或 `::1`。仅当可信回环 Nginx 覆写 `X-NewsLens-Client-IP` 时显式设置，按真实访客限流；其他 peer 与普通 XFF 一律不信任 |
| `REDIS_URL` | 仅 DB14（包括查询参数 db）；业务键前缀 `newslens:` |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD_HASH` | 单管理员，无默认密码，标准库 scrypt |
| `PUBLIC_BASE_URL` | 默认 `http://127.0.0.1:15041`；必须与浏览器实际 Origin 一致，部署时显式修改 |
| `BROWSER_PROFILE_DIR` | 默认 `../var/browser/jin10`；目录 0700，flock 独占；生产 Profile 退出不删除 |
| `AI_MASTER_KEY` | 可选的 Base64 32 字节 AES-GCM 主密钥；启用 AI 或金十登录导出前必须配置，丢失后已加密 Key/Token 无法恢复；匿名采集不要求 |

`/docker/dev` 是共享服务。应用不会创建库、读共享凭据、启停共享服务或自动迁移。在线迁移另需授权；操作者安全注入显式 `DATABASE_URL` 后才手动运行 `uv run alembic upgrade head`，Alembic 不自动加载 `.env`。不 `source .env`、不将凭据放 shell 历史、不重置不明已有库。

以下是本地开发/排查命令；正式服务已由 systemd 管理，不要重复占用同一端口：

```bash
# backend/；不在 API lifespan 中启动 worker。
uv run uvicorn app.main:app --host 127.0.0.1 --port 15040 --no-proxy-headers
# 另一终端，backend/：
uv run python -m app.worker
# --once 领取一次；有后继任务时需持续 worker 才能继续。
uv run python -m app.worker --once

# web/；开发代理已指向 127.0.0.1:15040，含 WebSocket。
# 首次克隆补齐公开标题和 hash 路由配置，不覆盖已有 .env。
test -e .env || cp .env.example .env
pnpm install --frozen-lockfile
pnpm dev
```

默认访问 `http://127.0.0.1:15041`；Vite 开发/预览只监听回环，端口占用报错，不自动换端口。可在忽略的 `web/.env.development.local` 覆盖 `VITE_PROXY_TARGET`。`VITE_*` 不放密钥。生产需另行配置 HTTPS、同源 API 与 WebSocket 反代，不能直接开放 VNC、CDP、PG 或 Redis。后端始终使用 `--no-proxy-headers`，默认只按 ASGI peer 限流，不信任客户端 X-Forwarded-For。

若部署在本站 Nginx 后，需配套使用模板中的 `proxy_set_header X-NewsLens-Client-IP $remote_addr`（覆写而非追加），并在后端显式设置 `TRUSTED_PROXY_IP=127.0.0.1`，才会按访客 IP 而非统一回环地址限流。可信 peer 缺失、重复或非法专用 IP 头返回400；非可信 peer 的同名头被忽略。不能在任何可由外部直达、未覆写该头的代理前启用此设置。验证码为 PNG 像素，不包含可直接解码的答案文本，答案摘要仍只存 Redis。代理模板同时将 API `proxy_read_timeout` 设为200秒；AI模型列表全部分页和配置测试共用后端180秒预算，前端190秒。**本次只修改模板和代码，未修改正式 `.env`、安装 Nginx 配置或 reload；上述配置启用需单独部署授权。**

## 生产部署与维护

当前站点 **https://news.134333.xyz/**，DNS 指向 `51.222.109.56`，使用宿主 Nginx 和既有通配符证书。Nginx 直接读取独立候选的静态前端，反代 API 与鉴权 WebSocket 到 `127.0.0.1:15040`；**生产没有 Vite 进程，15041 仍仅留给开发/预览**。15042/15043 仅在金十人工任务期间回环监听，不对公网开放。

```bash
cd /srv/NewsLens
./status.sh  # 只读 unit 状态及当前构建身份；未运行返回非零
./start.sh   # 构建当前工作区、检查，通过后切换；不是 git pull，也不在线迁移
./stop.sh    # 只停止 newslens-api / newslens-worker，不 disable，不删数据或构建
```

- `start.sh/stop.sh/status.sh` 可在任意 cwd 调用。`start.sh` 必须有对应 systemd 权限；当前沿用 root 身份，没有创建专用账号。只管理 `newslens-api.service` 和 `newslens-worker.service`，不会启动/停止共享 PostgreSQL、Redis 或其他项目。
- `runtime/builds/<UTC时间-随机ID>/`：锁定依赖的独立后端 venv、两份 SKILL、构建前端与 `build.json`；`runtime/current` 原子切换。`build.json` 记录 `git_sha=null`、本地工作区构建和产物 SHA256；当前部署脚本不绑定 Git 提交，不把构建冒充已提交版本。旧构建保留，不自动删除。
- `backend/.env` 保持 0600、不复制秘密；候选 `.env` 仅链接原文件。当前 `PUBLIC_BASE_URL=https://news.134333.xyz`；systemd 强制 Profile 到 `/srv/NewsLens/var/browser/jin10`。配置、Profile 和业务库不随构建切换。不要把开发环境 Origin 写回正在运行的正式配置。
- 切换前执行配置/PG/Redis/迁移版本只读检查、后端静态/普通单测/离线 SQL、前端 frozen install/lint/test/build。失败不停止旧实例；切换失败/中断尝试恢复旧产物、unit 和原启用/运行状态，并报告结果。**不自动回滚数据库或配置**。SIGTERM 等待 worker 浏览器清理。
- unit 的 `ExecStart/ExecStop` 使用 `--systemd api|worker` 前台模式，不再次构建、取部署锁或调用 systemctl。由 systemd 开机启动/故障重启；隔离临时目录、只允许项目 `var/` 持久写入。Nginx 仅需遍历构建父目录/读取静态目录，不获得 `.env`、后端或 Profile 的读取权限。
- Nginx 源文件 `deploy/news.134333.xyz.conf`，已安装到 `/etc/nginx/conf.d/134333.xyz/news.134333.xyz.conf`；unit 由 `deploy/render-unit.py` 生成。`start.sh` 不自动改 Nginx。修改该站点源配置需明确部署授权，安装后 `nginx -t` 成功才平滑 reload，失败恢复本站旧配置，不能重启整套共享服务。
- 正式 `newslens` 已在用户明确许可后创建并迁移至 `0001`：六张业务表 + `alembic_version`，无外键、未搬测试数据。后续迁移仍需独立授权；应用和启动脚本不自动执行在线迁移、入队采集、请求新闻/AI。

部署脚本隔离验证：`python3 deploy/test_deployment.py -v`，仅临时目录和替身 systemctl，覆盖含空格路径/任意 cwd、锁、构建失败、成功切换、健康失败、中断恢复、停止保留数据及只读状态。真实部署另核验进程 cwd 对应当前构建、API 就绪和切换后 worker 新心跳。当前 HTTPS 已验证首页、API、管理员路由保护和未认证 WS 拒绝；管理员密码由操作者自行设置，金十认证与 Profile 复用已由正式登录任务验证，详情见 `MEMORY.md`。

## 管理操作与 API

进入 `/admin` 需真实管理员登录。本地新实现中，常驻 worker 为启用来源约每60秒安排实时周期，首轮仅最新窗口、不自动追溯回补起点；“立即检查实时增量”也走同一链路。后续周期从首页衔接上个高水位，未完成周期每三页保存后继；来源停用后不再安排新周期，在途提交也会校验停用并停止。取消只结束该任务，若要停止后续新周期须停用来源。历史回补必须手动触发，优先级100低于实时10；修改回补起点仅重置历史进度，保留新实时链路的高水位/覆盖证明，不删新闻。改起点或启用仍须相关任务结束，单独停用可在采集中保存。相同来源/任务类型的活跃提交去重，同源采集仍串行，仅金十登录与HTTP采集可并行。正文500保留pending、继续列表；网络故障/429仍停止当前段。可显式补抓pending全文，金十restricted仅对未明确付费内容在凭据generation变化后重试，每次最多20篇，不绕权限。

金十：先运行独立 worker，再创建登录任务 → 打开弹窗、连接只读画面 → 未登录时用金十 APP 扫官网二维码 → 点击“撤销输入并验证恢复”，完成登录校验并保存采集凭据。**已有登录也会保留同一手动会话，直到显式验证结束或15分钟等待到期，不再检测已登录就立即退出；无需退出或重新扫码。**如需操作官网控件，先请求暂停，收到 worker `paused` 确认后才能连交互画面。恢复先撤权，再在同页由官方 SDK 强刷；异常仍显示类别并等待，不自动导航、刷新或重试。SDK 成功后只导出适用于官网的 `x-token`，按 Job → SourceState → AppSetting 短事务保存密文；导出/保存失败、取消或失租不能报告登录任务成功，且不覆盖有效旧凭据。成功保存后关闭会话；关闭弹窗/断线不结束任务、不自动恢复操作。人工等待过期不自动重建浏览器，也不阻止匿名公开采集。

来源页分别显示“官网登录会话”和“HTTP 采集凭据”。凭据状态为 `missing/available/expired/unavailable`；缺主密钥或解密失败明确不可用但允许匿名采集。必须配置 `AI_MASTER_KEY` 才能创建登录任务，不自动生成或替换。仅明确401对实际使用的 generation 作废并最多匿名读取一次，旧请求不能作废新凭据；403、产品不足、429不套用匿名降级。`available` 只说明 SDK 验证及密文保存成功，不证明 Token API 或会员权益已验收。Token 不返回页面、不进入任务/raw/日志，只发往 `https://reference-api.jin10.com`；跨 origin 跳转剥离，HTTP 使用独立 `DummyCookieJar`。

采集目标固定为官网 [热点头条 `https://xnews.jin10.com/53`](https://xnews.jin10.com/53)，调用列表 `reference?nav_bar_id=53&page_size=20&page={n}` 和正文 `reference/getOne?id={id}&type=news`；每个实际请求、重试和跳转都经过来源限流与租约检查。只把免费内容中明确 `more=false` 且非空完整正文标记 ready；VIP/PLUS付费正文不采，即便已保存 Token 也跳过。字段变化、历史缺口、空页或重复页明确失败，不切换浏览器或冒充历史覆盖。checkpoint 标记为 `adapter_version=jin10_hot53_v1`；非此版本（含旧 `jin10_api_v1`）的断点无论是否完成，都从第1页和设置的回补起点重新扫描，丢弃其他栏目的页码、高水位及覆盖证明，避免错误跳过本栏目的历史。旧栏目断点已另行清空、来源已启用并通过抽样；本轮本地调度开发不再清理存量或改变线上状态。

JSON 业务响应 `{code,data,message}`，成功 `code=0`，故障为真实 HTTP 状态；分页 `{items,total,page,page_size}`，最多 100/页。RSS 成功直接返回 `application/rss+xml`，不套 JSON。路由前缀 `/api/v1`：

| 路由 | 权限/说明 |
| --- | --- |
| `GET /health/live`、`GET /health/ready` | 匿名；PG/Redis/迁移版本故障 503 |
| `GET /auth/captcha` | `{captcha_id,image}`，PNG，120 秒且 GETDEL 单次使用 |
| `POST /auth/login` | `{username,password,captcha_id,code}` → `{token}` |
| `POST /auth/logout`、`GET /users/me` | 服务端注销/管理员身份 |
| `GET /admin/status`、`GET /admin/sources` | 独立AI可用/已配置/已测试/已启用状态、主密钥格式就绪、worker心跳、真实来源数量及断点；不把 adapter_ready 当完整覆盖 |
| `PUT /admin/sources/{source}/weight` | 管理员；`{weight: 1..10}` 严格整数，默认5，来源状态DTO返回 `weight`；仅影响AI输入，独立保存不检查采集空闲、不入队或修改采集配置 |
| `PATCH /admin/sources/{source}` | `{enabled?,backfill_start_at?}`；仅指定来源，带时区且不晚于现在；活动相关任务时409，不自动采集/删除数据 |
| `GET/PUT /admin/settings/backfill` | 显式全局批量设置，使用相同冲突规则；重复保存相同起点不重置断点 |
| `GET /admin/news`、`GET /admin/news/{id}` | 全部原文分页，支持 q/source/date_from/date_to/category/analysis_status；详情仅管理员可读 |
| `GET /admin/reports` | 默认近30个已结束沪日，日期范围最多366天；含无日报记录日期的真实覆盖、状态、阻塞与can_generate |
| `GET /admin/jobs` | kind/source/status分页，counts按同类型/来源但不受状态分页影响；无真实同单位总量不算百分比 |
| `POST /admin/sources/{source}/crawl` | `{mode: incremental/backfill/details/sample}` 显式入队；sample 仅首页最多 3 篇 |
| `POST /admin/jobs/{id}/cancel` | 取消；旧 owner 不能提交数据/生成后继 |
| `POST /admin/news/{id}/discard` | 管理员填写1–500字的确认原因；保留原文/元数据、修订加一，使当前分析/当日日报失效；幂等且不可被采集重扫恢复 |
| `GET /admin/ai/settings`、`PUT /admin/ai/settings/{realtime|daily}` | 管理员分别保存实时/日报协议、Base URL、模型、思考强度和上游 Key；Key 加密存储且不回显 |
| `GET/PUT /admin/ai/realtime/concurrency` | 独立读取/保存实时逐条分析最大并发；严格整数1–32、默认1，不改变模型配置/测试/启停 |
| `POST /admin/ai/settings/{purpose}/models|test|enable` | 读取上游模型列表、测试所选请求与思考配置、测试后启停；能力不从模型名推断 |
| `GET /admin/ai/analyses/progress`、`POST /admin/ai/analyses/backfill` | 按新闻发布时间统计范围进度/批量入队缺失分析，默认48小时；手动固定结束为点击时刻，不是重新采集 |
| `GET /admin/ai/news`、`POST /admin/ai/analyses` | 查看最近原文、显式勾选最多100条已取得全文的新闻入队分析 |
| `GET /admin/ai/reports/{date}/coverage`、`POST /admin/ai/reports/{date}` | 查看入选与跳过统计，按日期提交生成。`can_generate` 表示满足生成条件，`complete` 仅用于采集诊断 |
| `GET /admin/ai/jobs`、`POST /admin/ai/jobs/{id}/retry` | 查看 AI 任务；失败任务仅通过管理员显式重试 |
| `GET /admin/skills/{purpose}`、`GET /admin/skills/{purpose}/versions` | 当前SKILL及分页历史，purpose为realtime/daily；无数据库版本时读取内置v0且GET不写入 |
| `GET /admin/skills/{purpose}/versions/{revision}`、`GET /admin/skills/{purpose}/diff` | 单版本正文、from_revision/to_revision纯文本对比 |
| `POST /admin/skills/{purpose}/versions`、`POST /admin/skills/{purpose}/rollback` | 带非空change_note和expected_revision；保存/回滚创建新版本，并发冲突409 |
| `DELETE /admin/skills/{purpose}/versions/{revision}` | 逻辑删除非当前/非内置版本，不删任务快照 |
| `GET /admin/sources/jin10/auth` | 管理员；仅凭据四状态、saved_at/verified_at及固定错误码，不返密文、Token、generation或账号 |
| `POST /admin/browser/jin10/start` | 检查主密钥后创建或返回活跃登录任务，SDK+密文保存成功才完成 |
| `GET /admin/browser/jin10` | 有效租约内的会话 ID/状态，不返回 Profile/Cookie |
| `POST /admin/browser/jin10/command` | `{session_id,action: takeover/release/resume}` |
| `POST /admin/browser/jin10/ticket` | `{session_id,mode: view/control}`，30 秒一次性票据 |
| `WS /admin/browser/jin10/ws` | 正确 Origin + 子协议 `newslens-vnc,<ticket>`，不把票据放 URL；逐消息/每秒复核管理员会话与租约 |
| `GET /public/calendar?month=YYYY-MM` | UTC+8 月计数，仅已发布分析和日报 |
| `GET /public/analyses?date=YYYY-MM-DD`、`GET /public/analyses/{id}` | 当前且原文修订匹配的已发布分析 |
| `GET /public/reports/{date}` | 完整当前已发布日报，否则 404 |
| `GET /rss/analyses.xml`、`GET /rss/daily.xml` | 匿名 RSS 2.0，各最多100条，仅当前已发布内容；无内容时为合法空 feed |

AI 配置页 `/#/admin/ai` 的当前分析队列复用 `GET /admin/jobs`，固定 `kind=analyze_news`，可切换执行中/排队中并按10条分页；数量来自服务端全量 counts，不用当前页估算。新版（已随 `20261213T153038Z-d2a531bb` 部署）显示新闻标题、发布时间、来源、入队时间、任务/新闻ID和请求模型/校验保存等真实阶段，每5秒在页面可见、无请求且会话不变时独立刷新；离页清理定时器，不重读配置或覆盖未保存的 Key，不伪造模型百分比。所选时间范围另按新闻篇数展示已分析/可分析、排队/执行/未入队/失败/取消、当前分析失效及待全文/排除数量；低分已分析也计入完成。任务状态按当前配置与SKILL代次统计，和下方全量任务数不同。点击“开始回补分析”仅对已有全文的缺失分析入队（历史优先级100），范围结束固定为提交时刻；旧失败/取消不重建，需在完整任务页显式处理。基础队列已随 `20261212T075420Z-b9047dbb` 部署，当时仅手动刷新且不含回补；历史及其他类型任务仍在完整任务页查看。

`/`、`/analysis/:id`、`/daily/:date` 匿名可读，`/dashboard` 跳转 `/`。生产使用 hash 路由：阅读日期示例 `/#/?date=2026-11-30&page=2`，分析/日报为 `/#/analysis/:id`、`/#/daily/:date`；RSS 使用同样的绝对站内链接。订阅地址为站点根路径下 `/api/v1/rss/analyses.xml` 和 `/api/v1/rss/daily.xml`，本地开发经已有同源代理访问；正式站两份订阅已上线，目前因尚无已发布分析/日报而返回合法空 feed。

公开 DTO 不暴露原文正文、raw payload、任务内部字段或用量。纯文本渲染，原文链接仅无凭据 HTTP(S)。前端保留认证会话代次和旧响应隔离；主动退出真实撤销，远端失败如实提示并清本地身份，不冒充远端撤销成功。

## 时间、队列与日报

- TIMESTAMPTZ；按 Asia/Shanghai 发布时间归日；默认回补 `2026-11-01T00:00:00+08:00`。完整页均到达时间下界才标记列表覆盖；空页、重复游标、RSS 结束不冒充覆盖。
- PG jobs 唯一队列；短事务 SKIP LOCKED/同源 advisory lock，60 秒租约、15 秒心跳，owner+代次+有效期保护所有数据、断点、进度和终态提交；网络不占数据库事务。实时 10、日报/登录 20、历史 100 优先级。worker 的 general（采集/日报）与login各1槽，analyze_news走独立analysis池。并发上限来自 `ai:realtime:concurrency`（默认1、1–32），动态调整；领取分析时以短advisory锁和所有worker有效running分析租约计数限额，调低仅等待在途完成、不取消。领取前按kind过滤，仅金十登录与采集放开互斥；`--once`总体最多执行一个任务，也遵守分析全局上限。SIGTERM或任一通道基础设施异常取消并等待所有通道、分析任务和浏览器/子进程清理，不重复取消父子清理链。
- 状态 `queued/running/waiting_human/succeeded/failed/cancelled`；采集任务不叠加任务层重试，HTTP 仅安全 GET 最多三次。已入队 AI 任务固定配置与 SKILL 快照。
- 分析和日报遇到 `UPSTREAM_NETWORK_ERROR`（连接异常或请求超时）或 `UPSTREAM_REJECTED_REQUEST`（上游拒绝请求）时，原任务按每次失败后 15 秒、60 秒、2 分钟、6 分钟、15 分钟的间隔重新排队，之后每 15 分钟继续，不限次数。等待时间写入 `jobs.available_at`，重启后保留，等待时释放执行槽。到期后按队列优先级领取，任务页可查北京时间和次数、取消重试。已完成的日报批次会复用，输入快照改变时停止。上游可能已处理超时的请求，重发可能重复计费。单列的 HTTP 401、403、429、格式错误、引用不完整及租约过期不走此策略。日报 `INCOMPLETE_RESPONSE` 可能来自上游中断或输出预算耗尽，按相同间隔从已完成的批次继续，受任务总尝试上限约束（默认含首次共 3 次）。已进入失败终态的任务须显式重试。
- 实时AI启用后，常驻worker自动补齐按新闻发布时间计算的最近48小时（闭区间，排除未来新闻）缺失分析，不再要求正文在启用后采集；每轮先排除当前已发布且修订匹配的分析，以及同新闻版本/配置/SKILL任意状态的已尝试任务，再按发布时间从新到旧最多入队100篇。手动按时间回补可更早，不受显式ID接口的单批100篇限制，读取分批但只写PG队列，不在API中调用模型。手动/自动共用分析身份，historical仅影响优先级；兼容旧任务去重键。任务固定配置与SKILL快照，停用或修改配置不改变已入队任务；同代次失败/取消不自动重试。日报旧快照任务同样不消耗每轮8份新任务预算，不因日期转成历史而自动重试。
- 列表覆盖证明累计保存到既有 checkpoint 的 `coverage_ranges`，仅合并已完成且重叠/相接的区间；未完成、错误扫描不新增证明，不跨时间缺口。兼容旧完整断点，增量重扫保留既有完成区间；连续区间和缺口仅供采集诊断，不作为日报生成或发布的前提。
- 实时首轮基线不证明此前历史。后续只有触及上次高水位才新增连续覆盖区间；官网窗口耗尽保留 `HISTORY_WINDOW_EXHAUSTED` 和 `coverage_gaps`，下一新周期回首页，不无限重试同一空页或伪造完整。已证明区间仍累计合并。管理员明确确认废稿时保留原因与原文，从业务范围排除，不再作为正文缺失；HTTP500/超时不自动废稿。
- 每来源起点独立，控制保留范围及手动历史回补目标，但不会让首次实时基线自动追历史；自动实时周期由来源启用控制。日报自动检查范围与条件见“日报自动发布”。按来源发布时间和当前有效分析建立快照，分批归纳，不截断单项或静默丢输入。快照变化时拒绝发布。AI Master Key 未设置或未通过配置测试时不能保存/启用。

## SKILL 与分析版本

- SKILL 正文最多20,000字符、提交说明最多200字符，均非空；UTF-8原文SHA256。使用现有 `app_settings` 中的 `skill:{purpose}:head` / `v{revision}`，不新增表、外键或迁移。首次保存持久化内置v0并创建v1；回滚以旧正文创建新版本，不倒改历史；同正文提交409。
- 当前版本只影响未来入队任务，不改变链路启停或模型协议测试资格，也不自动重跑历史。旧任务的完整配置/SKILL快照不因编辑、回滚或逻辑删除而变化。正文和diff只按纯文本渲染。
- 新实时任务快照的 `analysis_schema_version=4` 参与哈希：严格整数 `content_importance`/`importance`、固定金融分类、3–6个关键词及event（subject/action/object/time/stage）。程序入库前重算 `importance=round((4*content_importance+source_weight)/5)`；提示词目标为1–4摘要30–60字、5–7约60–100字、8–10约120–180字，标题/摘要/要点/影响/不确定性合计分别不超过160/300/500字，原文短不凑字数。不自行统计未明确的机构/人数，估算保留提出方及限定词。模型只读正文事实，不用发稿元数据推断事件日期。固定契约追加于SKILL后；旧v1–v3任务沿用对应结构，v3仍接受3–8个关键词。已保存的自定义SKILL不会随内置文件自动更新，启用前应核对其输出要求。
- `event.stage` 标注主事件：confirmed（已发生）、forecast（预测）、planned（计划）、rumor（传闻）、denied（否认）、unknown（不明）。非确认阶段单独保留；旧包无此字段时根据动作和摘要主句保守判断。摘要与要点去重仅忽略首尾空白，保留单位大小写、符号和内部空格。
- 最终星级<=4不公开，后台标记“低权重（已隐藏）”。日报先核对分析齐备，再筛除最终星级或内容分<=4的包；历史无内容分时不补造分数。无入选包时不生成空日报。
- 日报按当日固定快照聚合，识别动词别名、美国CPI统计期、财报期和美联储决议方向/幅度及明确的北京时间凌晨日期差异。仅主题相似不合并。摘要索引、要点引用和成员信息保留各来源及分歧。超限组按包拆分，单包超限明确失败。中间批次 `final=false` 目标2500字以内，最终 `final=true` 约5000字，不强制截断，逐层校验入选ID全集。
- 日报失效后，自动调度和手动请求在来源锁和日期锁内复核来源启用状态和入选快照。入选快照、配置和SKILL匹配成功任务、没有其他当前日报且原发布内容和引用校验通过时，直接恢复原版本并更新覆盖统计，不再请求模型。日期转为历史不重试失败或取消的任务。已分析数为入选加过滤，原文数再加缺分析数；历史日报未记录过滤数时相关总数显示“未记录”。
- 三种协议均按单次请求设置输出Token上限和总超时：实时分析4096/120秒、中间批次12288/240秒、最终日报16384/300秒；管理页探测仍为8192/180秒。以上是请求预算，不保证上游实际支持。
- Responses请求使用 `stream=true`，按[官方SSE协议](https://developers.openai.com/api/docs/guides/streaming-responses)逐事件消费，只保留 `response.completed` 内的完整结果，再验证JSON结构、用量、思考和引用。不累计增量或思考文本；失败/不完整事件、截断或缺完成事件不作为成功。请求层只发送一次，任务层网络重试规则见上文。单事件/完整结果仍受2MiB限制，SSE总传输预算为16MiB，避免大量增量协议字段挤占最终结果预算。非流式JSON仍限2MiB并沿用原校验。Chat与Anthropic维持原请求方式，不新增配置或依赖。

## 验证

AI进度与时间范围回补检查（2026-12-12，**当时本地未部署，2026-12-13已上线**）：`uv sync --locked`、Ruff check/format（97文件）、非集成pytest **345 passed /56 deselected（14.92s）**；前端frozen install、lint:check、**129 tests /7 files（25.55s）**、vue-tsc/build（1811模块，11.38s）通过，仅既有PURE注释警告。离线Alembic七表，无FK/DROP TABLE/DROP SCHEMA/TRUNCATE；新增范围边界、超过100篇、旧终态去重及统计的真实PG集成测试已收集，合计56项集成仅collect（0.49s），缺显式测试连接未执行。不把单测及收集成功写成真实数据库或模型验收；未写正式队列、调用真实模型、提交推送或部署。

前轮分析包v4、日报恢复与请求预算检查（2026-12-12，**当时未部署，随后已上线**）：后端locked、Ruff check/format、非集成pytest **337 passed /55 deselected**；离线Alembic七表、无FK/DROP/TRUNCATE。前端frozen install、lint、**119 tests**、vue-tsc及构建通过，仅既有PURE警告。未提供两项 `NEWSLENS_TEST_*`，未运行数据库和Redis集成。

12月10日扩围及SSE增量读取检查（2026-12-11，**未部署**）：`uv sync --locked`、Ruff check/format（99文件）、非集成pytest **302 passed /55 deselected（13.94s）**；前端frozen install/lint/**119 tests（7 files，16.06s）**/vue-tsc/build1807（10.73s）通过，仅既有PURE警告。离线Alembic七表、无FK/DROP/TRUNCATE；55项集成只collect，显式两项 `NEWSLENS_TEST_*` 未提供，未执行PG/Redis集成或派生正式凭据。流式回归共21项，新增总流大于2MiB但单事件合规、16MiB总上限、单事件/完成结果限额、逐字节拆分CRLF/CR/LF及Unicode、完成后截断拒绝；真实模型评估不替代完整生产链路验收。

前次实时采集本地检查（2026-12-11，**未部署**）：`uv sync --locked`、Ruff check/format（95文件）、非集成pytest **269 passed /54 deselected（13.29s）**；前端 frozen install、lint、**118 tests（7 files，16.49s）**、vue-tsc/build（1807模块）通过，仅既有 `@vueuse/core` PURE警告。覆盖实时首轮/衔接/同秒分页/三页续扫/窗口缺口、独立worker调度与退出、WSCN正文/付费标记、管理员废稿保审计/在途防复活/前端会话及卸载隔离等。**54项集成只收集通过，显式两项 `NEWSLENS_TEST_*` 均缺失，未执行PG/Redis集成，不从正式配置派生连接**；多调度器原子去重、真实数据库废稿与在途采集串行仍待隔离环境验证。本轮不访问真实模型、不启动正式采集、不提交推送或部署。

前序修复与部署实际检查（2026-12-10）：金十专测 **40 passed**；`./start.sh` 重跑 locked/Ruff/format（78文件）、后端 **189 passed / 48 deselected (5.37s)**、前端 frozen/lint/**106 tests（7 files）**/vue-tsc/build1804通过，仅既有 PURE 警告。另核对离线Alembic七表无FK/破坏语句、部署替身 **5 passed**、shell语法、渲染unit的 `systemd-analyze verify` 和差异空白检查。候选 `20261210T160302Z-685bdc67` 的 SHA256 为 `9d01e21e917e19aa373dfe0d81ab7e86cb5c34f00bad2e0aff9707a7149a908c`；真实上线健康及无业务任务触发结果见当前状态。以下本地检查为上线前历史，**48项集成仍因缺显式连接未执行，正式 Token/会员/回补未验**。

前序金十解耦重构实际检查（2026-12-10，当时本地未部署）：后端 `uv sync --locked`、Ruff check/format（78文件）、`uv run pytest -q -m 'not integration'` **179 passed / 48 deselected (5.44s)**；离线Alembic仍七表，无FK/DROP/TRUNCATE。前端 frozen install、lint、**106 tests（7 files）**、vue-tsc/build（1804模块）通过，仅既有 `@vueuse/core` PURE 警告。部署隔离替身 **5 passed**，shell语法和差异空白检查通过。普通测试新增API解析/权限、AES-GCM/代次/失租、跨origin剥离及限流、HTTP不启动浏览器、空页/重复页/旧断点和worker真实人工等待双槽清理、前端四状态/旧响应隔离等回归。集成测试 **48项仅收集通过，未执行**：缺操作者显式测试PG/Redis连接，不从正式配置派生；真实数据库领取互斥/续页/受限重试和真实账号API/会员权益仍待获授权环境验收。此前仅匿名少量API结构探查证实两页与公开/预览正文契约，不等于正式回补成功。

前序全功能审查修复实际检查（2026-12-10，当时本地未部署）：后端 `uv sync --locked`、Ruff check/format（72文件）、`uv run pytest -q -m 'not integration'` **135 passed / 45 deselected (5.20s)**；Alembic离线SQL七表，无FK/DROP/TRUNCATE。前端 frozen install、lint、**100 tests（7 files）**、vue-tsc/build（1804模块）通过，仅既有 `@vueuse/core` PURE 警告。`python3 -B deploy/test_deployment.py -v` **5 passed**、三个shell脚本语法与 `git diff --check` 通过。缺少显式两项 `NEWSLENS_TEST_*` 连接，未运行PG/Redis/VNC集成，未派生生产凭据；新增100条既有任务与8个失败日报快照的真实数据库回归源码不等于已验收。普通测试覆盖SQL过滤/限量、连续覆盖与缺口、网络错误不丢旧覆盖、验证码PNG结构、代理信任及分访客限流、Alembic拒绝越界、AI总预算和hash链接交互。

较早阶段历史检查：locked sync、Ruff check/format、**73普通测试通过**、离线Alembic仍7表且无FK/DROP/TRUNCATE。2026-12-10操作者另行明确授权只读 `backend/.env`，复用账号在内存派生既有 `newslens_test` 与 Redis DB14 连接，仅传给测试子进程；连接只读预检通过，未建库或更改凭据。先运行 `uv run pytest -q tests/integration/test_admin_features.py -m integration --maxfail=1`：**4 passed (1.39s)**；再运行 `uv run pytest -q -m integration`：**37 passed / 5 skipped / 73 deselected (14.38s)**，5 skip仅为未启用的可选真实外站用例。覆盖新增SKILL并发版本与不可变快照、来源设置事务冲突、新闻/任务SQL投影和日报完整性等；测试前后随机schema与Redis测试键集合一致，新增残留均0。没有真实上游请求、正式库写入或服务重启，无需代码修复或再次部署。前端 frozen install/lint、**80 tests（7 files）**、vue-tsc/build（1801模块）通过，仅既有 `@vueuse/core` PURE 警告；字号与受控浏览器验证见上节。

第四阶段历史本地实际检查：后端 `uv sync --locked`、Ruff check/format、普通测试 **47 passed**；显式隔离 `newslens_test` + Redis DB14 全量 **80 passed / 5 skipped (13.64s)**，5 skipped 仅为未启用的可选外站 live 测试。前端 `pnpm install --frozen-lockfile`、lint、**64 tests**、vue-tsc/build（1768模块）通过；仅有既有 `@vueuse/core` PURE 注释位置警告。离线 Alembic SQL 7 张表、无外键或破坏性语句。测试连接从已授权配置在内存派生，仅传测试进程；这些隔离检查不包含在线迁移或真实 AI 请求。此后四期已部署，实际部署与公网检查结果见本文首节及 `MEMORY.md`。

以下是可复现的基础本地检查命令；离线 Alembic 只生成 SQL：

```bash
cd /srv/NewsLens/backend
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pytest -q -m 'not integration'
uv run alembic upgrade head --sql
cd /srv/NewsLens/web
pnpm install --frozen-lockfile
pnpm lint:check
pnpm test --run
pnpm build
```

隔离集成要求操作者显式提供 `NEWSLENS_TEST_DATABASE_URL`（专用 `/newslens_test`，可建 schema）与 `NEWSLENS_TEST_REDIS_URL`（DB14），安全注入后 `uv run pytest -q -m integration`。缺连接明确失败，不跳过假装通过。每项随机 `test_<uuid>` schema 和 `newslens:test:<uuid>:` 前缀，只迁移/清理自身对象，无 FLUSHDB。VNC 集成会临时占用登记的 15042/15043，不能与运行中业务浏览器并行。

隔离集成还包含本机回环 mock 上游测试；它验证 HTTP 契约、密钥加密、思考关闭门控、租约下分析发布及完整日报引用，不联系真实模型。Anthropic 关闭模式发送 `thinking: {"type":"disabled"}`；Qwen 只有探测得到明确 `reasoning_tokens=0` 才允许启用。**mock 通过不证明 SUB2API 或具体模型真实支持该模式**。第四期本地实现与线上部署状态见 `MEMORY.md`。
