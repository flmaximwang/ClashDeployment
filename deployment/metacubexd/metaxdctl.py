#!/usr/bin/env python3
"""MetaCubeXD All-in-one 部署与同步 CLI。

    install   首次装机：建目录、生成运行时密钥、导入基础配置与 Merge、启动容器
    sync      从 GitHub 拉取 shared-rules 并与本机 merge-base 合成收敛（幂等；每小时由 systemd 触发）
    status    只读体检：容器、激活配置、规则/规则组/地区组/出口
    rollback  把 Merge 恢复到上一次成功同步前的快照并重新激活
    update    拉取配置的镜像并安全更新运行中的容器（校验失败自动回滚）

所有子命令都只做“收敛到期望状态”，不做增量补丁：期望状态 = 本机 merge-base.yaml
加上 GitHub 仓库里的 shared-rules.yaml（前者维护运行时参数与本机 DNS/hosts，后者由仓库唯一决定）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import metaxd

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent

IMAGE = os.environ.get(
    'METAXD_IMAGE',
    'ghcr.io/metacubex/metacubexd-server:latest',
)
GH = os.environ.get('METAXD_GH', 'gh')

# api.github.com 直连偶发 TLS 阻断，代理走 HTTP/1.1 更稳；两种方式交替重试。
GITHUB_PROXIES = (os.environ.get('METAXD_GITHUB_PROXY', 'http://127.0.0.1:7890'), '')
MAX_ATTEMPTS = 5


def log(message: str) -> None:
    print(message, flush=True)


# --------------------------------------------------------------------------- github

def github_token() -> str:
    """优先环境变量；否则借用 gh 的登录态。公开仓库两者都可以为空。"""
    for key in ('GH_TOKEN', 'GITHUB_TOKEN'):
        if os.environ.get(key):
            return os.environ[key]
    candidates = [shutil.which(GH), '/usr/bin/gh', '/usr/local/bin/gh', '/home/ubuntu/.local/bin/gh']
    gh = next((path for path in candidates if path and Path(path).exists()), None)
    if not gh:
        return ''
    commands = [[gh, 'auth', 'token']]
    if os.geteuid() == 0:
        commands.insert(0, ['runuser', '-u', 'ubuntu', '--', 'env', 'HOME=/home/ubuntu', gh, 'auth', 'token'])
    for command in commands:
        try:
            token = subprocess.run(command, capture_output=True, text=True, timeout=10,
                                   check=False).stdout.strip()
            if token:
                return token
        except (OSError, subprocess.TimeoutExpired):
            continue
    return ''


def github_get(url: str, raw=False) -> str:
    """同一个请求在“走代理 / 走直连”之间交替，最多 5 次。"""
    token = github_token()
    last = 'unknown error'
    for attempt in range(MAX_ATTEMPTS):
        proxy = GITHUB_PROXIES[attempt % len(GITHUB_PROXIES)]
        opener = build_opener(ProxyHandler({'https': proxy} if proxy else {}))
        headers = {'Accept': 'application/vnd.github.raw+json' if raw else 'application/vnd.github+json'}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        try:
            with opener.open(Request(url, headers=headers), timeout=25) as response:
                return response.read().decode()
        except (HTTPError, URLError, OSError) as error:
            last = f'{type(error).__name__}: {error}'
    raise RuntimeError(f'拉取 GitHub 失败（{MAX_ATTEMPTS} 次）：{last}')


SHARED_PATHS = (
    'deployment/metacubexd/shared-rules.yaml',
    'config/build/shared-rules.yaml',
    'config/shared-rules.yaml',
    'shared-rules.yaml',
)
LOCAL_BASE_CANDIDATES = (
    HERE / 'merge-base.yaml',
    HERE.parent / 'config' / 'merge-base.yaml',
    REPO_ROOT / 'config' / 'merge-base.yaml',
)
LOCAL_SHARED_CANDIDATES = (
    HERE / 'shared-rules.yaml',
    HERE.parent / 'config' / 'shared-rules.yaml',
    REPO_ROOT / 'config' / 'build' / 'shared-rules.yaml',
    REPO_ROOT / 'config' / 'shared-rules.yaml',
)
UNITS_CANDIDATES = (
    HERE / 'systemd',
    HERE.parent / 'systemd',
    REPO_ROOT / 'systemd',
)


def local_config_path(candidates: tuple[Path, ...], label: str) -> Path:
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(f'找不到 {label}（试过 {", ".join(str(p) for p in candidates)}）')


def fetch_shared(repo: str) -> tuple[dict, str]:
    """先取 commit SHA，再按 SHA 读文件，避免读到新旧混杂的内容。

    路径兼容本仓库 deployment/metacubexd/、旧版 config/build/ 与 config/ 以及独立规则仓库根目录。
    """
    commit = json.loads(github_get(f'https://api.github.com/repos/{repo}/commits/main'))['sha']
    last = 'not found'
    for path in SHARED_PATHS:
        try:
            raw = github_get(f'https://api.github.com/repos/{repo}/contents/{path}?ref={commit}', raw=True)
        except RuntimeError as error:
            last = str(error)
            continue
        shared = metaxd.load_yaml(raw)
        check_shared(shared)
        return shared, commit
    raise RuntimeError(f'{repo} 在 {commit} 上找不到 shared-rules.yaml（试过 {", ".join(SHARED_PATHS)}）：{last}')


def rule_target(rule: str) -> str:
    """规则末段是策略组，但 GEOIP/IP-CIDR 类规则尾部可能还有 no-resolve 等选项。"""
    fields = [field.strip() for field in rule.split(',')]
    for field in reversed(fields[1:]):
        if field in ('no-resolve', 'src'):
            continue
        return field
    return fields[-1]


def check_shared(shared) -> None:
    if not isinstance(shared, dict) or set(shared) != set(metaxd.MERGE_KEYS):
        raise RuntimeError(f'shared-rules.yaml 只能包含 {", ".join(metaxd.MERGE_KEYS)}')
    rules, providers, groups = shared['rules'], shared['rule-providers'], shared['proxy-groups']
    if not (isinstance(rules, list) and rules and all(isinstance(r, str) for r in rules)):
        raise RuntimeError('rules 必须是非空字符串列表')
    if not rules[-1].startswith('MATCH,') or any(r.startswith('MATCH,') for r in rules[:-1]):
        raise RuntimeError('rules 必须以唯一的 MATCH 收尾')
    if not isinstance(providers, dict) or not providers:
        raise RuntimeError('rule-providers 必须是非空映射')
    if not (isinstance(groups, list) and groups and all(isinstance(g, dict) and 'name' in g for g in groups)):
        raise RuntimeError('proxy-groups 必须是带 name 的映射列表')
    named = {group['name'] for group in groups}
    dynamic_groups = 0
    for group in groups:
        for target in group.get('proxies') or []:
            if target in ('DIRECT', 'REJECT', 'REJECT-DROP', 'PASS', 'COMPATIBLE') or target in named:
                continue
            raise RuntimeError(f'策略组「{group["name"]}」引用了未定义的组「{target}」')
        # 策略组通过 include-all / include-all-providers（或兼容旧写法 use）动态吸纳节点。
        if group.get('use') is not None:
            if not (isinstance(group['use'], list) and group['use'] and all(isinstance(u, str) for u in group['use'])):
                raise RuntimeError(f'策略组「{group["name"]}」的 use 必须是非空字符串列表')
        for flag in ('include-all', 'include-all-providers'):
            if group.get(flag) is not None and not isinstance(group[flag], bool):
                raise RuntimeError(f'策略组「{group["name"]}」的 {flag} 必须是布尔值')
        if group['name'] != 'GLOBAL' and (
            group.get('include-all') or group.get('include-all-providers') or group.get('use')
        ):
            dynamic_groups += 1
        if group.get('filter') is not None:
            try:
                re.compile(group['filter'])
            except re.error as error:
                raise RuntimeError(f'策略组「{group["name"]}」的 filter 不是合法正则：{error}') from None
        if group.get('type') == 'url-test' and not group.get('url'):
            raise RuntimeError(f'测速组「{group["name"]}」缺少 url')
        if group.get('type') not in ('select', 'url-test', 'fallback', 'load-balance', 'relay'):
            raise RuntimeError(f'策略组「{group["name"]}」类型「{group.get("type")}」不受支持')
    if dynamic_groups == 0:
        raise RuntimeError('proxy-groups 中没有任何策略组通过 include-all / include-all-providers / use 吸纳节点')
    for rule in rules:
        target = rule_target(rule)
        if target in ('DIRECT', 'REJECT', 'REJECT-DROP', 'PASS') or target == 'GLOBAL':
            continue
        if target not in named:
            raise RuntimeError(f'规则指向未定义的策略组「{target}」：{rule}')


# --------------------------------------------------------------------------- install

def write(path: Path, content: str, mode: int = 0o600) -> None:
    metaxd.atomic_write(path, content, mode)


def install(args) -> None:
    with metaxd.config_lock():
        _install(args)


def _install(args) -> None:
    if (metaxd.ROOT / 'runtime.env').exists() and not args.force:
        raise SystemExit(f'{metaxd.ROOT} 已存在；要重装请加 --force')
    metaxd.DATA.mkdir(parents=True, exist_ok=True)
    os.chmod(metaxd.ROOT, 0o700)
    os.chmod(metaxd.DATA, 0o700)

    source = Path(args.mihomo_bin)
    if not source.exists():
        raise SystemExit(f'找不到宿主机 mihomo 二进制：{source}')
    shutil.copy2(source, metaxd.DATA / 'mihomo')
    for name in ('Country.mmdb', 'geoip.dat', 'geosite.dat', 'asn.mmdb'):
        candidate = source.parent / name
        if candidate.exists():
            shutil.copy2(candidate, metaxd.DATA / name)

    if not args.secret:
        raise SystemExit('必须提供 --secret（原 mihomo 配置里的 secret，或新生成的随机串）')
    runtime = [
        f'CONTROL_TOKEN={secrets.token_urlsafe(36)}',
        f'CLASH_SECRET={args.secret}',
        f'MIHOMO_BIN={args.mihomo_path}',
        f'TZ={args.timezone}',
    ]
    write(metaxd.ROOT / 'runtime.env', '\n'.join(runtime) + '\n')

    # 装机时优先用 GitHub 上的最新覆写；拉不到再用仓库里带的快照，保证离线也能装。
    try:
        shared, commit = fetch_shared(args.repo)
        log(f'已取 GitHub {commit} 的覆写')
    except RuntimeError as error:
        shared = metaxd.load_file(local_config_path(LOCAL_SHARED_CANDIDATES, 'shared-rules.yaml'))
        commit = 'local-snapshot'
        log(f'拉取 GitHub 失败（{error}），改用仓库内快照')

    merge = desired_merge(shared)
    if args.pool_file:
        base_doc = metaxd.load_file(Path(args.pool_file))
        if not isinstance(base_doc, dict) or not (base_doc.get('proxy-providers') or base_doc.get('proxies')):
            raise SystemExit(f'{args.pool_file} 必须包含非空 proxy-providers 或 proxies')
        base_name = args.airport_name or Path(args.pool_file).stem
    else:
        if not args.airport_name or not args.airport_url:
            raise SystemExit('未指定 --pool-file 时，必须提供 --airport-name 和 --airport-url')
        base_name = args.airport_name
        provider = {
            'type': 'http',
            'url': args.airport_url,
            'path': './airport.yaml',
            'interval': int(args.airport_interval),
            'proxy': 'DIRECT',
            'header': {'User-Agent': ['mihomo/1.19.33']},
            'health-check': {'enable': True, 'url': 'https://www.google.com/generate_204', 'interval': 60},
        }
        base_doc = {'proxy-providers': {'active': provider}}

    metaxd.validate(merge | base_doc)
    log('候选 Merge 通过 mihomo -t 校验')

    install_files()
    start_container()
    wait_for_profiles()
    save_profile(metaxd.MERGE_NAME, 'merge', merge)
    merge_id = metaxd.merge_profile()['id']

    save_profile(base_name, 'local', base_doc)
    metaxd.activate(metaxd.airport_profile(base_name)['id'])

    metaxd.all_outbound_nodes(base_doc)
    summary = metaxd.verify(shared, traffic=not args.skip_traffic)
    metaxd.save_state(metaxd.snapshot())
    write_state_file(base_name, merge_id, args.repo)

    if not args.skip_units:
        install_units()
    log(json.dumps(summary, ensure_ascii=False, indent=2))
    log('装机完成；systemd 定时器已启用（每小时同步 GitHub 覆写）')


def install_files() -> None:
    """把脚本与静态配置拷进部署目录，systemd 单元因此不依赖仓库路径。"""
    items = [
        (HERE / 'metaxd.py', metaxd.ROOT / 'scripts' / 'metaxd.py', 0o755),
        (HERE / 'metaxdctl.py', metaxd.ROOT / 'scripts' / 'metaxdctl.py', 0o755),
        (local_config_path(LOCAL_BASE_CANDIDATES, 'merge-base.yaml'), metaxd.ROOT / 'config' / 'merge-base.yaml', 0o644),
        (local_config_path(LOCAL_SHARED_CANDIDATES, 'shared-rules.yaml'), metaxd.ROOT / 'config' / 'shared-rules.yaml', 0o644),
    ]
    for source, target, mode in items:
        if source.resolve() == target.resolve():
            continue
        write(target, source.read_text(), mode)


def start_container() -> None:
    if shutil.which('docker') is None:
        raise SystemExit('缺少 docker')
    subprocess.run(['docker', 'rm', '-f', metaxd.CONTAINER], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([
        'docker', 'run', '-d', '--name', metaxd.CONTAINER, '--restart', 'unless-stopped',
        '--env-file', str(metaxd.ROOT / 'runtime.env'),
        '-e', f'DEFAULT_BACKEND_URL=http://127.0.0.1:{metaxd.API_PORT}',
        '--mount', f'type=bind,src={metaxd.DATA},dst=/data',
        '-p', f'127.0.0.1:{metaxd.UI_PORT}:8080',
        '-p', f'127.0.0.1:{metaxd.API_PORT}:9090',
        '-p', f'127.0.0.1:{metaxd.PROXY_PORT}:7890',
        '-p', f'127.0.0.1:{metaxd.PROXY_PORT}:7890/udp',
        '-p', f'127.0.0.1:{metaxd.DNS_PORT}:1053',
        '-p', f'127.0.0.1:{metaxd.DNS_PORT}:1053/udp',
        IMAGE,
    ], check=True, stdout=subprocess.DEVNULL)


def wait_for_profiles() -> None:
    # 新装实例的配置列表就是空数组，不能用真值判断就绪，只能看接口是否 200。
    metaxd.wait_for(lambda: metaxd.control('/profiles') is not None, 'All-in-one 控制面未就绪', timeout=90)


def save_profile(name: str, kind: str, content: dict) -> None:
    existing = [p for p in metaxd.profiles() if p['name'] == name and p['type'] == kind]
    if existing:
        metaxd.control(f'/profiles/{existing[0]["id"]}', 'PUT', {'content': metaxd.dump_yaml(content)})
    else:
        metaxd.control('/profiles', 'POST', {'name': name, 'type': kind, 'content': metaxd.dump_yaml(content)})


def write_state_file(airport: str, merge_id: str, repo: str) -> None:
    path = metaxd.ROOT / 'deployment.json'
    state = json.loads(path.read_text()) if path.exists() else {}
    state.update({'airport': airport, 'merge_id': merge_id, 'repo': repo})
    metaxd.atomic_write(
        path,
        json.dumps(state, ensure_ascii=False, indent=2) + '\n',
    )


UNIT_DIR = Path(os.environ.get('METAXD_UNIT_DIR', '/etc/systemd/system'))


def install_units() -> None:
    units_dir = local_config_path(UNITS_CANDIDATES, 'systemd 目录')
    for unit in ('metacubexd-rules-sync.service', 'metacubexd-rules-sync.timer'):
        text = (units_dir / unit).read_text().replace('{{ROOT}}', str(metaxd.ROOT))
        write(UNIT_DIR / unit, text, 0o644)
    if UNIT_DIR != Path('/etc/systemd/system'):
        log(f'已写入 {UNIT_DIR}（非默认目录，跳过 systemctl）')
        return
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', 'enable', '--now', 'metacubexd-rules-sync.timer'], check=True)
    log('已安装并启用 metacubexd-rules-sync.timer')


# --------------------------------------------------------------------------- sync

def desired_merge(shared: dict) -> dict:
    base = metaxd.load_file(local_config_path(LOCAL_BASE_CANDIDATES, 'merge-base.yaml')) or {}
    return base | shared


def merge_drift(expected: dict, current: dict, running: dict) -> tuple[bool, list[str], list[str]]:
    """比较期望 Merge 与当前 Merge、运行配置的差异。

    返回 (merge_changed, running_drift, removed_keys)：
    - merge_changed: 控制面 Merge 是否与期望不一致（含新增、修改、删除键）；
    - running_drift: 运行配置 active.yaml 与期望不一致的键（含已从 Merge 删除但仍残留在运行配置中的键）；
    - removed_keys: 曾存在于当前 Merge、现已从期望 Merge 删除的键。
    """
    removed_keys = [key for key in current if key not in expected]
    merge_changed = current != expected
    running_drift = [
        key for key, value in expected.items()
        if running.get(key) != value
    ]
    for key in removed_keys:
        if key in running:
            running_drift.append(key)
    return merge_changed, running_drift, removed_keys


def sync(args) -> None:
    deployment = metaxd.load_state('deployment.json')
    repo = args.repo or deployment.get('repo')
    if not repo:
        raise SystemExit('缺少 --repo owner/name（或 install 时用 --repo 写进 deployment.json）')
    shared, commit = fetch_shared(repo)

    with metaxd.config_lock():
        # 在配置锁内读取 merge-base.yaml，避免与 node-dns-fix.py 更新 hosts 产生并发覆盖。
        expected_merge = desired_merge(shared)
        current = metaxd.load_yaml(metaxd.read_merge()) or {}
        running = metaxd.running_config() or {}
        prev_active = metaxd.active_profile()

        merge_changed, running_drift, removed_keys = merge_drift(
            expected_merge, current, running
        )

        if not merge_changed and not running_drift:
            metaxd.verify(expected_merge, traffic=False)
            log(f'GitHub {commit}：Merge 与生产一致，无需写入')
            return

        candidate = {
            key: value for key, value in running.items()
            if key not in removed_keys
        } | expected_merge
        metaxd.validate(candidate)

        snapshot_path = metaxd.ROOT / 'merge-before-last-sync.yaml'
        write(snapshot_path, metaxd.read_merge())
        need_activate = bool(running_drift)
        selection = metaxd.snapshot() if need_activate else {}
        merge_written = False

        try:
            metaxd.write_merge(expected_merge)
            merge_written = True
            if need_activate:
                if metaxd.active_profile()['id'] != prev_active['id']:
                    raise RuntimeError('写入期间激活配置发生变化')
                metaxd.activate(prev_active['id'])
                applied = metaxd.running_config() or {}
                for key, value in expected_merge.items():
                    if applied.get(key) != value:
                        raise RuntimeError(f'重新激活后 {key} 与期望不一致')
                for key in removed_keys:
                    if key in applied:
                        raise RuntimeError(f'重新激活后 {key} 未按期望移除')
                metaxd.all_outbound_nodes(applied)
                summary = metaxd.verify(expected_merge, traffic=False)
                metaxd.restore(selection)
            else:
                # 运行配置已与期望一致（例如 node-dns-fix.py 已同步更新 merge-base.yaml 与 active.yaml 并热重载），
                # 仅对齐控制面 Merge，避免无意义重载。
                summary = metaxd.verify(expected_merge, traffic=False)
        except Exception as error:
            log(f'同步失败：{error}')
            if merge_written:
                try:
                    _rollback(
                        snapshot_path,
                        prev_active['id'],
                        reactivate=need_activate,
                    )
                except Exception as rollback_error:
                    log(f'回滚失败：{rollback_error}')
            raise

        if need_activate:
            metaxd.save_state(metaxd.snapshot())
        else:
            log(f'GitHub {commit}：运行配置已与期望一致，已对齐 Merge（无需重载）')
            return

    if not args.skip_traffic:
        try:
            summary['traffic'] = metaxd.verify_traffic()
        except Exception as error:
            summary['traffic_warning'] = str(error)
            log(f'警告：配置已生效，但出口探测失败：{error}')

    log(json.dumps(summary | {'github': commit}, ensure_ascii=False, indent=2))


def _rollback(
    snapshot_path: Path,
    prev_active_id: str | None = None,
    reactivate: bool = True,
) -> None:
    if not snapshot_path.exists():
        return
    log('同步失败，回滚到上一份 Merge')
    snapshot = metaxd.load_yaml(snapshot_path.read_text())
    metaxd.write_merge(snapshot)
    if reactivate:
        target_id = prev_active_id or metaxd.active_profile()['id']
        metaxd.activate(target_id)
        metaxd.verify(snapshot, traffic=False)


def rollback(args) -> None:
    snapshot = metaxd.ROOT / 'merge-before-last-sync.yaml'
    if not snapshot.exists():
        raise SystemExit('没有可回滚的快照')
    with metaxd.config_lock():
        restored = metaxd.load_yaml(snapshot.read_text())
        metaxd.write_merge(restored)
        metaxd.activate(metaxd.active_profile()['id'])
        summary = metaxd.verify(restored, traffic=not args.skip_traffic)
    log(json.dumps(summary, ensure_ascii=False, indent=2))


# --------------------------------------------------------------------------- status

def status(args) -> None:
    container = subprocess.run(
        ['docker', 'inspect', '--format', '{{.State.Status}} {{.State.Health.Status}}', metaxd.CONTAINER],
        capture_output=True, text=True, check=False,
    ).stdout.strip()
    running = metaxd.running_config() or {}
    merge = metaxd.load_yaml(metaxd.read_merge()) or {}
    check_keys = list(dict.fromkeys((*metaxd.MERGE_KEYS, *merge)))
    drift = [key for key in check_keys if merge.get(key) != running.get(key)]
    nodes, per_provider = metaxd.all_outbound_nodes(running)
    report = {
        'container': container,
        'active_profile': metaxd.active_profile()['name'],
        'merge': metaxd.MERGE_NAME,
        'merge_drift': drift or None,
        'providers': per_provider,
        'nodes': len(nodes),
    }
    if drift:
        report['warning'] = 'Merge 与运行配置不一致，说明有未收敛的改动'
    log(json.dumps(report, ensure_ascii=False, indent=2))
    if args.verify:
        log(json.dumps(metaxd.verify(running, traffic=True), ensure_ascii=False, indent=2))


# --------------------------------------------------------------------------- update

UPDATE_HEALTH_TIMEOUT = 120
UPDATE_READY_TIMEOUT = 60
UPDATE_NODES_TIMEOUT = 120


def pull_image(image: str) -> None:
    result = subprocess.run(['docker', 'pull', image], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        raise RuntimeError(f'拉取镜像 {image} 失败：{detail or f"exit code {result.returncode}"}')


def docker_inspect(name: str) -> dict | None:
    result = subprocess.run(['docker', 'inspect', name], capture_output=True, text=True, check=False)
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    return data[0] if data else None


def image_info(ref: str) -> dict:
    result = subprocess.run(['docker', 'image', 'inspect', ref], capture_output=True, text=True, check=False)
    if result.returncode != 0 or not result.stdout.strip():
        detail = (result.stderr or result.stdout or '').strip()
        raise RuntimeError(f'读取镜像信息失败（{ref}）：{detail or f"exit code {result.returncode}"}')
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f'读取镜像信息失败（{ref}）：{error}') from None
    if not data:
        raise RuntimeError(f'读取镜像信息失败（{ref}）：没有返回内容')
    info = data[0]
    digests = info.get('RepoDigests') or []
    return {
        'id': info.get('Id') or '',
        'digest': digests[0] if digests else '',
    }


def container_health(name: str = metaxd.CONTAINER) -> str:
    result = subprocess.run(
        ['docker', 'inspect', '--format',
         '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}', name],
        capture_output=True, text=True, check=False,
    )
    return result.stdout.strip()


def snapshot_container(info: dict) -> dict:
    config = info.get('Config') or {}
    host = info.get('HostConfig') or {}
    restart = host.get('RestartPolicy') or {}
    return {
        'env': list(config.get('Env') or []),
        'mounts': list(info.get('Mounts') or []),
        'port_bindings': host.get('PortBindings') or {},
        'restart_policy': restart.get('Name') or '',
        'restart_retries': restart.get('MaximumRetryCount') or 0,
        'network_mode': host.get('NetworkMode') or '',
        'extra_hosts': list(host.get('ExtraHosts') or []),
        'labels': dict(config.get('Labels') or {}),
    }


def mount_args(mounts: list[dict]) -> list[str]:
    args: list[str] = []
    for mount in mounts:
        mount_type = mount.get('Type') or 'bind'
        target = mount.get('Destination') or mount.get('Target')
        if not target:
            continue
        if mount_type == 'volume':
            source = mount.get('Name') or ''
        else:
            source = mount.get('Source') or ''
        fields = [f'type={mount_type}', f'target={target}']
        if source:
            fields.append(f'source={source}')
        rw = mount.get('RW')
        if rw is False or (rw is None and str(mount.get('Mode') or '').startswith('ro')):
            fields.append('readonly')
        propagation = mount.get('Propagation')
        if mount_type == 'bind' and propagation and propagation != 'rprivate':
            fields.append(f'bind-propagation={propagation}')
        args.extend(['--mount', ','.join(fields)])
    return args


def port_args(bindings: dict) -> list[str]:
    args: list[str] = []
    for container_port, host_bindings in (bindings or {}).items():
        port, _, proto = str(container_port).partition('/')
        suffix = f'/{proto}' if proto and proto != 'tcp' else ''
        for binding in host_bindings or []:
            if not isinstance(binding, dict):
                continue
            host_ip = binding.get('HostIp') or ''
            host_port = binding.get('HostPort') or ''
            if host_ip:
                ip = f'[{host_ip}]' if ':' in host_ip else host_ip
                spec = f'{ip}:{host_port}:{port}{suffix}'
            elif host_port:
                spec = f'{host_port}:{port}{suffix}'
            else:
                spec = f'{port}{suffix}'
            args.extend(['-p', spec])
    return args


def create_container(snapshot: dict, image: str) -> None:
    fd, env_name = tempfile.mkstemp(prefix='metaxd-env-', suffix='.env')
    env_path = Path(env_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            fd = -1
            for entry in snapshot.get('env') or []:
                handle.write(f'{entry}\n')

        command = ['docker', 'run', '-d', '--name', metaxd.CONTAINER, '--env-file', str(env_path)]
        restart_policy = snapshot.get('restart_policy') or ''
        if restart_policy:
            if restart_policy == 'on-failure' and snapshot.get('restart_retries'):
                restart_policy = f'on-failure:{snapshot["restart_retries"]}'
            command.extend(['--restart', restart_policy])
        network_mode = snapshot.get('network_mode') or ''
        if network_mode and network_mode != 'default':
            command.extend(['--network', network_mode])
        command.extend(mount_args(snapshot.get('mounts') or []))
        command.extend(port_args(snapshot.get('port_bindings') or {}))
        for host in snapshot.get('extra_hosts') or []:
            command.extend(['--add-host', str(host)])
        for key, value in (snapshot.get('labels') or {}).items():
            command.extend(['--label', f'{key}={value}'])
        command.append(image)

        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or '').strip()
            raise RuntimeError(f'创建容器失败：{detail or f"exit code {result.returncode}"}')
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        env_path.unlink(missing_ok=True)


def panel_http_status() -> int | None:
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(Request(f'http://127.0.0.1:{metaxd.UI_PORT}/'), timeout=10) as response:
            return response.status
    except (HTTPError, URLError, OSError):
        return None


def ready_outbound_nodes():
    nodes, counts = metaxd.all_outbound_nodes()
    return (nodes, counts) if nodes else None


def wait_for_update_ready():
    metaxd.wait_for(
        lambda: container_health() == 'healthy',
        f'容器 {metaxd.CONTAINER} 在 {UPDATE_HEALTH_TIMEOUT} 秒内未变为 healthy',
        timeout=UPDATE_HEALTH_TIMEOUT,
    )
    metaxd.wait_for(
        lambda: metaxd.control('/profiles') is not None,
        'All-in-one 控制面未就绪',
        timeout=UPDATE_READY_TIMEOUT,
    )
    metaxd.wait_for(
        lambda: panel_http_status() == 200,
        f'面板根地址 http://127.0.0.1:{metaxd.UI_PORT}/ 未返回 HTTP 200',
        timeout=UPDATE_READY_TIMEOUT,
    )
    version = metaxd.wait_for(
        lambda: metaxd.clash('/version'),
        '内核 API 不可用',
        timeout=UPDATE_READY_TIMEOUT,
    )
    metaxd.wait_for(
        ready_outbound_nodes,
        '内核没有任何可用的出站 provider/node',
        timeout=UPDATE_NODES_TIMEOUT,
    )
    return version


def core_version_value(response) -> str | None:
    if isinstance(response, dict):
        return response.get('version') or None
    return response or None


def optional_core_version() -> str | None:
    try:
        return core_version_value(metaxd.clash('/version'))
    except (RuntimeError, OSError):
        return None


def update(args) -> None:
    with metaxd.config_lock():
        _update(args)


def _update(args) -> None:
    if shutil.which('docker') is None:
        raise RuntimeError('缺少 docker')
    pull_image(IMAGE)
    info = docker_inspect(metaxd.CONTAINER)
    if info is None:
        raise RuntimeError(f'容器 {metaxd.CONTAINER} 不存在，请先运行 install')

    previous_image = info.get('Image') or ''
    new_meta = image_info(IMAGE)
    new_image = new_meta['id']
    if previous_image == new_image:
        log(json.dumps({
            'updated': False,
            'previous_image': previous_image,
            'new_image': new_image,
            'image': IMAGE,
            'digest': new_meta['digest'] or None,
            'container_health': container_health(),
            'core_version': optional_core_version(),
        }, ensure_ascii=False, indent=2))
        log('镜像已是最新，未重建容器')
        return

    snapshot = snapshot_container(info)
    log(f'镜像有更新：{previous_image} -> {new_image}')
    result = subprocess.run(
        ['docker', 'rm', '-f', metaxd.CONTAINER],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        raise RuntimeError(f'删除旧容器失败：{detail or f"exit code {result.returncode}"}')

    try:
        create_container(snapshot, new_image)
        version = core_version_value(wait_for_update_ready())
        health = container_health()
    except Exception as error:
        log(f'更新失败，开始回滚到原镜像 {previous_image}：{error}')
        rollback_error = None
        try:
            subprocess.run(
                ['docker', 'rm', '-f', metaxd.CONTAINER],
                capture_output=True, text=True, check=False,
            )
            create_container(snapshot, previous_image)
            metaxd.wait_for(
                lambda: metaxd.control('/profiles') is not None,
                '回滚后控制面未就绪',
                timeout=90,
            )
        except Exception as rollback_failure:
            rollback_error = rollback_failure
        if rollback_error is not None:
            raise RuntimeError(f'更新失败：{error}；回滚失败：{rollback_error}') from error
        raise RuntimeError(f'更新失败：{error}；回滚成功，已恢复原镜像') from error

    log(json.dumps({
        'updated': True,
        'previous_image': previous_image,
        'new_image': new_image,
        'image': IMAGE,
        'digest': new_meta['digest'] or None,
        'container_health': health,
        'core_version': version,
    }, ensure_ascii=False, indent=2))


# --------------------------------------------------------------------------- main

def main() -> int:
    parser = argparse.ArgumentParser(description='MetaCubeXD All-in-one 部署与同步')
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('install', help='首次装机')
    p.add_argument('--secret', required=True, help='内核 secret（CLASH_SECRET）')
    p.add_argument('--airport-name', help='基础配置显示名（使用 --pool-file 时默认取文件名）')
    p.add_argument('--airport-url', help='单机场订阅 URL（使用 --pool-file 时可省）')
    p.add_argument('--pool-file', help='多机场订阅池 YAML 路径（导入为初始基础配置）')
    p.add_argument('--airport-interval', default='21600', help='订阅刷新秒数，默认 6 小时')
    p.add_argument('--mihomo-bin', default='/opt/mihomo/mihomo', help='宿主机 mihomo 二进制')
    p.add_argument('--mihomo-path', default='/data/mihomo', help='容器内二进制路径')
    p.add_argument('--timezone', default='Asia/Shanghai')
    p.add_argument('--repo', required=True, help='GitHub 仓库 owner/name（同步源）')
    p.add_argument('--skip-traffic', action='store_true', help='跳过出口探测')
    p.add_argument('--skip-units', action='store_true', help='不安装 systemd 单元（测试用）')
    p.add_argument('--force', action='store_true')
    p.set_defaults(func=install)

    p = sub.add_parser('sync', help='从 GitHub 拉取 shared-rules 并与本机 merge-base 合成收敛')
    p.add_argument('--repo', help='GitHub 仓库 owner/name，默认取 deployment.json')
    p.add_argument('--skip-traffic', action='store_true')
    p.set_defaults(func=sync)

    p = sub.add_parser('status', help='只读体检')
    p.add_argument('--verify', action='store_true', help='同时做行为验收')
    p.set_defaults(func=status)

    p = sub.add_parser('rollback', help='回滚到上次同步前')
    p.add_argument('--skip-traffic', action='store_true')
    p.set_defaults(func=rollback)

    p = sub.add_parser('update', help='拉取配置镜像并安全更新运行中的容器')
    p.set_defaults(func=update)

    args = parser.parse_args()
    try:
        args.func(args)
    except RuntimeError as error:
        log(f'失败：{error}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
