#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由器端每日数据任务主流程：远程基线增量更新（方案 B）。

流程：
  1. 从代码托管平台 API 拉取目标仓库的 dx.txt / dx.m3u 作为基线；失败时回退到本地 last 缓存
  2. 调 fetch-channels.py 在路由器本机重放认证，拉取官方频道列表页面（临时策略路由，自动清理）
  3. parse-channel-list.py 解析 → channels.json（脱敏）
  4. build-playlist.py --baseline-dir 按本地规则增量清洗 → 临时目录的新 dx.txt / dx.m3u
  5. 安全闸：新地址/频道数不得少于基线、也不得异常暴增；不通过则中止且不改远程仓库
  6. 与远程基线比较，仅当内容变化时用内容 API（PUT contents）更新发生变化的文件
  7. 保存 last 缓存、state/status.json，全程写 logs/iptv.log

可配置项（环境变量，均有默认值）：
  IPTV_BASE       运行目录，默认 /etc/iptv
  IPTV_WORK       临时工作目录，默认 /tmp/iptv_run（运行时自动清理）
  GITEE_API_BASE  内容 API 前缀，默认 https://gitee.com/api/v5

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
import json
import os
import shutil
import subprocess
import sys
import time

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
STATUS_FILE = os.path.join(STATE, "status.json")
UA = "iptv-router/1.0"

# 安全闸默认阈值（可在 settings.json 用同名键覆盖）
DEFAULT_GUARD = {
    "guard_max_add_addresses": 40,
    "guard_max_add_channels": 20,
    "guard_min_addresses": 50,
}
PLACEHOLDER_MARKERS = ("OWNER/REPO", "YOUR_", "REPLACE", "CHANGE_ME")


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


def rotate_log():
    """日志超过 256KB 时仅保留最近 500 行，避免长期运行占满存储。"""
    try:
        if os.path.getsize(LOG_FILE) > 256 * 1024:
            with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.write("\n".join(lines[-500:]) + "\n")
    except OSError:
        pass


def write_status(obj):
    os.makedirs(STATE, exist_ok=True)
    tmp = STATUS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATUS_FILE)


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


def curl_bytes(args, timeout=30):
    rc, out, err = run(["curl", "-sS", "-m", str(timeout), "-A", UA] + list(args), timeout + 15)
    return rc, out, err


def contents_url(repo, path):
    return "%s/repos/%s/contents/%s" % (API_BASE, repo, path)


def fetch_remote(repo, branch, path):
    rc, out, err = curl_bytes([contents_url(repo, path) + "?ref=" + branch], timeout=25)
    if rc != 0:
        raise RuntimeError("curl rc=%d %s" % (rc, err.strip()[:120]))
    try:
        j = json.loads(out)
        return base64.b64decode(j["content"]), j["sha"]
    except Exception:
        raise RuntimeError("bad content api response")


