# ClashDeployment：可维护的多端代理部署方案

本仓库包含面向不同运行平台的「机场只提供节点、规则与策略组自管」代理部署方案，按运行平台选用：

- **Ubuntu Server（Mihomo + MetaCubeXD）**：下文主文档，适合在 Linux 服务器上通过容器 + `systemd` 定时器自动同步 `deployment/metacubexd/shared-rules.yaml`。
- **桌面端（Clash Verge Rev）**：见 [overrides/clash-verge-rev/README.md](overrides/clash-verge-rev/README.md)，由 `config/base.yaml` + `config/rules/*.yaml` 编译生成全局扩展脚本 `overrides/clash-verge-rev/global-override.js`。
- **macOS / iOS 客户端（Stash）**：见 [overrides/stash/README.md](overrides/stash/README.md)，通过 iCloud Drive 同步由 `config/base.yaml` + `config/rules/*.yaml` 编译得到的 `.stoverride` 覆写，全接管机场策略与规则，并可选集成 Stash 内置 Tailscale 节点。

---

## Ubuntu Server 部署（Mihomo + MetaCubeXD）

一台 Ubuntu 服务器，跑一个 MetaCubeXD All-in-one 容器，做成「谁改什么、怎么验证、怎么回滚」都写死的系统。

这套部署解决的是一个具体的分工问题：

- **机场只提供节点。** 订阅链接只写进 `proxy-providers`，机场给的规则、策略组、DNS 全部不用。
- **规则与策略组由你自己管。** 它们放在一个 GitHub 仓库里，机器每小时的 systemd 定时器去拉，一致性由脚本保证，不靠人手动贴。
- **每台机器的选择留在本机。** 「现在用哪个节点」这类状态存在容器里，同步规则不会重置它。

## 结构

```
一台机器
├── 容器 metacubexd-prod            ghcr.io/metacubex/metacubexd-server（默认 :latest，可用 METAXD_IMAGE 覆盖）
│   ├── 基础配置（可建多个订阅池）     proxy-providers（1~N 家机场）或远程订阅，面板随时切换
│   └── Merge「自管规则与地区策略」     merge-base.yaml 运行时设置 + GitHub shared-rules.yaml
└── /opt/metacubexd-prod
    ├── runtime.env                 CONTROL_TOKEN / CLASH_SECRET / MIHOMO_BIN / TZ（0600）
    ├── deployment.json             airport / merge_id / repo
    ├── config/merge-base.yaml      运行时设置（DNS、sniffer、TUN、CORS…）
    ├── config/shared-rules.yaml    覆写快照（GitHub 拉不到时的兜底）
    ├── scripts/metaxd.py           公共库：控制面、内核面、校验
    ├── scripts/metaxdctl.py        install / sync / status / rollback / update
    ├── scripts/node-dns-fix.py     入口域名 hosts 兜底（机场 GeoDNS 假 IP 自愈）
    └── data/                       容器挂载点：二进制、geo 数据、profiles、active.yaml
```

端口只监听回环：

| 端口 | 用途 |
| --- | --- |
| `127.0.0.1:8788` | MetaCubeXD 面板（control API） |
| `127.0.0.1:9090` | Mihomo 内核 RESTful API |
| `127.0.0.1:7890` | mixed 代理（TCP + UDP） |
| `127.0.0.1:1053` | DNS（TCP + UDP） |

## 前置条件

- Ubuntu 24.04（22.04 也可），Docker 已装。
- 宿主机上有一个 `mihomo` 二进制和配套 geo 数据（`Country.mmdb`、`geoip.dat`、`geosite.dat`）。默认从 `/opt/mihomo/` 取，可用 `--mihomo-bin` 指定目录。
- 一个 GitHub 仓库，里面有一个 `shared-rules.yaml`，只含 `rules` / `rule-providers` / `proxy-groups` 三段。位置依次尝试 `deployment/metacubexd/shared-rules.yaml`、`config/build/shared-rules.yaml`、`config/shared-rules.yaml`、根目录 `shared-rules.yaml`，兼容本仓库、旧版布局和独立规则仓库。私有仓库需要一个能读它的 token（`GH_TOKEN` / `GITHUB_TOKEN`，或机器上已登录的 `gh`）。公开仓库两者都可以不配。
- 一个机场订阅 URL。

