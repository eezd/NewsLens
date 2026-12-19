"""只恢复可独立证明归属的未完成版本。旧证据不完整时停止操作。"""

import datetime as dt
import json
import re
import tempfile
from pathlib import Path


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def instant(value):
    timestamp = dt.datetime.fromisoformat(value)
    require(timestamp.tzinfo is not None, 'Actions 时间戳缺少时区')
    return timestamp


def evidence(api, old, current, sync):
    run_id = old['release_run_id']
    require(
        type(run_id) is int
        and run_id > 0
        and run_id != current['release_run_id']
        and old['release_request_id'] != current['release_request_id'],
        '请新建独立发布任务恢复原版',
    )
    route = f'/actions/runs/{run_id}'
    run = api.json(route, '核实原发布任务')
    attempt = run['run_attempt']
    require(
        run['id'] == run_id
        and run['repository']['full_name'] == sync.GITEA_OWNER + '/' + sync.GITEA_REPO
        and run['path'] == 'release.yml@refs/heads/main'
        and run['event'] == 'workflow_dispatch'
        and run['head_branch'] == 'main'
        and run['head_sha'] == old['control_sha']
        and type(attempt) is int
        and attempt > 0
        and run['status'] == 'completed'
        and run['conclusion'] in ('failure', 'cancelled', 'timed_out'),
        '原任务身份不符或尚未终止',
    )
    response = api.json(f'{route}/attempts/{attempt}/jobs', '核实原任务尝试')
    require(response['total_count'] == len(response['jobs']) == 1, '无法唯一定位旧发布任务')
    job = response['jobs'][0]
    require(
        job['run_id'] == run_id
        and job['run_attempt'] == attempt
        and job['head_sha'] == run['head_sha']
        and job['status'] == 'completed'
        and job['conclusion'] in ('failure', 'cancelled', 'timed_out')
        and type(job['id']) is int
        and job['id'] > 0,
        '旧发布任务尝试身份或终态不符',
    )
    steps = [step for step in job['steps'] if step['name'] == 'Resolve source once']
    require(
        len(steps) == 1 and steps[0]['status'] == 'completed' and steps[0]['conclusion'] == 'success',
        '缺少成功的可信解析步骤',
    )
    step = steps[0]
    start, end = instant(step['started_at']), instant(step['completed_at'])
    with api.open(api.root + f'/actions/jobs/{job["id"]}/logs', '核对原任务解析日志') as stream:
        logs = stream.read(16 * 1024**2 + 1)
    require(len(logs) <= 16 * 1024**2, '原任务日志超限，无法确认唯一凭证')
    # Gitea 步骤时间只精确到秒，日志含小数秒。以日志中的执行组限定同秒内的步骤边界。
    groups = list(re.finditer(rb'^\S+ ::group::Run ([^\r\n]+)', logs, re.MULTILINE))
    resolver = [i for i, group in enumerate(groups) if group[1] == b'python3 scripts/resolve-release.py']
    matches = list(re.finditer(rb'^(\S+) NEWSLENS_RESOLVED (\{[^\r\n]+\})\r?$', logs, re.MULTILINE))
    require(
        len(resolver) == len(matches) == 1 and resolver[0] + 1 < len(groups), '原发布解析证据或步骤不唯一'
    )
    match, index = matches[0], resolver[0]
    require(
        groups[index].end() < match.start() < groups[index + 1].start()
        and start <= instant(match[1].decode()).replace(microsecond=0) <= end,
        '原发布解析证据不属于可信步骤',
    )
    record = json.loads(match[2])
    fields = (
        'release_run_id',
        'release_request_id',
        'release_inputs',
        'source_branch',
        'source_branch_head',
        'source_sha',
        'control_sha',
        'version',
    )
    context = {key: old[key] for key in fields}
    context['schema'] = 1
    require(record == {'attempt': attempt, 'context': context}, '原始解析凭证与构建元数据不一致')
    return context, (run_id, attempt, job['id'], step['number'], start, end)


def package_route(sync, tag):
    owner, name = sync.GITEA_IMAGE.split('/')[1:]
    return f'/packages/{owner}/container/{name}/{tag}'


