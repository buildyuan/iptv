# 03 · 定时任务与可观测性

## 1. crond 配置

OpenWrt 使用 procd 管理 BusyBox crond，读 `/etc/crontabs/root`。推荐条目：

```cron
0 3 * * * /usr/bin/python3 /etc/iptv/bin/run-daily.py >> /etc/iptv/logs/cron.log 2>&1
40 3 * * * /usr/bin/python3 /etc/iptv/bin/run-daily.py --retry-if-needed >> /etc/iptv/logs/cron.log 2>&1
40 4 * * * /usr/bin/python3 /etc/iptv/bin/run-daily.py --retry-if-needed >> /etc/iptv/logs/cron.log 2>&1
```

- 03:00 为主任务；03:40 / 04:40 为**补跑**：带 `--retry-if-needed`，仅当 `status.json` 的
  `last_ok_time` 不是今天才真正执行，今天已成功则输出 `SKIP already-ok-today` 直接返回 0；
  两种 SKIP（`already-ok-today` / `already-running`）都会在 `history.jsonl` 留 `skip` 记录，
  只看 status.json 不会误以为补跑没触发。
- 单次运行内部还会对「拉基线 / 抓官方列表 / 推送」各做最多 3 次退避重试（默认 30/60/120 秒 + 随机抖动，
  环境变量 `IPTV_RETRY_DELAYS` 可覆盖）；`FAIL_AUTH`/`FAIL_CONFIG` 认证配置类错误不重试并立即标记
  `error_class=auth/config`；推送失败按 HTTP 码分类——401/403 记 `error_class=auth` 且不重试，
  其余记 `error_class=push` 可重试。
- 修改后执行 `/etc/init.d/cron restart`（或 `reload`），确认 `ps | grep crond` 存在。
- 使用绝对路径：cron 默认 `PATH` 很短；`run-daily.py` 内部已补 `PATH=/usr/sbin:/usr/bin:/sbin:/bin:…`，
  但 `python3` 本身仍建议绝对路径。
- 日志同时写三处：脚本直接写 `logs/iptv.log`（>256KB 截尾）；stdout 被 cron 重定向到 `logs/cron.log`
  （>256KB 截尾）；每条日志还经 `logger -t iptv` 进 OpenWrt 的 logd（`logread -e iptv` 可查——OpenWrt
  日志由 logd 记录，syslogd 不必运行）。排查时任选其一。
- 与固件/其它任务冲突：避免与自己设的“定时重启/升级”同一分钟；不要在 03:00 安排重启类任务。

## 2. 日志与状态文件

| 文件 | 内容 | 维护 |
|---|---|---|
| `logs/iptv.log` | 每阶段一行摘要（`START`/`BASELINE`/`FETCH`/`PARSE`/`BUILD`/`GUARD`/`PUSH`/`DONE`/`FAIL`） | 超过 256 KB 自动只保留最近 500 行 |
| `logs/cron.log` | 每日 cron 执行时 stdout 的追加输出（与 iptv.log 内容相同） | 手动按需清理；增长很慢（约每天十几行） |
| `state/status.json` | 最近一次运行结果摘要（失败时保留 `last_ok_time`） | 原子替换写入 |
| `state/history.jsonl` | 每次运行一行摘要（时间/成败/阶段/耗时/更新文件），便于看趋势 | 追加写；超 256 KB 截取最近 200 行 |

`status.json` 成功示例：

```json
{
 "ok": true,
 "time": "1970-01-01 03:00:02",
 "last_ok_time": "1970-01-01 03:00:02",
 "last_attempt_time": "1970-01-01 03:00:02",
 "duration_ms": 0,
 "baseline_source": "remote",
 "updated": [],
 "channels": 0,
 "addrs": 0,
 "groups": 0,
 "sha256": {"dx.txt": "…", "dx.m3u": "…", "fcc.m3u": "…"},
 "next_retry": "",
 "error_class": ""
}
```

失败示例（数值为占位示意）：

```json
{
 "ok": false,
 "time": "1970-01-01 03:00:01",
 "last_ok_time": "1970-01-01 03:00:00",
 "last_attempt_time": "1970-01-01 03:00:01",
 "duration_ms": 0,
 "stage": "fetch",
 "error": "StageError: FETCH rc=1 … FAIL_AUTH rc=0 size=0000",
 "error_class": "auth",
 "updated": [],
 "next_retry": "1970-01-01 03:40"
}
```

