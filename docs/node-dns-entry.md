# 节点入口被解析到假 IP：现象、根因与自愈

## 现象

机器本身完全正常，但代理整体不可用，所有依赖代理的东西（Hermes 的 Discord 网关、`sync` 的出口探测、面板里节点的延迟测试）一起坏掉。

典型表现：

- `curl -x http://127.0.0.1:7890 https://www.gstatic.com/generate_204` 返回 `000`；
- 面板 provider 里节点列表有 49 个，但延迟全部超时；
- 网关日志刷 `Cannot connect to host discord.com:443 ssl:default [None]`，之后按 30/60/120/240/300 秒退避重连，永远失败；
- `docker logs metacubexd-prod` 里节点连接报 `connection refused` / `i/o timeout`。

## 根因

机场把所有节点挂在同一个入口域名下（`type: anytls`，`server: <随机子域>.xxx.com`，端口若干）。这个域名由机场做 GeoDNS：

- **境外递归**拿到真实 A 记录，TCP 通；
- **国内递归**（223.5.5.5 / 119.29.29.29 / 180.76.76.76，以及 alidns、doh.pub）拿到一个**假入口**，该 IP 全端口 timeout，连境外探针也连不上。

于是内核把 50 个节点全部发往一个黑洞，代理整体失效。机场没挂，机器没挂，网络也没挂——只是国内 DNS 给出的入口地址是死路。

诊断的关键一步：**从境外视角确认域名指向哪个 IP**，再对那个 IP 做 TCP 探活。用 check-host.net 的 `check-dns` / `check-tcp` 就能在不装额外工具的情况下做到，这也是脚本自动化时选的探针。

## 处理办法：hosts 兜底，而不是换 DNS

在 Merge 里加一条 `hosts`，把入口域名钉到境外解析出来的可用 IP：

```yaml
hosts:
  "<入口域名>": <可用 IP>
```

为什么是 hosts 而不是给内核换 `nameserver`：

- 换 DNS 只能改变「向谁问」，问了以后国内递归给的还是假 IP（污染发生在递归链路上，不只在某一台服务器）；
- hosts 是内核自己的静态映射，优先级最高，写进去就一定生效；
- 只影响这一个域名，不改变其它域名的解析路径，爆炸半径最小。

为什么写在 `config/merge-base.yaml` 而不是直接改 `data/active.yaml`：

- `metaxdctl.py sync` 每小时在 `config.lock` 锁内读取本机 `merge-base.yaml` 与 GitHub 的 `shared-rules.yaml` 合成期望 Merge；直接写 `active.yaml` 会被下次 `sync` 覆盖；
- `merge-base.yaml` 是本机运行时骨架的真相，`sync` 会比对期望 Merge 中的全部键（含 `dns`、`hosts` 等）；当 `node-dns-fix.py` 已同时更新 `merge-base.yaml` 与 `active.yaml` 并热重载后，下次 `sync` 会检测到运行配置已与期望一致，仅对齐控制面 Merge 而不触发无意义重载，也不会覆盖刚写入的 `hosts`。

## 自愈

`deployment/metacubexd/node-dns-fix.py` + `deployment/metacubexd/systemd/node-dns-fix.{service,timer}`：开机 2 分钟后跑一次，之后每 10 分钟一次。

逻辑：

1. **代理健康**（`选择代理` 未落到 `DIRECT` 且经 7890 探活 `discord.com` / `google.com` 成功）→ 只确保 hosts 在位，不重载，不打扰连接；
2. **代理不通** → 用 check-host.net 的境外探针取真实 A 记录，按出现次数排序；
3. 对候选 IP 逐个做 TCP 探活（13601 / 13600 / 14600 / 15600 / 13026），选第一个通的；
4. 写 `merge-base.yaml` 与 `active.yaml`（只动带 `# --- node-dns-fix begin/end ---` 标记的那一段）；
5. 容器内 `mihomo -t` 校验候选配置 → `PUT /configs` 热重载 → 复验代理；
6. 任一步失败，回滚两个文件并重新激活旧配置，日志里记一行失败原因。

改文件前会留 `*.bak-YYYYmmdd-HHMMSS` 快照。

刻意不做的两件事：

- **不把候选 IP 写死进仓库。** IP 会轮换，仓库里只放脚本与单元，IP 永远由运行期探测得出。
- **探不到可用 IP 时不乱换。** 所有候选都不通，说明是机场整段故障，脚本只记日志退出（`exit 1`），保持现状，等人来处理。

