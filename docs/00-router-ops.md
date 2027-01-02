# 00 · 路由器端自动更新指南（router-scripts）

在 OpenWrt 路由器内部定时执行数据抓取、清洗与同步的运维脚本与运维文档：不依赖常开的 PC，由路由器自己完成
「重放认证拉取官方数据 → 解析清洗 → 按远程基线增量更新 → 推送回代码托管仓库」的完整闭环，并保留
状态、日志与失败保护。

> 本文档说明 `buildyuan/iptv` 仓库中**路由器端如何跑数据任务**（`router-scripts/`）。光猫到路由器的网络拓扑与接线说明见
> `docs/08-network-topology.md`；路由器侧 IPTV 网络隔离与回看路由见
> `openwrt-iptv-playbook`；PC 侧抓包、解析、重放、差异核对工具链见 `openwrt-iptv-pc-tools`。

## 1. 项目目的

- 让路由器在无人值守的情况下，按计划刷新外部数据（当前落地为 IPTV 频道列表 `dx.txt` / `dx.m3u` / `fcc.m3u`）
- 以远程仓库现有文件作为基线做增量更新，保留基线独有的本地频道、第三方源与顺序（方案 B）
- 仅当内容确有变化时才写远端，无变化保持静默；任何一步异常则中止、不写坏远端
- 把环境依赖、配置、运行状态、日志和凭据全部参数化并分区存放，便于迁移到其他路由器或环境

## 2. 适用场景

- 光猫 iTV 口只有一条线路、路由器以 iTV 终端身份接入并承担组播/回看转发，无法再让 PC 代劳抓取
- 官方数据列表需要每日（或周期性）刷新，且已有播放列表需要与远端仓库保持同步
- 路由器性能/存储有限，希望不安装 git、不部署常驻服务，仅靠 crond + 少量脚本完成任务
- 需要把定时任务做成幂等、可观测、失败不破坏现网数据的轻量流水线

## 3. 路由器环境假设

| 项 | 假设/建议 | 说明 |
|---|---|---|
| 系统 | OpenWrt 24.x（procd + BusyBox；示例基线 24.10） | 其他现代 OpenWrt 版本同理 |
| CPU / 架构 | ARM64 / ARM / MIPS 均可 | 任务为短时单进程，无架构相关代码 |
| 内存 | 建议空闲 ≥ 50 MB；无 swap 也可运行 | 脚本串行执行、单进程，峰值低 |
| 存储 | overlay 剩余 ≥ 25 MB（装完依赖后仍留 ≥ 10 MB） | 仅安装 Python 精简包，不装 git |
| Python | `python3-light` + `python3-urllib` + `python3-xml` + `python3-openssl` + `python3-idna`（3.11 基线） | 只用标准库，不引入第三方 pip 包；在线 EPG/台标查询需要 HTTPS/XML/IDNA |
| 外部命令 | GNU `wget`（支持 `--post-file` / `--save-cookies`，fetch-channels POST 凭据走 0600 文件）、`curl`、`ip rule`、`logger`、`crond` | 见 `router-scripts/install/bootstrap-packages.sh` |
| 网络接口 | 已有一个独立的 iTV 侧网桥/接口（能拿到运营商内网地址），且已有回看策略路由 | 由 `openwrt-iptv-playbook` 搭建 |
| 策略路由 | 通过 `itv_table`（默认 `100`）与临时规则优先级 `rule_prio` 把认证/抓取流量导到 iTV 接口 | 脚本执行期间临时 `ip rule add`，结束必删 |
| 时间 | 已配置 NTP 与时区 | crond 按本地时间触发 |
| 防火墙 | WAN 入站默认拒绝 | 不需要对外暴露任何端口 |
| 外网 | 可访问代码托管平台 API 与认证节点 | 高延迟/偶发超时由脚本超时与重试/失败保护处理 |

首次在新路由器上使用前，建议逐项核对：`python3 -V`、`wget --help | grep -- --save-cookies`、`ip rule`、
`crontab -l`、`df -k /overlay`、`free`。

## 4. 目录结构

