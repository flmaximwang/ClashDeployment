#!/usr/bin/env python3
"""节点入口域名 DNS 纠偏（Server / metacubexd-prod）。

背景：机场所有节点挂在同一个入口域名下。国内递归解析会给一个不可用的假入口
（境外探针也连不上），导致 mihomo 节点全灭、Discord 等网关掉线。本脚本用境外
探针（check-host.net）拿真实 A 记录，做 TCP 探活，把可用 IP 写进
merge-base.yaml 与 active.yaml 的 hosts 段兜底，校验后热重载。

设计约束：
1. 只动 hosts 段里的这一条，其余配置一律不碰；
2. 写 active.yaml 前先用容器内 mihomo -t 校验，失败即回滚并重新加载旧配置；
3. 代理健康且 hosts 已在位时不重载。
"""
from __future__ import annotations

import json
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path('/opt/metacubexd-prod')
DATA = ROOT / 'data'
BASE = ROOT / 'config' / 'merge-base.yaml'
ACTIVE = DATA / 'active.yaml'
LOG = ROOT / 'node-dns-fix.log'
HOST = 'xqvtrmzkpnal7.rvenqtmlakxo.com'
PORTS = (13601, 13600, 14600, 15600, 13026)
BEGIN = '# --- node-dns-fix begin ---'
END = '# --- node-dns-fix end ---'
PROBE_URL = 'https://www.gstatic.com/generate_204'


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


def proxy_ok(timeout: int = 10) -> bool:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({'http': 'http://127.0.0.1:7890', 'https': 'http://127.0.0.1:7890'})
    )
    try:
        with opener.open(PROBE_URL, timeout=timeout) as response:
            return response.status == 204
    except Exception:  # noqa: BLE001 - 任何失败都视为不通
        return False


def pinned_ip() -> str | None:
    for path in (BASE, ACTIVE):
        if not path.exists():
            continue
        match = re.search(rf'(?m)^\s*"{re.escape(HOST)}":\s*([0-9.]+)\s*$', path.read_text(encoding='utf-8'))
        if match:
            return match.group(1)
    return None


def apply_block(path: Path, ip: str) -> bool:
    """把 hosts 条目收敛到指定 IP，返回是否有改动。"""
    text = path.read_text(encoding='utf-8')
    original = text
    text = re.sub(r'(?ms)^' + re.escape(BEGIN) + r'.*?^' + re.escape(END) + r'\n', '', text)
    if re.search(r'(?m)^hosts:', text):
        text = re.sub(rf'(?m)^(\s*)"{re.escape(HOST)}":\s*[0-9.]+\s*$', rf'\g<1>"{HOST}": {ip}', text)
        if f'"{HOST}"' not in text:
            text = re.sub(r'(?m)^hosts:\s*$', f'hosts:\n  "{HOST}": {ip}', text, count=1)
    else:
        anchor = re.search(r'(?m)^mode:', text)
        if not anchor:
            raise RuntimeError(f'{path} 里找不到 mode: 锚点')
        block = f'{BEGIN}\nhosts:\n  "{HOST}": {ip}\n{END}\n'
        text = text[:anchor.start()] + block + text[anchor.start():]
    if text != original:
        backup = path.with_name(path.name + '.bak-' + time.strftime('%Y%m%d-%H%M%S'))
        backup.write_text(original, encoding='utf-8')
        backup.chmod(0o600)
        path.write_text(text, encoding='utf-8')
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
    request = urllib.request.Request(
        'http://127.0.0.1:9090/configs',
        data=json.dumps({'path': '/data/active.yaml', 'force': True}).encode(),
        headers={'Authorization': 'Bearer ' + clash_secret(), 'Content-Type': 'application/json'},
        method='PUT',
    )
    urllib.request.urlopen(request, timeout=30).read()


def switch_to(ip: str) -> int:
    backups = {path: path.read_text(encoding='utf-8') for path in (BASE, ACTIVE)}
    try:
        apply_block(BASE, ip)
        apply_block(ACTIVE, ip)
        validate(ACTIVE)
        reload_runtime()
        if not proxy_ok():
            raise RuntimeError('重载后代理仍不通')
    except Exception as error:  # noqa: BLE001
        for path, text in backups.items():
            path.write_text(text, encoding='utf-8')
        try:
            reload_runtime()
        except Exception:  # noqa: BLE001
            pass
        log(f'切换到 {ip} 失败已回滚：{error}')
        return 1
    log(f'已切换到 {ip}，代理恢复')
    return 0


def main() -> int:
    pinned = pinned_ip()
    if proxy_ok() and pinned:
        base_changed = apply_block(BASE, pinned)
        if apply_block(ACTIVE, pinned):
            validate(ACTIVE)
            reload_runtime()
            log(f'代理健康，补写 hosts {pinned} 并重载')
        elif base_changed:
            log(f'代理健康，merge-base 已补写 hosts {pinned}')
        else:
            log(f'代理健康，hosts {pinned} 在位')
        return 0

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
    return switch_to(chosen)


if __name__ == '__main__':
    sys.exit(main())