`shared-rules.yaml` 的校验规则在 `metaxdctl.py:check_shared()` 里，装机与每次同步都会跑：三键齐全、`rules` 非空且唯一的 `MATCH` 收尾、策略组引用的组必须存在、`filter` 必须能编译成正则、`url-test` 组必须有 `url`、且至少有一个非 `GLOBAL` 策略组通过 `include-all` / `include-all-providers` / `use` 动态吸纳节点。

## 节点是怎么来的

基础配置里没有一条 `proxies`，只有一个 `proxy-providers`：

```yaml
proxy-providers:
  active:
    type: http
    url: https://机场订阅链接
    path: ./airport.yaml        # 相对 data/，内核自己写的缓存，不用维护
    interval: 21600             # 6 小时
    proxy: DIRECT               # 拉订阅本身不走代理
    header:
      User-Agent: [mihomo/1.19.33]
    health-check:
      enable: true
      url: https://www.gstatic.com/generate_204
      interval: 60
```

拉取是**内核自己做的**，不是面板的功能，也不存在外部下载脚本。定时器 `sync` 只写 Merge（规则、策略组及本机 `merge-base.yaml` 运行时设置），不碰节点。

- 内核按 `interval` 拉 `url`，把结果落到 `path`。删掉那个文件，下次照样重拉。
- 从订阅里**只取 `proxies` 段**，机场给的 `rules`、`proxy-groups`、`dns`（含 `dns.nameserver-policy`）全部丢弃——这就是「机场只提供节点」的实现方式。注意：因此部分机场节点入口 IP 频繁轮换或在 `clash.meta` UA 下省略 `dns.nameserver-policy` 时，必须把各订阅的节点入口域名显式写入宿主本机 `/opt/metacubexd-prod/config/merge-base.yaml` 的 `dns.fake-ip-filter` 与 `dns.nameserver-policy`（指向对应机场官方 DoH），且**严禁设置 `proxy-server-nameserver`**，修改后执行 `metaxdctl.py sync` 即可原子生效。
- 策略组用 Mihomo 原生的 **`include-all: true`** 动态吸纳当前激活配置中的全部节点（不论它包含 1 家还是 N 家 `proxy-providers`，也不挑 provider 名字，甚至直接导入普通远程订阅也兼容）。节点换了、切池了，组的成员自动跟着换，规则配置一个字都不用改。
- 部分订阅服务端 nginx 会对云服务器直连 IP 返回 `HTTP 403`，配置 `proxy: DIRECT` 会导致缓存冻结不更新；可将受拦截订阅改为 `proxy: 选择代理`，同时务必保留至少一条可直连拉取的订阅使用 `proxy: DIRECT` 作为启动兜底（见 `deployment/metacubexd/providers.example.yaml`）。
- 面板 `/providers/proxies` 里各 HTTP provider 的 `vehicleType` 是 `HTTP`、`updatedAt` 是最后拉取时间；其余条目是策略组，`vehicleType` 显示 `Compatible`。

不必等 6 小时就能刷新：

```bash
# 面板里 provider 页面点刷新，或直接调内核 API（将 <name> 换为对应 provider 名）
curl -X PUT http://127.0.0.1:9090/providers/proxies/<name> \
     -H "Authorization: Bearer ***"
```

### 多机场订阅池 & 面板一键切换

因为 `shared-rules.yaml` 使用 `include-all: true` 而不硬编码任何 provider 名字，你可以直接在 MetaCubeXD 面板的「配置文件」页创建任意多个基础配置（参考 `deployment/metacubexd/providers.example.yaml`）：

- `机场订阅池 1`：包含 `renzhe` + `mojie` 两个 `proxy-providers`（地区组默认混合测速，也可手动固定节点）
- `机场订阅池 2`：只放单个机场，或另一组多机场组合
- 或者直接添加一条普通远程订阅链接

