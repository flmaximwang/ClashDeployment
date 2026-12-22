# Clash Verge Rev 全局覆写脚本

本目录保存由 [`config/base.yaml`](../../config/base.yaml) 与 [`config/rules/`](../../config/rules/) 编译生成的 **Clash Verge Rev 全局扩展脚本**（Global Extend Script），用于在 Windows / macOS / Linux 桌面端全接管机场订阅的策略组与分流规则。

## 文件说明

| 文件 | 说明 |
| --- | --- |
| [`global-override.js`](global-override.js) | 编译产物，直接导入 Clash Verge Rev 的「全局扩展脚本」使用 |
| [`../../scripts/build-rules.py`](../../scripts/build-rules.py) | 统一编译脚本：校验并同步生成 `shared-rules.yaml`、`global-override.js` 与 `General.stoverride` |

## 设计原则

与本仓库的 Mihomo / MetaCubeXD 方案保持完全一致：

1. **订阅无关**：不引用机场自带的策略组名，全部策略组通过 Mihomo 原生 `include-all: true` + `filter` 自动吸纳当前订阅中的全部节点（`proxies` 与 `proxy-providers` 均兼容）。
2. **只接管三段**：`main(config, profileName)` 仅全量替换 `rule-providers`、`proxy-groups` 与 `rules` 三个键，保留订阅节点以及 Clash Verge Rev 界面/本地扩展配置托管的 `dns`、`tun`、`mode`、`allow-lan` 等运行时设置。
3. **单一真相源**：不要手工修改 `global-override.js`。修改规则或策略组时，统一编辑 [`config/base.yaml`](../../config/base.yaml) / [`config/rules/`](../../config/rules/) 后重新编译。

## 使用方法

1. 打开 **Clash Verge Rev** → **订阅（Profiles）**。
2. 在「全局扩展脚本（Global Extend Script）」中右键 → **编辑文件**（或新建全局扩展脚本），将 [`global-override.js`](global-override.js) 的完整内容粘贴保存；或在「全局扩展脚本」启用该脚本。
3. 确认 Clash Verge Rev 设置中已启用兼容 Mihomo 的规则支持（GeoData 文件正常加载；如需域名嗅探或 TUN 模式，直接在客户端界面开关即可）。
4. 切换到任意机场订阅，在「代理」与「规则」页面确认已加载自管策略组（共 47 个，其中 7 个隐藏自动子组）与规则（以 `MATCH,Final` 收尾）。

## 重新编译

修改 [`config/base.yaml`](../../config/base.yaml) 或 [`config/rules/*.yaml`](../../config/rules/) 后，在仓库根目录运行：

```bash
python3 scripts/build-rules.py
# 若本地未全局安装 PyYAML，可用 uv：
uv run --with pyyaml python scripts/build-rules.py
```

检查三端产物是否与 `config/` 源文件同步（可用于提交前校验）：

```bash
python3 scripts/build-rules.py --check
```
