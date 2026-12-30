import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from build_rules.clash_verge_rev import render_verge_js
from build_rules.core import load_source, load_yaml
from build_rules.mihomo import build_mihomo_doc, render_mihomo_yaml
from build_rules.stash import build_stash_doc, render_stash_yaml

STATIC_CDN_RULES = (
    'RULE-SET,StaticResources,静态资源',
    'RULE-SET,CDNResources,静态资源',
    'RULE-SET,AdditionalCDNResources,静态资源',
)

STASH_GITHUB_RULES = (
    'DOMAIN-SUFFIX,github.com,Github',
    'DOMAIN-SUFFIX,githubusercontent.com,Github',
    'DOMAIN-SUFFIX,githubassets.com,Github',
    'DOMAIN-SUFFIX,github.io,Github',
    'DOMAIN-SUFFIX,github.dev,Github',
    'DOMAIN-SUFFIX,ghcr.io,Github',
)

TAILSCALE_COMMON_RULES = (
    'DOMAIN,controlplane.tailscale.com,Tailscale',
    'DOMAIN-SUFFIX,tailscale.com,Tailscale',
    'DOMAIN-SUFFIX,tailscale.io,DIRECT',
    'DST-PORT,41641,DIRECT',
    'DST-PORT,3478,DIRECT',
    'DST-PORT,33445,DIRECT',
)

TAILSCALE_TAILNET_RULES = (
    'DOMAIN-SUFFIX,ts.net,DIRECT',
    'IP-CIDR,100.64.0.0/10,DIRECT,no-resolve',
    'IP-CIDR6,fd7a:115c:a1e0::/48,DIRECT,no-resolve',
)

STASH_REGIONAL_DYNAMIC_GROUPS = (
    '🇭🇰香港节点-自动',
    '🇭🇰香港节点',
    '🏝️台湾节点-自动',
    '🏝️台湾节点',
    '🇸🇬新加坡节点-自动',
    '🇸🇬新加坡节点',
    '🇯🇵日本节点-自动',
    '🇯🇵日本节点',
    '🇺🇸美国节点-自动',
    '🇺🇸美国节点',
    '🇰🇷韩国节点-自动',
    '🇰🇷韩国节点',
    '🇬🇧英国节点-自动',
    '🇬🇧英国节点',
)


def _extract_verge_rules(js_path: Path) -> list[str]:
    text = js_path.read_text(encoding='utf-8')
    match = re.search(r'^const RULES = (\[.*?\]);$', text, flags=re.MULTILINE | re.DOTALL)
    if not match:
        raise AssertionError(f'无法从 {js_path} 解析 RULES 常量')
    return json.loads(match.group(1))