```text
buildyuan/iptv/
├── README.md                      · 订阅说明（含路由器端自动更新入口）
├── AGENTS.md                      · 仓库协作总则（数据文件 + 路由器脚本）
├── LICENSE                        · MIT（全仓统一）
├── .gitignore / .gitattributes
├── dx.txt / dx.m3u / fcc.m3u     · 订阅数据（自动生成/维护，勿手工改写格式）
├── telecom.m3u                   · 历史地址归档（全部出现过地址去重、名称取最新，勿手工编辑）
├── config/                        · 配置模板（全占位符；真实配置本地私有）
├── router-scripts/
│   ├── router/
│   │   ├── run-daily.py           · 每日任务主流程
│   │   └── fetch-channels.py      · 本机重放认证，拉取官方频道列表页面
│   ├── playlist/
│   │   ├── parse-channel-list.py  · 频道列表页面 → 脱敏 JSON / m3u / txt
│   │   └── build-playlist.py      · 按规则清洗 + 基线增量合并 → dx.txt / dx.m3u / fcc.m3u
│   └── install/
│       └── bootstrap-packages.sh  · 路由器依赖安装与运行环境自检（幂等）
├── docs/                          · 00（本指南）以及 01–08；images/ 为文档插图（SVG）
└── examples/
    └── daily-run-walkthrough.md   · 从零部署到一次完整定时运行的示例流程
```

除根目录的订阅数据文件（`dx.txt` / `dx.m3u` / `fcc.m3u` / `telecom.m3u`）与原有 `README.md` 外，仓库只保存模板、脚本与说明文档；
`settings.json`、`gitee.token`、`stb-auth-params.json`、`playlist-rules.json`、`last/`、`state/`、`logs/` 等真实文件
全部被根 `.gitignore` 忽略。脚本修改与提交规范见根目录 `AGENTS.md`。

## 5. 脚本用途

| 脚本 | 运行位置 | 职责 | 关键参数 / 环境变量 | 退出码 |
|---|---|---|---|---|
| `router-scripts/router/run-daily.py` | 路由器 | 编排全流程：取基线、调抓取、解析、清洗、安全闸、按需 PUT 远端、落 last/状态/日志；加单实例锁并清理临时目录 | 环境变量 `IPTV_BASE`（默认 `/etc/iptv`）、`IPTV_WORK`（默认 `/tmp/iptv_run`）、`GITEE_API_BASE` | 0 成功（含无变化/跳过）/ 1 失败 |
| `router-scripts/router/fetch-channels.py` | 路由器 | 临时加策略路由 → wget 带 cookie 会话重放两级认证 → 拉频道列表页 → 清理规则与临时文件 | `--params`、`--out`、`--node`、`--table`、`--prio`、`--workdir`、`--timeout` | 0 成功 / 1 认证失败 / 2 配置或规则错误 / 3 列表请求失败 |
| `router-scripts/playlist/parse-channel-list.py` | 路由器/PC | 解析频道列表页面，输出去令牌化的 `channels.json` 与列表文件 | `页面路径 --out <目录>` | 0 / 1 / 2 |
| `router-scripts/playlist/build-playlist.py` | 路由器/PC | 按 `playlist-rules.json` 清洗（改名、钉地址、4K 合并、备用源、过滤/分组）；`--baseline-dir` 时做方案 B 增量合并 + 重建 m3u | `--channels`、`--rules`、`--baseline-dir`、`--out-dir`、`--basename`、`--fcc-name`、`--include-pip`、`--epg-file`、`--logo-index-file`（rules 新增 `epg_lookup`、`epg_aliases`、`logo_provider`、`logo_index_url`、`logo_names`、`fcc_m3u_addr_template`（输出 dx.txt / dx.m3u / fcc.m3u；m3u_addr_template 已废弃）） | 0 / 1 输入错误 / 2 规则或参数错误 |
| `router-scripts/install/bootstrap-packages.sh` | 路由器 | 幂等安装 `python3-light`、`python3-urllib`、`python3-xml`、`python3-openssl`、`python3-idna`、`curl`、`ca-bundle`（必要时 `wget-ssl`），校验模块/工具/`ip rule`/存储 | 无 | 0 成功 / 非 0 缺失 |

