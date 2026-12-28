# Stash 覆写部署流程（macOS / iOS）

本目录是一套**独立于仓库根目录 Ubuntu Server（Mihomo + MetaCubeXD）流程**的客户端代理配置方案，面向使用 **Stash** 的 macOS 与 iOS 设备，通过 iCloud Drive 同步覆写文件。

## 设计原则

与服务端方案类似，这套覆写解决「换机场不想重写规则」的问题，遵循四条约定：

1. **订阅无关**：不引用任何机场自带策略组名，全部策略组通过 `include-all: true` + `filter` 按节点名地区关键字现场生成。
2. **完全接管机场策略与规则**：`General.stoverride`（v3.5.0）使用 `proxy-groups: #!replace` 与 `rules: #!replace` 清除订阅自带的策略组与规则，并以 `MATCH,通用节点` 兜底；因此多覆写同时启用时，**`General.stoverride` 必须排在列表首位**，让后续覆写（如 `Tailscale-*`、`ClaudeCode`）在其基础上叠加节点与前插规则。
3. **统一策略组命名与 Stash 兼容规则集**：
   - 通用出口：`通用节点`（select，可选 `自动选择` / `手动选择` / 各地区组）、`自动选择`（url-test）、`手动选择`（select，可选各地区自动子组或具体节点）；
   - 地区组：`🇭🇰香港节点`、`🏝️台湾节点`、`🇯🇵日本节点`、`🇸🇬新加坡节点`、`🇺🇸美国节点`、`🇰🇷韩国节点`、`🇬🇧英国节点`（`select`，可切到隐藏的 `*-自动` 测速子组或手动节点）；
   - 特殊策略组：对齐 `deployment/metacubexd/shared-rules.yaml` 体系，包含 `Google AI`（不含香港，默认美国）、`反VPN直连`（签证预约 / 移民政务 / 强风控站点，默认 `DIRECT`）、`Tailscale`（Tailscale 控制面分流，默认 `DIRECT`，可按需切到代理）、`学术服务`（学术出版 / 文献库，默认走 `通用节点`，可整体切 `DIRECT`）、`AI 服务（国际）`、`AI 服务（大陆）`、`静态资源`、`苹果服务`、`谷歌服务`、`微软服务`、`Github`、`哔哩哔哩`、`巴哈姆特`、`Youtube`、`Netflix`、`TikTok`、`Telegram`、`Twitter`、`广告拦截`；将 Mihomo 专用的 `GEOSITE` 与 `.mrs` 替换为显式规则及 Stash 兼容的 `text`/`yaml` `rule-providers`；
   - 自建节点与内置 Tailscale 节点隔离：`自动选择`、`手动选择` 及各地区动态组均已配置 `exclude-filter: (?i)^(custom-|自定义\|)` 与 `exclude-type: tailscale`（Stash 5.1+ 支持），自动排除 `custom-*`、`自定义|Tailscale` 及任意 `type: tailscale` 节点，避免链式代理或控制面拨号回环；已注册的 `自定义|Tailscale` 等节点**无需改名**，可保持原设备身份。
4. **凭据不入库**：含真实密码、中转 IP 或 Tailscale `auth-key` 的覆写只提交脱敏模板（`*.example.stoverride`），本地真实文件由 `.gitignore` 排除。

## 文件清单与启用矩阵

| 文件 | 用途 | macOS | iOS | 说明 |
| --- | --- | :---: | :---: | --- |
| `overrides/General.stoverride` | 核心全接管分流 + 地区组 + 19 个特殊策略组 | 启用（置顶） | 启用（置顶） | 订阅无关，`#!replace` 清除机场自带组与规则 |
| `overrides/Tailscale-MacOS.example.stoverride` | macOS 内置 Tailscale 节点 + 控制面/DNS 规则（仅出站） | 按模板生成 | 关闭 | 复制为 `Tailscale-MacOS.stoverride` 并填 Mac 专用 `auth-key` |
| `overrides/Tailscale-iOS.example.stoverride` | iOS 内置 Tailscale 节点 + 控制面/DNS 规则（仅出站） | 关闭 | 按模板生成 | 复制为 `Tailscale-iOS.stoverride` 并填 iOS 专用 `auth-key` |
| `overrides/ClaudeCode.example.stoverride` | Claude / Stripe 链式长效出口模板 | 按模板生成 | 按模板生成 | 复制为 `ClaudeCode.stoverride` 并填节点凭据 |