判断规则：`ok=true` 且 `updated=[]` 表示无变化；`updated=["dx.m3u","fcc.m3u","dx.txt"]` 表示已推送（按此顺序逐个 PUT
并回读校验）；`ok=false` 看 `stage`、`error_class`（`auth`/`config`/`fetch`/`guard`/`push` 等；规则漏配
`fcc_m3u_addr_template` 会在 config 阶段提前失败）与 `next_retry`；
`last_ok_time` 始终保留最近一次成功时间，可用于判断是否已超过 24 小时未成功。

## 3. 日志格式约定

- 每行：`YYYY-MM-DD HH:MM:SS <TAG> ...`（本地时间）
- `RETRY <阶段> attempt=n/m wait=Ns err=...` 表示阶段重试；`FAIL stage=... class=<error_class> ...` 表示失败
- `FETCH` 行只输出状态标记：`AUTH_OK=1`、`SIZE=<字节>`、`CHANNELCOUNT=<数字>`、`FETCH_OK=1`；失败为
  `FAIL_AUTH` / `FAIL_LIST` / `FAIL_RULE`
- `BUILD` 行输出规则摘要与 `CHANNELS=... ADDRS=... GROUPS=...`
- `GUARD` 行输出基线与新结果的统计对象
- 永不输出：令牌、Cookie、认证参数、页面正文、完整 URL 带令牌部分

## 4. 系统日志（logread）的局限

- 系统日志是内存环形缓冲，容量有限，新日志覆盖旧日志；重启后清空。
- **高频噪声**会极大缩短可回溯时间：
  - 组播转发告警 `igmpproxy: MRT_DEL_MFC; Errno(2)` 常成批出现（换台/离开组播时），可占系统日志
    绝大部分行
  - BusyBox crond 会为**每次任务启动**写一行（cron 设施的 err 级别），若存在每分钟任务，每分钟 1 行
  - 另见 `docs/06-lessons-and-pitfalls.md`
- 结论：**不要依赖 logread 排查前一天的定时任务**，以 `logs/iptv.log`、`state/status.json`、
  `last/` 文件 mtime 为准。如需系统级证据，可另配持久日志（写入闪存前注意擦写寿命与空间）或降低噪声。

## 5. 验证 cron 是否真实触发（一次性探针）

不想到点干等时，可以临时加一个下一分钟执行的一次性条目，验证后立刻还原：

```sh
cp /etc/crontabs/root /tmp/crontab.bak
# 选下一分钟的 m h，追加一行，例如：
#   <m> <h> * * * /bin/date +%s >> /tmp/cron_probe.out; /usr/bin/python3 /etc/iptv/bin/run-daily.py >> /etc/iptv/logs/cron.log 2>&1; echo rc=$? >> /tmp/cron_probe.out
/etc/init.d/cron restart
# 等待 /tmp/cron_probe.out 出现 rc=0，且 cron.log 有新输出
cp /tmp/crontab.bak /etc/crontabs/root && /etc/init.d/cron restart
rm -f /tmp/crontab.bak /tmp/cron_probe.out
```

验证完检查：crontab 与备份一致、无临时文件/规则残留。生产环境应以 `logs/` 与 `status.json` 时间为准。

## 6. 异常与告警（轻量做法）

- 本仓库不内置外部推送告警；最直接的“告警”是 `status.json` 的 `ok=false` 与 `logs/iptv.log` 的 `FAIL`
- 可选扩展（自行评估开销）：失败时将 `status.json` 附带说明提交到另一个私有仓库/分支、或接 Webhook；
  任何扩展都不得把令牌/认证参数写进日志或仓库
- 观察指标：`last_ok_time` 是否超过 24 小时未更新、`error_class` 分布（`auth`/`config` 需人工处理，
  `fetch`/`push` 多为网络问题）、`baseline_source=last` 持续出现、`updated` 长期为空但官方应有变化、
  日志中 `FAIL_AUTH` 或 `RETRY` 频繁出现、`state/history.jsonl` 的成功率趋势
