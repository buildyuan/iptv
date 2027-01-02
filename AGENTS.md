# AGENTS.md — 协作约定（buildyuan/iptv）

面向在本仓库工作的 AI 助手与人工协作者。本仓库是**公开仓库**：根目录是面向订阅用户的 IPTV 频道列表数据，
`router-scripts/`、`config/`、`docs/`、`examples/` 是路由器端自动更新任务的脚本与说明。**动手前先读本文件与
`docs/00-router-ops.md`**；红线规则（脱敏、参数化、验证）优先于一切。

## 1. 仓库定位与边界

- **数据文件（根目录）**：`dx.txt`、`dx.m3u`、`fcc.m3u` 为订阅产物，由 `router-scripts/router/run-daily.py` 每日从官方表
  增量清洗后自动推送（有变化才提交；`fcc.m3u` 为 rtp2httpd+FCC 单播版，与 `dx.m3u` 除地址行外逐行一致）；
  `telecom.m3u` 为历史地址归档（汇总所有出现过的**内网**地址、按地址去重、名称取最新，由维护者本地归档脚本
  从仓库 git 历史与当前成品重新生成，脚本不入库，生成口径见 `docs/00-router-ops.md` §7）。订阅地址依赖
  `raw/main/dx.txt`、`raw/main/dx.m3u`、`raw/main/fcc.m3u`
  路径与文件名。根 `README.md` 是订阅者说明（保留原有内容，仅可追加/维护「路由器端自动更新（维护）」小节）。
- **运维脚本**：`router-scripts/{router,playlist,install}/` 在路由器 `/etc/iptv` 布局下运行，负责抓取认证重放、
  解析清洗、基线增量、安全闸、同步远端、状态与日志。
- **不属于本仓库**：路由器 IPTV 网络隔离/组播/回看配置（见 `openwrt-iptv-playbook`）；PC 侧抓包、差异核对工具链
  （见 `openwrt-iptv-pc-tools`）。不要把网络配置脚本、pcap 解析逻辑搬进来。
- **运行环境约束**：低配 OpenWrt（无 swap、overlay 紧张、固件升级后软件包丢失），改动优先轻量、幂等、失败保持现状。

### 1.1 数据文件专门规则（不可违反）

1. **不要手工编辑/格式化** `dx.txt`、`dx.m3u`、`fcc.m3u`；列表变更只能通过清洗规则 + `router-scripts/playlist/build-playlist.py`
   或路由器端定时任务产生。不要改文件名、移出根目录或更改订阅 URL 路径。
2. `.gitattributes` 以 `* text=auto eol=lf` 统一所有文本文件为 LF；**禁止**恢复 `-text` 或任何会让仓库/工作区产出 CRLF 的规则。
   `dx.txt`、`dx.m3u`、`fcc.m3u`、`telecom.m3u` 与脚本/文档一样均存 LF。
3. 自动推送只允许写 `dx.txt`、`dx.m3u` 与 `fcc.m3u` 三个固定远端路径（推送顺序固定 dx.m3u → fcc.m3u → dx.txt）；
   **不得**把推送路径/文件列表改为可配置后覆盖
   代码目录（本仓库与代码同仓，令牌可写整个仓库）。
4. `telecom.m3u` 为历史地址归档，只能由归档脚本从仓库 git 历史重新生成，不要手工编辑或删除；
   不要覆盖根 `README.md` 的订阅说明内容（只维护新增小节）。
5. 涉及数据内容的验证优先只读检查（对比 `git diff`、哈希、份数）；测试任务必须用独立临时 `IPTV_BASE` 副本，
   不能直接在 `/etc/iptv` 或真实远端上试错。

## 2. 敏感信息红线（绝对禁止入库）

**禁止提交**以下任何真实值（示例、注释、文档、提交信息同样禁止）：

- 账号、令牌、Cookie、会话 ID、认证参数（`Authenticator`、`tempKey`、`userToken`、`EncryptToken` 等）
- 真实 MAC、STBID、序列号、UserID、运营商内部号段/节点 IP、组播地址、回看/播放 URL
- 真实频道名、分组名、频道数量、清洗规则、频道映射表（属于业务数据，仅存本地 `config/playlist-rules.json`）
- 真实主机名/用户名/本机绝对路径（`C:\Users\...`、`/home/<someone>`）、Git 账号/私有仓库地址
- 抓包文件、HTML 响应、运行产物（`last/`、`state/`、`logs/`、`channels.json`、`*.m3u` 测试输出）

