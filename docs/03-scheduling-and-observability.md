# 03 · 定时任务与可观测性

## 1. crond 配置

OpenWrt 使用 procd 管理 BusyBox crond，读 `/etc/crontabs/root`。推荐条目：

```cron
0 3 * * * /usr/bin/python3 /etc/iptv/bin/run-daily.py >> /etc/iptv/logs/cron.log 2>&1
```

- 修改后执行 `/etc/init.d/cron restart`（或 `reload`），确认 `ps | grep crond` 存在。
- 使用绝对路径：cron 默认 `PATH` 很短；`run-daily.py` 内部已补 `PATH=/usr/sbin:/usr/bin:/sbin:/bin:…`，
  但 `python3` 本身仍建议绝对路径。
- 日志同时写两处：脚本直接写 `logs/iptv.log`；stdout 被 cron 重定向到 `logs/cron.log`。排查时看任一份即可。
- 与固件/其它任务冲突：避免与自己设的“定时重启/升级”同一分钟；不要在 03:00 安排重启类任务。

## 2. 日志与状态文件

| 文件 | 内容 | 维护 |
|---|---|---|
| `logs/iptv.log` | 每阶段一行摘要（`START`/`BASELINE`/`FETCH`/`PARSE`/`BUILD`/`GUARD`/`PUSH`/`DONE`/`FAIL`） | 超过 256 KB 自动只保留最近 500 行 |
| `logs/cron.log` | 每日 cron 执行时 stdout 的追加输出（与 iptv.log 内容相同） | 手动按需清理；增长很慢（约每天十几行） |
| `state/status.json` | 最近一次运行结果摘要 | 原子替换写入 |

`status.json` 成功示例：

```json
{
 "ok": true,
 "time": "1970-01-01 03:00:02",
 "baseline_source": "remote",
 "updated": [],
 "channels": 0,
 "addrs": 0,
 "groups": 0
}
```

失败示例（数值为占位示意）：

```json
{
 "ok": false,
 "time": "1970-01-01 03:00:01",
 "stage": "fetch",
 "error": "RuntimeError: fetch failed rc=1 FAIL_AUTH rc=0 size=0000",
 "updated": []
}
```

判断规则：`ok=true` 且 `updated=[]` 表示无变化；`updated=["dx.txt","dx.m3u"]` 表示已推送；`ok=false` 看
`stage` 与 `error`。

## 3. 日志格式约定

- 每行：`YYYY-MM-DD HH:MM:SS <TAG> ...`（本地时间）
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
- 观察指标：连续失败次数、`baseline_source=last` 持续出现、`updated` 长期为空但官方应有变化、
  日志中 `FAIL_AUTH` 出现
