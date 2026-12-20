# 示例：从零部署到一次完整定时运行

> 所有 `<...>` 与示例地址/名称均为占位符，按实际环境替换。命令中的 `/etc/iptv` 为默认运行目录，
> 也可用 `IPTV_BASE` 指向其它路径。

## 1. 获取仓库并准备依赖

把仓库放到任意工作机（或直接拷到路由器），然后在**路由器**上执行依赖安装。若脚本先在 PC 侧编辑，
再通过 scp 上传到路由器（路径与账号自定，不写入仓库）：

```sh
# 在路由器上（已把仓库内容放到 /tmp/router-ops）
sh /tmp/router-ops/router-scripts/install/bootstrap-packages.sh
```

看到 `DONE` 且 python 模块校验通过即可。

## 2. 生成私有配置

```sh
mkdir -p /tmp/router-ops/config
cp /tmp/router-ops/config/settings.example.json       /tmp/router-ops/config/settings.json
cp /tmp/router-ops/config/stb-auth-params.example.json /tmp/router-ops/config/stb-auth-params.json
cp /tmp/router-ops/config/playlist-rules.example.json  /tmp/router-ops/config/playlist-rules.json
```

逐个填写：

- `settings.json`：`repo` 改成 `OWNER/REPO` 的真实值，核对 `branch`、`itv_table`、`rule_prio`（与路由器现有
  策略路由不冲突）、安全闸阈值
- `stb-auth-params.json`：填入你在授权终端上抓包得到的真实参数（`epg.node`、`form.*`、`tempKey`）
- `playlist-rules.json`：填入真实清洗规则（字段说明见 `openwrt-iptv-pc-tools` 文档或模板注释）
- 令牌：`printf '%s' '<TOKEN>' > config/gitee.token`（仅目标仓库内容写权限）

## 3. 部署布局

```sh
BASE=/etc/iptv
mkdir -p "$BASE"/{bin,scripts,config,last,state,logs}
cp /tmp/router-ops/router-scripts/router/run-daily.py /tmp/router-ops/router-scripts/router/fetch-channels.py "$BASE/bin/"
cp /tmp/router-ops/router-scripts/playlist/parse-channel-list.py /tmp/router-ops/router-scripts/playlist/build-playlist.py "$BASE/scripts/"
cp /tmp/router-ops/config/{settings.json,stb-auth-params.json,playlist-rules.json,gitee.token} "$BASE/config/"
chmod 755 "$BASE/bin/"*.py "$BASE/scripts/"*.py
chmod 700 "$BASE/config" && chmod 600 "$BASE/config/"*
```

## 4. 首次手动运行

```sh
python3 /etc/iptv/bin/run-daily.py; echo "rc=$?"
cat /etc/iptv/state/status.json
tail -20 /etc/iptv/logs/iptv.log
```

期望日志片段（数值为占位示意）：

```text
1970-01-01 03:00:00 START
1970-01-01 03:00:01 BASELINE source=remote txt=NNN m3u=NNN
1970-01-01 03:00:02 FETCH rc=0 AUTH_OK=1 | SIZE=NNN | CHANNELCOUNT=NNN | FETCH_OK=1
1970-01-01 03:00:02 PARSE rc=0 total=NNN main=NNN pip=NNN multicast=NNN timeshift_main=NNN | ...
1970-01-01 03:00:02 BUILD rc=0 ... CHANNELS=NNN ADDRS=NNN GROUPS=NNN | TXT_OK ... | M3U_OK ... | DONE
1970-01-01 03:00:02 GUARD base={...} new={...}
1970-01-01 03:00:02 PUSH no-change
1970-01-01 03:00:02 DONE updated=none channels=NNN addrs=NNN
```

- `PUSH no-change`：正常（输入未变）；有变化时应看到 `PUSH dx.txt OK sha_old=...` 等
- 失败：`FAIL stage=<名称> ...`，`status.json` 的 `"ok": false`，此时远端与 `last/` 均未改变

## 5. 启用定时与升级保留

```sh
# 追加 cron（先确认尚无同名任务）
grep -q 'run-daily.py' /etc/crontabs/root || \
  echo '0 3 * * * /usr/bin/python3 /etc/iptv/bin/run-daily.py >> /etc/iptv/logs/cron.log 2>&1' >> /etc/crontabs/root
/etc/init.d/cron restart

# 升级保留
grep -q '^/etc/iptv/' /etc/sysupgrade.conf || printf '/etc/iptv/\n/etc/crontabs/root\n' >> /etc/sysupgrade.conf
```

## 6. 安全试跑（可选）

复制一份运行目录到 `/tmp`，用环境变量指向副本验证（不碰生产、不改远端）：

```sh
rm -rf /tmp/router-ops-test && mkdir -p /tmp/router-ops-test
cp -a /etc/iptv/. /tmp/router-ops-test/
rm -rf /tmp/router-ops-test/last /tmp/router-ops-test/state /tmp/router-ops-test/logs
IPTV_BASE=/tmp/router-ops-test IPTV_WORK=/tmp/router-ops-run python3 /tmp/router-ops-test/bin/run-daily.py
# 结束后确认 /tmp/router-ops-test 与 /tmp/router-ops-run 已清理（按需手动删除副本）
```

## 7. 次日检查清单

1. `cat /etc/iptv/state/status.json`：`ok=true`，时间对应当天触发时刻
2. `tail -20 /etc/iptv/logs/iptv.log`：一条完整 START→DONE
3. 远端仓库：有变化时应有自动提交；无变化则无新提交（正常）
4. 路由器：`ip rule | grep <rule_prio>` 为空、`/tmp/iptv_run*` 不存在、iTV 接口地址与组播仍正常