**占位符规范**：

| 类型 | 占位写法 |
|---|---|
| MAC / STBID | `AA:BB:CC:DD:EE:FF`、`00000000000000000000000000000000` |
| IPv4（示例） | `192.0.2.0/24`、`198.51.100.0/24`、`203.0.113.0/24`（RFC 5737） |
| 组播地址 | `239.0.0.x:5140` |
| 账号 / 仓库 | `USER00000000@ITV`、`OWNER/REPO` |
| 令牌 / 长十六进制 | `<YOUR_API_TOKEN>`、`REPLACE-WITH-...`（须能触发占位符拒绝逻辑） |

- 私有文件由根 `.gitignore` 覆盖：`config/settings.json`、`config/gitee.token`、`config/stb-auth-params.json`、
  `config/playlist-rules.json`、`secrets/`、`*.local*`、`/last/`、`/state/`、`/logs/`、`/capture/`、`/work/`、
  日志/HTML/pcap、`__pycache__` 等。**不要用 `git add -f` 绕过**。
- 提交前必须执行 §6 扫描，命中占位符以外的真实值特征时立即停止提交并清理历史。

## 3. 文件组织规则

```text
dx.txt / dx.m3u / fcc.m3u / telecom.m3u   订阅数据（根；受保护，按 §1.1 处理）
README.md                       订阅说明（原有）；含「路由器端自动更新（维护）」入口小节
AGENTS.md                       本文件（仓库协作总则）
LICENSE                         根 LICENSE（MIT，沿用原有）
.gitignore / .gitattributes
config/                         仅 *.example.json 模板，全占位符
router-scripts/router/          主流程与抓取（run-daily.py、fetch-channels.py）
router-scripts/playlist/        列表解析与清洗构建（parse-channel-list.py、build-playlist.py）
router-scripts/install/         路由器依赖安装/自检（bootstrap-packages.sh）
docs/                           编号文档：00-router-ops.md（总览）、01–08
docs/images/                    文档插图（SVG）：network-topology.svg、script-upstream-downstream.svg
examples/                       daily-run-walkthrough.md（端到端示例，全占位符）
```

- 根文件名大写：`README.md`、`AGENTS.md`、`LICENSE`；其余目录与文件全小写，脚本 kebab-case。
- 新增脚本按职责归位（主流程/抓取 → `router-scripts/router/`；列表处理 → `router-scripts/playlist/`；
  安装检查 → `router-scripts/install/`）；不在根目录散放脚本。
- 不在仓库中保存运行时目录；路由器上的运行布局是 `/etc/iptv/{bin,scripts,config,last,state,logs}`，
  由 `docs/00-router-ops.md` §6.3 的拷贝步骤从本仓库文件组装（`bin/` 取自 `router-scripts/router/`、
  `scripts/` 取自 `router-scripts/playlist/`）。
- 文件编码 UTF-8 无 BOM；脚本/文档/JSON 与订阅数据文件均用 LF（`.gitattributes` 已声明并强制）。

### 3.1 与 openwrt-iptv-pc-tools 的上下游关系（同源文件，必须同步）

![脚本与配置模板上下游关系](docs/images/script-upstream-downstream.svg)

- **上游源码**：`openwrt-iptv-pc-tools` 仓库的 `scripts/iptv/parse-channel-list.py`、`scripts/iptv/build-playlist.py`、`config/playlist-rules.example.json`、`config/stb-auth-params.example.json`。
- **本仓副本**：`router-scripts/playlist/` 两个同名脚本与 `config/` 两个同名模板，是面向路由器独立运行的**部署副本**（路由器无 git，必须自包含，不能删除或改成引用上游）。
- **同步规则**：修改任一处必须同步另一处。两份脚本除用法示例路径（`scripts/iptv/...` ↔ `router-scripts/playlist/...`）外保持一致（路径归一后 `diff` 应为空）；两份配置模板保持字节一致。只改上游不改本仓（或反之）都视为未完成。
- **范围**：仅上列 2 个脚本 + 2 个模板同源；本仓的 `router/`、`install/` 脚本仅在本仓，`openwrt-iptv-pc-tools` 的抓包/重放/差异脚本仅在上游。
- 维护顺序：先改上游 `openwrt-iptv-pc-tools` → 同步到本仓 → 按 `docs/00-router-ops.md` §6.3 部署到路由器 `/etc/iptv`。

