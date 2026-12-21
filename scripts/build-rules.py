#!/usr/bin/env python3
"""统一规则编译器 CLI：从 config/base.yaml + config/rules/*.yaml 编译三端覆写产物。

模块化实现见 scripts/build_rules/：
  - core.py             共享加载、目标筛选、映射与去重
  - mihomo.py           Mihomo / MetaCubeXD 校验与 YAML 渲染
  - clash_verge_rev.py  Clash Verge Rev JS 渲染
  - stash.py            Stash 校验与 .stoverride YAML 渲染
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from build_rules.core import load_source  # noqa: E402
from build_rules.mihomo import build_mihomo_doc, render_mihomo_yaml  # noqa: E402
from build_rules.stash import build_stash_doc, render_stash_yaml  # noqa: E402
from build_rules.clash_verge_rev import render_verge_js  # noqa: E402

DEFAULT_BASE = REPO_ROOT / 'config' / 'base.yaml'
DEFAULT_RULES_DIR = REPO_ROOT / 'config' / 'rules'
DEFAULT_MIHOMO = REPO_ROOT / 'deployment' / 'metacubexd' / 'shared-rules.yaml'
DEFAULT_VERGE = REPO_ROOT / 'overrides' / 'clash-verge-rev' / 'global-override.js'
DEFAULT_STASH = REPO_ROOT / 'overrides' / 'stash' / 'overrides' / 'General.stoverride'


def build_selected(
    base_path: Path,
    rules_dir: Path | None,
    target: str,
    out_paths: dict[str, Path],
) -> list[tuple[str, Path, str, str]]:
    """返回 [(label, path, content, summary), ...]。"""
    source, _ = load_source(base_path, rules_dir)
    results: list[tuple[str, Path, str, str]] = []

    if target in ('all', 'mihomo', 'verge'):
        mihomo_doc = build_mihomo_doc(source)
        mihomo_summary = (
            f'{len(mihomo_doc["rule-providers"])} providers / '
            f'{len(mihomo_doc["proxy-groups"])} groups / '
            f'{len(mihomo_doc["rules"])} rules'
        )
        if target in ('all', 'mihomo'):
            results.append(('mihomo', out_paths['mihomo'], render_mihomo_yaml(mihomo_doc), mihomo_summary))
        if target in ('all', 'verge'):
            results.append(('verge', out_paths['verge'], render_verge_js(mihomo_doc), mihomo_summary))

    if target in ('all', 'stash'):
        stash_doc = build_stash_doc(source)
        stash_summary = (
            f'{len(stash_doc["rule-providers"])} providers / '
            f'{len(stash_doc["proxy-groups"])} groups / '
            f'{len(stash_doc["rules"])} rules'
        )
        results.append(('stash', out_paths['stash'], render_stash_yaml(source['meta'], stash_doc), stash_summary))

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description='从 config/base.yaml + config/rules/*.yaml 编译 Mihomo / Clash Verge Rev / Stash 覆写产物')
    parser.add_argument('--target', choices=('all', 'mihomo', 'verge', 'stash'), default='all', help='选择编译目标（默认 all）')
    parser.add_argument('--source', type=Path, help='兼容单文件模式：包含 rules 的完整规则源 YAML 路径')
    parser.add_argument('--base', type=Path, default=DEFAULT_BASE, help='基础定义 YAML 路径（meta / target_mappings / rule-providers / proxy-groups）')
    parser.add_argument('--rules-dir', type=Path, default=DEFAULT_RULES_DIR, help='按顺序命名的规则目录（*.yaml）')
    parser.add_argument('--mihomo-out', type=Path, default=DEFAULT_MIHOMO, help='Mihomo shared-rules.yaml 输出路径')
    parser.add_argument('--verge-out', type=Path, default=DEFAULT_VERGE, help='Clash Verge Rev global-override.js 输出路径')
    parser.add_argument('--stash-out', type=Path, default=DEFAULT_STASH, help='Stash General.stoverride 输出路径')
    parser.add_argument('--check', action='store_true', help='仅检查目标产物是否与源文件一致')
    args = parser.parse_args()

    if args.source is not None:
        base_path, rules_dir, source_label = args.source, None, str(args.source)
    else:
        base_path, rules_dir, source_label = args.base, args.rules_dir, f'{args.base} + {args.rules_dir}/*.yaml'

    out_paths = {'mihomo': args.mihomo_out, 'verge': args.verge_out, 'stash': args.stash_out}
    built = build_selected(base_path, rules_dir, args.target, out_paths)

    if args.check:
        stale = []
        for label, path, content, _ in built:
            if not path.exists() or path.read_text(encoding='utf-8') != content:
                stale.append(f'{label}: {path}')
        if stale:
            raise SystemExit('编译产物与源文件不同步：\n  ' + '\n  '.join(stale))
        stats = '；'.join(f'{label}: {summary}' for label, _, _, summary in built)
        print(f'OK: 产物与 {source_label} 一致（{stats}）')
        return 0

    for _, path, content, _ in built:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8', newline='\n')

    lines = '\n'.join(f'  - [{label}] {path} ({summary})' for label, path, _, summary in built)
    print(f'已编译产物：\n{lines}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
