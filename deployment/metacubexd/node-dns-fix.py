#!/usr/bin/env python3
"""节点入口域名 DNS 纠偏（Server / metacubexd-prod）。

背景：机场所有节点挂在同一个入口域名下。国内递归解析会给一个不可用的假入口
（境外探针也连不上），导致 mihomo 节点全灭、Discord 等网关掉线。本脚本用境外
探针（check-host.net）拿真实 A 记录，做 TCP 探活，把可用 IP 写进
merge-base.yaml 与 active.yaml 的 hosts 段兜底，校验后热重载。

设计约束：
1. 只动 hosts 段里的这一条，其余配置一律不碰；
2. 写 active.yaml 前先用容器内 mihomo -t 校验，失败即回滚并重新加载旧配置；
3. 健康探测必须同时满足：选择代理未回落到 DIRECT + 经 7890 能通墙外真实目标
   （discord.com / google.com，避免 gstatic 直连放行导致假健康）；
4. 代理健康且 hosts 已在位时不重载；重载后若选择代理停在 DIRECT 则自动切回。

与 nameserver-policy / 多订阅 / metaxdctl.py sync 的协作说明：
- hosts 优先级高于 dns.nameserver-policy：若 HOST 对应机场已提供或迁移至官方 DoH
  （并在本机 merge-base.yaml 中配置了 dns.fake-ip-filter 与 dns.nameserver-policy，
  注意不要设置 proxy-server-nameserver），旧的失效 hosts 固定 IP 会遮蔽新 DoH 解析结果，
  需同步清理 hosts 中旧固定项并视情况停用本定时器或调整 HOST。
- 多订阅场景下，本脚本仅维护单个常量 HOST 的 hosts 兜底；其余订阅入口域名统一通过本机
  merge-base.yaml 的 dns.nameserver-policy + dns.fake-ip-filter 维护。此外探活基于
  选择代理的实际出口，只要当前策略组经其他健康订阅可通即不会触发重探。
- 本脚本与 metaxdctl.py sync 共用 config.lock，二者均以 merge-base.yaml 为运行时骨架真相；
  本脚本更新 merge-base.yaml（并可能同步 active.yaml 热重载）后，下次 sync 会检测到运行配置
  已与期望一致，仅对齐控制面 Merge，避免覆盖刚写入的 hosts 或无意义重载。
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import metaxd

ROOT = Path(os.environ.get('METAXD_ROOT', '/opt/metacubexd-prod'))
DATA = ROOT / 'data'
BASE = ROOT / 'config' / 'merge-base.yaml'
ACTIVE = DATA / 'active.yaml'
LOG = ROOT / 'node-dns-fix.log'

HOST = 'xqvtrmzkpnal7.rvenqtmlakxo.com'
PORTS = (13601, 13600, 14600, 15600, 13026)
BEGIN = '# --- node-dns-fix begin ---'
END = '# --- node-dns-fix end ---'
SELECTOR_GROUP = '选择代理'
FALLBACK_TARGETS = ('故障转移', '自动选择', '日本节点', '香港节点')
# 均为国内直连不可达的真实境外目标，避免 gstatic 直连放行掩盖代理全灭
PROBE_HEADERS = {'User-Agent': 'curl/8'}
PROBE_TARGETS = (
    ('https://discord.com/api/v10/gateway', 200, '选择代理'),
    ('https://www.google.com/generate_204', 204, '谷歌服务'),
)
DIRECT_LIKE = ('DIRECT', 'REJECT', 'REJECT-DROP')


def log(message: str) -> None:
    line = time.strftime('%Y-%m-%d %H:%M:%S ') + message
    print(line, flush=True)
    with LOG.open('a', encoding='utf-8') as handle:
        handle.write(line + '\n')


def clash_secret() -> str:
    for line in (ROOT / 'runtime.env').read_text().splitlines():
        if line.startswith('CLASH_SECRET='):
            return line.split('=', 1)[1].strip()
    raise RuntimeError('runtime.env 里没有 CLASH_SECRET')


def _mihomo_api(path: str, method: str = 'GET', payload: dict | None = None, timeout: int = 15):
    headers = {'Authorization': 'Bearer ' + clash_secret()}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(
        'http://127.0.0.1:9090' + path,
        data=data,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def selector_info(group: str = SELECTOR_GROUP) -> tuple[str | None, list[str]]:
    try:
        data = _mihomo_api('/proxies/' + urllib.parse.quote(group, safe=''))
        if isinstance(data, dict):
            return data.get('now'), list(data.get('all') or [])
    except Exception:  # noqa: BLE001
        pass
    return None, []


def ensure_non_direct(group: str = SELECTOR_GROUP) -> bool:
    """若主选择组停在 DIRECT，切回首个可用的非 DIRECT 策略组。"""
    now, options = selector_info(group)
    if now != 'DIRECT':
        return False
    target = next((name for name in FALLBACK_TARGETS if name in options), None)
    if not target:
        target = next((name for name in options if name not in ('DIRECT', 'REJECT')), None)
    if not target:
        return False
    try:
        _mihomo_api(
            '/proxies/' + urllib.parse.quote(group, safe=''),
            method='PUT',
            payload={'name': target},
        )
        log(f'检测到 {group} 停在 DIRECT，已自动切回 {target}')
        return True
    except Exception as error:  # noqa: BLE001
        log(f'切回 {group} -> {target} 失败：{error}')
        return False


def probe_proxy(timeout: int = 10) -> tuple[bool, list[str]]:
    """探活代理并返回 (是否健康, 失败原因列表)。"""
    now, _ = selector_info()
    if now == 'DIRECT':
        return False, [f'{SELECTOR_GROUP}=DIRECT']
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({'http': 'http://127.0.0.1:7890', 'https': 'http://127.0.0.1:7890'})
    )
    errors: list[str] = []
    for url, expected, group in PROBE_TARGETS:
        if group != SELECTOR_GROUP:
            group_now, _ = selector_info(group)
            if group_now in DIRECT_LIKE:
                errors.append(f'{group}={group_now}（跳过 {urllib.parse.urlparse(url).netloc}）')
                continue
        try:
            request = urllib.request.Request(url, headers=PROBE_HEADERS)
            with opener.open(request, timeout=timeout) as response:
                if response.status == expected:
                    return True, []
                errors.append(f'{urllib.parse.urlparse(url).netloc}: HTTP {response.status}')
        except urllib.error.HTTPError as error:
            errors.append(f'{urllib.parse.urlparse(url).netloc}: HTTP {error.code}')
            continue
        except Exception as error:  # noqa: BLE001 - 尝试下一个探活目标
            errors.append(f'{urllib.parse.urlparse(url).netloc}: {type(error).__name__}')
            continue
    return False, errors


def proxy_ok(timeout: int = 10) -> bool:
    healthy, _ = probe_proxy(timeout=timeout)
    return healthy


HOST_LINE_RE = rf'(?m)^(\s*)[\"\']?{re.escape(HOST)}[\"\']?:\s*([0-9.]+)\s*$'


def pinned_ip() -> str | None:
    for path in (BASE, ACTIVE):
        if not path.exists():
            continue
        match = re.search(HOST_LINE_RE, path.read_text(encoding='utf-8'))
        if match:
            return match.group(2)
    return None


def apply_block(path: Path, ip: str) -> bool:
    """把 hosts 条目收敛到指定 IP，返回是否有改动。"""
    text = path.read_text(encoding='utf-8')
    original = text
    # 若 hosts 段里已有该域名（无论是否带引号）且 IP 已一致，直接视为已收敛，避免因引号差异触发无意义重载
    existing = re.findall(HOST_LINE_RE, text)
    if len(existing) == 1 and existing[0][1] == ip and re.search(r'(?m)^hosts:', text):
        return False
    text = re.sub(r'(?ms)^' + re.escape(BEGIN) + r'.*?^' + re.escape(END) + r'\n', '', text)
    if re.search(r'(?m)^hosts:', text):
        if re.search(HOST_LINE_RE, text):
            # 去重：先删掉所有旧行，再在 hosts: 下写唯一一条
            text = re.sub(HOST_LINE_RE + r'\n?', '', text)
        text = re.sub(r'(?m)^hosts:\s*$', f'hosts:\n  "{HOST}": {ip}', text, count=1)
    else:
        anchor = re.search(r'(?m)^mode:', text)
        if not anchor:
            raise RuntimeError(f'{path} 里找不到 mode: 锚点')
        block = f'{BEGIN}\nhosts:\n  "{HOST}": {ip}\n{END}\n'
        text = text[:anchor.start()] + block + text[anchor.start():]
    if text != original:
        mode = path.stat().st_mode & 0o777
        backup = path.with_name(path.name + '.bak-' + time.strftime('%Y%m%d-%H%M%S'))
        metaxd.atomic_write(backup, original, 0o600)
        metaxd.atomic_write(path, text, mode)
        return True
    return False


def _check_host(path: str, timeout: int = 20):
    """check-host.net 会限流，403/5xx 时退避重试。"""
    last: Exception | None = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(
                'https://check-host.net' + path,
                data=b'' if path.startswith('/check-dns') else None,
                headers={'Accept': 'application/json', 'User-Agent': 'curl/8'},
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except Exception as error:  # noqa: BLE001
            last = error
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f'check-host 请求失败：{last}')


def foreign_a_records() -> list[str]:
    """用境外探针解析，绕开国内被污染的递归解析。"""
    payload = _check_host(f'/check-dns?host={HOST}&max_nodes=6')
    request_id = payload['request_id']
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        time.sleep(5)
        result = _check_host(f'/check-result/{request_id}')
        counts: dict[str, int] = {}
        for entries in result.values():
            for entry in entries or []:
                for address in (entry or {}).get('A', []) if isinstance(entry, dict) else []:
                    counts[address] = counts.get(address, 0) + 1
        if counts:
            return [ip for ip, _ in sorted(counts.items(), key=lambda item: -item[1])]
    return []


def reachable(ip: str) -> bool:
    for port in PORTS:
        try:
            with socket.create_connection((ip, port), timeout=3):
                return True
        except OSError:
            continue
    return False


def validate(path: Path) -> None:
    result = subprocess.run(
        ['docker', 'exec', 'metacubexd-prod', '/data/mihomo', '-t', '-d', '/data', '-f', '/data/' + path.name],
        capture_output=True, text=True, timeout=90,
    )
    if result.returncode:
        raise RuntimeError(' | '.join((result.stdout + result.stderr).strip().splitlines()[-3:]))


def reload_runtime() -> None:
    _mihomo_api('/configs', method='PUT', payload={'path': '/data/active.yaml', 'force': True}, timeout=30)


def restore_if_unchanged(backups: dict[Path, str], written: dict[Path, str]) -> set[Path]:
    """只回滚仍等于本次写入内容的文件，避免覆盖并发流程的合法修改。"""
    restored: set[Path] = set()
    for path, original in backups.items():
        if path not in written:
            continue
        try:
            current = path.read_text(encoding='utf-8')
        except OSError as error:
            log(f'回滚前读取 {path} 失败，跳过：{error}')
            continue
        if current != written.get(path):
            log(f'{path} 在本次写入后已被其他流程修改，放弃整份回写')
            continue
        mode = path.stat().st_mode & 0o777
        metaxd.atomic_write(path, original, mode)
        restored.add(path)
    return restored


def apply_hosts(ip: str) -> int:
    """在配置锁内原子写入 hosts、校验并重载；失败时只回滚本次改动。"""
    with metaxd.config_lock(path=ROOT / metaxd.CONFIG_LOCK_NAME):
        backups = {path: path.read_text(encoding='utf-8') for path in (BASE, ACTIVE)}
        written: dict[Path, str] = {}
        try:
            base_changed = apply_block(BASE, ip)
            if base_changed:
                written[BASE] = BASE.read_text(encoding='utf-8')
            active_changed = apply_block(ACTIVE, ip)
            if active_changed:
                written[ACTIVE] = ACTIVE.read_text(encoding='utf-8')
            if not active_changed:
                if base_changed:
                    log(f'merge-base 已补写 hosts {ip}')
                return 0
            validate(ACTIVE)
            reload_runtime()
            time.sleep(2)
        except Exception as error:  # noqa: BLE001
            restored = restore_if_unchanged(backups, written)
            if ACTIVE in restored:
                try:
                    reload_runtime()
                except Exception as reload_error:  # noqa: BLE001
                    log(f'回滚后重载失败：{reload_error}')
            log(f'hosts 写入 {ip} 失败已回滚：{error}')
            return 1
        log(f'已写入 hosts {ip} 并重载')
        return 0


def switch_to(ip: str) -> int:
    with metaxd.config_lock(path=ROOT / metaxd.CONFIG_LOCK_NAME):
        backups = {path: path.read_text(encoding='utf-8') for path in (BASE, ACTIVE)}
        written: dict[Path, str] = {}
        try:
            if apply_block(BASE, ip):
                written[BASE] = BASE.read_text(encoding='utf-8')
            if apply_block(ACTIVE, ip):
                written[ACTIVE] = ACTIVE.read_text(encoding='utf-8')
            if written:
                validate(ACTIVE)
                reload_runtime()
                time.sleep(2)
            ensure_non_direct()
            healthy, errors = probe_proxy()
            if not healthy:
                detail = '；'.join(errors) if errors else '未知原因'
                prefix = '重载后代理仍不通' if written else '当前入口未变且代理仍不通'
                raise RuntimeError(f'{prefix}（{detail}）')
        except Exception as error:  # noqa: BLE001
            restored = restore_if_unchanged(backups, written)
            if ACTIVE in restored:
                try:
                    reload_runtime()
                except Exception as reload_error:  # noqa: BLE001
                    log(f'回滚后重载失败：{reload_error}')
            action = f'切换到 {ip} 失败已回滚' if written else f'保持 {ip} 未重载'
            log(f'{action}：{error}')
            return 1
        log(f'已切换到 {ip}，代理恢复' if written else f'入口 {ip} 未变，代理已恢复')
        return 0


def main() -> int:
    with metaxd.config_lock():
        pinned = pinned_ip()
        if ensure_non_direct():
            time.sleep(1)
        healthy, errors = probe_proxy()

    if healthy and pinned:
        with metaxd.config_lock():
            if apply_hosts(pinned):
                return 1
            now, _ = selector_info()
            log(f'代理健康（{SELECTOR_GROUP}={now}），hosts {pinned} 在位')
        return 0

    if errors:
        log('代理探活失败：' + '；'.join(errors))
    candidates: list[str] = [pinned] if pinned else []
    try:
        candidates += [ip for ip in foreign_a_records() if ip not in candidates]
    except Exception as error:  # noqa: BLE001
        log(f'境外解析失败：{error}')
    log('候选入口 IP：' + (', '.join(candidates) or '无'))
    chosen = next((ip for ip in candidates if reachable(ip)), None)
    if not chosen:
        log('没有可用入口 IP（可能是机场整段故障），保持现状')
        return 1
    with metaxd.config_lock():
        return switch_to(chosen)


if __name__ == '__main__':
    sys.exit(main())