## 4. 脚本修改规范

### 4.1 通用红线

1. **只用标准库**：运行环境是 `python3-light` + `python3-urllib` + `python3-xml` + `python3-openssl` + `python3-idna`，禁止第三方依赖（`requests` 等）、pip、`git`。
   Shell 脚本只用 `/bin/sh` + BusyBox/基础 GNU 工具。
2. **可配置化**：主机名、IP、端口、仓库、分支、路由表/优先级、路径、阈值、频道名/地址/URL 都必须来自环境变量、
   命令行参数或本地私有 JSON，**禁止写死**。新增配置项先更新 `config/*.example.json` 或环境变量表，再同步
   `docs/00-router-ops.md`；示例只用占位符。默认值必须通用（`/etc/iptv`、`/tmp/iptv_run`）。
3. **占位符拒绝**：从私有配置读取的关键值（`repo`、token）必须能识别 `OWNER/REPO`、`YOUR_`、`REPLACE`、
   `CHANGE_ME` 并失败退出（`run-daily.py::reject_placeholder`）。
4. **cron 环境兼容**：显式补齐 `PATH=/usr/sbin:/usr/bin:/sbin:/bin:…`；外部命令用绝对路径或 `sys.executable`；
   所有外部调用必须设超时；示例 crontab 使用绝对路径。
5. **失败安全**：异常时必须写 `FAIL stage=<阶段>` 日志、写 `status.json`（`ok=false`）、不改远端、不覆盖 `last/`、
   清理锁/临时目录/临时策略规则；异常文本中令牌替换为 `***`。
6. **不打印敏感值**：只输出状态标记（`AUTH_OK=1`、`SIZE=`、`CHANNELCOUNT=`、`rc=` 等）；禁止打印表单、
   Cookie、令牌、认证参数、页面正文。
7. **幂等与清理**：临时 `ip rule` 必须在 `finally` 删除（先清理可能残留的同规则）；Cookie/认证页/临时 HTML
   必须删除；工作目录与锁 `finally` 清理；产物写临时文件后 `os.replace` 原子落盘。
8. **兼容运行环境**：不依赖 Bash 扩展（安装脚本 POSIX `sh`）；Python 3.11 语法兼容；`/tmp` 是 tmpfs，
   持久数据只在 `IPTV_BASE` 下读写。

### 4.2 脚本契约

| 脚本 | 输入 | 输出 / 副作用 | 退出码 |
|---|---|---|---|
| `router-scripts/router/run-daily.py` | `IPTV_BASE` 下 4 个私有配置、环境变量 | `last/dx.{txt,m3u}`、`last/fcc.m3u`、`state/status.json`、`state/history.jsonl`、`logs/iptv.log`，按需 PUT 远端（仅 `dx.txt`/`dx.m3u`/`fcc.m3u`；顺序 dx.m3u→fcc.m3u→dx.txt，推后回读校验） | 0 成功/跳过；1 失败 |
| `router-scripts/router/fetch-channels.py` | `--params` JSON（`epg.node`、`tempKey`、`form.*`） | `--out` 页面 HTML；临时规则、Cookie 清理 | 0；1 认证失败；2 配置/规则失败；3 列表失败 |
| `router-scripts/playlist/parse-channel-list.py` | 频道列表页面 HTML | `--out` 目录下 `channels.json`、`channels-{all,main}.m3u`、`channels-main.txt`（均脱敏） | 0；1 输入/解析失败；2 参数错误 |
| `router-scripts/playlist/build-playlist.py` | `channels.json` + `--rules` JSON +（可选）`--baseline-dir` | `--out-dir` 下 `dx.txt`、`dx.m3u`（LF）；配置 `fcc_m3u_addr_template` 时额外输出 `fcc.m3u`（LF） | 0；1 输入错误；2 规则/参数错误 |
| `router-scripts/install/bootstrap-packages.sh` | 无（root 运行） | 装包并校验；无网络配置改动 | 0；非 0 缺失 |