**切换方式**：在 MetaCubeXD「配置文件」页直接点选目标池激活即可，不需要碰命令行：
- MetaCubeXD 自动把你选中的池与唯一的 Merge（`自管规则与地区策略`）合成并重载 Mihomo。
- 如果多个池里都用到了同一家机场，把它们的 `path` 写成相同路径（如 `./renzhe.yaml`）即可共享缓存。
- 每小时的 `metaxdctl.py sync` 只同步 Merge（本机 `merge-base.yaml` + GitHub `shared-rules.yaml`），**永远尊重你在面板里当前激活的那个池，不会切走**。

## 装机

```bash
sudo python3 deployment/metacubexd/metaxdctl.py install \
    --secret '你的内核 secret' \
    --airport-name '机场名' \
    --airport-url 'https://机场订阅链接' \
    --repo owner/shared-rules-repo
```

必填的是 `--secret`、`--airport-name`、`--airport-url`、`--repo`。可选：

- `--airport-interval 21600` 订阅刷新间隔，默认 6 小时
- `--mihomo-bin /opt/mihomo/mihomo` 宿主机二进制
- `--mihomo-path /data/mihomo` 容器内路径
- `--timezone Asia/Shanghai`
- `--skip-traffic` 跳过出口探测（离线或节点未就绪时用）
- `--skip-units` 只装机，不装 systemd 单元（做隔离测试用）
- `--force` 已装过时强制重装

install 做的事，按顺序：

1. 建目录，权限 0700。
2. 拷二进制与 geo 数据进 `data/`。
3. 生成 `runtime.env`（`CONTROL_TOKEN` 随机 36 字节，`CLASH_SECRET` 用你给的 secret）。
4. **取 GitHub 当前 main 的 commit SHA，按 SHA 读 `shared-rules.yaml`**，与本机 `merge-base.yaml` 拼成候选 Merge；拉不到就用仓库里带的快照，保证离线也能装。
5. `mihomo -t` 校验候选配置。容器还没起时用宿主机二进制的 `-d data` 就地校验（所以 geo 数据必须一起拷）。
6. 起容器，等 control API 返回 200（新实例的 profile 列表就是空数组，不能拿真值判断）。
7. 写入 Merge 与基础配置，激活基础配置，等 provider 拉到节点。
8. 跑完整验收（见下），把当前手动选择存进 `selections.json`，写 `deployment.json`。
9. 装 `metacubexd-rules-sync.timer`，每小时同步一次。

## 同步：只收敛，不打补丁

`sync` 的期望状态永远等于本机 `merge-base.yaml` 加 GitHub 上那份 `shared-rules.yaml`，没有增量修改这条路。

1. 取 GitHub main 的 SHA，按 SHA 读文件（避免读到新旧混杂的半套内容），跑 `check_shared`。
2. 获取 `config.lock` 后读取本机 `merge-base.yaml` 合成 `expected_merge`，比对控制面 Merge、运行配置 `active.yaml` 与 `expected_merge` 在**全部键**（含 `rules` / `rule-providers` / `proxy-groups` 及 `dns`、`hosts` 等本机运行时键）上是否一致。完全一致则只做不花流量的验收，打印「无需写入」返回。
3. 若仅控制面 Merge 滞后、运行配置已与 `expected_merge` 一致（例如 `node-dns-fix.py` 刚同步更新了 `merge-base.yaml` 与 `active.yaml` 并热重载），则校验并仅对齐控制面 Merge，不触发无意义重载。
4. 若运行配置存在漂移才走完整激活流程：`mihomo -t` 校验完整候选 → 把当前 Merge 存成 `merge-before-last-sync.yaml` → 记下手动选择 → 写 Merge → 确认激活配置没被别人改过 → 重新激活 → 回读校验全部期望键 → 拉节点 → 完整验收 → 恢复手动选择。
5. 任一步抛出异常，回滚到 `merge-before-last-sync.yaml`（若触发了激活则重新激活），然后才把错误抛出去。

即：**规则由仓库唯一决定，本机运行时参数（含 `dns`、`hosts`）由 `merge-base.yaml` 决定，本机的节点池与选择不被覆盖。**

`rollback` 是手动版的第 4 步：把 Merge 退回上次同步前的快照，重新激活并验收。

## 更新镜像

镜像默认使用浮动的 `ghcr.io/metacubex/metacubexd-server:latest`，不再按 digest 钉死；需要可复现时用环境变量 `METAXD_IMAGE` 指定标签或 digest。升级用：