## 6. 使用方法

### 6.1 准备路由器依赖

在路由器上执行（需要 root 与外网）：

```sh
sh router-scripts/install/bootstrap-packages.sh
```

脚本只装包与做只读检查，不改动网络配置；固件升级后需要重新执行一次。

### 6.2 准备私有配置

```sh
cp config/settings.example.json       config/settings.json
cp config/stb-auth-params.example.json config/stb-auth-params.json
cp config/playlist-rules.example.json  config/playlist-rules.json
printf '%s' '<YOUR_API_TOKEN>'        > config/gitee.token
```

按文件内注释与 `docs/05-sync-and-auth.md` 填写真实值（仓库 `owner/repo`、分支、路由表号、认证参数、
清洗规则、最小权限令牌）。建议权限：`config/` 目录 `700`，其中文件 `600`。

`settings.json` 字段：

| 字段 | 说明 | 默认 |
|---|---|---|
| `repo` | 目标数据仓库，`owner/repo` 形式（占位符会被拒绝执行） | 无，必填 |
| `branch` | 目标分支 | `main` |
| `itv_table` | 抓取认证流量使用的策略路由表号 | `100` |
| `rule_prio` | 抓取期间临时规则的优先级 | `999` |
| `guard_max_add_addresses` | 安全闸：地址数相对基线最多增加多少 | `40` |
| `guard_max_add_channels` | 安全闸：频道数相对基线最多增加多少 | `20` |
| `guard_min_addresses` | 安全闸：输出地址数下限 | `50` |

### 6.3 部署到路由器的运行目录

默认运行目录为 `/etc/iptv`（可用 `IPTV_BASE` 覆盖，见 6.6）。按如下布局拷贝（示例命令在仓库根执行）：

```sh
IPTV_BASE=/etc/iptv
mkdir -p "$IPTV_BASE"/{bin,scripts,config,last,state,logs}
cp router-scripts/router/run-daily.py router-scripts/router/fetch-channels.py "$IPTV_BASE/bin/"
cp router-scripts/playlist/parse-channel-list.py router-scripts/playlist/build-playlist.py "$IPTV_BASE/scripts/"
chmod 755 "$IPTV_BASE/bin/"*.py "$IPTV_BASE/scripts/"*.py
# 将 6.2 中准备好的 4 个私有配置文件拷入 $IPTV_BASE/config/
chmod 700 "$IPTV_BASE/config" && chmod 600 "$IPTV_BASE/config/"*
```

运行目录布局：

```text
/etc/iptv/
├── bin/        run-daily.py、fetch-channels.py
├── scripts/    parse-channel-list.py、build-playlist.py
├── config/     settings.json、gitee.token、stb-auth-params.json、playlist-rules.json（700/600）
├── last/       最近一次成功的 dx.txt / dx.m3u / fcc.m3u 缓存（远端不可用时的基线回退）
├── state/      status.json（最近一次运行结果，失败保留 last_ok_time）、history.jsonl（每次运行摘要）
└── logs/       iptv.log（主日志，>256KB 自动截尾）、cron.log（cron 标准输出重定向）
```

### 6.4 首次手动试运行

```sh
python3 /etc/iptv/bin/run-daily.py
echo "rc=$?"
cat /etc/iptv/state/status.json
tail -20 /etc/iptv/logs/iptv.log
```

预期：`DONE updated=none` 或 `updated=dx.m3u,fcc.m3u,dx.txt`，`status.json` 中 `"ok": true`。
若失败：不要直接改生产目录反复试，按 `docs/02-daily-flow.md` 用独立临时 `IPTV_BASE` 副本排查。

### 6.5 配置定时任务与升级保留

在路由器 `/etc/crontabs/root` 追加（路径/时间按需修改）：

```cron
0 3 * * * /usr/bin/python3 /etc/iptv/bin/run-daily.py >> /etc/iptv/logs/cron.log 2>&1
40 3 * * * /usr/bin/python3 /etc/iptv/bin/run-daily.py --retry-if-needed >> /etc/iptv/logs/cron.log 2>&1
40 4 * * * /usr/bin/python3 /etc/iptv/bin/run-daily.py --retry-if-needed >> /etc/iptv/logs/cron.log 2>&1
```