## 部署

```bash
sudo install -m 755 -o root -g root deployment/metacubexd/node-dns-fix.py /opt/metacubexd-prod/scripts/node-dns-fix.py
sudo install -m 644 deployment/metacubexd/systemd/node-dns-fix.service /etc/systemd/system/
sudo install -m 644 deployment/metacubexd/systemd/node-dns-fix.timer   /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now node-dns-fix.timer
sudo systemctl start node-dns-fix.service     # 立刻跑一次
systemctl list-timers node-dns-fix.timer --no-pager
sudo tail -f /opt/metacubexd-prod/node-dns-fix.log
```

`node-dns-fix.service` 是 `Type=oneshot`，没有 `[Install]` 段：它只被 timer 触发，手工 `enable` 它没有意义。

## 验证

- `sudo tail /opt/metacubexd-prod/node-dns-fix.log`：出现「代理健康，hosts <IP> 在位」即正常。
- `curl -x http://127.0.0.1:7890 -o /dev/null -w '%{http_code}\n' https://www.gstatic.com/generate_204` → `204`。
- `sudo grep -A2 '^hosts:' /opt/metacubexd-prod/config/merge-base.yaml` 与 `data/active.yaml` 应有一致的条目。
- 想知道当前钉的是哪个 IP：`sudo python3 -c "import runpy;m=runpy.run_path('/opt/metacubexd-prod/scripts/node-dns-fix.py');print(m['pinned_ip']())"`。

## 回滚

```bash
sudo systemctl disable --now node-dns-fix.timer
sudo cp /opt/metacubexd-prod/config/merge-base.yaml.bak-<时间戳> /opt/metacubexd-prod/config/merge-base.yaml
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py sync
```

只想换一个 IP：把 hosts 那行的值改掉，再 `sudo systemctl start node-dns-fix.service`（它会识别到在位但不通，重新探测）。

## 边界

- **`hosts` 与 `dns.nameserver-policy`（官方 DoH）的优先级**：在 Mihomo 中，`hosts` 优先级高于 `dns.nameserver-policy`。当机场已提供或迁移至官方 DoH 时，推荐在本机 `merge-base.yaml` 中将节点入口域名写入 `dns.fake-ip-filter` 与 `dns.nameserver-policy`（指向官方 DoH，严禁设置 `proxy-server-nameserver`），并**同步清理 `hosts` 中旧的固定 IP**（同时停用对应的 `node-dns-fix.timer` 或更新 `HOST`），避免失效的 `hosts` 固定 IP 遮蔽新的 DoH 解析结果；清理后运行 `metaxdctl.py sync` 即可原子生效。
- **多订阅场景**：`node-dns-fix.py` 目前只针对单个配置常量 `HOST` 做 `hosts` 兜底；其余订阅的入口域名统一由本机 `merge-base.yaml` 的 `dns.nameserver-policy` + `dns.fake-ip-filter` 负责。且探活基于 `选择代理` 当前实际出口，只要当前策略组经其他健康订阅可通即不会触发重探。
- **机场整段故障**：所有候选 IP 都不通，脚本不动配置，等机场恢复。
- **机场换入口域名**：`HOST` 常量需要跟着改。出现「域名变了但脚本还在钉旧域名」的症状是：代理恢复了却仍然全灭，且 hosts 里那条域名已经不在订阅里。改完 `HOST` 后重跑一次。
- **机场改了端口**：`PORTS` 只是探活用的候选集，不影响实际连接（实际端口来自订阅），但端口全变会导致探测误判，需要同步更新 `PORTS`。
- **check-host.net 限流**：脚本对 403/5xx 做 3 次退避重试，仍失败就只记日志、不动配置。

## 现场记录：2026-12-03

- 19:12:13 Discord 断开，此后重连全失败（`Cannot connect to host discord.com:443`）。
- 国内解析 → `13.214.192.74`（全端口 timeout，境外探针亦不通）；境外解析 → `13.158.51.23`（多节点 TCP 13601 成功）。
- 19:22 手工在 `active.yaml` 写 hosts 并热重载，19:25:26 网关重连成功（`Connected as <bot>#1576`）。
- 随后脚本落成，19:27 首次运行补写 `merge-base.yaml`，19:28 timer 启用，每 10 分钟自愈。
