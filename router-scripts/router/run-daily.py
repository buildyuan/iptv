#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由器端每日数据任务主流程：远程基线增量更新（方案 B）。

流程：
  1. 从代码托管平台 API 拉取目标仓库的 dx.txt / dx.m3u / fcc.m3u 作为基线；失败时回退到本地 last 缓存
     （fcc.m3u 远端不存在——404 或空数组——按新文件处理不阻塞；网络/API 故障会重试，全部失败才回退 last）
  2. 调 fetch-channels.py 在路由器本机重放认证，拉取官方频道列表页面（临时策略路由，自动清理）
  3. parse-channel-list.py 解析 → channels.json（脱敏）
  4. build-playlist.py --baseline-dir 按本地规则增量清洗 → 临时目录的新 dx.txt / dx.m3u / fcc.m3u
  5. 安全闸：新地址/频道数不得少于基线、也不得异常暴增；fcc.m3u 必须与 dx.m3u 除地址行外逐行一致；
     不通过则中止且不改远程仓库
  6. 与远程基线比较，仅当内容变化时用内容 API（PUT contents）更新发生变化的文件
  7. 保存 last 缓存、state/status.json、state/history.jsonl，全程写 logs/iptv.log；
     log() 的每条日志同步经 logger 转发 syslog（OpenWrt 日志由 logd 记录，syslogd
     不必运行，logread -e iptv 即可查看）；iptv.log / cron.log 超 256KB 自动截尾轮转

2026-12-22 加固（参考 rtp2httpd 的退避重试 / 失败保留旧数据 / 可观测思路）：
  - 拉基线、抓官方列表、推送三类外部操作各有最多 3 次退避重试（默认 30/60/120 秒 + 20% 随机抖动，
    IPTV_RETRY_DELAYS 环境变量可覆盖）；认证失败（FAIL_AUTH/FAIL_CONFIG）不重试、单独标记为 auth/config
  - 抓取工具自适应：curl 优先，GET 缺失时回退 wget / uclient-fetch（PUT 仍依赖 curl 并明确报错）
  - 推送顺序固定 dx.m3u -> fcc.m3u -> dx.txt，逐个 PUT 后立即回读校验字节一致，不一致/失败触发重试；
    fcc.m3u 远端不存在时按新文件创建（PUT 不带 sha）
  - status.json 增加 last_ok_time / last_attempt_time / duration_ms / sha256 / next_retry / error_class，
    失败时保留最近成功时间；state/history.jsonl 追加每次运行摘要（>256KB 截取最近 200 行）
  - 支持 --retry-if-needed：仅当今天还没有成功记录才执行（供 03:40/04:40 补跑 cron 使用）

可配置项（环境变量，均有默认值）：
  IPTV_BASE       运行目录，默认 /etc/iptv
  IPTV_WORK       临时工作目录，默认 /tmp/iptv_run（运行时自动清理）
  GITEE_API_BASE  内容 API 前缀，默认 https://gitee.com/api/v5
  IPTV_RETRY_DELAYS 重试等待秒数，逗号分隔，默认 30,60,120

运行目录布局（IPTV_BASE 下）：
  config/settings.json          仓库、分支、路由表号、规则优先级与安全闸阈值
  config/gitee.token            访问令牌（只读权限之外需该仓库写权限）
  config/stb-auth-params.json   认证重放参数（本地私有）
  config/playlist-rules.json    频道清洗规则（本地私有）
  bin/run-daily.py              本脚本
  bin/fetch-channels.py         认证重放抓取
  scripts/parse-channel-list.py
  scripts/build-playlist.py
  last/  state/  logs/          运行期生成

