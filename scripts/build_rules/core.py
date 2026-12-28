"""共享规则加载、目标筛选、映射与去重逻辑。"""
from __future__ import annotations

from pathlib import Path

import yaml

ALL_TARGETS = ('mihomo', 'stash')
GROUP_KEY_ORDER = (
    'name', 'icon', 'hidden', 'include-all', 'type', 'filter',
    'exclude-filter', 'exclude-type', 'url',
    'proxies', 'interval', 'tolerance', 'lazy',
)


class MihomoLoader(yaml.SafeLoader):
    """mihomo 按 YAML 1.2 读配置；off/on 必须保持字符串。"""

    yaml_implicit_resolvers = {
        key: [(tag, pattern) for tag, pattern in resolvers
              if tag != 'tag:yaml.org,2002:bool' or key in 'tTfF']
        for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


def load_yaml(text: str):
    return yaml.load(text, Loader=MihomoLoader)


def load_source(base_path: Path, rules_dir: Path | None) -> tuple[dict, Path]:
    source = load_yaml(base_path.read_text(encoding='utf-8'))
    if rules_dir is not None:
        rule_files = sorted(rules_dir.glob('*.yaml'))
        if not rule_files:
            raise RuntimeError(f'{rules_dir} 下没有找到任何 .yaml 规则文件')
        sections: list[dict] = []
        for rf in rule_files:
            loaded = load_yaml(rf.read_text(encoding='utf-8'))
            if not isinstance(loaded, list):
                raise RuntimeError(f'{rf} 必须是 rule section 列表')
            sections.extend(loaded)
        source['rules'] = sections
    return source, base_path.parent


def rule_target(rule: str) -> str:
    """规则末段是策略组，但 GEOIP/IP-CIDR 类规则尾部可能还有 no-resolve 等选项。"""
    fields = [field.strip() for field in rule.split(',')]
    for field in reversed(fields[1:]):
        if field in ('no-resolve', 'src'):
            continue
        return field
    return fields[-1]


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


def compile_rules(source: dict, target: str) -> list[str]:
    mappings = source.get('target_mappings', {}).get(target, {})
    group_map = mappings.get('groups', {})
    rules: list[str] = []
    seen_exact: set[str] = set()
    seen_domain_keys: set[tuple[str, str]] = set()

    def append_rule(raw_rule: str) -> None:
        mapped = map_rule_target(raw_rule, group_map)
        parts = [field.strip() for field in mapped.split(',')]
        if len(parts) >= 3 and parts[0] in ('DOMAIN', 'DOMAIN-SUFFIX'):
            key = (parts[0], parts[1])
            if key in seen_domain_keys:
                return
            seen_domain_keys.add(key)
        elif mapped in seen_exact:
            return
        seen_exact.add(mapped)
        rules.append(mapped)

    for section in source['rules']:
        if not matches_target(section, target):
            continue
        for entry in section.get('items', []):
            if isinstance(entry, str):
                append_rule(entry)
            elif isinstance(entry, dict) and matches_target(entry, target):
                append_rule(entry['rule'])

    return rules
