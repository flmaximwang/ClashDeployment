# Ubuntu Server 部署（Mihomo + MetaCubeXD）

本目录集中存放 **Ubuntu Server（Mihomo + MetaCubeXD All-in-one）** 所需的全部部署脚本、运行时骨架、订阅池模板、`systemd` 单元以及编译生成的覆写快照，与规则源码（[`config/`](../../config/)）和桌面/移动端覆写（[`overrides/`](../../overrides/)）完全分离。

完整架构与日常运维文档见：
- 仓库总览与装机流程：[`README.md`](../../README.md)
- 架构设计：[`docs/architecture.md`](../../docs/architecture.md)
- 运维与排障：[`docs/operations.md`](../../docs/operations.md)
- 入口 DNS 自愈说明：[`docs/node-dns-entry.md`](../../docs/node-dns-entry.md)

## 文件清单

| 文件 / 目录 | 类型 | 说明 |
| --- | --- | --- |
| `shared-rules.yaml` | 编译产物（勿手改） | 由 `make build-mihomo` / `scripts/build-rules.py --target mihomo` 生成；仅含 `rule-providers`、`rules`、`proxy-groups` 三段，供服务器定时从 GitHub 拉取并在装机时离线兜底 |
| `merge-base.yaml` | 运行时骨架 | DNS（含各订阅入口域名的 `fake-ip-filter` 与 `nameserver-policy`，禁止设 `proxy-server-nameserver`）、sniffer、TUN、CORS 等内核与环境参数；装机时落到 `/opt/metacubexd-prod/config/merge-base.yaml`，修改后执行 `metaxdctl.py sync` 即可原子生效 |
| `providers.example.yaml` | 可选模板 | 多机场订阅池写法示例（含 `DIRECT` 启动兜底与防 `HTTP 403` 的 `proxy: 选择代理` 示范）；仅在用 `--pool-file` 或面板新建多机场 Local 配置时参考复制，含真实 token 的副本（如 `providers.yaml`）不会入库 |
| `metaxd.py` | 公共库 | 控制面 API、Mihomo 内核 API、`mihomo -t` 校验、节点选择快照/恢复与验收 |
| `metaxdctl.py` | CLI 工具 | `install` / `sync` / `status` / `rollback` / `update`；`sync` 会检测 `merge-base.yaml` 与 `shared-rules.yaml` 全部键的变更，并与 `node-dns-fix.py` 协同避免误覆盖或无意义重载 |
| `node-dns-fix.py` | 自愈脚本 | 单一指定入口域名被污染到死 IP 时自动探测并补写 `merge-base.yaml` 与 `active.yaml` 的 `hosts` 段；注意 `hosts` 优先级高于 `dns.nameserver-policy`，机场迁移官方 DoH 后需清理旧固定 IP |
| `systemd/` | 单元模板 | `metacubexd-rules-sync.{service,timer}`（每小时同步 Merge）与 `node-dns-fix.{service,timer}`（每 10 分钟自愈入口 DNS） |

## 常用命令

### 1. 重新编译本目录的 `shared-rules.yaml`

在仓库根目录执行：

```bash
make build-mihomo   # 仅编译 deployment/metacubexd/shared-rules.yaml
make verify         # 校验三端产物同步 + Python 语法 + Stash 引用闭包
```

### 2. 首次装机（或 `--force` 重装）

```bash
sudo python3 deployment/metacubexd/metaxdctl.py install \
    --secret '你的内核 secret' \
    --airport-name '机场名' \
    --airport-url 'https://机场订阅链接' \
    --repo flmaximwang/ClashDeployment
```

使用多机场订阅池时，可复制 `providers.example.yaml` 填写订阅 URL 后改为 `--pool-file <你的文件>`。若某订阅对云服务器直连 IP 返回 `HTTP 403`，可将其 `proxy` 设为 `选择代理`，同时保留至少一条可直连拉取的订阅使用 `proxy: DIRECT` 作为启动兜底；同时把各订阅节点入口域名写入本机 `/opt/metacubexd-prod/config/merge-base.yaml` 的 `dns.fake-ip-filter` 与 `dns.nameserver-policy`（示例仅占位，需替换为订阅对应的官方 DoH，禁止设置 `proxy-server-nameserver`），再运行 `metaxdctl.py sync` 生效。

### 3. 升级现有服务器的 `metaxdctl.py`（路径迁移后必做）

`shared-rules.yaml` 已从 `config/shared-rules.yaml` 迁至 `deployment/metacubexd/shared-rules.yaml`。正在运行旧版脚本的服务器请先更新本机脚本，再执行一次 `sync`：

```bash
sudo install -m 755 deployment/metacubexd/metaxd.py    /opt/metacubexd-prod/scripts/metaxd.py
sudo install -m 755 deployment/metacubexd/metaxdctl.py /opt/metacubexd-prod/scripts/metaxdctl.py
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py sync
sudo python3 /opt/metacubexd-prod/scripts/metaxdctl.py status --verify
```

> 新版 `metaxdctl.py` 的 `SHARED_PATHS` 会按 `deployment/metacubexd/shared-rules.yaml` → `config/build/shared-rules.yaml` → `config/shared-rules.yaml` → `shared-rules.yaml` 依次尝试，兼容旧版布局；但服务器上旧版脚本只认后两个路径，因此迁移后务必先更新脚本。

### 4. 部署 / 更新 `node-dns-fix` 定时器

```bash
sudo install -m 755 -o root -g root deployment/metacubexd/node-dns-fix.py /opt/metacubexd-prod/scripts/node-dns-fix.py
sudo install -m 644 deployment/metacubexd/systemd/node-dns-fix.service /etc/systemd/system/
sudo install -m 644 deployment/metacubexd/systemd/node-dns-fix.timer   /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now node-dns-fix.timer
```
