# 07 · 安全与脱敏合规

## 1. 敏感资产清单

| 资产 | 位置（仅本地/路由器） | 泄露影响 |
|---|---|---|
| 远端访问令牌 | `config/gitee.token` | 可被用来改目标仓库内容 |
| 认证重放参数（`Authenticator`、`tempKey`、`userToken`、`STBID`、`UserID`、MAC 等） | `config/stb-auth-params.json` | 可被用于冒充终端认证、拉取列表 |
| 清洗规则（真实频道名、组播地址、回看 URL、频道映射） | `config/playlist-rules.json` | 暴露内网业务数据与可播放地址 |
| 运行产物 | `last/`、`state/`、`logs/`、临时 HTML | 含业务数据或会话痕迹 |
| 抓包、Cookie、认证页 | 临时目录（使用后即删） | 会话/身份信息 |

以上内容**一律不入库、不贴到公共渠道**。仓库只保存脚本与全占位符模板。

## 2. 路由器端防护

- `config/` 目录 `chmod 700`，其中文件 `chmod 600`（root 独占）
- 令牌使用最小权限：只授予目标数据仓库的内容写权限，不授予账号级全权限；定期轮换，怀疑泄露立即吊销
- 令牌不写进 crontab、脚本、命令行参数、环境变量（避免 `ps` 可见）；仅由脚本读取文件并经临时文件传给 curl
- 脚本异常文本替换令牌为 `***`；日志只打印状态标记与计数
- 防火墙保持 WAN 入站默认拒绝，不暴露 Web/API 端口
- 备份包含敏感数据，存放于受控介质；不要放到共享目录或公共云盘
- 测试用副本同样含真实配置时，测完立即删除（`/tmp` 重启会清空，但不要主动留长时间）

## 3. 仓库端红线

`.gitignore` 已覆盖：

- `config/settings.json`、`config/gitee.token`、`config/stb-auth-params.json`、`config/playlist-rules.json`
- `secrets/`、`*.local*`
- `/last/`、`/state/`、`/logs/`、`bin/`（若以仓库目录直接运行）
- `*.log`、`*.html`、`*.pcap*`

禁止用 `git add -f` 绕过；禁止在示例、文档、注释、提交信息里写真实值。占位符必须使用文档保留地址
（`192.0.2.0/24`、`198.51.100.0/24`、`203.0.113.0/24`）、`239.0.0.x`、`AA:BB:CC:DD:EE:FF`、`OWNER/REPO`、
`<YOUR_...>` 等。

## 4. 提交前检查命令

```sh
# 查看待提交与已跟踪文件，确认没有私有文件
git status --short
git ls-files | grep -Ei 'settings\.json$|gitee\.token|stb-auth-params\.json$|playlist-rules\.json$|/last/|/state/|/logs/|\.pcap' && echo '!!! 私有文件被跟踪' || echo OK

# 在已跟踪文件中扫描真实值特征（按实际环境补充：真实网段/MAC/域名/账号）
git grep -nE '([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}|@ITV|10\.[0-9]+\.|192\.168\.|C:/|Users/|/home/|@(gitee|github)\.com' || echo 'no obvious secrets'
```

若发现真实值已进入 git 历史：立即停止推送，使用 `git filter-repo` 或重建仓库清除历史，并轮换已泄露的
令牌/认证参数。

## 5. 合规提醒

- 本工具仅用于**你本人有权管理的网络与账号**；重放认证与抓取数据可能受运营商服务条款或当地法律约束，
  请自行确认授权范围
- 派生数据（频道列表、回看地址）可能被视为运营商业务数据：选择公开仓库前先评估是否应使用**私有仓库**
- 如面向公众发布本仓库，保持全部模板占位符与文档脱敏；不要附带任何抓包、截图或真实日志片段