class TestRuleOrdering(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source, _ = load_source(ROOT / 'config' / 'base.yaml', ROOT / 'config' / 'rules')
        cls.mihomo_doc = build_mihomo_doc(cls.source)
        cls.stash_doc = build_stash_doc(cls.source)

    def test_compiled_outputs_match_source(self) -> None:
        mihomo_path = ROOT / 'deployment' / 'metacubexd' / 'shared-rules.yaml'
        verge_path = ROOT / 'overrides' / 'clash-verge-rev' / 'global-override.js'
        stash_path = ROOT / 'overrides' / 'stash' / 'overrides' / 'General.stoverride'

        self.assertEqual(mihomo_path.read_text(encoding='utf-8'), render_mihomo_yaml(self.mihomo_doc))
        self.assertEqual(verge_path.read_text(encoding='utf-8'), render_verge_js(self.mihomo_doc))
        self.assertEqual(
            stash_path.read_text(encoding='utf-8'),
            render_stash_yaml(self.source['meta'], self.stash_doc),
        )

    def test_mihomo_github_precedes_static_cdn_rules(self) -> None:
        shared_path = ROOT / 'deployment' / 'metacubexd' / 'shared-rules.yaml'
        rules = load_yaml(shared_path.read_text(encoding='utf-8'))['rules']

        github_rule = 'GEOSITE,github,Github'
        self.assertEqual(rules.count(github_rule), 1)
        github_idx = rules.index(github_rule)

        for cdn_rule in STATIC_CDN_RULES:
            self.assertIn(cdn_rule, rules)
            self.assertLess(
                github_idx,
                rules.index(cdn_rule),
                f'{github_rule} 必须早于 {cdn_rule}',
            )

        # 确认早于 StaticResources 的其它高优先级分流未被破坏
        self.assertLess(rules.index('DOMAIN-SUFFIX,apple.com,苹果服务'), rules.index(STATIC_CDN_RULES[0]))
        self.assertLess(rules.index('DOMAIN-SUFFIX,apple.com,苹果服务'), github_idx)

    def test_verge_github_precedes_static_cdn_rules(self) -> None:
        verge_path = ROOT / 'overrides' / 'clash-verge-rev' / 'global-override.js'
        rules = _extract_verge_rules(verge_path)

        github_rule = 'GEOSITE,github,Github'
        self.assertEqual(rules.count(github_rule), 1)
        github_idx = rules.index(github_rule)

        for cdn_rule in STATIC_CDN_RULES:
            self.assertIn(cdn_rule, rules)
            self.assertLess(
                github_idx,
                rules.index(cdn_rule),
                f'Clash Verge Rev 中 {github_rule} 必须早于 {cdn_rule}',
            )

    def test_stash_github_precedes_static_cdn_rules(self) -> None:
        stash_path = ROOT / 'overrides' / 'stash' / 'overrides' / 'General.stoverride'
        rules = load_yaml(stash_path.read_text(encoding='utf-8'))['rules']

        first_cdn_idx = min(rules.index(cdn_rule) for cdn_rule in STATIC_CDN_RULES)
        for github_rule in STASH_GITHUB_RULES:
            self.assertEqual(rules.count(github_rule), 1)
            self.assertLess(
                rules.index(github_rule),
                first_cdn_idx,
                f'Stash 中 {github_rule} 必须早于 StaticResources / CDN 规则',
            )

    def test_stash_excludes_tailscale_and_custom_nodes(self) -> None:
        stash_path = ROOT / 'overrides' / 'stash' / 'overrides' / 'General.stoverride'
        groups = {g['name']: g for g in load_yaml(stash_path.read_text(encoding='utf-8'))['proxy-groups']}

        expected_filter = '^(?:[^c]|c[^u]|cu[^s]|cus[^t]|cust[^o]|custo[^m]).*[^A-Z-]'
        for name in ('手动选择', '自动选择'):
            self.assertEqual(groups[name].get('filter'), expected_filter)

        for name in ('手动选择', '自动选择', *STASH_REGIONAL_DYNAMIC_GROUPS):
            group = groups[name]
            exclude_filter = group.get('exclude-filter')
            self.assertIsNotNone(exclude_filter, f'{name} 缺少 exclude-filter')
            pattern = re.compile(exclude_filter)
            for excluded in ('自定义|Tailscale', 'custom-ts-iphone', 'custom-ts-macos', 'CUSTOM-test'):
                self.assertIsNotNone(
                    pattern.search(excluded),
                    f'{name} 的 exclude-filter 未排除 {excluded!r}',
                )
            for kept in ('香港 01', '🇺🇸US-01', '🇭🇰香港节点-自动', '🇸🇬新加坡节点-自动'):
                self.assertIsNone(
                    pattern.search(kept),
                    f'{name} 的 exclude-filter 误排除了 {kept!r}',
                )
            self.assertEqual(group.get('exclude-type'), 'tailscale', f'{name} 应设置 exclude-type: tailscale')

    def test_tailscale_group_defined_with_direct_first(self) -> None:
        stash_path = ROOT / 'overrides' / 'stash' / 'overrides' / 'General.stoverride'
        shared_path = ROOT / 'deployment' / 'metacubexd' / 'shared-rules.yaml'

        stash_groups = {g['name']: g for g in load_yaml(stash_path.read_text(encoding='utf-8'))['proxy-groups']}
        mihomo_groups = {g['name']: g for g in load_yaml(shared_path.read_text(encoding='utf-8'))['proxy-groups']}

        self.assertIn('Tailscale', stash_groups)
        self.assertEqual(stash_groups['Tailscale']['type'], 'select')
        self.assertEqual(
            stash_groups['Tailscale']['proxies'],
            ['DIRECT', '通用节点', '🇭🇰香港节点', '🇸🇬新加坡节点', '🇯🇵日本节点', '🇺🇸美国节点', '手动选择'],
        )

        self.assertIn('Tailscale', mihomo_groups)
        self.assertEqual(mihomo_groups['Tailscale']['type'], 'select')
        self.assertEqual(
            mihomo_groups['Tailscale']['proxies'],
            ['DIRECT', '选择代理', '香港节点', '新加坡节点', '日本节点', '美国节点', '手动选择'],
        )
        self.assertIn('Tailscale', mihomo_groups['GLOBAL']['proxies'])

    def test_tailscale_rules_order_and_platform_split(self) -> None:
        shared_path = ROOT / 'deployment' / 'metacubexd' / 'shared-rules.yaml'
        verge_path = ROOT / 'overrides' / 'clash-verge-rev' / 'global-override.js'
        stash_path = ROOT / 'overrides' / 'stash' / 'overrides' / 'General.stoverride'

        mihomo_rules = load_yaml(shared_path.read_text(encoding='utf-8'))['rules']
        verge_rules = _extract_verge_rules(verge_path)
        stash_rules = load_yaml(stash_path.read_text(encoding='utf-8'))['rules']

        for label, rules, gfw_rule in (
            ('Mihomo', mihomo_rules, 'RULE-SET,GFWList,选择代理'),
            ('Verge', verge_rules, 'RULE-SET,GFWList,选择代理'),
            ('Stash', stash_rules, 'RULE-SET,GFWList,通用节点'),
        ):
            earliest_later_idx = min(
                rules.index(later) for later in (*STATIC_CDN_RULES, gfw_rule)
            )
            for ts_rule in TAILSCALE_COMMON_RULES:
                self.assertEqual(rules.count(ts_rule), 1, f'{label} 缺少或重复规则：{ts_rule}')
                self.assertLess(
                    rules.index(ts_rule),
                    earliest_later_idx,
                    f'{label} 中 {ts_rule} 必须早于 StaticResources / AdditionalCDNResources / GFWList',
                )

        # tailnet 内网地址三端统一 DIRECT（Stash 不再依赖内置 Tailscale 设备覆写，
        # 也避免通过 HTTP 代理访问 100.64.0.0/10 时落入 MATCH 走境外节点超时）
        for rule in TAILSCALE_TAILNET_RULES:
            self.assertEqual(stash_rules.count(rule), 1, f'Stash 缺少规则：{rule}')
            self.assertEqual(mihomo_rules.count(rule), 1, f'Mihomo 缺少规则：{rule}')
            self.assertEqual(verge_rules.count(rule), 1, f'Verge 缺少规则：{rule}')

        # 校验 Mihomo merge-base.yaml 的 fake-ip-filter 放行 Tailscale 域名
        merge_base = load_yaml((ROOT / 'deployment' / 'metacubexd' / 'merge-base.yaml').read_text(encoding='utf-8'))
        fake_ip_filter = merge_base['dns']['fake-ip-filter']
        for domain in ('+.tailscale.com', '+.tailscale.io', '+.ts.net'):
            self.assertIn(domain, fake_ip_filter)


if __name__ == '__main__':
    unittest.main()