### 4.3 修改约束（不得随意弱化）

- **安全闸**：`guard_min_addresses` / `guard_max_add_*` 是防止写坏远端的最后屏障，保持可配置；调阈值需说明理由，
  不得放宽为「输出为空也推送」。`status.json` 字段保持向后兼容（`ok`、`time`、`stage`/`error`、`updated`、
  `channels`、`addrs`、`groups`），2026-12-22 起新增 `last_ok_time`、`last_attempt_time`、`duration_ms`、
  `sha256`、`next_retry`、`error_class`（失败时 `last_ok_time` 保留最近成功时间）；外部步骤重试最多 3 次
  （`IPTV_RETRY_DELAYS` 默认 `30,60,120` 秒 + 抖动），认证/配置错误不重试。
- **方案 B 语义**：`--baseline-dir` 必须保留基线独有频道、已有地址与顺序，只做增量补充；不要改回全量覆盖。
  `address_names` 多目标时按地址拆频道块的行为不要回退。
- **输出格式**：`dx.txt` 为 `分组,#genre#` + `名称,地址`；`dx.m3u` 以 txt 为准重建并保留基线
  `catchup-source` / `tvg-name`；`fcc.m3u` 与 `dx.m3u` 除地址行（换成 rtp2httpd+FCC 单播）外逐行一致；
  行尾 LF。改前备份样例，改后核对 txt/m3u/fcc 一致性及与远端差异。
- **认证链顺序**：同一 cookie jar 先 `ValidAuthentication` 再 `getchannellist`；规则必须请求前添加、之后删除；
  不记录 `tempKey` / `form` 内容。POST 凭据一律写 0600 临时文件用 `wget --post-file` 传入，不进命令行 argv。
- **测试入口**：`run-daily.py` / `fetch-channels.py` / `parse-channel-list.py` / `build-playlist.py` /
  `archive_m3u.py` / `common.py` 的回归测试在 PC 工作区 `epg/tests/`（62 例，不入库——依赖 iptv 仓
  路径与工作区脚本），`python -m unittest discover -s epg/tests -v` 运行；`build-playlist.py` 另有
  pc-tools 仓入库的 `tests/test_build_playlist.py`（23 例），改 build-playlist.py 后两处都要跑。
- **联网写操作**：除 `run-daily.py` 正常「有变化才 PUT」外，任何新增逻辑都不得在测试中写远端；测试只用独立
  `IPTV_BASE`/`IPTV_WORK` 副本与占位符配置。远端写入路径固定为 `dx.txt`、`dx.m3u`、`fcc.m3u`，不得参数化。
- 修改脚本必须同步更新 docstring（用法、参数、退出码、注意事项）与相关文档路径。

## 5. 私有配置

| 文件（本地，不入库） | 模板 | 权限 | 内容 |
|---|---|---|---|
| `config/settings.json` | `config/settings.example.json` | 600 | `repo`、`branch`、`itv_table`、`rule_prio`、安全闸阈值 |
| `config/gitee.token` | 无（单独创建） | 600 | 仅目标仓库写权限的最小化令牌 |
| `config/stb-auth-params.json` | `config/stb-auth-params.example.json` | 600 | 认证重放参数与节点 |
| `config/playlist-rules.json` | `config/playlist-rules.example.json` | 600 | 真实频道清洗规则（业务数据） |

部署后位于路由器 `/etc/iptv/config/`：目录 `700`、文件 `600`；不得提交、写日志或贴到公共渠道。认证参数会过期，
失效时仅替换该本地私有文件，不在代码里写兜底假值。

## 6. 验证方式（改完必须做）