def package_identity(api, sync, tag):
    data = api.json(package_route(sync, tag), '核实版本镜像包身份')
    require(
        data['type'] == 'container'
        and data['name'] == sync.GITEA_REPO.lower()
        and data['owner']['login'] == sync.GITEA_OWNER
        and data['version'] == tag
        and type(data['id']) is int
        and data['id'] > 0,
        '镜像包身份不匹配',
    )
    return data['id'], data['created_at'], data['creator']['id']


def inspect(release, item, sync, observed_tags, validate_context, validate_build):
    tags = observed_tags(release.version, release.auth)
    if item is None:
        require(not tags, '缺少对应发布记录，保留现有镜像')
        return None
    api = release.api
    release.check_release(item)
    assets = sync.index(item['assets'], 'name', '未完成版附件')
    require(
        item['tag_name'] == release.version
        and item['target_commitish'] == release.sha
        and item['name'] == release.version
        and type(item['draft']) is bool
        and item['prerelease'] is False
        and sync.BUILD in assets
        and assets.keys() <= sync.package_names(release.version) | {sync.SUMS, sync.BUILD}
        and release.history.commit('refs/tags/' + release.version) == release.sha,
        '未完成版的来源、状态、TAG 或附件归属不明',
    )
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / sync.BUILD
        digest = api.gitea_asset(assets[sync.BUILD], path)
        old = json.loads(path.read_bytes())
    validate_build(old, release.version)
    require(
        old['schema'] == 5
        and old['source_sha'] == release.sha
        and old['source_branch'] == release.context['source_branch']
        and release.context['release_inputs']['source_sha'] == release.sha,
        '恢复需要可核实的 schema 5、原分支和显式完整 SHA',
    )
    context, job = evidence(api, old, release.context, sync)
    validate_context(context)
    require(
        release.history.ancestor(old['control_sha'], release.history.heads['refs/heads/main'])
        and release.history.ancestor(release.sha, old['source_branch_head']),
        '原来源或控制提交历史不符',
    )
    packages = {p['name']: p['sha256'] for p in old['packages']}
    for name in packages.keys() & assets.keys():
        require(api.gitea_asset(assets[name], None) == packages[name], '未完成版安装包内容不符')
    if sync.SUMS in assets:
        with tempfile.TemporaryDirectory() as directory:
            sums = Path(directory) / sync.SUMS
            api.gitea_asset(assets[sync.SUMS], sums)
            require(
                sorted(sums.read_text().splitlines()) == sorted(d + '  ' + n for n, d in packages.items()),
                '未完成版校验清单不符',
            )
    image = old['image']
    expected = {
        release.version: image['digest'],
        **{tag: image['platforms'][p] for p, tag in image['architecture_tags'].items()},
    }
    require(tags.items() <= expected.items(), '现有镜像与原发布摘要不符')
    registry = sync.API(sync.GITEA_API, api.auth)
    ids = {tag: package_identity(registry, sync, tag) for tag in tags}
    # 统计字段和附件顺序由调用方的稳定身份比较排除。
    return {'job': job, 'build': digest, 'tags': tags, 'ids': ids}


def remove(release, item, old, sync, observed_tags):
    api = release.api
    registry = sync.API(sync.GITEA_API, api.auth)
    remaining = old['tags'].copy()
    for tag in sorted(remaining):
        release.check_release(item)
        require(
            observed_tags(release.version, release.auth) == remaining
            and package_identity(registry, sync, tag) == old['ids'][tag],
            '清理前镜像发生变化',
        )
        with registry.open(
            registry.root + package_route(sync, tag), '精确删除未完成版本镜像', method='DELETE'
        ) as response:
            require(response.status == 204, '无法确认镜像删除结果')
        del remaining[tag]
    require(not observed_tags(release.version, release.auth), '未完成镜像仍存在')
    release.check_release(item)
    with api.open(
        api.root + f'/releases/{item["id"]}', '仅清理原未完成 Release', method='DELETE'
    ) as response:
        require(response.status == 204, '无法确认原版本清理结果')
    release.history.refresh(release.context)
    require(
        release.history.commit('refs/tags/' + release.version) == release.sha
        and release.inventory()[1] is None,
        '清理后原 TAG 或版本状态异常',
    )
