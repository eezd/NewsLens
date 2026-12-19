# NewsLens 安装包

安装包包含对应系统的命令行启动器、`web/dist` 静态站点、配置样例和许可证。API、采集器和浏览器在同版本 Linux 镜像中运行。需要支持 Linux 容器的 Docker Engine 或 Docker Desktop、可访问的 PostgreSQL 和 Redis，以及提供 HTTPS 和同源反代的 Web 服务器。Windows 下请用 `newslens.exe` 替代 `./newslens`。

1. 与 Release 的 `SHA256SUMS` 核对安装包，解压后运行 `./newslens version`。核对系统、架构和提交。首次启动需能拉取 `git.134333.xyz/eezd/newslens:<版本>`。
2. 在站点目录外将 `backend.env.example` 复制为 `backend.env`，仅向管理员开放。按同版本 README 配置 `PUBLIC_BASE_URL`、口令哈希、密钥和容器可达的服务地址。Docker `--env-file` 每行使用 `名称=值`，去掉值外层引号。数据库使用专库 `newslens`，Redis 仅使用 DB14。容器中的 `127.0.0.1` 指向容器自身。浏览器目录保留样例相对路径。
3. 由数据库管理员核对备份并批准后，可使用 `docker run --rm --env-file backend.env git.134333.xyz/eezd/newslens:<版本> alembic upgrade head` 初始化专库。启动器不会自动迁移。
4. 在前台执行 `./newslens api backend.env`，确认 `http://127.0.0.1:15040/api/v1/health/ready` 就绪，再在另一终端运行 `./newslens worker backend.env`。worker 会处理真实任务。两个容器共享网络以访问回环 VNC，浏览器 Profile 保存在 `newslens-browser` 卷。停止时先退出 worker，再退出 API。
5. Web 服务器仅托管 `web/dist`，将 `/api/v1/` 转发至回环 API，支持 WebSocket 升级。不要公开配置、Profile 或 VNC 端口。容器网络下应核实反代来源，禁止盲目信任转发头。未配置可信回环代理时，访客可能共用网关地址的限流额度。