03:40 / 04:40 为补跑：`--retry-if-needed` 仅在今天尚无成功记录时执行，当天已成功会输出 `SKIP already-ok-today` 跳过。
重启 cron：`/etc/init.d/cron restart`。在 `/etc/sysupgrade.conf` 追加需要固件升级后保留的路径：

```text
/etc/iptv/
/etc/crontabs/root
```

### 6.6 环境变量（可选）

| 变量 | 默认 | 用途 |
|---|---|---|
| `IPTV_BASE` | `/etc/iptv` | 运行目录（配置、脚本、last/state/logs 的根） |
| `IPTV_WORK` | `/tmp/iptv_run` | 当次运行的临时目录（结束自动清理） |
| `GITEE_API_BASE` | `https://gitee.com/api/v5` | 内容 API 前缀（迁移到兼容 API 的环境时覆盖） |
| `IPTV_RETRY_DELAYS` | `30,60,120` | 外部步骤（拉基线/抓列表/推送）的重试等待秒数，逗号分隔；实际等待再加 0–40% 抖动 |

`run-daily.py` 会主动补齐 `PATH=/usr/sbin:/usr/bin:/sbin:/bin:…`，避免 cron 极简环境下找不到 `curl/wget/ip`。

### 6.7 部署 rtp2httpd + FCC（fcc.m3u 单播，dx.m3u 回落组播）

