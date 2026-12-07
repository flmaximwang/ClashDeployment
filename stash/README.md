# Stash 覆写部署流程（macOS / iOS）

本目录是一套**独立于仓库根目录 Ubuntu Server（Mihomo + MetaCubeXD）流程**的客户端代理配置方案，面向使用 **Stash** 的 macOS 与 iOS 设备，通过 iCloud Drive 同步覆写文件。

## 设计原则

与服务端方案类似，这套覆写解决「换机场不想重写规则」的问题，遵循四条约定：

1. **订阅无关**：不引用任何机场自带策略组名，全部策略组通过 `include-all: true` + `filter` 按节点名地区关键字现场生成。
2. **完全接管机场策略与规则**：`General.stoverride`（v3.0.0）使用 `proxy-groups: #!replace` 与 `rules: #!replace` 清除订阅自带的策略组与规则，并以 `MATCH,通用节点` 兜底；因此多覆写同时启用时，**`General.stoverride` 必须排在列表首位**，让后续覆写（如 `Tailscale-*`、`ClaudeCode`）在其基础上叠加节点与前插规则。
3. **统一策略组命名与 Stash 兼容规则集**：
   - 通用出口：`通用节点`（select，可选 `自动选择` / `手动选择` / 各地区组）、`自动选择`（url-test）、`手动选择`；
   - 地区组：`🇭🇰香港节点`、`🏝️台湾节点`、`🇯🇵日本节点`、`🇸🇬新加坡节点`、`🇺🇸美国节点`、`🇰🇷韩国节点`、`🇬🇧英国节点`；
   - 特殊策略组：对齐 `config/shared-rules.yaml` 体系，包含 `Google AI`（不含香港，默认美国）、`AI服务`、`中国大陆 AI`、`静态资源`、`苹果服务`、`谷歌服务`、`微软服务`、`Github`、`哔哩哔哩`、`巴哈姆特`、`Youtube`、`Netflix`、`TikTok`、`Telegram`、`Twitter`、`广告拦截`；将 Mihomo 专用的 `GEOSITE` 与 `.mrs` 替换为显式规则及 Stash 兼容的 `text` `rule-providers`；
   - 自建节点统一用 `custom-` 前缀，自动被 `自动选择` / `手动选择` 等动态组排除，避免链式代理或控制面拨号回环。
4. **凭据不入库**：含真实密码、中转 IP 或 Tailscale `auth-key` 的覆写只提交脱敏模板（`*.example.stoverride`），本地真实文件由 `.gitignore` 排除。

## 文件清单与启用矩阵

| 文件 | 用途 | macOS | iOS | 说明 |
| --- | --- | :---: | :---: | --- |
| `overrides/General.stoverride` | 核心全接管分流 + 地区组 + 16 个特殊策略组 | 启用（置顶） | 启用（置顶） | 订阅无关，`#!replace` 清除机场自带组与规则 |
| `overrides/Tailscale-MacOS.example.stoverride` | macOS 内置 Tailscale 节点 + 控制面/DNS 规则（仅出站） | 按模板生成 | 关闭 | 复制为 `Tailscale-MacOS.stoverride` 并填 Mac 专用 `auth-key` |
| `overrides/Tailscale-iOS.example.stoverride` | iOS 内置 Tailscale 节点 + 控制面/DNS 规则（仅出站） | 关闭 | 按模板生成 | 复制为 `Tailscale-iOS.stoverride` 并填 iOS 专用 `auth-key` |
| `overrides/ClaudeCode.example.stoverride` | Claude / Stripe 链式长效出口模板 | 按模板生成 | 按模板生成 | 复制为 `ClaudeCode.stoverride` 并填节点凭据 |

## 部署步骤

1. **准备覆写目录**
   - macOS 上 Stash 的 iCloud 覆写目录默认位于：
     `~/Library/Mobile Documents/iCloud~ws~stash~icloud/Documents/override/`
   - 放入该目录的 `.stoverride` 文件会自动经 iCloud Drive 同步到同 Apple ID 下的 iPhone / iPad Stash。

2. **复制并按需填写覆写**
   ```bash
   STASH_OV="$HOME/Library/Mobile Documents/iCloud~ws~stash~icloud/Documents/override"
   cp stash/overrides/General.stoverride "$STASH_OV/"

   # 按设备分别复制模板并填入各自的 Tailscale auth-key（一次性 key 不可跨设备复用）：
   cp stash/overrides/Tailscale-MacOS.example.stoverride "$STASH_OV/Tailscale-MacOS.stoverride"
   cp stash/overrides/Tailscale-iOS.example.stoverride "$STASH_OV/Tailscale-iOS.stoverride"

   # 如需 Claude 专属出口，复制模板后填入真实凭据：
   cp stash/overrides/ClaudeCode.example.stoverride "$STASH_OV/ClaudeCode.stoverride"
   ```