## 架构说明：为什么用 Stash 内置 Tailscale 而非外置官方 App？

很多人在 macOS 上会直觉以为「Stash 跳过 TUN 里排除 `100.64.0.0/10`，就能和官方 Tailscale App 共存」，实际并非如此：

- **macOS 双 VPN 冲突机理**：在 macOS `NetworkExtension` 机制下，Stash 将 `100.64.0.0/10` 加入「跳过 TUN（`excludedRoutes`）」时，系统并不是把流量“让给另一个 VPN”，而是**显式写入一条 `100.64.0.0/10 -> 物理网卡（en*）` 的静态路由**，直接压掉官方 Tailscale App 指向其自身 `utun` 的同前缀路由，导致 Tailscale 在线却全段不通。要强行双开，只能额外部署 root `LaunchDaemon` 监听网络变更，往内核硬塞两条更细的 `/11` 路由（`100.64.0.0/11` 与 `100.96.0.0/11`）靠最长前缀匹配抢回来。
- **iOS 单 VPN 限制**：iOS 系统本身只允许同时激活一个 VPN，无法同时运行 Stash 与官方 Tailscale App。
- **单 VPN 方案与边界**：改用 Stash 内置 `type: tailscale` 节点并退出外置 Tailscale App 后，全系统只有 Stash 一个 `utun`，零路由冲突、无需后台守护脚本。但注意其边界：
  - **适合场景**：从 Mac / iPhone **主动出站**访问 tailnet 内的 NAS / 服务器（SSH、`git annex`、内网 Web 等）。
  - **不适用场景**：如果需要**入站**连回本机（其他设备通过 Tailscale 主动 SSH 到这台 Mac）、Taildrop、Exit Node / Subnet Router 发布等完整功能，仍需使用官方 Tailscale App（并自行配合 `/11` 路由守护或关闭 Stash 增强模式）。

## 部署步骤

1. **准备覆写目录**
   - macOS 上 Stash 的 iCloud 覆写目录默认位于：
     `~/Library/Mobile Documents/iCloud~ws~stash~icloud/Documents/override/`
   - 放入该目录的 `.stoverride` 文件会自动经 iCloud Drive 同步到同 Apple ID 下的 iPhone / iPad Stash。

2. **复制并按需填写覆写**
   ```bash
   STASH_OV="$HOME/Library/Mobile Documents/iCloud~ws~stash~icloud/Documents/override"
   cp overrides/stash/overrides/General.stoverride "$STASH_OV/"

   # 按设备分别复制模板并填入各自的 Tailscale auth-key（一次性 key 不可跨设备复用）：
   cp overrides/stash/overrides/Tailscale-MacOS.example.stoverride "$STASH_OV/Tailscale-MacOS.stoverride"
   cp overrides/stash/overrides/Tailscale-iOS.example.stoverride "$STASH_OV/Tailscale-iOS.stoverride"

   # 如需 Claude 专属出口，复制模板后填入真实凭据：
   cp overrides/stash/overrides/ClaudeCode.example.stoverride "$STASH_OV/ClaudeCode.stoverride"
   ```
   - 建议将含 `auth-key` 的文件设为 `chmod 600`；设备注册成功后，若创建 key 时勾选了 **Reusable**，建议在 Tailscale 后台吊销该 key。
   - **注册成功后不要改代理名**（`custom-ts-macos` / `custom-ts-iphone`）：Stash 按代理名持久化设备身份，改名会重新注册成一台新设备。

3. **在各设备 Stash 中启用覆写并开启增强模式**
   - **macOS**：退出并关闭外置 `Tailscale.app`；在 Stash 覆写中启用 `General`（**排在首位**）+ `Tailscale-MacOS`；开启 Stash **增强模式（TUN）**（确保不读系统代理的 CLI 与 Gemini 等应用同样受规则接管）。
   - **iOS**：在 Stash 覆写中启用 `General`（**排在首位**）+ `Tailscale-iOS`。

