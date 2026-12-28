# 日常操作与故障处理

## 四个入口

| 入口 | 用途 |
| --- | --- |
| `metaxdctl.py install` | 首次装机、换基础订阅池 |
| `metaxdctl.py sync` | 收敛本机 `merge-base.yaml` 与 GitHub `shared-rules.yaml`（定时器自动跑） |
| `metaxdctl.py status --verify` | 只读体检 |
| `metaxdctl.py update` | 拉取配置镜像并安全更新容器（无变化跳过，失败回滚） |

`status` 不带 `--verify` 只查容器与漂移，很快；带 `--verify` 会做 DNS 与出口探测，需要几十秒。

## 改规则

改 GitHub 仓库里的 `shared-rules.yaml`，然后：

```bash
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py sync
```

推送后也可以等定时器，最多一小时。想知道下一次同步有没有落地，看两处：

- `systemctl status metacubexd-rules-sync.timer` 的 `Trigger:` 时间。
- `status` 的 `merge_drift` 是否为 `null`。

同步成功后节点选择会被恢复，不需要重新选。

### 规则写错了怎么办

`check_shared` 和 `mihomo -t` 两道闸，任一没过都不会写入。日志里会给出具体那一条：

- `shared-rules.yaml 只能包含 rules, rule-providers, proxy-groups` —— 多写了键。
- `rules 必须以唯一的 MATCH 收尾` —— MATCH 不在最后，或有两条。
- `策略组「X」引用了未定义的组「Y」` —— 组之间引用不闭包。
- `规则指向未定义的策略组「Y」：DOMAIN,example.com,Y` —— 规则指向了不存在的组。
- `mihomo 拒绝了候选配置：` 后面跟三行内核原生报错，同时写进 `validation-error.log`。

### 已经在线上坏了怎么办

```bash
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py rollback
```

退回上一次成功同步前的 Merge 快照（`merge-before-last-sync.yaml`），重新激活并验收。

注意 `rollback` 只能退一步，而且只退 Merge。要退更远，直接改仓库 `shared-rules.yaml` 或本机 `merge-base.yaml` 再 `sync` —— 因为同步是收敛式的，把文件改对就会回到正确状态。

## 改运行时骨架（DNS / `nameserver-policy` / `hosts` 等）

DNS、sniffer、TUN、CORS、`mode`、`hosts` 这些运行时参数在仓库模板 `deployment/metacubexd/merge-base.yaml`，部署到服务器后由宿主本机 `/opt/metacubexd-prod/config/merge-base.yaml` 维护。修改本机 `merge-base.yaml` 后**不需要重装**，直接执行 `sync` 即可走完 `mihomo -t` 校验 → 备份 → 写入 Merge → 激活 → 校验/失败回滚流程（若运行配置已由 `node-dns-fix` 等流程热更新，则只对齐 Merge，不重载）：

```bash
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py sync
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py status --verify
```

### 节点入口 DNS 策略配置原则

- **为什么必须写进本机 `merge-base.yaml`**：Mihomo 的 `proxy-providers` 仅导入订阅里的 `proxies:`，会丢弃订阅自带的 `dns.nameserver-policy`；且部分订阅在 `clash.meta` User-Agent 下不再下发 `dns.nameserver-policy`。当机场节点入口 IP 频繁轮换时，默认公共 DNS 会返回陈旧或不可达 IP。
- **正确写法**：将各订阅的节点入口域名显式加入宿主本机 `/opt/metacubexd-prod/config/merge-base.yaml` 的 `dns.fake-ip-filter` 与 `dns.nameserver-policy`（指向对应机场的官方 DoH，勿把真实域名/DoH 提交到仓库）：

