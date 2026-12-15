#!/usr/bin/env python3
"""统一规则编译器：从 config/rules-source.yaml 编译三端代理覆写产物。

输出目标：
  1. config/shared-rules.yaml            Mihomo / MetaCubeXD 共享规则与策略组
  2. clash-verge-rev/global-override.js  Clash Verge Rev 全局扩展脚本
  3. stash/overrides/General.stoverride   Stash（macOS / iOS）全接管覆写
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent

sys.path.insert(0, str(SCRIPT_DIR))
import metaxd  # noqa: E402
import metaxdctl  # noqa: E402

DEFAULT_SOURCE = REPO_ROOT / 'config' / 'rules-source.yaml'
DEFAULT_MIHOMO = REPO_ROOT / 'config' / 'shared-rules.yaml'
DEFAULT_VERGE = REPO_ROOT / 'clash-verge-rev' / 'global-override.js'
DEFAULT_STASH = REPO_ROOT / 'stash' / 'overrides' / 'General.stoverride'

ALL_TARGETS = ('mihomo', 'stash')
STASH_BUILTINS = {'DIRECT', 'REJECT', 'REJECT-DROP'}
GROUP_KEY_ORDER = ('name', 'icon', 'include-all', 'type', 'filter', 'url', 'proxies', 'interval', 'tolerance', 'lazy')


def matches_target(item: dict, target: str) -> bool:
    targets = item.get('targets', ALL_TARGETS)
    return target in targets


def map_rule_target(rule: str, group_map: dict[str, str]) -> str:
    """将单条规则的目标策略组按映射表替换为目标平台组名。"""
    fields = [field.strip() for field in rule.split(',')]
    for idx in range(len(fields) - 1, 0, -1):
        if fields[idx] in ('no-resolve', 'src'):
            continue
        fields[idx] = group_map.get(fields[idx], fields[idx])
        break
    return ','.join(fields)


def compile_providers(source: dict, target: str) -> dict:
    providers: dict[str, dict] = {}
    for item in source['rule-providers']:
        if not matches_target(item, target):
            continue
        cfg = {k: v for k, v in item.items() if k not in ('name', 'targets')}
        if target == 'stash':
            cfg.pop('path', None)
        providers[item['name']] = cfg
    return providers


def compile_groups(source: dict, target: str) -> list[dict]:
    mappings = source.get('target_mappings', {}).get(target, {})
    group_map = mappings.get('groups', {})
    groups: list[dict] = []

    for item in source['proxy-groups']:
        if not matches_target(item, target):
            continue
        merged = {k: v for k, v in item.items() if k not in ('targets', 'mihomo', 'stash')}
        for key, value in (item.get(target) or {}).items():
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = value
        if target == 'stash':
            merged.pop('icon', None)
        merged['name'] = group_map.get(merged['name'], merged['name'])
        if 'proxies' in merged and merged['proxies'] is not None:
            merged['proxies'] = [group_map.get(p, p) for p in merged['proxies']]
        ordered = {k: merged[k] for k in GROUP_KEY_ORDER if k in merged}
        for k, v in merged.items():
            if k not in ordered:
                ordered[k] = v
        groups.append(ordered)

    group_order = mappings.get('group_order')
    if group_order:
        order_index = {name: idx for idx, name in enumerate(group_order)}
        missing = [g['name'] for g in groups if g['name'] not in order_index]
        if missing:
            raise RuntimeError(f'{target} 的 group_order 缺少策略组：{missing}')
        groups.sort(key=lambda g: order_index[g['name']])

    return groups


def compile_rules(source: dict, target: str, source_dir: Path) -> list[str]:
    mappings = source.get('target_mappings', {}).get(target, {})
    group_map = mappings.get('groups', {})
    rules: list[str] = []

    for section in source['rules']:
        if not matches_target(section, target):
            continue
        if section.get('include_extra_file'):
            extra_path = source_dir / section['include_extra_file']
            extra_rules = metaxd.load_yaml(extra_path.read_text(encoding='utf-8'))
            for r in extra_rules:
                rules.append(map_rule_target(r, group_map))
            continue
        for entry in section.get('items', []):
            if isinstance(entry, str):
                rules.append(map_rule_target(entry, group_map))
            elif isinstance(entry, dict) and matches_target(entry, target):
                rules.append(map_rule_target(entry['rule'], group_map))

    return rules


def check_stash(stash_doc: dict) -> None:
    """校验 Stash 覆写产物兼容性与引用闭包。"""
    groups = [g['name'] for g in stash_doc['proxy-groups']]
    group_set = set(groups)
    providers = set(stash_doc['rule-providers'].keys())
    rules = stash_doc['rules']

    if not rules or not rules[-1].startswith('MATCH,') or any(r.startswith('MATCH,') for r in rules[:-1]):
        raise RuntimeError('Stash rules 必须以唯一的 MATCH 收尾')

    for name, cfg in stash_doc['rule-providers'].items():
        if cfg.get('format') == 'mrs':
            raise RuntimeError(f'Stash 不支持 .mrs 规则集：{name}')

    for group in stash_doc['proxy-groups']:
        for member in group.get('proxies') or []:
            if member not in group_set and member not in STASH_BUILTINS:
                raise RuntimeError(f'Stash 策略组「{group["name"]}」引用了未定义组「{member}」')

    for rule in rules:
        if rule.startswith(('GEOSITE,', 'AND,')):
            raise RuntimeError(f'Stash 不支持该规则语法：{rule}')
        if rule.startswith('RULE-SET,'):
            provider = rule.split(',')[1].strip()
            if provider not in providers:
                raise RuntimeError(f'Stash RULE-SET 引用了未定义规则集「{provider}」')
        target = metaxdctl.rule_target(rule)
        if target not in group_set and target not in STASH_BUILTINS:
            raise RuntimeError(f'Stash 规则指向未定义策略组「{target}」：{rule}')


def render_mihomo_yaml(mihomo_doc: dict) -> str:
    header = (
        '# AUTO-GENERATED by scripts/build-rules.py from config/rules-source.yaml.\n'
        '# Do not edit manually; update config/rules-source.yaml and re-run the compiler.\n'
    )
    return header + yaml.safe_dump(mihomo_doc, allow_unicode=True, sort_keys=False, width=4096)


def render_verge_js(mihomo_doc: dict) -> str:
    providers_js = json.dumps(mihomo_doc['rule-providers'], ensure_ascii=False, indent=2)
    groups_js = json.dumps(mihomo_doc['proxy-groups'], ensure_ascii=False, indent=2)
    rules_js = json.dumps(mihomo_doc['rules'], ensure_ascii=False, indent=2)

    return (
        '// AUTO-GENERATED by scripts/build-rules.py from config/rules-source.yaml.\n'
        '// Do not edit manually; update config/rules-source.yaml and re-run the compiler.\n'
        '//\n'
        f'// Summary: {len(mihomo_doc["rule-providers"])} rule-providers, '
        f'{len(mihomo_doc["proxy-groups"])} proxy-groups, '
        f'{len(mihomo_doc["rules"])} rules.\n'
        '// Scope: replaces rule-providers / proxy-groups / rules only; keeps proxies,\n'
        '// proxy-providers, and Clash Verge Rev GUI settings (DNS / TUN / mode) intact.\n'
        '\n'
        'function main(config, profileName) {\n'
        '  if (!config || typeof config !== "object") {\n'
        '    return config;\n'
        '  }\n'
        '\n'
        '  config["rule-providers"] = RULE_PROVIDERS;\n'
        '  config["proxy-groups"] = PROXY_GROUPS;\n'
        '  config["rules"] = RULES;\n'
        '\n'
        '  return config;\n'
        '}\n'
        '\n'
        f'const RULE_PROVIDERS = {providers_js};\n'
        '\n'
        f'const PROXY_GROUPS = {groups_js};\n'
        '\n'
        f'const RULES = {rules_js};\n'
    )


class _LiteralStr(str):
    pass


def _literal_representer(dumper: yaml.Dumper, data: _LiteralStr) -> yaml.ScalarNode:
    return dumper.represent_scalar('tag:yaml.org,2002:str', data, style='|')


class _StashDumper(yaml.SafeDumper):
    pass


_StashDumper.add_representer(_LiteralStr, _literal_representer)


def render_stash_yaml(meta: dict, stash_doc: dict) -> str:
    header = (
        '# =====================================================================\n'
        '# AUTO-GENERATED by scripts/build-rules.py from config/rules-source.yaml.\n'
        '# Do not edit manually; update config/rules-source.yaml and re-run the compiler.\n'
        '# =====================================================================\n'
    )
    meta_doc = {
        'name': meta['name'],
        'desc': _LiteralStr(meta['desc']),
        'author': meta['author'],
        'date': str(meta['date']),
        'version': str(meta['version']),
    }
    meta_yaml = yaml.dump(meta_doc, Dumper=_StashDumper, allow_unicode=True, sort_keys=False, width=4096)
    providers_yaml = yaml.safe_dump(
        {'rule-providers': stash_doc['rule-providers']},
        allow_unicode=True, sort_keys=False, width=4096,
    )
    groups_yaml = yaml.safe_dump(
        {'proxy-groups': stash_doc['proxy-groups']},
        allow_unicode=True, sort_keys=False, width=4096,
    ).replace('proxy-groups:\n', 'proxy-groups: #!replace\n', 1)
    rules_yaml = yaml.safe_dump(
        {'rules': stash_doc['rules']},
        allow_unicode=True, sort_keys=False, width=4096,
    ).replace('rules:\n', 'rules: #!replace\n', 1)

    return header + meta_yaml + '\n' + providers_yaml + '\n' + groups_yaml + '\n' + rules_yaml


def build_all(source_path: Path) -> tuple[dict, dict, dict[str, str]]:
    source = metaxd.load_yaml(source_path.read_text(encoding='utf-8'))
    source_dir = source_path.parent

    mihomo_doc = {
        'rule-providers': compile_providers(source, 'mihomo'),
        'rules': compile_rules(source, 'mihomo', source_dir),
        'proxy-groups': compile_groups(source, 'mihomo'),
    }
    metaxdctl.check_shared(mihomo_doc)

    stash_doc = {
        'rule-providers': compile_providers(source, 'stash'),
        'proxy-groups': compile_groups(source, 'stash'),
        'rules': compile_rules(source, 'stash', source_dir),
    }
    check_stash(stash_doc)

    outputs = {
        'mihomo': render_mihomo_yaml(mihomo_doc),
        'verge': render_verge_js(mihomo_doc),
        'stash': render_stash_yaml(source['meta'], stash_doc),
    }
    return mihomo_doc, stash_doc, outputs


def main() -> int:
    parser = argparse.ArgumentParser(description='从统一规则源文件编译 Mihomo / Clash Verge Rev / Stash 覆写产物')
    parser.add_argument('--source', type=Path, default=DEFAULT_SOURCE, help='统一规则源 YAML 路径')
    parser.add_argument('--mihomo-out', type=Path, default=DEFAULT_MIHOMO, help='Mihomo shared-rules.yaml 输出路径')
    parser.add_argument('--verge-out', type=Path, default=DEFAULT_VERGE, help='Clash Verge Rev global-override.js 输出路径')
    parser.add_argument('--stash-out', type=Path, default=DEFAULT_STASH, help='Stash General.stoverride 输出路径')
    parser.add_argument('--check', action='store_true', help='仅检查三端编译产物是否与源文件一致')
    args = parser.parse_args()

    mihomo_doc, stash_doc, rendered = build_all(args.source)
    targets = (
        ('mihomo', args.mihomo_out, rendered['mihomo']),
        ('verge', args.verge_out, rendered['verge']),
        ('stash', args.stash_out, rendered['stash']),
    )

    if args.check:
        stale = []
        for label, path, content in targets:
            if not path.exists() or path.read_text(encoding='utf-8') != content:
                stale.append(f'{label}: {path}')
        if stale:
            raise SystemExit('编译产物与源文件不同步：\n  ' + '\n  '.join(stale))
        print(
            f'OK: 三端产物与 {args.source} 一致'
            f'（Mihomo/Verge: {len(mihomo_doc["rule-providers"])} providers, '
            f'{len(mihomo_doc["proxy-groups"])} groups, {len(mihomo_doc["rules"])} rules; '
            f'Stash: {len(stash_doc["rule-providers"])} providers, '
            f'{len(stash_doc["proxy-groups"])} groups, {len(stash_doc["rules"])} rules）'
        )
        return 0

    for _, path, content in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8', newline='\n')

    print(
        f'已编译三端产物：\n'
        f'  - {args.mihomo_out}\n'
        f'  - {args.verge_out}\n'
        f'  - {args.stash_out}\n'
        f'统计：Mihomo/Verge {len(mihomo_doc["rule-providers"])} providers / '
        f'{len(mihomo_doc["proxy-groups"])} groups / {len(mihomo_doc["rules"])} rules；'
        f'Stash {len(stash_doc["rule-providers"])} providers / '
        f'{len(stash_doc["proxy-groups"])} groups / {len(stash_doc["rules"])} rules'
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
