# 02 · 每日任务流程

## 1. 总览

```text
crond (run-daily.py)
  │
  ├─ 0. 抢锁（mkdir 原子） + 清理旧工作目录 + 日志轮转
  ├─ 1. 取基线：内容 API GET dx.txt / dx.m3u（必选）+ fcc.m3u（可选）→ 失败回退 last/ 缓存
  ├─ 2. 抓取：fetch-channels.py（临时 ip rule；实测重放认证；拉列表页；删规则）
  ├─ 3. 解析：parse-channel-list.py  →  脱敏后的 channels.json
  ├─ 4. 清洗：build-playlist.py --baseline-dir → 新 dx.txt / dx.m3u / fcc.m3u
  ├─ 5. 安全闸：数量/结构校验（失败即中止，不写远端）
  ├─ 6. 推送：仅内容变化的文件 → 内容 API PUT（带当前 sha）
  └─ 7. 落盘：last/ 缓存 + state/status.json + logs/iptv.log
```

任何阶段异常 → 写 `FAIL stage=<阶段>` 日志、`status.json` 为 `ok=false`、**不改远端**、`last/` 保持上一版；
最后 `finally` 清理临时工作目录与锁。

## 2. 阶段与失败语义

| 阶段 (`stage`) | 行为 | 失败时表现 |
|---|---|---|
| `baseline` | GET 远端必选文件 `dx.txt`/`dx.m3u` + 可选 `fcc.m3u`（远端缺失按新文件处理，不回退 last）；必选文件任一失败回退 `last/<同名文件>`，并标 `baseline_source=last` | 远端与本地缓存都缺 → `FAIL stage=baseline` |
| `fetch` | 调 `fetch-channels.py`：加临时规则 → wget cookie 会话两级重放 → 保存列表页 → 删规则 | 认证失败 `FAIL_AUTH`（退出码 1）或列表失败（3）都会使主流程 `FAIL stage=fetch` |
| `parse` | 解析列表页为 `channels.json`（脱敏）等 | `FAIL stage=parse` |
| `build` | 按规则清洗 + 基线增量合并，写出 `dx.txt`、`dx.m3u`（配置 `fcc_m3u_addr_template` 时同构生成 `fcc.m3u`） | `FAIL stage=build` |
| `guard` | 地址/频道数不得少于基线、不得暴增、结构下限校验 | `FAIL stage=guard` |
| `push` | 仅变化文件；PUT 前重取远端 sha 并比较，若远端已是新内容则跳过 | `FAIL stage=push`（此前已成功的文件可能已提交，重跑会补齐其余） |
| `save` | 写 `last/`（临时文件 + rename）与 `status.json` | 失败通常只在磁盘满等环境问题 |

`baseline_source` 用于区分本次基线来自 `remote` 还是 `last`：若长期为 `last`，说明远端读取持续异常。

## 3. 方案 B（基线增量）到底怎么做

输入：抓取表（官方）与基线（远端/`last/` 中的当前成品）。

1. 抓取表经 `playlist-rules.json` 清洗：跳过画中画/无组播；`address_names` 按地址钉名；`rename` 改名；
   `merge_4k` 合并；同组同名合并；`extra_backup` 备用源插第 2 位；`drop_*`/`group_*` 过滤排序
2. 与基线逐频道合并：
   - 基线有、抓取表也有的频道：**基线地址与顺序全部保留**；仅补充抓取表新出现的地址
     （`extra_backup` 对应地址插第 2 位，其余追加到末尾）
   - 基线有、抓取表没有的频道：**原样保留**（本地台、第三方源等）
   - 抓取表有、基线没有的新官方频道：追加到对应分组（组名经 `baseline_group_map` 映射）
3. 写出 `dx.txt`（LF，`分组,#genre#` + `名称,地址`）并以它为准重建 `dx.m3u`（LF）：
   每个基线地址沿用原有 `catchup-source` 与 `tvg-name`；新地址回退到同频道已有回看源或 `replay_*` 规则；
   配置 `fcc_m3u_addr_template` 时以同一份行列表渲染 `fcc.m3u`（仅地址行换成 rtp2httpd+FCC 单播，
   与 dx.m3u 除地址行外逐行一致）
4. 安全闸通过后，如果新内容与基线字节相同 → `PUSH no-change`；否则按 dx.m3u → fcc.m3u → dx.txt 顺序逐文件 PUT

因此“无变化”是正常且最常见的成功结果，不产生提交。

## 4. 锁与并发

- 锁路径：`$IPTV_BASE/.run.lock`（`mkdir` 原子创建）
- 已存在且 mtime 小于 2 小时 → 输出 `SKIP already-running`，退出码 0，不写 status
- 已存在且超过 2 小时 → 视为残留，删除后重建
- 退出（成功或失败）都会在 `finally` 删除锁与工作目录

## 5. 退出码与快速判断

| 退出码 | 含义 |
|---|---|
| 0 | 成功（包括 `PUSH no-change`、`SKIP already-running`） |
| 1 | 失败：看 `logs/iptv.log` 的 `FAIL stage=...` 与 `state/status.json` 的 `stage`/`error` |

排查顺序：`status.json` → `iptv.log` 最后 20 行 → 对应阶段的手动复现（在隔离副本中进行，见 `AGENTS.md` §6）。

## 6. 屏蔽规则对基线的兜底（reapply_drops）

清洗规则 `playlist-rules.json` 的 `drop_names` / `drop_groups` 在合并基线**之前**对抓取表生效一次；
基线合并（方案 B）会把"抓取表没有但基线里有"的频道按 kept_only 原样保留——若被屏蔽频道曾进过一次
基线，屏蔽会失效。因此合并后 `build-playlist.py` 会再兜一遍（`reapply_drops`），保证屏蔽语义对基线
频道同样成立：

- 日志 `drop-after-merge: channels=N addrs=M group_channels=K names=...` 列出被兜底删除的数量与名单
  （前 10 个），`baseline-kept-only: ...` 列出全部基线续命频道（审计用）；
- stdout 输出 `DROPPED_AFTER_MERGE channels=N addrs=M`，`run-daily.py` 的守卫据此把基线计数扣掉
  这部分再比较——否则基线一旦含被屏蔽频道（如购物台），正确的屏蔽会被误判为 `output shrank`
  而连续失败不推送（R5-P1-1）。
