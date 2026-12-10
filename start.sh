#!/usr/bin/env bash
set -Eeuo pipefail
project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd -- "$project_dir"
services=(newslens-api.service newslens-worker.service)

# systemd 模式只 exec 已构建程序，不构建、不取部署锁、不调用 systemctl。
if [[ $# == 2 && $1 == --systemd ]]; then
    build_dir=$(readlink -f -- runtime/current)
    export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
    export BROWSER_PROFILE_DIR="$project_dir/var/browser/jin10"
    cd -- "$build_dir/backend"
    case "$2" in
        api) exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 15040 --no-proxy-headers --no-access-log ;;
        worker) exec .venv/bin/python -m app.worker ;;
        *) printf '未知服务角色\n' >&2; exit 2 ;;
    esac
fi
(( $# == 0 )) || { printf '用法：%s [--systemd api|worker]\n' "$0" >&2; exit 2; }
for tool in uv pnpm python3 flock systemctl curl; do command -v "$tool" >/dev/null; done
mkdir -p runtime/builds
exec 9>>runtime/.deploy.lock
flock -n 9 || { printf '项目正在构建或启停\n' >&2; exit 1; }

# 配置与数据库必须事先就绪；启动绝不创建库、迁移或入队。
(cd backend && uv run python "$project_dir/deploy/preflight.py")
(cd backend && uv sync --locked && uv run ruff check . && uv run ruff format --check . && uv run pytest -q -m 'not integration')
(cd backend && uv run alembic upgrade head --sql > /dev/null)
build_id="$(date -u +%Y%m%dT%H%M%SZ)-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:8])')"
candidate_dir="$project_dir/runtime/builds/$build_id"
mkdir -p "$candidate_dir/backend" "$candidate_dir/web"
chmod 700 "$candidate_dir/backend"
# 宿主默认 umask 可能为 0077；Nginx 只需遍历父目录和读取 web/dist。
chmod a+x runtime runtime/builds "$candidate_dir"
# 不复制 .env 或原地 venv；候选独立安装锁定依赖。
cp -a backend/app backend/skills backend/alembic backend/alembic.ini backend/pyproject.toml backend/uv.lock "$candidate_dir/backend/"
ln -s "$project_dir/backend/.env" "$candidate_dir/backend/.env"
(cd "$candidate_dir/backend" && uv sync --locked --no-dev)
(cd web && pnpm install --frozen-lockfile && pnpm lint:check && pnpm test --run && pnpm build)
cp -a web/dist "$candidate_dir/web/"
chmod -R a+rX "$candidate_dir/web"
python3 - "$candidate_dir" "$build_id" <<'PY'
import hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
files = list((root / 'backend/app').rglob('*.py')) + list((root / 'backend/skills').rglob('*.md')) + list((root / 'web/dist').rglob('*'))
h = hashlib.sha256()
for file in sorted(f for f in files if f.is_file()):
    h.update(str(file.relative_to(root)).encode())
    h.update(file.read_bytes())
(root / 'build.json').write_text(json.dumps({'build_id': sys.argv[2], 'git_sha': None, 'local_uncommitted_build': True, 'artifact_sha256': h.hexdigest()}, indent=2) + '\n')
PY
# 切换前再次核实候选配置，构建失败绝不停止旧实例。
(cd "$candidate_dir/backend" && .venv/bin/python "$project_dir/deploy/preflight.py")
mkdir -p -m 700 var/browser
mkdir -m 700 "$candidate_dir/rollback"
previous=$(readlink -f runtime/current 2>/dev/null || true)
active=() enabled=() existed=()
for service in "${services[@]}"; do
    if systemctl is-active --quiet "$service"; then active+=(yes); else active+=(no); fi
    if systemctl is-enabled --quiet "$service"; then enabled+=(yes); else enabled+=(no); fi
    if [[ -e /etc/systemd/system/$service ]]; then
        cp -a "/etc/systemd/system/$service" "$candidate_dir/rollback/$service"
        existed+=(yes)
    else existed+=(no); fi
done
switched=0
rollback() {
    printf '切换失败，恢复原产物、unit 与启动状态（不回退数据库）\n' >&2
    local failed=0
    systemctl stop "${services[@]}" || failed=1
    if [[ -n $previous ]]; then
        ln -sfn "$previous" runtime/.previous && mv -Tf runtime/.previous runtime/current || failed=1
    else rm -f runtime/current; fi
    for i in "${!services[@]}"; do
        service=${services[$i]}
        if [[ ${enabled[$i]} == no ]]; then systemctl disable "$service" || failed=1; fi
        if [[ ${existed[$i]} == yes ]]; then
            cp -a "$candidate_dir/rollback/$service" "/etc/systemd/system/$service" || failed=1
        else rm -f "/etc/systemd/system/$service"; fi
    done
    systemctl daemon-reload || failed=1
    for i in "${!services[@]}"; do
        if [[ ${active[$i]} == yes ]]; then systemctl start "${services[$i]}" || failed=1; fi
    done
    if [[ -n $previous && ${active[0]} == yes && ${active[1]} == yes ]]; then
        python3 "$project_dir/deploy/check-running.py" "$previous" || failed=1
    fi
    printf '恢复结果：%s；失败候选保留：%s\n' "$failed" "$candidate_dir" >&2
    return "$failed"
}
on_exit() {
    local result=$?
    trap - EXIT INT TERM
    if (( switched )); then rollback || printf '恢复不完整，请检查本项目 unit\n' >&2; fi
    exit "$result"
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
switched=1
# 先停止 worker，等待任务和浏览器清理，再替换 API。
for i in 1 0; do
    if [[ ${active[$i]} == yes ]]; then systemctl stop "${services[$i]}"; fi
done
for role in api worker; do
    python3 "$project_dir/deploy/render-unit.py" "$project_dir" "$role" > "$candidate_dir/newslens-$role.service"
    install -m 644 "$candidate_dir/newslens-$role.service" "/etc/systemd/system/newslens-$role.service"
done
ln -s "$candidate_dir" runtime/.next
mv -Tf runtime/.next runtime/current
systemctl daemon-reload
systemctl enable "${services[@]}"
systemctl start newslens-api.service
systemctl start newslens-worker.service
python3 "$project_dir/deploy/check-running.py" "$candidate_dir"
switched=0
printf 'NewsLens 构建并启动成功：%s\n' "$build_id"
