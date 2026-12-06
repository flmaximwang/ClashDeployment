# Stash 覆写部署流程（macOS / iOS）

本目录是一套**独立于仓库根目录 Ubuntu Server（Mihomo + MetaCubeXD）流程**的客户端代理配置方案，面向使用 **Stash** 的 macOS 与 iOS 设备，通过 iCloud Drive 同步覆写文件。

## 设计原则

与服务端方案类似，这套覆写解决「换机场不想重写规则」的问题，遵循四条约定：

1. **订阅无关**：不引用任何机场自带策略组名，全部跨订阅策略组通过 `include-all: true` + `filter` 按节点名地区关键字现场生成。
2. **命名隔离**：覆写定义的策略组统一带 `跨订阅-` 前缀（以及 `Google AI` 专用组），与订阅自带组一眼区分；自建节点统一用 `custom-` 前缀，自动被所有跨订阅组排除，避免链式代理拨号回环。
3. **不写 `MATCH`**：覆写规则前插到订阅规则之前，只接管需要确定性出口的域名与 `GEOIP,LAN/CN,DIRECT`，其余流量继续沿用订阅原规则。
4. **凭据不入库**：含真实密码、中转 IP 或 Tailscale `auth-key` 的覆写只提交脱敏模板（`*.example.stoverride`），本地真实文件由 `.gitignore` 排除。

## 文件清单与启用矩阵

| 文件 | 用途 | macOS | iOS | 说明 |
| --- | --- | :---: | :---: | --- |
| `overrides/General.stoverride` | 核心通用分流 + 地区组 + `Google AI` 组 | 启用 | 启用 | 订阅无关，可直接放入 Stash 覆写目录 |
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
   - macOS：启用 `General` + `Tailscale-MacOS`（并关闭外置 Tailscale.app，避免与 Stash 增强模式产生双 VPN 路由冲突）。
   - iOS：启用 `General` + `Tailscale-iOS`。
   - 策略页确认 `Google AI` 当前选中 `🇺🇸跨订阅-美国`（或其他可用地区，默认即美国）。

## Google AI（Gemini + Antigravity）规则说明

`General.stoverride` 将 Gemini（含 iOS App）与 Antigravity 合并到同一个 `Google AI` 策略组（美 / 日 / 英 / 韩 / 新 / 台 + 自动优选，刻意不含香港）：

- **同出口一致性**：OAuth（`accounts.google.com` / `oauth2.googleapis.com`）与 Gemini App 地区判定入口（`robinfrontend-pa.googleapis.com`）必须从同一地区节点出去，避免账号与判定地区分裂。
- **App 后端兜底**：通过 `DOMAIN-KEYWORD,-pa.googleapis.com` 覆盖 `signaler-pa`、`assistantfrontend-pa`、`geller-pa` 等 `*-pa` 系列后端，并显式收纳 `update.googleapis.com`、`googleusercontent.com`、`gvt1.com`。
- **iOS 缓存注意**：更换 `Google AI` 地区或更新覆写版本后，需从后台**强制退出 Gemini App 再重开**，否则 App 会继续展示上次缓存的地区受限提示。
- **节点 IP 送中**：若日志确认 `robinfrontend-pa.googleapis.com` 已命中 `Google AI` 且出口为美国节点，但仍提示地区不支持，属于该共享节点 IP 被 Google 自有 GeoIP 判为中国大陆；切到另一台美国节点或英国节点即可。

## 本地校验

修改 `.stoverride` 后，可在提交前用系统自带 Ruby 校验 YAML 语法与策略组引用闭包：

```bash
ruby -ryaml -e '
  c = YAML.load_file("stash/overrides/General.stoverride")
  groups = c["proxy-groups"].map { |g| g["name"] }
  bad = c["rules"].map { |r| r.split(",").last.strip }.uniq.reject { |t|
    groups.include?(t) || %w[DIRECT REJECT no-resolve].include?(t)
  }
  abort "bad targets: #{bad}" unless bad.empty?
  puts "OK: version=#{c["version"]}, groups=#{groups.size}, rules=#{c["rules"].size}"
'
```