```bash
sudo python3 deployment/metacubexd/metaxdctl.py update
```

`update` 的行为：

1. 拉取 `METAXD_IMAGE`（或默认 `latest`）；拉取失败直接报错，旧容器不动。
2. 容器不存在时提示先运行 `install`，不删除任何东西。
3. 比对拉取到的镜像 ID 与容器当前镜像 ID；相同则报告已是最新并返回 0，不重建、不重启。
4. 不同则先快照旧容器的环境变量、挂载（含读写属性）、全部端口映射（含额外绑定、TCP/UDP）、重启策略、网络模式、extra hosts 与 labels，再移除旧容器。
5. 用新镜像重建同名容器，保留上述配置与 `/data` 挂载；环境变量通过 0600 临时 `--env-file` 传入（不出现在命令行），用完即删。
6. 等待容器 `healthy`、控制面 `/profiles` 就绪、面板根地址返回 HTTP 200、内核 `/version` 可访问且至少有一个可用出站 provider/node。
7. 任一步失败则删除失败的新容器，用旧镜像 ID 和同一份快照重建旧容器并等待控制面恢复，然后以非零退出；错误信息会说明回滚是否成功。

成功或无需更新时输出 JSON 摘要，包含是否更新、镜像 ID/摘要、容器健康状态与内核版本。

## 验收标准

`verify()` 不只看接口返回码，它检查的是行为：

- Merge 与运行配置在期望 Merge 的全部键上逐段相等（含 `dns`、`hosts` 等本机运行时键）。
- 当前激活的订阅池至少提供一个可用的 `proxy-providers` 或内联 `proxies`。
- 每个地区组和手动选择组的成员都是当前激活订阅池节点并集或显式子组的子集。
- 地区组是 `select`，其自动子组是 `URLTest`。
- 手动选择组包含各地区自动子组，可进一步选择地区自动或具体节点。
- 规则条数与规则集数量对得上。
- DNS 同时响应 TCP 与 UDP。
- 经代理口探测三个出口：Discord gateway、GitHub、gstatic 204。

`status --verify` 是只读体检，输出容器状态、激活配置、Merge 漂移、provider、节点数，再加上面那套验收。

## 定时器

`deployment/metacubexd/systemd/metacubexd-rules-sync.service` 装进 `/etc/systemd/system/` 时，`{{ROOT}}` 会替换成实际部署目录，所以改部署路径不需要改单元。

```ini
ExecStart=/usr/bin/python3 {{ROOT}}/scripts/metaxdctl.py sync
```

`Type=oneshot`、`UMask=0077`、`TimeoutStartSec=5min`；timer 是 `OnCalendar=hourly`、`Persistent=true`。日志用 `journalctl -u metacubexd-rules-sync` 看。

另有一个独立的 `node-dns-fix` 定时器（`deployment/metacubexd/systemd/node-dns-fix.{service,timer}`，每 10 分钟一次），只负责在机场域名被国内 DNS 解析到死 IP 时把 hosts 找回来：代理健康时什么都不做，不重载连接。见 [docs/node-dns-entry.md](docs/node-dns-entry.md)。

## 改配置的正确姿势

| 想改什么 | 改哪里 | 怎么生效 |
| --- | --- | --- |
| 规则、规则集、策略组 | GitHub 仓库的 `shared-rules.yaml` | 等定时器，或手动 `sync` |
| DNS（含 `nameserver-policy` / `fake-ip-filter`）、`hosts`、sniffer、TUN、CORS 等运行时设置 | 本机 `/opt/metacubexd-prod/config/merge-base.yaml` | 直接跑 `metaxdctl.py sync`（自动校验、备份、写入、激活并支持失败回滚） |
| 换机场 | `install --force --airport-url ...` | 重装基础配置，Merge 与选择保留 |
| 立刻刷新节点 | 面板 provider 页，或 `PUT /providers/proxies/<name>` | 内核重拉订阅，`interval` 只决定自动周期 |
| 更新 MetaCubeXD 镜像 | 不用改仓库：运行 `metaxdctl.py update` | 拉取配置镜像（默认 `latest`），无变化跳过，失败回滚 |
| 节点入口域名被解析到死 IP | 不用手改：`node-dns-fix` 定时器自动探测并写 hosts | 每 10 分钟自检，或 `systemctl start node-dns-fix` |
| 单台机器的节点选择 | 面板 | 立即生效，同步不会覆盖 |