```bash
# 1) 语法
python3 -m py_compile router-scripts/router/*.py router-scripts/playlist/*.py
sh -n router-scripts/install/bootstrap-packages.sh
find . -name __pycache__ -type d -exec rm -rf {} +

# 2) 忽略与属性
git check-ignore -v config/settings.json config/gitee.token config/stb-auth-params.json config/playlist-rules.json
git check-attr text eol -- dx.txt dx.m3u fcc.m3u telecom.m3u README.md AGENTS.md

# 3) 敏感值扫描（命中的只能是占位符/正则本身；出现真实值即人工复核）
git grep -nE '([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}|@ITV|10\.[0-9]+\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|C:/|/Users/|/home/|@(gitee|github)\.com' || true

# 4) 确认数据文件未被代码类提交改动（代码/文档提交前后应无差异）
git diff --exit-code -- dx.txt dx.m3u fcc.m3u telecom.m3u && echo data-unchanged
```

路由器上的验证（按影响从小到大，**必须使用独立副本**）：

1. **隔离副本端到端**：把仓库文件按部署布局拷到 `/tmp/iptv-ops-test/{bin,scripts}`（`bin` ← `router-scripts/router/`，
   `scripts` ← `router-scripts/playlist/`），复制生产 `config/`，以
   `IPTV_BASE=/tmp/iptv-ops-test IPTV_WORK=/tmp/iptv-ops-run python3 /tmp/iptv-ops-test/bin/run-daily.py` 运行；
   期望 `rc=0`、`PUSH no-change` 或预期变更；结束后确认 `/tmp/iptv-ops-*` 已清理。
2. **负向测试**（副本内）：篡改 `Authenticator` 末位 → 期望 `FETCH rc=1 FAIL_AUTH`、退出码 1、`status.ok=false`、
   `stage=fetch`、不写远端；预置新鲜 `.run.lock` → `SKIP already-running`、退出码 0；占位 `settings.repo` → 退出码 1。
3. **残留检查**：`ip rule | grep <rule_prio>` 为 0；`IPTV_WORK` 与锁目录不存在；`last/` 仅在成功时更新。
4. **cron 实测**：临时添加下一分钟的一次性 crontab 行（备份原文件），验证被 crond 真实触发并写 `cron.log`，
   随后还原 crontab、重启 cron、删除探针文件；不长期保留测试用 cron 行。
5. **生产核对**：`status.json` 为 `ok=true` 且时间吻合；日志无令牌泄露；`git status` 干净、数据文件无意外 diff。

不满足以上验证的改动不提交、不部署生产；任何远端推送前先 `git fetch` 确认无冲突并检查差异仅包含预期文件。

## 7. 文档更新要求

行为/接口/配置/布局变化必须在同一提交内同步：

- 根 `README.md`：只维护「路由器端自动更新（维护）」小节与新入口（不改写订阅说明正文）
- `docs/00-router-ops.md`（原独立仓库 README）：目录结构、脚本用途表、配置字段表、环境变量表、使用方法、FAQ
- `AGENTS.md`：红线、契约、验证方式、文件组织规则变化
- `docs/01`–`08`：对应主题；踩坑与经验追加到 `docs/06-lessons-and-pitfalls.md`（现象→原因→处理）
- `docs/08-network-topology.md` 与 `docs/images/`：光猫到路由器的网络拓扑接线图、两种接入方案对比与单线复用取舍；接线/方案变化同步更新
- `config/*.example.json`：新增/改名配置字段与占位符同步
- `examples/daily-run-walkthrough.md`：流程实质变化时同步

文档只使用通用占位符，不写本机路径、真实账号/仓库/地址/频道名或具体运营商信息；工具链引用统一用
`openwrt-iptv-pc-tools` 与 `openwrt-iptv-playbook` 的仓库名。

## 8. 提交规范

- Conventional Commits 前缀：`feat:`、`fix:`、`docs:`、`refactor:`、`chore:`；正文说明改动点、验证结果与风险。
- 自动更新提交由任务产生（`chore: auto-update dx.txt / dx.m3u / fcc.m3u (...)`），手动提交勿混入数据文件变更。
- 提交前执行 `git status --short`、`git diff --cached --stat` 与 §6 扫描；禁止提交二进制、日志、缓存与任何私有配置。
- 推送：本仓库同时镜像 Gitee（`origin`，主）与 GitHub（`github`）；代码/文档提交应同步推送两端（`git push origin main`、
  `git push github main`），先 `git pull --ff-only` 避免覆盖自动更新提交。不要强推。
- 新增可执行脚本设置可执行位（`git update-index --chmod=+x <path>`）。