`fcc.m3u` 通过路由器上的 [rtp2httpd](https://github.com/stackia/rtp2httpd) 转为单播，并启用运营商 FCC 快速换台；
`dx.m3u`（2027-01-01 起回落原生 `rtp://` 组播 + rtsp 回看）与 `dx.txt` 保持原生组播，供支持组播的设备直接播放/兜底。
`build-playlist.py` 按私有规则 `fcc_m3u_addr_template` 渲染 fcc.m3u 地址行（dx.m3u 固定直出 `rtp://`，原 `m3u_addr_template` 已废弃、配置非空值会报错），
内部主键与 txt 仍为组播 `IP:端口`，因此基线合并、回看继承、归档去重均不受影响。

安装（OpenWrt 24.10 / `aarch64_cortex-a53` 示例，其它架构取 GitHub Release 对应 ipk）：

```sh
# 官方源无此包，从 Release 下载对应架构 ipk（纯 C，仅依赖 libc）
curl -sSL -o /tmp/rtp2httpd.ipk \
  https://github.com/stackia/rtp2httpd/releases/download/v3.18.1/rtp2httpd_3.18.1-r1_aarch64_cortex-a53.ipk
opkg install /tmp/rtp2httpd.ipk

cat > /etc/config/rtp2httpd <<'EOF'
config rtp2httpd
	option disabled "0"
	option respawn "1"
	option verbose "1"
	list listen "<ROUTER_LAN_IP>:5140"
	option upstream_interface "br-itv"
	option maxclients "8"
	option workers "1"
	option fcc_listen_port_range "40000-40100"
EOF
/etc/init.d/rtp2httpd restart
```

防火墙（**`itv` 区域 `input=REJECT` 会丢弃本机入站的组播 UDP，必须放行**；注意不要设置 `dest`，否则 fw4 不生效）：

```sh
# 放行 itv → 本机组播 UDP:5140，以及 FCC 单播回包 UDP:40000-40100
uci add firewall rule; idx=$(uci show firewall | grep -oE 'firewall\.@rule\[[0-9]+\]=rule' | tail -1 | grep -oE '[0-9]+')
uci set firewall.@rule[$idx].name='Allow-rtp2httpd-multicast-itv'
uci set firewall.@rule[$idx].src='itv'; uci set firewall.@rule[$idx].proto='udp'
uci set firewall.@rule[$idx].dest_ip='239.0.0.0/16'; uci set firewall.@rule[$idx].dest_port='5140'
uci set firewall.@rule[$idx].family='ipv4'; uci set firewall.@rule[$idx].target='ACCEPT'
# 同理添加 Allow-rtp2httpd-fcc-itv（src=itv, proto=udp, dest_port=40000-40100, target=ACCEPT）
uci commit firewall; /etc/init.d/firewall reload
```

私有 `/etc/iptv/config/playlist-rules.json` 增加（示例为本机实测值，勿入库）：

```json
"fcc_m3u_addr_template": "http://<ROUTER_LAN_IP>:5140/rtp/{addr}?fcc=<FCC_IP>:8027&fcc-type=huawei"
```

验证（**必须以实际收到的字节数为准**，`HTTP 200` 不算）：

```sh
curl -sS -m 5 -o /dev/null -w '%{http_code} %{size_download}\n' \
  'http://<ROUTER_LAN_IP>:5140/rtp/239.0.0.1:5140?fcc=<FCC_IP>:8027&fcc-type=huawei'
nft list chain inet fw4 input_itv | grep rtp2httpd   # 检查计数器有包
http://<ROUTER_LAN_IP>:5140/status                      # 状态页
```

FCC 说明：成都电信 FCC 服务器 `<FCC_IP>:8027`（华为协议，来自机顶盒频道表 `ChannelFCCIP`/`ChannelFCCPort`，
203/299 条频道 `FCCEnable=2`）；实测首个 IDR 关键帧由原生组播的 640–800 ms 降至 27–44 ms。未启用 FCC 的频道
带该参数会回退到组播，不影响播放。`igmpproxy` 保留用于 `dx.txt` / `dx.m3u` 的 rtp 组播兜底与回放。

## 7. 数据存放与同步方式

- **基线来源**：每轮先通过内容 API GET 目标仓库的 `dx.txt` / `dx.m3u` / `fcc.m3u`（fcc.m3u 远端暂缺不阻塞，
  按新文件处理）；若远端暂时不可用则回退 `last/`
  缓存（`baseline_source=last`），两者都没有才失败
- **方案 B 增量**：抓取解析后的列表不直接覆盖远端，而是与基线逐频道合并——基线已有地址与顺序全部保留，
  只补充抓取表中新出现的官方地址/频道；基线独有频道（本地台、第三方源等）原样保留
- **安全闸**：地址/频道数不得低于基线、不得异常暴增、结构下限校验；`fcc.m3u` 与 `dx.m3u` 除地址行外必须
  逐行一致；不通过直接失败且不触碰远端
- **写入条件**：仅当新内容与基线字节不同才 PUT；无变化输出 `PUSH no-change`，不产生空提交；固定先推
  `dx.m3u` 再推 `fcc.m3u`（远端不存在时按新文件创建）最后 `dx.txt`，每次 PUT 后立即回读校验字节一致，
  失败/不一致按退避重试
- **本地留痕**：成功后写 `last/`（当前生效版本）、`state/status.json`（结果摘要，含 `last_ok_time`/`sha256`）
  并追加 `state/history.jsonl`；完整过程见 `logs/iptv.log`
- **telecom.m3u（历史归档）**：由维护者本地归档脚本（不入库）从仓库 git 历史里 `dx.txt` / `dx.m3u` /
  `telecom.m3u` 的每个修订 + 当前成品汇总生成——只归档内网地址（`IP:端口` 形态且 IP 属于组播 224-239
  或私网段；历史遗留的外网 http/IPv6 源、畸形行一律忽略）、按地址去重、同一地址多个历史名称取最新；
  只能重新生成，不能手工编辑
- **不得入库**：真实 `config/*`、令牌、认证参数、清洗规则、`last/`、`state/`、`logs/`、页面/抓包等
  一律不入库（见 `.gitignore` 与 `docs/07-security-and-redaction.md`）

## 8. 注意事项

- **认证参数有时效**：重放参数来自一次机顶盒认证抓包，其有效期未知；失效时任务会以 `FAIL_AUTH`
  失败退出、远端保持不变。需重新抓包更新 `config/stb-auth-params.json`（`docs/05-sync-and-auth.md`）
- **节点可能漂移**：认证节点地址写在 `stb-auth-params.json` 的 `epg.node`；抓取失败且日志提示连接问题时，
  先确认当前可用节点
- **单实例**：`run-daily.py` 用原子 `mkdir` 锁；并发触发会输出 `SKIP already-running` 并返回 0（含
  history.jsonl 留痕）；超过 2 小时的残留锁会自动回收，且锁内写 pid——锁被接管后旧实例退出不会
  误删新实例的锁/工作文件。日志轮转（>256KB 截尾）在锁内执行，避免并发实例互截日志
- **临时规则必清理**：`fetch-channels.py` 在 `finally` 中 `ip rule del`；异常后可用 `ip rule | grep <rule_prio>`
  核查是否残留
- **固件升级**：`/etc/iptv/` 与 crontab 可保留（需写入 `sysupgrade.conf`），但 `python3-light` 等软件包
  与 `rtp2httpd` 通常不保留，升级后重跑 `bootstrap-packages.sh`，并按 6.7 重装 `rtp2httpd`、恢复
  `/etc/config/rtp2httpd` 与两条 itv 防火墙规则
- **不装 git**：推送走内容 API，只装 Python/curl，节省十几 MB overlay；无需维护本地仓库副本
- **日志容量**：`iptv.log` 超 256KB 自动截尾；系统 syslog 为内存环形缓冲，若有高频告警（如组播转发
  告警、每分钟任务日志）保留窗口可能只有数小时，排查时以 `logs/` 为准
- **只操作授权网络**：重放认证、抓取数据仅限你本人有权使用的线路与账号；请遵守当地法律与运营商条款

## 9. 常见问题（FAQ）

**Q1. 日志出现 `FAIL_AUTH` / `status.json` 为 `ok=false, stage=fetch`？**
认证参数过期或节点不可达。远端未被修改。先确认网络（`ip -4 addr show <itv_iface>`）与节点，再重新抓包
更新 `config/stb-auth-params.json`；不要在未确认的情况下反复重跑。

**Q2. 运行成功但仓库没有新提交？**
`PUSH no-change` 表示清洗结果与远端基线完全一致，这是预期行为；只有官方数据发生变化时才提交。

**Q3. 出现 `SKIP already-running`？**
上一次运行尚未结束或残留锁未超时。确认没有其它进程后，等待 2 小时自动回收，或手动删除
`$IPTV_BASE/.run.lock`。

**Q4. 报 `settings.repo 仍为占位符` 或 `InvalidURL`？**
`config/settings.json` 还是模板内容（`OWNER/REPO`），请替换为真实 `owner/repo`。

**Q5. cron 到点没执行？**
检查 `/etc/init.d/cron restart` 是否执行、`logread | grep crond` 是否有记录、脚本路径是否为绝对路径、
cron 行内是否带重定向；`run-daily.py` 已补 `PATH`，但 `python3` 建议写绝对路径（如 `/usr/bin/python3`）。
若 03:00 失败但 03:40/04:40 补跑未生效，确认 crontab 中包含两条 `--retry-if-needed` 行且 `state/status.json`
的 `last_ok_time` 不是今天。

**Q6. 固件升级后任务不跑了？**
重新执行 `bootstrap-packages.sh`，确认 `sysupgrade.conf` 含 `/etc/iptv/` 与 `/etc/crontabs/root`，
再跑一次手动命令验证。

**Q7. 日志里出现 `MRT_DEL_MFC; Errno(2)` 或每分钟一条 cron 记录？**
组播转发删除不存在的转发表项告警、crond 记录每次任务启动。二者与数据任务无关，但会加快系统日志
覆盖；详见 `docs/03-scheduling-and-observability.md` 与 `docs/06-lessons-and-pitfalls.md`。

**Q8. 是否需要 PC 参与？**
日常运行不需要。PC 只在首次部署、生成/更新私有配置、重抓认证参数或排查时使用。

## 10. 相关仓库

- `openwrt-iptv-playbook`：路由器侧 iTV 隔离、组播代理与回看策略路由（本仓库的前置网络条件）
- `openwrt-iptv-pc-tools`：PC 侧抓包、认证重放、解析、差异核对工具链与规则字段说明
