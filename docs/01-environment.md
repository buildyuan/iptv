# 01 · 路由器运行环境

## 1. 基线环境（实际验证过的类型）

| 项 | 典型值 |
|---|---|
| 设备 | 家用 Wi-Fi 6 路由器，4 核 ARM64，RAM 约 512 MB（可用约 100–120 MB，无 swap） |
| 系统 | OpenWrt 24.10 系列（Linux 6.6，procd，BusyBox 1.36） |
| 存储 | overlay 约 60 MB，装完依赖后仍应留 ≥ 10 MB；`/tmp` 为 tmpfs（内存盘） |
| 时间 | NTP 客户端已启用，时区为东八区；crond 按本地时间触发 |
| 默认软件 | `curl`、GNU `wget`（支持 cookie 与 POST）、`ca-bundle`、`ssh/scp`、`tcpdump`、`crond` |
| 默认缺失 | `python3`、`git`、`jq`、`openssl` 命令（按需安装，本仓库不需要 git/jq） |

具体设备与网络拓扑不在本仓库记录；换设备时按下面清单重新核对。

## 2. 依赖与体积

| 包 | 用途 | 备注 |
|---|---|---|
| `python3-light` + 依赖 | 运行解析/清洗/主流程脚本 | 无第三方库；仅标准库 |
| `python3-urllib` | 补齐 `urllib.parse` / `urllib.request` 等（拆分打包） | 依赖 `python3-email`，体积很小 |
| `python3-xml` | 提供 `xml.etree.ElementTree`，解析 EPG XMLTV | 在线 EPG 匹配 tvg-id/icon 必需 |
| `python3-openssl` | 提供 `ssl` 模块，支持 HTTPS | 拉取 Gitee 上的 EPG / 台标清单必需 |
| `python3-idna` | 提供 IDNA 编码，解析 HTTPS 域名 | 依赖 `python3-codecs`；缺失时 urllib 报 `unknown encoding: idna` |
| `curl` | 调用内容 API 读写远端、更新内容 | 需支持 `-X PUT`、`--data-binary` |
| `ca-bundle` | TLS 根证书 | 访问 HTTPS 必需 |
| `wget-ssl` | 支持 `--post-file` / `--save-cookies` / `--load-cookies` | 若系统自带 wget 不支持 cookie 或 --post-file 则补装 |

经验值：上述 Python 包合计约 12 MB overlay；如改为安装 `git` 需额外约 17 MB，本方案通过内容 API 推送，
**不需要 git**。升级固件后软件包通常不保留，`/etc/iptv/` 与 crontab 可按 `04-persistence-and-upgrades.md`
保留。

## 3. 网络与路由前提

- 路由器自身已有一个可拿到运营商内网地址的 iTV 侧接口/网桥（下文 `<itv_iface>`），并已启用组播转发
  与回看策略路由（搭建方法见 `openwrt-iptv-playbook`）。
- 抓取认证时需要一个临时策略路由：`to <EPG 节点> lookup <itv_table> priority <rule_prio>`；脚本会在
  请求前添加、`finally` 删除。`itv_table`/`rule_prio` 在 `settings.json` 配置，确认不与现有规则冲突。
- 防火墙保持 WAN 入站默认拒绝即可；不需要端口映射。出站需能访问内容 API 与认证节点。
- 认证节点地址写在私有参数文件 `epg.node`（`host:port`），可能随平台调度漂移；失败时先确认节点。

## 4. 新路由器上手检查清单

```sh
# 系统与资源
cat /etc/openwrt_release
uname -a
free
df -k /overlay
date

# 依赖
python3 -V
python3 -c "import json,re,gzip,argparse,collections,base64,hashlib,urllib.parse; print('stdlib ok')"
wget --help 2>&1 | grep -- --save-cookies
curl --version | head -1
ip rule
crond --help 2>&1 | head -3

# 网络
ip -4 addr show            # 确认 iTV 侧接口已有期望网段地址
ip rule | head
ps | grep -E 'crond|igmpproxy'
```

缺依赖时在路由器上执行 `sh router-scripts/install/bootstrap-packages.sh`（幂等，只装包与自检）。

## 5. 限制与取舍

- **无 swap、内存小**：脚本必须串行、单实例、短时运行；禁止常驻大内存进程或并发抓取。
- **overlay 小**：不装 git/jq；私有配置与状态文件都很小（KB 级）；日志自动截尾。
- **`/tmp` 易失**：工作目录放 `/tmp`，成功产物另存 `last/`；重启后 `/tmp` 清空。
- **BusyBox 环境**：安装脚本用 POSIX `sh`；不要依赖 Bash 数组、`[[ ]]`、GNU 专有参数。
- **cron 环境极简**：环境变量（除极少数）不继承，`run-daily.py` 会补齐 `PATH`；cron 行使用绝对路径。