```yaml
dns:
  # ... 其余基础 DNS 配置 ...
  nameserver-policy:
    '+.node-entry.provider-a.example.com': 'https://doh.provider-a.example.com/dns-query'
    '+.node-entry.provider-b.example.com': 'https://doh.provider-b.example.com/dns-query'
  fake-ip-filter:
    - '*.lan'
    - '*.local'
    - +.tencentyun.com
    - +.tailscale.com
    - +.tailscale.io
    - +.ts.net
    - '+.node-entry.provider-a.example.com'
    - '+.node-entry.provider-b.example.com'
```

- **严禁设置 `proxy-server-nameserver`**：一旦设置 `proxy-server-nameserver`，代理节点域名会改走该列表而绕过 `nameserver-policy`，导致针对各订阅入口域名配置的官方 DoH 策略失效。
- **`hosts` 优先级高于 `nameserver-policy`**：若某机场已迁移官方 DoH，务必同步清理或更新本机 `merge-base.yaml` 的 `hosts` 中针对该域名的旧固定 IP、更新对应的 `dns.nameserver-policy`（并检查 `node-dns-fix` 定时器是否仍在回写旧 `HOST`），否则失效的 `hosts` 固定 IP 会遮蔽新的 DoH 解析结果。改完后执行 `metaxdctl.py sync` 即可把删除的 `hosts` 项从 Merge 与 `active.yaml` 中原子清除。
- 请勿在面板 UI 里手改 Merge 来代替修改 `merge-base.yaml`，否则下次 `sync` 会以 `merge-base.yaml | shared-rules.yaml` 为准把面板手改收敛回来。

## 更新镜像

镜像默认是浮动的 `ghcr.io/metacubex/metacubexd-server:latest`，不再按 digest 钉死；需要复现时用 `METAXD_IMAGE` 指定标签或 digest。手动升级：

```bash
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py update
```

它会拉取配置的镜像并与运行中容器的镜像 ID 比较：相同则跳过重建直接返回；不同则先快照原容器的环境变量、挂载（含 RW/RO）、全部端口映射、重启策略、网络模式、extra hosts 与 labels，再用新镜像重建同名容器。环境变量通过 0600 临时 `--env-file` 传入，用完即删。重建后会等待容器 `healthy`、控制面 `/profiles`、面板根地址 200、内核 `/version` 以及至少一个可用出站节点；任一步失败都会用旧镜像 ID 和同一份快照回滚，并在错误信息里说明回滚结果。

## 换机场

```bash
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py install --force \
    --secret '...' --airport-name '新机场' --airport-url '新订阅链接' --repo owner/repo
```

- 旧机场的基础配置会被 `save_profile` 覆盖同名项；名字不同则会留下一个孤儿 profile，可以在面板里删。
- 节点选择会尝试恢复，能匹配上的保留，匹配不上的回默认。
- 地区组会自动按新机场的节点名重新筛（`include-all: true` + `filter`，不需要改规则）；自动子组和手动候选同步更新。

## 故障处理

### 容器不在跑

```bash
docker ps -a --filter name=metacubexd-prod
docker logs --tail 50 metacubexd-prod
```

容器 `--restart unless-stopped`，正常会自己起来。起不来看日志里 `mihomo` 的报错 —— 多半是配置语法（此时 `validate` 会在写入前就拦住，能进到这一步通常是磁盘或权限问题）。

### 容器健康但没节点或订阅长期冻结不更新

`status` 里 `nodes` 为 0，或面板 `/providers/proxies` 中某 provider 的 `updatedAt` 长时间停留在旧时间、节点列表/入口域名与订阅最新内容不符：

- 订阅 URL 失效或过期 —— 面板里看基础配置的 `proxy-providers.<name>` 状态。
- **直连 IP 被服务端拦截（`HTTP 403`）导致缓存冻结**：部分订阅服务端 nginx 会对云服务器直连 IP 返回 `HTTP 403`。若该 provider 配置了 `proxy: DIRECT`，Mihomo 刷新失败后会静默保留旧缓存文件，节点入口更新后导致全线超时。
  - **排查**：在宿主机直连测试 `curl -I -A 'mihomo/1.19.33' '<订阅 URL>'` 与经代理测试 `curl -I -x http://127.0.0.1:7890 -A 'mihomo/1.19.33' '<订阅 URL>'`。
  - **修复**：在面板基础配置中将返回 `403` 的 provider 改为 `proxy: 选择代理`（通常可恢复 `HTTP 200`），同时**务必保留至少一条可直连拉取的订阅维持 `proxy: DIRECT` 作为启动兜底**，避免冷启动时所有 provider 互相依赖代理形成死锁。