3. **在各设备 Stash 中按启用矩阵勾选**
   - macOS：启用 `General`（排首位）+ `Tailscale-MacOS`（并关闭外置 Tailscale.app，避免与 Stash 增强模式产生双 VPN 路由冲突）。
   - iOS：启用 `General`（排首位）+ `Tailscale-iOS`。
   - 策略页确认 `Google AI` 当前选中 `🇺🇸美国节点`（或其他可用地区，默认即美国）。

## Tailscale 裸 IP（`100.64.0.0/10`）与 Stash TUN 排坑

使用 Stash 内置 `type: tailscale` 节点时，如果访问 `*.ts.net`（MagicDNS，走 Fake-IP）正常，但直接访问 `100.x.x.x` 裸 IP（如 `ssh 100.107.237.60`、`git annex push`）超时，通常是因为系统路由表里 `100.64.0.0/10` 被排除出了 Stash `utun` 网卡（落回物理网卡）：

1. 打开 Stash **设置**：
   - 确认 **「通过 Stash TUN 路由 Tailscale tailnet 地址」** 已开启；
   - 进入 **「跳过 TUN」**，检查并删除其中的 **`100.64.0.0/10`**；
   - **保留「跳过代理」中的 `100.64.0.0/10` 与 `*.ts.net`**（它们用于让流量走 TUN 而非 HTTP 代理）。
2. 关闭再重新打开 Stash **增强模式（TUN）** 刷新系统路由表。
3. 验证 `route -n get 100.x.x.x` 输出的 `interface` 为 Stash 的 `utun*`（而非物理网卡 `en*`）。

## Google AI（Gemini + Antigravity）规则说明

`General.stoverride` 将 Gemini（含 iOS App）与 Antigravity 合并到同一个 `Google AI` 策略组（美 / 日 / 英 / 韩 / 新 / 台 + 自动选择，刻意不含香港）：

- **同出口一致性**：OAuth（`accounts.google.com` / `oauth2.googleapis.com`）与 Gemini App 地区判定入口（`robinfrontend-pa.googleapis.com`）必须从同一地区节点出去，避免账号与判定地区分裂。
- **App 后端兜底**：通过 `DOMAIN-KEYWORD,-pa.googleapis.com` 覆盖 `signaler-pa`、`assistantfrontend-pa`、`geller-pa` 等 `*-pa` 系列后端，并显式收纳 `update.googleapis.com`、`googleusercontent.com`、`gvt1.com`。
- **iOS 缓存注意**：更换 `Google AI` 地区或更新覆写版本后，需从后台**强制退出 Gemini App 再重开**，否则 App 会继续展示上次缓存的地区受限提示。
- **节点 IP 送中**：若日志确认 `robinfrontend-pa.googleapis.com` 已命中 `Google AI` 且出口为美国节点，但仍提示地区不支持，属于该共享节点 IP 被 Google 自有 GeoIP 判为中国大陆；切到另一台美国节点或英国节点即可。

## 本地校验

修改 `.stoverride` 后，可在提交前用系统自带 Ruby 校验 YAML 语法、策略组引用闭包与 `RULE-SET` 完整性：

```bash
ruby -ryaml -e '
  c = YAML.load_file("stash/overrides/General.stoverride")
  groups = c["proxy-groups"].map { |g| g["name"] }
  providers = (c["rule-providers"] || {}).keys
  builtins = %w[DIRECT REJECT REJECT-DROP]

  bad_group_refs = c["proxy-groups"].flat_map { |g| Array(g["proxies"]) }.uniq.reject { |p|
    groups.include?(p) || builtins.include?(p)
  }
  bad_rule_targets = c["rules"].map { |r|
    parts = r.split(",").map(&:strip)
    parts.last == "no-resolve" ? parts[-2] : parts.last
  }.uniq.reject { |t| groups.include?(t) || builtins.include?(t) }
  bad_rulesets = c["rules"].select { |r| r.start_with?("RULE-SET,") }.map { |r|
    r.split(",")[1].strip
  }.uniq.reject { |p| providers.include?(p) }

  abort "bad group refs: #{bad_group_refs}" unless bad_group_refs.empty?
  abort "bad rule targets: #{bad_rule_targets}" unless bad_rule_targets.empty?
  abort "bad rule-sets: #{bad_rulesets}" unless bad_rulesets.empty?
  puts "OK: version=#{c["version"]}, groups=#{groups.size}, providers=#{providers.size}, rules=#{c["rules"].size}"
'
```