4. **配置 Stash TUN 路由（启用内置 Tailscale 必做，否则裸 IP `100.x.y.z` 超时）**
   - 默认/旧版 Stash 的「跳过 TUN」列表包含 `100.64.0.0/10`（会覆盖 Stash 内置 Tailnet 路由开关，导致 `*.ts.net` 走 Fake-IP 正常，但直接 `ssh 100.x.y.z` / `git annex push` 落回物理网卡超时）。
   - 打开 Stash **设置**：
     1. 确认 **「通过 Stash TUN 路由 Tailscale tailnet 地址」** 为开启状态（注意：如果你的本地宽带/校园网使用 `100.64.0.0/10` 作为运营商 CGNAT 内网地址，请勿开启）。
     2. 进入 **「跳过 TUN」**，删除其中的 **`100.64.0.0/10`**（可直接粘贴下方已移除该项的列表）：
        ```text
        10.0.0.0/8,127.0.0.0/8,169.254.0.0/16,172.16.0.0/12,192.0.0.0/24,192.88.99.0/24,192.168.0.0/16,224.0.0.0/4,233.252.0.0/24,240.0.0.0/4,fc00::/7,fe80::/10
        ```
     3. **保留「跳过代理」中的 `100.64.0.0/10` 与 `*.ts.net`**（作用是让这些流量走 TUN 而不是 HTTP 代理）。
   - 关闭再重新打开一次 Stash **增强模式（TUN）**，使系统重新下发 `utun` 路由表。

5. **验收**
   - **策略组**：在 Stash 策略页确认仅显示 29 个可见自管策略组（另有 7 个隐藏自动子组）、无机场残留组，`Google AI` 默认选中 `🇺🇸美国节点`，`反VPN直连` 与 `Tailscale` 默认选中 `DIRECT`，`学术服务` 默认选中 `通用节点`。
   - **Tailscale 裸 IP 与 MagicDNS**（macOS 终端）：
     ```bash
     # 应看到 interface: utun*（而非物理网卡 en*）
     route -n get 100.x.y.z

     # 裸 IP 与 MagicDNS 域名均应直通返回目标主机名
     ssh 100.x.y.z hostname
     ssh <device>.<tailnet>.ts.net hostname
     ```

## Google AI（Gemini + Antigravity）规则说明

`General.stoverride` 将 Gemini（含 iOS App）与 Antigravity 合并到同一个 `Google AI` 策略组（美 / 日 / 英 / 韩 / 新 / 台 + 自动选择，刻意不含香港）：

- **同出口一致性**：OAuth（`accounts.google.com` / `oauth2.googleapis.com`）与 Gemini App 地区判定入口（`robinfrontend-pa.googleapis.com`）必须从同一地区节点出去，避免账号与判定地区分裂。
- **App 后端兜底**：通过 `DOMAIN-KEYWORD,-pa.googleapis.com` 覆盖 `signaler-pa`、`assistantfrontend-pa`、`geller-pa` 等 `*-pa` 系列后端，并显式收纳 `update.googleapis.com`、`googleusercontent.com`、`gvt1.com`。
- **AI Studio / AIStudio2API**：`aistudio.google.com`、`*alkalimakersuite*`（`alkalimakersuite-pa.clients6.google.com` 等）与 `waa-pa.clients6.google.com` 显式收进 `Google AI`。这些 RPC 走的是 `*.clients6.google.com` 而非 `*-pa.googleapis.com`，漏配会落到 `谷歌服务` → `通用节点`，一旦出口是香港就会报 `403 Region not supported`。
- **iOS 缓存注意**：更换 `Google AI` 地区或更新覆写版本后，需从后台**强制退出 Gemini App 再重开**，否则 App 会继续展示上次缓存的地区受限提示。
- **节点 IP 送中**：若日志确认 `robinfrontend-pa.googleapis.com` 已命中 `Google AI` 且出口为美国节点，但仍提示地区不支持，属于该共享节点 IP 被 Google 自有 GeoIP 判为中国大陆；切到另一台美国节点或英国节点即可。

## 反VPN直连（签证预约 / 移民政务 / 强风控站点）规则说明

`General.stoverride` 将对机房 IP / 代理特征高度敏感的站点统一收敛到 `反VPN直连` 策略组，默认走 `DIRECT`（直连），如需绕回代理可一键切换：