- 出口不通 —— 配置了 `proxy: DIRECT` 的订阅需要宿主机本身能直连；配置了 `proxy: 选择代理` 的订阅需要兜底订阅先拉起可用节点。
- 间隔太长 —— `interval: 21600`，改完配置后可手动触发刷新。

手动刷新 provider（节点是内核自己拉的，不需要外部脚本）：

```bash
# 面板 provider 页面点刷新，或调内核 API（将 <name> 换为对应 provider 名，如 active / airport_a / airport_b）
curl -X PUT http://127.0.0.1:9090/providers/proxies/<name> \
     -H "Authorization: Bearer $CLASH_SECRET"
```

缓存文件位于 `data/` 下（对应 provider 的 `path`），由内核自行写入，删掉也会重拉；不要手动编辑它。

### DNS 不通

`verify` 报 `DNS +notcp 查询失败`：

```bash
dig @127.0.0.1 -p 1053 discord.com +short
```

- 端口没监听：`ss -lntup | grep 1053`，看容器端口映射是否还在。
- 有应答但为空：内核的 `nameserver` 在 `merge-base.yaml`，确认上游可达。
- 只有 UDP 通、TCP 不通：`dns.listen` 必须是 `0.0.0.0:1053`（容器内），写 `127.0.0.1:1053` 时容器外 TCP 打不进来。

### 出口探测失败或代理全挂（完整排障顺序）

`verify` 报 `出口探测失败：https://...` 或所有走代理的业务一起超时时，按以下顺序定位：

1. **先做基础出口探测**：
   `curl -x http://127.0.0.1:7890 -o /dev/null -w '%{http_code}\n' https://discord.com/api/v10/gateway`（期望 `200`）与 `https://www.gstatic.com/generate_204`（期望 `204`）。
   - 返回 `000`：节点不可用、入口 DNS 失效，或策略组停在死节点/坏组。
   - gstatic 返回 `200` 但验收要 `204`：出口存在透明代理或中间设备改写响应。
2. **检查策略组当前选中项（勿长期停留在单一易失效叶子节点）**：
   - 在面板或 `/proxies` 检查 `选择代理` 以及各地区/业务策略组（如 `香港节点`、`日本节点`、`谷歌服务` 等）。
   - 若组被手动固定在单个已失效的叶子节点或误落到 `DIRECT`，立刻切回对应的 `*-自动` 组（或 `选择代理` → `故障转移` / `自动选择`），避免单节点下线导致长期不可用。
3. **检查订阅缓存是否被 `HTTP 403` 冻结**：
   - 查看 `/providers/proxies` 的 `updatedAt`；若某 provider 长期未刷新且宿主机直连返回 `HTTP 403`，按上节改为 `proxy: 选择代理`（保留一条可直连订阅作为 `DIRECT` 启动兜底）并手动刷新。
4. **检查入口 DNS（`hosts` 优先级 & 官方 DoH `nameserver-policy`）**：
   - 检查 `/opt/metacubexd-prod/config/merge-base.yaml` 与 `data/active.yaml` 是否存在陈旧/失联的 `hosts` 固定 IP；`hosts` 优先级高于 `dns.nameserver-policy`，机场迁移官方 DoH 后必须清理旧 `hosts` 固定项并更新本地 `nameserver-policy`。
   - 确认各订阅节点入口域名已写入本机 `merge-base.yaml` 的 `dns.fake-ip-filter` 与 `dns.nameserver-policy`（指向官方 DoH），且**未设置 `proxy-server-nameserver`**。
