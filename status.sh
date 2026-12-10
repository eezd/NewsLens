#!/usr/bin/env bash
set -euo pipefail
(( $# == 0 )) || { printf '用法：%s\n' "$0" >&2; exit 2; }
project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
result=0
# 不创建 runtime/锁、不启停服务；不输出 journal 中可能包含的任意数据。
for service in newslens-api.service newslens-worker.service; do
    systemctl show "$service" -p Id -p ActiveState -p SubState -p MainPID -p UnitFileState
    systemctl is-active --quiet "$service" || result=$?
done
if [[ -f $project_dir/runtime/current/build.json ]]; then
    python3 -m json.tool "$project_dir/runtime/current/build.json"
else
    printf '没有本地构建记录\n'
fi
exit "$result"