def put_remote(repo, branch, path, content, sha, message, token):
    payload = {
        "access_token": token,
        "content": base64.b64encode(content).decode("ascii"),
        "sha": sha,
        "message": message,
        "branch": branch,
    }
    pf = os.path.join(WORK, "push_payload.json")
    with open(pf, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    try:
        rc, out, err = curl_bytes([
            "-X", "PUT", "-H", "Content-Type: application/json",
            "--data-binary", "@" + pf, "-w", "\n%{http_code}",
            contents_url(repo, path),
        ], timeout=45)
    finally:
        try:
            os.remove(pf)
        except OSError:
            pass
    body, _, code = out.rpartition("\n")
    ok = rc == 0 and code.strip() in ("200", "201")
    if not ok:
        raise RuntimeError("push %s failed http=%s rc=%d" % (path, code.strip(), rc))
    # 确认响应里是文件对象（含 sha）而非错误 message
    try:
        j = json.loads(body)
        if not j.get("sha") and not j.get("content"):
            raise RuntimeError("push %s unexpected response" % path)
    except ValueError:
        raise RuntimeError("push %s non-json response" % path)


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


def reject_placeholder(value, what):
    if not value:
        raise RuntimeError("%s 未配置" % what)
    up = value.upper()
    if any(m in up for m in PLACEHOLDER_MARKERS):
        raise RuntimeError("%s 仍为占位符，请先在私有配置中填写真实值" % what)


def main():
    os.makedirs(LOGS, exist_ok=True)
    os.makedirs(LAST, exist_ok=True)
    os.makedirs(STATE, exist_ok=True)
    rotate_log()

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
        return 0

    stage = "init"
    updated = []
    try:
        settings = json.load(open(SETTINGS_FILE, encoding="utf-8"))
        repo = str(settings.get("repo", "")).strip()
        reject_placeholder(repo, "settings.repo")
        if "/" not in repo:
            raise RuntimeError("settings.repo 应为 owner/repo 形式")
        branch = str(settings.get("branch", "main")).strip() or "main"
        table = str(settings.get("itv_table", "100"))
        prio = str(settings.get("rule_prio", "999"))
        guard = dict(DEFAULT_GUARD)
        for k in DEFAULT_GUARD:
            if k in settings:
                guard[k] = int(settings[k])
        if not os.path.exists(PARAMS_FILE):
            raise RuntimeError("missing auth params file")
        if not os.path.exists(RULES_FILE):
            raise RuntimeError("missing playlist rules file")
        if not os.path.exists(TOKEN_FILE):
            raise RuntimeError("missing token file")

        if os.path.isdir(WORK):
            shutil.rmtree(WORK, ignore_errors=True)
        for d in ("baseline", "parsed", "out"):
            os.makedirs(os.path.join(WORK, d), exist_ok=True)
        log("START")

        # 1. 基线：远端仓库现有 dx.txt / dx.m3u，失败回退 last 缓存
        stage = "baseline"
        baseline_source = "remote"
        base = {}
        for name in ("dx.txt", "dx.m3u"):
            dest = os.path.join(WORK, "baseline", name)
            try:
                raw, _sha = fetch_remote(repo, branch, name)
                if not raw:
                    raise RuntimeError("empty remote file")
                with open(dest, "wb") as f:
                    f.write(raw)
                base[name] = raw
            except Exception as e:
                log("WARN baseline %s remote failed: %s" % (name, str(e)[:120]))
                baseline_source = "last"
                cached = os.path.join(LAST, name)
                if not os.path.exists(cached):
                    raise RuntimeError("no baseline for %s and no last cache" % name)
                shutil.copyfile(cached, dest)
                with open(dest, "rb") as f:
                    base[name] = f.read()
        log("BASELINE source=%s txt=%s m3u=%s" % (baseline_source, len(base["dx.txt"]), len(base["dx.m3u"])))

        # 2. 本机重放拉取官方频道列表
        stage = "fetch"
        list_html = os.path.join(WORK, "list.html")
        rc, out, err = run([
            sys.executable or "/usr/bin/python3",
            os.path.join(BIN, "fetch-channels.py"),
            "--params", PARAMS_FILE,
            "--out", list_html,
            "--table", table,
            "--prio", prio,
            "--workdir", os.path.join(WORK, "fetch"),
        ], timeout=90)
        tail = " | ".join([l for l in (out + "\n" + err).splitlines() if l.strip()][-4:])
        log("FETCH rc=%d %s" % (rc, tail[:300]))
        if rc != 0 or not os.path.exists(list_html):
            raise RuntimeError("fetch failed rc=%d %s" % (rc, tail[:160]))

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
            raise RuntimeError("parse failed rc=%d" % rc)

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
        new_txt_p = os.path.join(WORK, "out", "dx.txt")
        new_m3u_p = os.path.join(WORK, "out", "dx.m3u")
        if rc != 0 or not os.path.exists(new_txt_p) or not os.path.exists(new_m3u_p):
            raise RuntimeError("build failed rc=%d" % rc)
        with open(new_txt_p, "rb") as f:
            new_txt = f.read()
        with open(new_m3u_p, "rb") as f:
            new_m3u = f.read()
        new = {"dx.txt": new_txt, "dx.m3u": new_m3u}

        # 5. 安全闸
        stage = "guard"
        bc, nc = count_dx(base["dx.txt"]), count_dx(new["dx.txt"])
        log("GUARD base=%s new=%s" % (bc, nc))
        if nc["addrs"] < bc["addrs"] or nc["channels"] < bc["channels"]:
            raise RuntimeError("output shrank vs baseline")
        if nc["addrs"] > bc["addrs"] + guard["guard_max_add_addresses"] or \
                nc["channels"] > bc["channels"] + guard["guard_max_add_channels"]:
            raise RuntimeError("output grew abnormally")
        if nc["groups"] < 1 or nc["addrs"] < guard["guard_min_addresses"]:
            raise RuntimeError("output structure invalid")

        # 6. 推送（仅变化文件；PUT 前重新取远端 sha 并比对）
        stage = "push"
        with open(TOKEN_FILE, encoding="utf-8") as f:
            token = f.read().strip()
        reject_placeholder(token, "token")
        changed = [n for n in ("dx.txt", "dx.m3u") if new[n] != base[n]]
        if not changed:
            log("PUSH no-change")
        else:
            msg = "chore: auto-update dx.txt / dx.m3u (%s)" % time.strftime("%Y-%m-%d")
            for name in changed:
                content = new[name]
                try:
                    cur_raw, cur_sha = fetch_remote(repo, branch, name)
                    if cur_raw == content:
                        log("PUSH %s already-up-to-date" % name)
                        continue
                except Exception as e:
                    raise RuntimeError("fetch current %s failed: %s" % (name, str(e)[:100]))
                put_remote(repo, branch, name, content, cur_sha, msg, token)
                updated.append(name)
                log("PUSH %s OK sha_old=%s" % (name, cur_sha[:10]))

        # 7. 保存 last 缓存与状态
        stage = "save"
        for name in ("dx.txt", "dx.m3u"):
            tmp = os.path.join(LAST, name + ".tmp")
            with open(tmp, "wb") as f:
                f.write(new[name])
            os.replace(tmp, os.path.join(LAST, name))
        status = {
            "ok": True,
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "baseline_source": baseline_source,
            "updated": updated,
            "channels": nc["channels"],
            "addrs": nc["addrs"],
            "groups": nc["groups"],
        }
        write_status(status)
        log("DONE updated=%s channels=%d addrs=%d" % (",".join(updated) or "none", nc["channels"], nc["addrs"]))
        return 0
    except Exception as e:
        msg = "%s: %s" % (type(e).__name__, str(e)[:200])
        try:
            with open(TOKEN_FILE, encoding="utf-8") as f:
                tok = f.read().strip()
            if tok:
                msg = msg.replace(tok, "***")
        except Exception:
            pass
        log("FAIL stage=%s %s" % (stage, msg))
        try:
            write_status({
                "ok": False,
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "stage": stage,
                "error": msg,
                "updated": updated,
            })
        except Exception:
            pass
        return 1
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
        shutil.rmtree(LOCK, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