5. **原子应用并复验**：
   - 修改完本机 `merge-base.yaml` 后运行 `sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py sync`（仅做配置收敛可用 `--skip-traffic`），再执行 `sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py status --verify` 确认全绿。

### 节点入口域名解析到假 IP
症状：机器正常、节点列表有内容，但**所有**节点延迟超时，走代理的请求全 `000`，依赖代理的服务（Discord 网关之类）一起掉线。

根因是机场的 GeoDNS：入口域名在国内递归下解析到一个死 IP（境外探针也连不上），境外解析才是可用的。

```bash
# 境外视角看域名指向哪里，并对该 IP 探端口
curl -s -X POST "https://check-host.net/check-dns?host=<入口域名>&max_nodes=4" -H "Accept: application/json"
curl -s "https://check-host.net/check-tcp?host=<候选IP>:<端口>&max_nodes=4" -H "Accept: application/json"
```

处理由 `node-dns-fix` 定时器自动完成（每 10 分钟）：代理不通时用境外探针取真实 IP、做 TCP 探活、写 hosts、校验后热重载，失败回滚。手工干预与原理见 [node-dns-entry.md](node-dns-entry.md)。

```bash
sudo tail /opt/metacubexd-prod/node-dns-fix.log
sudo systemctl start node-dns-fix.service     # 让探测立刻重跑一次
```

### GitHub 拉不到

```
拉取 GitHub 失败（5 次）：URLError: <urlopen error ...>
```

- 私有仓库没 token：`export GH_TOKEN=...`，或确保机器上有 `gh auth login` 的登录态（root 跑脚本时会 `runuser -u ubuntu` 借登录态）。
- 网络问题：`METAXD_GITHUB_PROXY` 默认 `http://127.0.0.1:7890`，脚本在该代理与直连之间交替；代理本身挂了就设成空串走直连。
- 只是想验证脚本：本地快照兜底 —— `install` 拉不到 GitHub 时会用仓库里的 `deployment/metacubexd/shared-rules.yaml`，但 `sync` 不会兜底（同步的语义就是「和 GitHub 一致」）。

### 同步报 `写入期间激活配置发生变化`

同步过程中有人在面板切了基础配置。这是保护：脚本拒绝把 Merge 写到一个它不认识的激活状态上。重跑一次 `sync` 即可。

## 日志位置

| 内容 | 位置 |
| --- | --- |
| 同步与定时器 | `journalctl -u metacubexd-rules-sync` |
| 容器与内核 | `docker logs metacubexd-prod` |
| 校验失败详情 | `/opt/metacubexd-prod/validation-error.log` |
| 上次同步前的 Merge | `/opt/metacubexd-prod/merge-before-last-sync.yaml` |
| 节点选择快照 | `/opt/metacubexd-prod/selections.json` |
| 入口 DNS 自愈 | `/opt/metacubexd-prod/node-dns-fix.log` |

## 第一次上线前值得做的检查

1. `status --verify` 全绿。
2. 故意在仓库里加一条错规则，推上去，确认定时器把错误拦住且生产没变（这是验证闸门真的在工作）。
3. 面板里把地区组切到“自动”或某个具体节点，手动 `sync` 一次，确认选择被保留。
4. 重启容器（`docker restart metacubexd-prod`），确认节点与选择都回来了。

## 历史工具

`docs/legacy/` 下是迁移期用的一次性脚本：拉两家机场订阅、生成候选规则 CSV、切组后核指纹与出口、模拟订阅源验地区组重筛、独立 mihomo 的 active 切换、产出 6000+ 条规则的产线。

它们硬编码了当时的路径（`/opt/sub-store/data/sub-store.json`、`/etc/mihomo-prod/config.yaml`、`/opt/mihomo`），机场名也已替换成占位值。**留作方法参考，不要直接跑**。今天要做的事，`metaxdctl.py` 五个子命令已经覆盖。