- **可选项**：`DIRECT`（默认）、`通用节点`、各地区组（`🇬🇧/🇺🇸/🇰🇷/🇯🇵/🇸🇬/🏝️/🇭🇰`）、`手动选择`。
- **覆盖面**：VFS Global（含 `atlantis-abs-uk.vfsglobal.com`）及其他签证中心（TLScontact、BLS、Capago、GVCW、Almaviva、ustraveldocs、usvisascheduling、CEAC）、主要国家移民与出入境官网（UKVI/GOV.UK、UKVCAS、France-Visas、EVUS、ESTA、I-94、IRCC、Home Affairs、INZ、日本 eVisa）、实名核验（Yoti、Onfido、Persona、Sumsub）、强风控票务/廉航（Ticketmaster、Ryanair、easyJet）及跨国支付/银行/券商（PayPal、Wise、Revolut、HSBC、Interactive Brokers；`stripe.com` 仍保留在 `AI 服务（国际）`）。
- **规则位置**：位于 `静态资源` / `GFWList` 之前，确保 CDN 托管的子域名不会落入代理或被抢走。
- **Cloudflare Turnstile 说明**：`challenges.cloudflare.com` 当前仍保留在 `AI 服务（国际）` 组，避免影响 ChatGPT / Claude 验证；若访问 VFS Global 等站点的验证组件出现异常，请优先确认浏览器未走代理或按需调整。

## 学术服务（出版 / 文献库 / 预印本）规则说明

`General.stoverride` 把学术相关的目标统一收敛到 `学术服务` 策略组，默认走 `通用节点`（与之前行为一致），需要在策略页一键切换出口：

- **可选项**：`通用节点`（默认）、各 `🇺🇸/🇭🇰/🏝️/🇸🇬/🇯🇵/🇰🇷/🇬🇧` 地区组、`手动选择`、`DIRECT`。校园网 / 图书馆免登录 IP 授权的场景直接切 `DIRECT`。
- **覆盖面**：出版社与期刊站（Elsevier、Springer Nature、Wiley、Cell、Lancet、Nature、Science、PNAS、NEJM、JAMA、BMJ、IEEE、ACM、ACS、RSC、OUP、CUP、SAGE、T&F、JSTOR）、索引与 DOI（Crossref、OpenAlex、Semantic Scholar、Web of Science、Scopus、PubMed/NCBI、Europe PMC）、预印本（arXiv、bioRxiv、medRxiv、ChemRxiv、SSRN、ResearchGate）以及科研工具（RCSB PDB、Figshare、ImageJ、BioRender、RosettaCommons、部分高校域名），另含 `libgen` / `zlibrary` / `annas-archive` 系列文献获取域名与关键字。
- **中国大陆站点不在此列**：知网、万方、维普等由末尾 `GEOIP,CN,DIRECT` 直连，避免把国内库也推到境外节点绕一圈。
- **规则位置**：`学术服务` 必须在 `谷歌服务` 之前，否则 `scholar.google.com` 会被 `DOMAIN-SUFFIX,google.com` 抢先命中。

## 与 Mihomo 规则保持一致

`General.stoverride`（Stash）、`deployment/metacubexd/shared-rules.yaml`（Mihomo / MetaCubeXD）与 `overrides/clash-verge-rev/global-override.js`（Clash Verge Rev）均由 [`config/base.yaml`](../../config/base.yaml) 与 [`config/rules/*.yaml`](../../config/rules/) 通过 [`scripts/build-rules.py`](../../scripts/build-rules.py) 编译生成。`Google AI` 已在三端统一同名；仅保留必要的端侧差异映射（如 `通用节点` ⇄ `选择代理`、地区组 emoji 前缀、Stash 跳过 `GEOSITE` 与 `.mrs`）。修改规则时请编辑对应功能文件后执行 `python3 scripts/build-rules.py`。

## 本地校验

修改 `.stoverride` 后，可在提交前用系统自带 Ruby 校验 YAML 语法、策略组引用闭包与 `RULE-SET` 完整性：

```bash
ruby -ryaml -e '
  c = YAML.load_file("overrides/stash/overrides/General.stoverride")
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