`merge-base.yaml` 与仓库里的 `shared-rules.yaml` 是分层关系：前者是运行时骨架（不含节点、不含规则），后者只覆盖三个阶段。两者用 `|` 合并，所以 `shared-rules.yaml` 里不要出现 `dns`、`tun` 这类键——`check_shared` 会直接拒掉。

## 隔离测试

整套脚本支持环境变量改路径与端口，可以在同一台机器上起第二套实例做验证：

```bash
export METAXD_ROOT=/tmp/mx-test METAXD_CONTAINER=mx-test \
       METAXD_UI_PORT=18788 METAXD_API_PORT=19090 \
       METAXD_PROXY_PORT=17899 METAXD_DNS_PORT=11553 \
       METAXD_UNIT_DIR=/tmp/mx-test/units
sudo -E python3 deployment/metacubexd/metaxdctl.py install ... --skip-units
```

可用变量：`METAXD_ROOT`、`METAXD_CONTAINER`、`METAXD_MERGE_NAME`、`METAXD_UI_PORT`、`METAXD_API_PORT`、`METAXD_PROXY_PORT`、`METAXD_DNS_PORT`、`METAXD_UNIT_DIR`、`METAXD_IMAGE`、`METAXD_GITHUB_PROXY`、`METAXD_GH`。

## 已知边界

- 镜像默认跟随 `ghcr.io/metacubex/metacubexd-server:latest`，需要复现或锁定版本时用 `METAXD_IMAGE` 指定标签或 digest；升级靠显式运行 `update`，拉取后比对镜像 ID，健康与内核检查失败会回滚到旧镜像。
- `mihomo -t` 只校验语法与引用闭包，不校验节点是否可用；节点可用性靠出口探测。
- 私有仓库必须带 token；纯匿名只能读公开仓库。
- 同步覆盖 `merge-base.yaml | shared-rules.yaml` 的全部键；在面板里手改 Merge 而不改本机 `merge-base.yaml` 会在下次 `sync` 时被收敛回期望状态。策略组建议长期停在 `*-自动` / `故障转移` / `自动选择`，避免固定在单一易失效叶子节点。
- 面板本身没有「从 GitHub 拉覆写」的能力，这套东西就是在它外面补这一层。

## 目录

```
Makefile                    常用命令入口（make build / make check / make verify）
config/
  base.yaml                 基础定义（元信息 / 端侧组名映射 / rule-providers / proxy-groups）
  rules/                    按功能策略组拆分的规则文件（三端共用，文件数字前缀即匹配顺序）
scripts/build-rules.py      统一规则编译器（生成 shared-rules.yaml / global-override.js / General.stoverride）
scripts/build_rules/        编译器模块（core.py / mihomo.py / clash_verge_rev.py / stash.py）
deployment/metacubexd/      Ubuntu Server（Mihomo + MetaCubeXD）部署与运维
  README.md                 目录清单与升级/部署说明
  shared-rules.yaml         编译产物：Mihomo 覆写快照（自动生成，勿手改）
  metaxd.py                 公共库：控制面、内核面、校验
  metaxdctl.py              CLI（install / sync / status / rollback / update）
  node-dns-fix.py           入口域名 hosts 自愈脚本
  merge-base.yaml           Mihomo 运行时骨架（DNS / sniffer / TUN / CORS）
  providers.example.yaml    多机场订阅池示例模板（可选，按需复制使用）
  systemd/                  systemd 单元模板（{{ROOT}} 占位）
docs/architecture.md        为什么这样分层
docs/operations.md          日常操作与故障处理
docs/legacy/                历史迁移期的一次性工具（路径按当时环境，需改）
overrides/
  clash-verge-rev/          编译产物：Clash Verge Rev 全局覆写脚本，见 overrides/clash-verge-rev/README.md
  stash/                    Stash（macOS / iOS）覆写部署流程，见 overrides/stash/README.md
```
