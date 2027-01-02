# 05 · 认证重放与远端同步

## 1. 两级认证重放（`fetch-channels.py`）

用途：在路由器本机模拟一次终端认证，换取可拉取官方频道列表页面的会话。核心是**同一 cookie 会话**：

1. 读取 `stb-auth-params.json`：`epg.node`、`tempKey`、`form`（`UserID`、`Authenticator`、`STBID`、
   `STBType`、`STBVersion`、`SoftwareVersion`、`areaId` 等）
2. 临时策略路由：`ip rule add to <node_host> lookup <itv_table> priority <rule_prio>`
3. `wget` 带 `--save-cookies --keep-session-cookies` POST 到第一级认证页（表单由 `form` 重建，
   `UserID` 双重 URL 编码、`mac` 单次 URL 编码）
4. 校验响应含成功标记并提取新的 `UserToken`；失败输出 `FAIL_AUTH`（退出码 1）
5. 同一个 cookie jar POST 第二级请求页（`UserToken` + `tempKey` + 短 STBID + `UserID` + 语言等），
   保存响应页面（大小须超过下限且含频道计数标记），否则 `FAIL_LIST`（退出码 3）
6. `finally`：删除临时策略路由、删除 cookie 与认证响应页；失败时删除输出页

关键点：

- **不带 cookie 会话直接请求会返回登录页**（页面含特定登录标记），所以必须复用同一 cookie jar
- `itv_table`/`rule_prio` 必须让流量走 iTV 接口；规则冲突或缺失时认证页都到不了
- 参数是会话级/有有效期的；失败时要重新从终端侧抓包获取（PC 工具见 `openwrt-iptv-pc-tools`），
  更新 `config/stb-auth-params.json`（600 权限），**不要**把真实参数写入仓库
- 节点地址可能随平台调度漂移：`epg.node` 为可配置字段，发现连接超时/拒绝时先与抓包记录核对；
  若换新节点，**同时确认策略路由的目标主机名/地址已更新**（脚本按 `epg.node` 主机部分加规则）
- 设计上仅做“读”：只请求认证页与频道列表页，不访问节目单等其它接口

## 2. 远端内容同步（`run-daily.py`）

默认使用代码托管平台（Gitee）API v5 的内容接口，避免在路由器安装 git：

| 操作 | 请求 | 说明 |
|---|---|---|
| 读基线 | `GET {API_BASE}/repos/{repo}/contents/{path}?ref={branch}` | 响应 JSON 的 `content` 为 base64、`sha` 为当前文件 sha；公开仓库可匿名读 |
| 写更新 | `PUT {API_BASE}/repos/{repo}/contents/{path}` | JSON：`access_token`、`content`(base64)、`sha`(旧快照)、`message`、`branch` |

- `API_BASE` 默认 `https://gitee.com/api/v5`，可用环境变量 `GITEE_API_BASE` 覆盖（兼容镜像/代理时）
- **令牌**：放在 `config/gitee.token`（单行、600 权限）；建议最小权限——仅目标仓库的内容写权限，
  不要使用账号全权限令牌；必要时定期轮换
- **防覆盖**：推送前重新 GET 取最新 `sha` 并与本地基线比较，若远端内容已与目标内容一致则跳过；
  仅在内容不同才 PUT，且只提交有变化的文件
- **无变化不提交**：`changed` 为空时日志 `PUSH no-change`，不产生任何远端变更
- **令牌安全**：令牌只经临时 payload 文件传给 curl（不进入 argv/日志），用完删除；异常消息中如出现
  令牌字符串会被替换为 `***`；不要把令牌写到命令行、crontab 或脚本里
- **API 响应校验**：PUT 返回 HTTP 200/201 且响应体为文件对象（含 `sha`/`content`）才算成功；否则失败

## 3. 基线回退与首次运行

- 每轮先读远端 `dx.txt`、`dx.m3u`；任一读取失败，尝试用 `last/` 中同名缓存代替（`baseline_source=last`）；
  两者都没有则失败
- 首次部署时 `last/` 为空，要求远端已存在可读的 `dx.txt` 与 `dx.m3u`（仓库初始文件），否则先手工建好
- 推送只按内容差异触发；仓库默认分支、文件路径与 `settings.json` 一致即可

## 4. 清洗规则与远端文件的关系

- 清洗规则全部在本地 `config/playlist-rules.json`（结构见模板与 `openwrt-iptv-pc-tools` 文档）
- 远端 `dx.txt` / `dx.m3u` 是“基线 + 产物”：保留本地独有频道与顺序，仅增量更新官方出现的新变化
- `settings.json` 中安全闸字段用于防止异常输出覆盖远端（见 `docs/00-router-ops.md` §6.2）

## 5. 推送失败的处理

- 远端不可达/鉴权失败：`FAIL stage=push`，`status.json` 记录 `error`，`last/` 不更新；可稍后重跑
- 若失败发生在多个文件之间（例如 dx.m3u 已推送、fcc.m3u 失败）：日志会显示已成功的文件；重跑时
  `baseline` 会读到新文件，仅补推剩余差异，不会重复提交无变化文件