退出码：0 成功（含无变化/跳过） / 1 失败
安全：令牌只从 config/gitee.token 读取，不写入日志/argv；异常信息中出现令牌会被遮蔽。
"""
import base64
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time

# R5-P3-14：脚本目录落在 overlay（/etc/iptv），禁止写 .pyc——此前 bin/scripts 下
# 会积累 __pycache__，占空间且随固件升级残留
sys.dont_write_bytecode = True

# cron 的环境变量极简：显式补齐 PATH，保证 curl / wget / ip / python3 可被找到
os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin:" + os.environ.get("PATH", "")

BASE = os.environ.get("IPTV_BASE", "/etc/iptv")
WORK = os.environ.get("IPTV_WORK", "/tmp/iptv_run")
API_BASE = os.environ.get("GITEE_API_BASE", "https://gitee.com/api/v5").rstrip("/")

CFG = os.path.join(BASE, "config")
SCRIPTS = os.path.join(BASE, "scripts")
BIN = os.path.join(BASE, "bin")
LAST = os.path.join(BASE, "last")
STATE = os.path.join(BASE, "state")
LOGS = os.path.join(BASE, "logs")
LOCK = os.path.join(BASE, ".run.lock")
TOKEN_FILE = os.path.join(CFG, "gitee.token")
SETTINGS_FILE = os.path.join(CFG, "settings.json")
PARAMS_FILE = os.path.join(CFG, "stb-auth-params.json")
RULES_FILE = os.path.join(CFG, "playlist-rules.json")
LOG_FILE = os.path.join(LOGS, "iptv.log")
CRON_LOG_FILE = os.path.join(LOGS, "cron.log")
STATUS_FILE = os.path.join(STATE, "status.json")
HISTORY_FILE = os.path.join(STATE, "history.jsonl")
UA = "iptv-router/1.0"

# 补跑 cron 时隙（与 crontab 中 03:00 / 03:40 / 04:40 对应）
RETRY_SLOTS = [(3, 0), (3, 40), (4, 40)]

# 仓库播放列表文件：dx.txt / dx.m3u 必须存在；fcc.m3u（rtp2httpd+FCC 单播）允许远端暂缺
FILES_REQUIRED = ("dx.txt", "dx.m3u")
FILES_ALL = ("dx.txt", "dx.m3u", "fcc.m3u")

# 安全闸默认阈值（可在 settings.json 用同名键覆盖）
DEFAULT_GUARD = {
    "guard_max_add_addresses": 40,
    "guard_max_add_channels": 20,
    "guard_min_addresses": 50,
}
PLACEHOLDER_MARKERS = ("OWNER/REPO", "YOUR_", "REPLACE", "CHANGE_ME")


class StageError(RuntimeError):
    """带错误分类与是否可重试标记的阶段异常"""

    def __init__(self, msg, error_class="internal", retryable=True):
        RuntimeError.__init__(self, msg)
        self.error_class = error_class
        self.retryable = retryable


def _retry_delays():
    raw = os.environ.get("IPTV_RETRY_DELAYS") or "30,60,120"
    out = []
    for part in raw.split(","):
        try:
            v = float(part.strip())
            if v >= 0:
                out.append(v)
        except ValueError:
            pass
    return tuple(out) if out else (30.0, 60.0, 120.0)


SYSLOG_TAG = "iptv"


def _syslog(msg):
    """把日志行转发给 syslog。OpenWrt 的日志守护进程是 logd（syslogd 未运行属正常），
    busybox logger 写 /dev/log 即被 logd 收录（logread -e iptv 可查），便于 ssh 上去
    第一时间看关键事件。logger 不可用时静默——日志文件仍是权威记录。"""
    try:
        subprocess.run(["logger", "-t", SYSLOG_TAG, msg],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except Exception:
        pass


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass
    _syslog(msg)


def rotate_log():
    """iptv.log / cron.log 超过 256KB 时原地截尾保留最近 500 行，避免长期运行占满存储。
    原地写（非 rename）是刻意选择：crontab 对 cron.log 的 `>>` 重定向是 O_APPEND，
    截尾后后续写入自动追加到新 EOF，不会写歪；rename 会让 crond 已持有的句柄指向
    旧 inode，把日志写进被改名的历史文件（Kimi R4-P3-1）。"""
    for p in (LOG_FILE, CRON_LOG_FILE):
        try:
            if os.path.exists(p) and os.path.getsize(p) > 256 * 1024:
                with open(p, encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()
                with open(p, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines[-500:]) + "\n")
        except OSError:
            pass


def load_prev_status():
    try:
        with open(STATUS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def write_status(obj):
    os.makedirs(STATE, exist_ok=True)
    tmp = STATUS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATUS_FILE)


def append_history(obj):
    os.makedirs(STATE, exist_ok=True)
    try:
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        if os.path.getsize(HISTORY_FILE) > 256 * 1024:
            with open(HISTORY_FILE, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                f.write("\n".join(lines[-200:]) + "\n")
    except OSError:
        pass


def next_retry_str(now=None):
    """下一次补跑时隙（今天更晚的 03:00/03:40/04:40，否则明天 03:00）"""
    st = now or time.localtime()
    now_ts = time.mktime(st)
    for h, m in RETRY_SLOTS:
        t = time.mktime((st.tm_year, st.tm_mon, st.tm_mday, h, m, 0, 0, 0, -1))
        if t > now_ts:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
    t = time.mktime((st.tm_year, st.tm_mon, st.tm_mday + 1, 3, 0, 0, 0, 0, -1))
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def run(cmd, timeout=90):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    return (
        p.returncode,
        p.stdout.decode("utf-8", "replace"),
        p.stderr.decode("utf-8", "replace"),
    )


def _which(name):
    for d in ("/usr/sbin", "/usr/bin", "/sbin", "/bin"):
        p = os.path.join(d, name)
        if os.path.exists(p) and os.access(p, os.X_OK):
            return p
    return shutil.which(name)


class NotFoundError(RuntimeError):
    """内容 API 返回 404/空数组（远端文件不存在）：不可重试——立即回退 last 缓存
    或按新文件处理，避免对确定性缺失空等 30+60+120 秒"""
    retryable = False


def http_get(url, timeout=25):
    """HTTP GET 文本（末行附 HTTP 状态码）：curl 优先，缺失时回退 wget / uclient-fetch"""
    curl = _which("curl")
    if curl:
        return run([curl, "-sS", "-L", "-m", str(timeout), "-A", UA,
                    "-w", "\n%{http_code}", url], timeout + 15)
    for tool in ("wget", "uclient-fetch"):
        exe = _which(tool)
        if exe:
            cmd = [exe, "-q", "-T", str(timeout), "-O", "-", url]
            # 回退工具拿不到状态码，code 置空（调用方按未知处理，不当作 404）
            rc, out, err = run(cmd, timeout + 15)
            return rc, out + "\n", err
    raise StageError("no HTTP tool (curl/wget/uclient-fetch)", "tool", retryable=False)


def http_put_json(url, payload_path, timeout=45):
    curl = _which("curl")
    if not curl:
        raise StageError("curl not found; PUT requires curl", "tool", retryable=False)
    return run([curl, "-sS", "-m", str(timeout), "-A", UA,
                "-X", "PUT", "-H", "Content-Type: application/json",
                "--data-binary", "@" + payload_path, "-w", "\n%{http_code}", url], timeout + 15)


def http_post_json(url, payload_path, timeout=45):
    curl = _which("curl")
    if not curl:
        raise StageError("curl not found; POST requires curl", "tool", retryable=False)
    return run([curl, "-sS", "-m", str(timeout), "-A", UA,
                "-X", "POST", "-H", "Content-Type: application/json",
                "--data-binary", "@" + payload_path, "-w", "\n%{http_code}", url], timeout + 15)


def contents_url(repo, path):
    return "%s/repos/%s/contents/%s" % (API_BASE, repo, path)


def fetch_remote(repo, branch, path, timeout=25):
    rc, out, err = http_get(contents_url(repo, path) + "?ref=" + branch, timeout=timeout)
    if rc != 0:
        raise RuntimeError("get %s rc=%d %s" % (path, rc, err.strip()[:120]))
    body, _, code = out.rpartition("\n")
    code = code.strip()
    # Gitee 对不存在的文件有两种形态：HTTP 404，或 HTTP 200 + 空数组 "[]"，都视为远端缺失
    if code == "404" or body.strip() == "[]":
        raise NotFoundError("remote %s not found (http=%s)" % (path, code or "?"))
    if code and not code.startswith("2"):
        raise RuntimeError("get %s http=%s %s" % (path, code, body.strip()[:80]))
    try:
        j = json.loads(body)
        return base64.b64decode(j["content"]), j["sha"]
    except Exception:
        raise RuntimeError("bad content api response for %s" % path)


def put_remote(repo, branch, path, content, sha, message, token):
    """远端写入：sha 为空按新文件创建（Gitee contents API 创建走 POST，更新才 PUT+sha）。

    R5-P3-7：此前创建也发不带 sha 的 PUT——Gitee 文档更新必须带 sha，创建路径从未
    在真实 API 上实测过（fcc.m3u 迄今由 PC 端 git 推送，路由器从未触发创建分支），
    首次触发很可能连续失败。按文档分流：无 sha → POST 创建（201），有 sha → PUT 更新。
    仍保留 PUT 后回读校验与响应体校验（须返回含 sha/content 的文件对象）。"""
    payload = {
        "access_token": token,
        "content": base64.b64encode(content).decode("ascii"),
        "message": message,
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha
    pf = os.path.join(WORK, "push_payload.json")
    # 载荷含 access_token：以 0600 建文件（默认 0644 在多用户/粘滞位目录下可被同机其他用户读取）
    fd = os.open(pf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    try:
        if sha:
            rc, out, err = http_put_json(contents_url(repo, path), pf)
        else:
            rc, out, err = http_post_json(contents_url(repo, path), pf)
    finally:
        try:
            os.remove(pf)
        except OSError:
            pass
    body, _, code = out.rpartition("\n")
    code = code.strip()
    if not (rc == 0 and code in ("200", "201")):
        # 401/403 是令牌/权限问题，重试无意义（Kimi R4-P2-6：此前统一 internal 可重试，
        # 认证失败也会白等 210 秒重试 3 次）
        cls = "auth" if code in ("401", "403") else "push"
        raise StageError("push %s failed http=%s rc=%d %s" % (path, code, rc, err.strip()[:80]),
                         cls, retryable=(cls != "auth"))
    # 确认响应里是文件对象（含 sha）而非错误 message
    try:
        j = json.loads(body)
        if not j.get("sha") and not j.get("content"):
            raise StageError("push %s unexpected response" % path, "push")
    except ValueError:
        raise StageError("push %s non-json response" % path, "push")


def push_changed(repo, branch, token, changed, new, message):
    """推送变更文件（固定顺序 dx.m3u → fcc.m3u → dx.txt），每次 PUT 后回读校验。

    从 main() 闭包提为模块级（Kimi R4-P2-6：推送链路此前 0 单测；提取后可用
    假 fetch_remote/put_remote 纯内存测试）。返回已确认同步的文件名列表（含
    "远端本就一致"的文件）；远端缺失按新文件创建（POST 创建，R5-P3-7）。"""
    updated = []
    for name in changed:
        content = new[name]
        try:
            cur_raw, cur_sha = fetch_remote(repo, branch, name)
        except NotFoundError:
            cur_raw, cur_sha = b"", None  # 远端暂缺，按新文件创建
        if cur_raw == content:
            log("PUSH %s already-up-to-date" % name)
            if name not in updated:
                updated.append(name)
            continue
        put_remote(repo, branch, name, content, cur_sha, message, token)
        chk_raw, _ = fetch_remote(repo, branch, name)
        if chk_raw != content:
            raise StageError("verify mismatch after put %s" % name, "push")
        if name not in updated:
            updated.append(name)
        log("PUSH %s OK sha_old=%s" % (name, (cur_sha or "new")[:10]))
    return updated


def count_dx(raw):
    """统计 dx.txt 结构：分组数 / 频道名去重数 / 地址行数。"""
    text = raw.decode("utf-8")
    groups = addrs = 0
    names = set()
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.endswith(",#genre#"):
            groups += 1
        elif "," in line:
            addrs += 1
            names.add(line.split(",", 1)[0])
    return {"groups": groups, "channels": len(names), "addrs": addrs}


def parse_dropped_after_merge(build_out):
    """从 build-playlist stdout 解析 DROPPED_AFTER_MERGE 行（reapply_drops 的删除计数）。

    基线含被屏蔽频道时产物计数必然小于基线原始计数，guard 须据此扣减（R5-P1-1）；
    未启用基线合并/旧版 build 无此行时返回全 0（口径不变）。"""
    m = re.search(r"^DROPPED_AFTER_MERGE channels=([0-9]+) addrs=([0-9]+)\s*$",
                  build_out or "", re.M)
    return ({"channels": int(m.group(1)), "addrs": int(m.group(2))}
            if m else {"channels": 0, "addrs": 0})


def canonical_addr(addr):
    """组播/单播地址归一为 IP:端口 主键（与 epg/common.py canonical_addr 同口径）。"""
    a = (addr or "").strip().lstrip("\ufeff")
    m = re.match(r"^https?://[^/]+/rtp/([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+:[0-9]+)", a, re.I)
    if m:
        return m.group(1)
    return re.sub(r"^rtp://", "", a, flags=re.I)


def _mask_token(msg):
    """日志脱敏：异常文本中可能出现令牌的地方统一替换为 ***（Kimi R4-P3-3：
    此前只有 main 的兜底 except 脱敏，with_retries 的 RETRY 行直接打原文）。"""
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            tok = f.read().strip()
        if tok:
            msg = str(msg).replace(tok, "***")
    except Exception:
        pass
    return msg


def fcc_consistent(m3u_raw, fcc_raw, fcc_tpl=""):
    """fcc.m3u 与 dx.m3u 必须同构但地址协议不同：注释/EXTINF 行逐字节一致；每个地址行
    dx 必须是 rtp:// 组播、fcc 必须是含 fcc= 的 http 单播且归一后同址。没有 la == lb
    短路——两份完全相同的内容（同单播或全组播）一律不通过；空行跳过。

    fcc_tpl 非空时（规则里已配置 fcc_m3u_addr_template）按模板逐字节校验期望地址行
    （tpl.replace("{addr}", la[6:]) == lb），防止 fcc.m3u 被渲染到错误的 rtp2httpd
    监听地址/FCC 服务器/端口仍通过协议级校验（协议级只验证 "http + 含 fcc= + 归一同址"，
    http://10.0.0.99:9999/...?fcc=1.1.1.1:8027 这类错地址也能过）。tpl 为空时退回协议级。
    返回 (True, "") 或 (False, 首个差异的行号与内容摘要)，便于无人值守排障。"""
    a = [l for l in m3u_raw.decode("utf-8", "replace").splitlines() if l.strip()]
    b = [l for l in fcc_raw.decode("utf-8", "replace").splitlines() if l.strip()]
    if len(a) != len(b):
        return False, "行数不一致 %d != %d" % (len(a), len(b))
    n_addr = 0
    for i, (la, lb) in enumerate(zip(a, b), 1):
        if la.startswith("#"):
            if la != lb:
                return False, "第 %d 行注释/EXTINF 不一致: %s | %s" % (i, la[:60], lb[:60])
            continue
        # 地址行：无论两边是否相等都必须满足协议契约（防两份同单播/全 rtp 短路通过）
        if not la.startswith("rtp://"):
            return False, "第 %d 行 dx 地址非 rtp:// 组播: %s" % (i, la[:80])
        if fcc_tpl:
            expect = fcc_tpl.replace("{addr}", la[6:])
            if lb != expect:
                return False, ("第 %d 行 fcc 地址与 fcc_m3u_addr_template 期望不符: got %s want %s"
                               % (i, lb[:80], expect[:80]))
        elif not lb.startswith(("http://", "https://")) or "fcc=" not in lb:
            return False, "第 %d 行 fcc 地址非 http+FCC 单播: %s" % (i, lb[:80])
        if canonical_addr(la) != canonical_addr(lb):
            return False, "第 %d 行归一地址不一致: %s | %s" % (i, la[:60], lb[:60])
        n_addr += 1
    if n_addr == 0:
        return False, "没有任何地址行（空播放列表?）"
    return True, ""


def reject_placeholder(value, what):
    if not value:
        raise StageError("%s 未配置" % what, "config", retryable=False)
    up = value.upper()
    if any(m in up for m in PLACEHOLDER_MARKERS):
        raise StageError("%s 仍为占位符，请先在私有配置中填写真实值" % what, "config", retryable=False)


def classify_fetch(out, err, rc):
    text = (out or "") + "\n" + (err or "")
    for tag, cls in (("FAIL_AUTH", "auth"), ("FAIL_CONFIG", "config"),
                     ("FAIL_RULE", "rule"), ("FAIL_LIST", "list")):
        if tag in text:
            return cls
    return "fetch" if rc else None


def with_retries(label, fn, delays=None):
    """对可重试阶段执行最多 len(delays)+1 次尝试；StageError(retryable=False) 直接抛出"""
    delays = _retry_delays() if delays is None else delays
    last = None
    for attempt in range(len(delays) + 1):
        try:
            return fn(attempt)
        except Exception as e:
            last = e
            # retryable=False 的异常（占位符/配置/NotFoundError 等确定性失败）直接抛出，
            # 不空等退避；其余异常按 delays 重试
            if not getattr(e, "retryable", True):
                raise
            if attempt >= len(delays):
                break
            wait = float(delays[attempt]) * (0.8 + 0.4 * random.random())
            log("RETRY %s attempt=%d/%d wait=%.0fs err=%s" %
                (label, attempt + 1, len(delays) + 1, wait, _mask_token(str(e)[:120])))
            time.sleep(wait)
    raise last


def main():
    os.makedirs(LOGS, exist_ok=True)
    os.makedirs(LAST, exist_ok=True)
    os.makedirs(STATE, exist_ok=True)

    # 单实例锁（mkdir 原子）；超过 2 小时的锁视为残留进程遗留
    try:
        os.mkdir(LOCK)
        locked = True
    except FileExistsError:
        try:
            age = time.time() - os.path.getmtime(LOCK)
            if age > 7200:
                shutil.rmtree(LOCK, ignore_errors=True)
                os.mkdir(LOCK)
                locked = True
            else:
                locked = False
        except OSError:
            locked = False
    if not locked:
        log("SKIP already-running")
        append_history({
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "skip": "already-running",
        })
        return 0
    # 锁归属标记（Kimi R4-P2-2）：finally 只清理"自己持有"的锁与 WORK——
    # 超 2 小时锁被新实例接管的场景里，旧实例退出时不能删掉新实例的锁/工作文件
    try:
        with open(os.path.join(LOCK, "pid"), "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    # 日志轮转移到锁内（R5-P3-4）：锁外 rotate 会在 03:00 与 03:40 实例并发时互相截断日志
    rotate_log()

    t_start = time.time()
    prev_status = load_prev_status()
    stage = "init"
    updated = []          # 已成功 PUT 的文件（跨重试保留）
    baseline_source = ""
    new = {}

    def base_status(ok):
        return {
            "ok": ok,
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "last_attempt_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "last_ok_time": time.strftime("%Y-%m-%d %H:%M:%S") if ok else (prev_status.get("last_ok_time") or ""),
            "duration_ms": int((time.time() - t_start) * 1000),
            "baseline_source": baseline_source,
            "updated": list(updated),
        }

    try:
        # R5-P3-4：补跑 SKIP 判断与留痕移到锁内——锁外写 history 会与正在运行的主任务
        # 并发（rotate_log 已同步移入锁内）；SKIP 留痕本身是 Kimi R4-P3-5 的既有行为
        if "--retry-if-needed" in sys.argv[1:]:
            if (prev_status.get("last_ok_time") or "").startswith(time.strftime("%Y-%m-%d")):
                log("SKIP already-ok-today (last_ok_time=%s)" % prev_status.get("last_ok_time"))
                append_history({
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "skip": "already-ok-today",
                    "last_ok_time": prev_status.get("last_ok_time") or "",
                })
                return 0
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                settings = json.load(f)
        except Exception as e:
            # settings.json 写坏按 config 类快速失败（Kimi R4-P3-3：此前落 internal）
            raise StageError("settings.json 解析失败: %s" % str(e)[:100],
                             "config", retryable=False)
        repo = str(settings.get("repo", "")).strip()
        reject_placeholder(repo, "settings.repo")
        if "/" not in repo:
            raise StageError("settings.repo 应为 owner/repo 形式", "config", retryable=False)
        branch = str(settings.get("branch", "main")).strip() or "main"
        table = str(settings.get("itv_table", "100"))
        prio = str(settings.get("rule_prio", "999"))
        guard = dict(DEFAULT_GUARD)
        for k in DEFAULT_GUARD:
            if k in settings:
                guard[k] = int(settings[k])
        if not os.path.exists(PARAMS_FILE):
            raise StageError("missing auth params file", "config", retryable=False)
        if not os.path.exists(RULES_FILE):
            raise StageError("missing playlist rules file", "config", retryable=False)
        if not os.path.exists(TOKEN_FILE):
            raise StageError("missing token file", "config", retryable=False)
        # 提前校验规则里必须配置 fcc_m3u_addr_template（fcc.m3u 为输出契约的一部分）：
        # 在 fetch 之前以 config 类快速失败，避免跑完抓取/解析后在 guard 才发现漏配
        try:
            with open(RULES_FILE, encoding="utf-8") as f:
                _rules_chk = json.load(f)
        except Exception as e:
            raise StageError("playlist rules 解析失败: %s" % str(e)[:100], "config", retryable=False)
        if not (_rules_chk.get("fcc_m3u_addr_template") or "").strip():
            raise StageError("规则未配置 fcc_m3u_addr_template，fcc.m3u 不会生成（输出契约要求三文件）",
                             "config", retryable=False)

        if os.path.isdir(WORK):
            shutil.rmtree(WORK, ignore_errors=True)
        for d in ("baseline", "parsed", "out"):
            os.makedirs(os.path.join(WORK, d), exist_ok=True)
        log("START")

        # 1. 基线：远端仓库 dx.txt / dx.m3u / fcc.m3u（带退避重试），全部失败才回退 last 缓存
        stage = "baseline"
        def fetch_baseline(attempt):
            got = {}
            for name in FILES_REQUIRED:
                raw, _sha = fetch_remote(repo, branch, name)
                if not raw:
                    raise RuntimeError("empty remote file %s" % name)
                got[name] = raw
            try:
                got["fcc.m3u"], _ = fetch_remote(repo, branch, "fcc.m3u")
            except NotFoundError:
                got["fcc.m3u"] = b""  # 远端暂无 fcc.m3u，视为新文件
            return got
        try:
            base = with_retries("baseline", fetch_baseline)
            baseline_source = "remote"
        except Exception as e:
            log("WARN baseline remote failed after retries: %s" % str(e)[:160])
            baseline_source = "last"
            base = {}
            for name in FILES_ALL:
                cached = os.path.join(LAST, name)
                if os.path.exists(cached):
                    with open(cached, "rb") as f:
                        base[name] = f.read()
                elif name in FILES_REQUIRED:
                    raise StageError("no baseline for %s and no last cache" % name, "baseline")
                else:
                    base[name] = b""
        for name in FILES_ALL:
            with open(os.path.join(WORK, "baseline", name), "wb") as f:
                f.write(base[name])
        log("BASELINE source=%s txt=%s m3u=%s fcc=%s" %
            (baseline_source, len(base["dx.txt"]), len(base["dx.m3u"]), len(base["fcc.m3u"])))

        # 2. 本机重放拉取官方频道列表（认证失败不重试；网络/列表失败退避重试）
        stage = "fetch"
        list_html = os.path.join(WORK, "list.html")
        def try_fetch(attempt):
            rc, out, err = run([
                sys.executable or "/usr/bin/python3",
                os.path.join(BIN, "fetch-channels.py"),
                "--params", PARAMS_FILE,
                "--out", list_html,
                "--table", table,
                "--prio", prio,
                "--workdir", os.path.join(WORK, "fetch"),
            ], timeout=90)
            text = out + "\n" + err
            tail = " | ".join([l for l in text.splitlines() if l.strip()][-4:])
            if rc != 0 or not os.path.exists(list_html):
                cls = classify_fetch(out, err, rc) or "fetch"
                retryable = cls not in ("auth", "config")
                raise StageError("FETCH rc=%d %s" % (rc, tail[:300]), cls, retryable=retryable)
            return rc, tail
        rc, tail = with_retries("fetch", try_fetch)
        log("FETCH rc=%d %s" % (rc, tail[:300]))

        # 3. 解析频道列表页面
        stage = "parse"
        rc, out, err = run([
            sys.executable or "/usr/bin/python3",
            os.path.join(SCRIPTS, "parse-channel-list.py"),
            list_html, "--out", os.path.join(WORK, "parsed"),
        ], timeout=60)
        tail = " | ".join([l for l in (out + "\n" + err).splitlines() if l.strip()][-4:])
        log("PARSE rc=%d %s" % (rc, tail[:260]))
        ch_path = os.path.join(WORK, "parsed", "channels.json")
        if rc != 0 or not os.path.exists(ch_path):
            raise StageError("parse failed rc=%d" % rc, "parse")

        # 4. 清洗并做基线增量合并
        stage = "build"
        rc, out, err = run([
            sys.executable or "/usr/bin/python3",
            os.path.join(SCRIPTS, "build-playlist.py"),
            "--channels", ch_path,
            "--rules", RULES_FILE,
            "--baseline-dir", os.path.join(WORK, "baseline"),
            "--out-dir", os.path.join(WORK, "out"),
        ], timeout=60)
        tail = " | ".join([l for l in (out + "\n" + err).splitlines() if l.strip()][-6:])
        log("BUILD rc=%d %s" % (rc, tail[:420]))
        # R5-P1-1：build 的 reapply_drops 会按屏蔽规则从基线合并结果里删频道（stdout 的
        # DROPPED_AFTER_MERGE 行）——guard 的基线计数必须扣掉这部分，否则基线一旦含
        # 被屏蔽频道（如购物台），正确的屏蔽会被误判成 output shrank 而连续失败不推送
        dropped = parse_dropped_after_merge(out)
        new_txt_p = os.path.join(WORK, "out", "dx.txt")
        new_m3u_p = os.path.join(WORK, "out", "dx.m3u")
        if rc != 0 or not os.path.exists(new_txt_p) or not os.path.exists(new_m3u_p):
            raise StageError("build failed rc=%d" % rc, "build")
        with open(new_txt_p, "rb") as f:
            new_txt = f.read()
        with open(new_m3u_p, "rb") as f:
            new_m3u = f.read()
        fcc_p = os.path.join(WORK, "out", "fcc.m3u")
        if os.path.exists(fcc_p):
            with open(fcc_p, "rb") as f:
                new_fcc = f.read()
        else:
            new_fcc = b""  # 规则未配置 fcc_m3u_addr_template 时文件不生成
        new = {"dx.txt": new_txt, "dx.m3u": new_m3u, "fcc.m3u": new_fcc}

        # 5. 安全闸
        stage = "guard"
        bc, nc = count_dx(base["dx.txt"]), count_dx(new["dx.txt"])
        bc_eff = {"channels": bc["channels"] - dropped["channels"],
                  "addrs": bc["addrs"] - dropped["addrs"]}
        log("GUARD base=%s new=%s drop-adjust=%s" % (bc, nc, dropped))
        if nc["addrs"] < bc_eff["addrs"] or nc["channels"] < bc_eff["channels"]:
            raise StageError("output shrank vs baseline (base=%s drop-adjusted=%s new=%s)"
                             % (bc, dropped, nc), "guard")
        if nc["addrs"] > bc["addrs"] + guard["guard_max_add_addresses"] or \
                nc["channels"] > bc["channels"] + guard["guard_max_add_channels"]:
            raise StageError("output grew abnormally", "guard")
        if nc["groups"] < 1 or nc["addrs"] < guard["guard_min_addresses"]:
            raise StageError("output structure invalid", "guard")
        # fcc.m3u 必须非空且与 dx.m3u 同构（注释行一致、地址行 rtp ↔ http+FCC 同址）；
        # 模板漏配已在 config 阶段拦截，这里为空属构建异常
        if not new["fcc.m3u"]:
            raise StageError("fcc.m3u 为空（fcc_m3u_addr_template 已配置但输出为空，检查 build 日志）", "guard")
        ok_fcc, why_fcc = fcc_consistent(
            new["dx.m3u"], new["fcc.m3u"],
            fcc_tpl=(_rules_chk.get("fcc_m3u_addr_template") or "").strip())
        if not ok_fcc:
            raise StageError("fcc.m3u inconsistent with dx.m3u: %s" % why_fcc, "guard")

        # 6. 推送（仅变化文件；固定先 dx.m3u 后 fcc.m3u 再 dx.txt，每次 PUT 后回读校验，失败退避重试）
        stage = "push"
        with open(TOKEN_FILE, encoding="utf-8") as f:
            token = f.read().strip()
        reject_placeholder(token, "token")
        changed = [n for n in ("dx.m3u", "fcc.m3u", "dx.txt") if new[n] != base[n]]
        if baseline_source == "last":
            # 回退本地缓存时，基线可能落后于远端（如上次部分推送失败后中断）：
            # 与 last 一致不等于与远端一致，三文件全部送入推送链路复核——
            # push_changed 内部 fetch 比对，一致仅记 already-up-to-date 不会误推
            # （Kimi R4-P2-3：此前该场景直接 no-change 并刷新 last_ok_time，
            #  远端不一致会被掩盖，且当日 03:40/04:40 补跑看到"已成功"全部跳过）
            changed = list(("dx.m3u", "fcc.m3u", "dx.txt"))
        if not changed:
            log("PUSH no-change")
        else:
            msg = "chore: auto-update dx.txt / dx.m3u / fcc.m3u (%s)" % time.strftime("%Y-%m-%d")
            updated = with_retries(
                "push",
                lambda attempt: push_changed(repo, branch, token, changed, new, msg))

        # 7. 保存 last 缓存与状态
        stage = "save"
        for name in FILES_ALL:
            if not new.get(name):
                continue  # fcc.m3u 未生成时不动旧缓存
            tmp = os.path.join(LAST, name + ".tmp")
            with open(tmp, "wb") as f:
                f.write(new[name])
            os.replace(tmp, os.path.join(LAST, name))
        status = base_status(True)
        status.update({
            "updated": updated,
            "channels": nc["channels"],
            "addrs": nc["addrs"],
            "groups": nc["groups"],
            # 只记录实际生成/写入的文件，避免把"空串哈希"误当成 fcc.m3u 的指纹
            "sha256": {n: hashlib.sha256(new[n]).hexdigest() for n in FILES_ALL if new.get(n)},
            "next_retry": "",
            "error_class": "",
        })
        write_status(status)
        append_history({
            "ts": status["time"], "ok": True, "duration_ms": status["duration_ms"],
            "baseline_source": baseline_source, "updated": updated,
            "channels": nc["channels"], "addrs": nc["addrs"], "groups": nc["groups"],
        })
        log("DONE updated=%s channels=%d addrs=%d duration_ms=%d" %
            (",".join(updated) or "none", nc["channels"], nc["addrs"], status["duration_ms"]))
        return 0
    except Exception as e:
        msg = _mask_token("%s: %s" % (type(e).__name__, str(e)[:200]))
        err_class = getattr(e, "error_class", None) or ("internal")
        log("FAIL stage=%s class=%s %s" % (stage, err_class, msg))
        try:
            st = base_status(False)
            st.update({
                "stage": stage,
                "error": msg,
                "error_class": err_class,
                "updated": list(updated),
                "next_retry": next_retry_str(),
            })
            write_status(st)
            append_history({
                "ts": st["time"], "ok": False, "stage": stage, "error_class": err_class,
                "duration_ms": st["duration_ms"], "error": msg[:160],
            })
        except Exception as e2:
            log("STATUS_WRITE_ERR %s: %s" % (type(e2).__name__, str(e2)[:160]))
        return 1
    finally:
        # 锁归属比对：pid 文件与自己的 PID 一致才清理锁与 WORK（Kimi R4-P2-2：
        # 锁被新实例接管后，旧实例退出不得删除新实例的锁/工作文件/推送载荷）
        try:
            with open(os.path.join(LOCK, "pid"), encoding="utf-8") as f:
                mine = f.read().strip() == str(os.getpid())
        except OSError:
            mine = False
        if mine:
            shutil.rmtree(WORK, ignore_errors=True)
            shutil.rmtree(LOCK, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
