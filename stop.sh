#!/usr/bin/env bash
set -euo pipefail
project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd -- "$project_dir"
if [[ $# == 2 && $1 == --systemd && ( $2 == api || $2 == worker ) ]]; then
    # systemd 同步发送 SIGTERM 并等待主进程/子进程退出，无额外停机命令。
    exit 0
fi
(( $# == 0 )) || { printf '用法：%s [--systemd api|worker]\n' "$0" >&2; exit 2; }
[[ -d runtime ]] || { printf '项目尚未部署\n' >&2; exit 1; }
exec 9>>runtime/.deploy.lock
flock -n 9 || { printf '项目正在构建或启停\n' >&2; exit 1; }
systemctl stop newslens-worker.service newslens-api.service
printf '已停止 NewsLens；保留配置、数据、产物和开机启用状态\n'
