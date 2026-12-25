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


if __name__ == '__main__':
    unittest.main()
