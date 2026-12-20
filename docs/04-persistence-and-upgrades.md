# 04 · 数据持久化、备份与固件升级

## 1. 目录归属

| 路径 | 介质 | 重启后 | 固件升级后 | 说明 |
|---|---|---|---|---|
| `/etc/iptv/`（`IPTV_BASE`） | overlay（闪存） | 保留 | 需写入 `sysupgrade.conf` 才保留 | 脚本、配置、last、state、logs |
| `/etc/crontabs/root` | overlay | 保留 | 需写入 `sysupgrade.conf` 才保留 | 定时条目 |
| `/tmp/...`（`IPTV_WORK`） | tmpfs（内存） | **丢失** | 丢失 | 仅运行期临时目录，结束即删 |
| 已安装软件包（`python3-light` 等） | overlay | 保留 | **通常丢失，需重装** | 升级后重跑 `bootstrap-packages.sh` |

`/etc/sysupgrade.conf` 追加（每行一个路径）：

```text
/etc/iptv/
/etc/crontabs/root
```

## 2. 权限

```sh
chmod 700 /etc/iptv/config
chmod 600 /etc/iptv/config/*
chmod 755 /etc/iptv/bin/*.py /etc/iptv/scripts/*.py
```

- `config/` 内含令牌、认证参数、清洗规则等，不应对其他用户可读。
- `last/`、`state/`、`logs/` 只含派生数据，权限保持 `644/755` 即可。
- 不要把 `/etc/iptv` 放到 Web 目录、共享目录或版本库工作区。

## 3. 备份与恢复

路由器端（示例，目标为外部存储或通过 scp 拉走）：

```sh
tar -czf /tmp/iptv-config-$(date +%Y%m%d).tar.gz -C /etc iptv crontabs/root
```

- 备份包**含敏感凭据**，只放在受控位置，不要提交到任何仓库或公共网盘。
- 恢复：解包到 `/` 后检查权限，`/etc/init.d/cron restart`，再跑一次手动 `run-daily.py` 验证。
- `run-daily.py` 自身失败不会破坏 `last/`；即使 `last/` 损坏，只要远端可达，基线仍从远端读取。

## 4. 固件升级 / 迁移到另一台路由器

升级（sysupgrade）后按顺序：

1. 确认 `/etc/iptv/` 仍存在（若未保留，从备份解包）
2. 重新执行 `sh router-scripts/install/bootstrap-packages.sh`（补装 Python 等依赖并自检）
3. 检查 `/etc/crontabs/root` 含任务行；`/etc/init.d/cron restart`；`ps | grep crond`
4. 手动跑一次 `python3 /etc/iptv/bin/run-daily.py`，看 `status.json`
5. 确认网络前提恢复：iTV 接口有地址、igmpproxy/回看规则正常（属 `openwrt-iptv-playbook` 范畴）

迁移到另一台已搭好网络前提的路由器：

1. 新机执行 `bootstrap-packages.sh`
2. 拷入 `bin/`、`scripts/`、`config/`（可整体拷贝 `/etc/iptv`，但**不要拷 `last/`、`state/`、`logs/`**）
3. 按新机环境修改 `config/settings.json`（`repo/branch`、`itv_table`、`rule_prio`）以及必要时
   `config/stb-auth-params.json` 的 `epg.node`
4. 写入 crontab 与 `sysupgrade.conf`
5. 首次在隔离副本或直接手动运行验证（建议先隔离副本，见 `AGENTS.md` §6）

## 5. 回滚

- 任务异常不改远端、不覆盖 `last/`，天然可回滚到上一版
- 若需停止自动更新：注释/删除 crontab 行并 `/etc/init.d/cron restart`
- 若需回退配置：恢复备份的 `/etc/iptv/config` 目录，再手动运行确认

## 6. 时间与证书

- 定时依赖系统时间正确：确认 NTP 启用（`uci show system | grep ntp` 或 `/etc/init.d/sysntpd status`）
- HTTPS 访问依赖 `ca-bundle` 与系统时间；证书校验失败常伴随时间错误，先看 `date`
