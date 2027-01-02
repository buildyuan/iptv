#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenWrt 路由器本地重放机顶盒认证，拉取官方频道列表页面（getchannellistHWCTC.jsp）。

与电脑侧的 refetch-channel-list.py 相同的认证流程，但全部在路由器本机执行：
  1. 临时 `ip rule add to <EPG节点> lookup <ITV_TABLE> priority <PRIO>`（finally 删除）
  2. wget 带 cookie jar POST ValidAuthenticationHWCTC.jsp → 校验 isSucessed = true 并取 UserToken
  3. wget 带同一 cookie jar POST getchannellistHWCTC.jsp → 保存频道列表 HTML
  4. 清理临时 cookie 与认证页（认证页/频道列表页可能含会话令牌，不入日志）

用法：
  python3 /etc/iptv/bin/fetch-channels.py --params /etc/iptv/config/stb-auth-params.json \
      --out /tmp/iptv_run/list.html [--node ip:port] [--table 100] [--prio 999]

退出码：0 成功 / 1 认证失败 / 2 参数或配置错误 / 3 频道列表请求失败

安全：只打印状态标记与长度，不打印任何令牌/表单值。
POST 凭据（宽带账号/MAC/Authenticator/UserToken/tempKey）一律写 0600 临时文件用
`wget --post-file` 传入，不进命令行 argv（Kimi R4-P2-1：--post-data 的参数在
/proc/<pid>/cmdline 里本机任意用户可读，网络慢时暴露长达数十秒；GNU wget 支持
--post-file，路由器已实测）。"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse

# R5-P3-14：禁止在 overlay（/etc/iptv）写 .pyc
sys.dont_write_bytecode = True


def run(cmd, timeout=40):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    return (
        p.returncode,
        p.stdout.decode("utf-8", "replace"),
        p.stderr.decode("utf-8", "replace"),
    )


def build_auth_body(p):
    f = p.get("form") or {}
    uid = f.get("UserID", "")
    uid_auth = urllib.parse.quote(urllib.parse.quote(uid, safe=""), safe="")
    mac_enc = urllib.parse.quote(f.get("mac", ""), safe="")
    vals = [
        ("UserID", uid_auth),
        ("Lang", f.get("Lang", "1")),
        ("SupportHD", f.get("SupportHD", "1")),
        ("NetUserID", ""),
        ("Authenticator", f.get("Authenticator", "")),
        ("STBType", f.get("STBType", "")),
        ("STBVersion", f.get("STBVersion", "")),
        ("conntype", f.get("conntype", "4")),
        ("STBID", f.get("STBID", "")),
        ("templateName", f.get("templateName", "")),
        ("areaId", f.get("areaId", "")),
        ("userToken", f.get("userToken", "")),
        ("userGroupId", f.get("userGroupId", "1")),
        ("productPackageId", ""),
        ("mac", mac_enc),
        ("UserField", f.get("UserField", "2")),
        ("SoftwareVersion", f.get("SoftwareVersion", "")),
        ("IsSmartStb", "0"),
        ("desktopId", ""),
        ("stbmaker", ""),
        ("XMPPCapability", ""),
        ("ChipID", ""),
        ("VIP", ""),
    ]
    return "&".join(f"{k}={v}" for k, v in vals)


def split_hostport(s):
    if ":" not in s:
        raise ValueError("EPG node 应为 ip:port")
    host, port = s.rsplit(":", 1)
    if not re.match(r"^[0-9A-Za-z.\-]+$", host) or not re.match(r"^[0-9]+$", port):
        # 端口用 [0-9] 而非 str.isdigit（R3-1：isdigit 对全角数字返回 True，int() 也接受）
        raise ValueError("EPG node 非法: %r" % s)
    return host, port


def cleanup_rules(host, table):
    """按 host 全量清理临时路由规则（Kimi R4-P3-2 + DeepSeek R5-P2-5）。

    脚本只为本 EPG host 建规则，这里遍历 ip rule show 把所有 `to <host>` 且带
    lookup 表的规则全部删除——不再限定 lookup 当前 table（R4-P3-2 只解决了 prio
    变化；settings.json 改过表号或 --host 换节点后，旧参数残留的规则匹配不到、
    永远删不掉且优先级更高）。SIGTERM 等异常退出漏删（finally 不执行）的规则也会
    在下次运行开始时被清掉。"""
    rc, out, err = run(["ip", "rule", "show"], timeout=10)
    if rc != 0:
        return
    pat = re.compile(
        r"^\s*([0-9]+):\s+.*\bto\s+" + re.escape(host) +
        r"(?:/[0-9]+)?\s+.*\blookup\s+([0-9]+)\s*$")
    for line in out.splitlines():
        m = pat.match(line)
        if m:
            run(["ip", "rule", "del", "to", host, "lookup", m.group(2),
                 "priority", m.group(1)], timeout=10)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--params", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--node", default="")
    ap.add_argument("--table", default="100")
    ap.add_argument("--prio", default="999")
    ap.add_argument("--workdir", default="/tmp/iptv_fetch")
    ap.add_argument("--timeout", default="15")
    args = ap.parse_args()

    try:
        p = json.load(open(args.params, encoding="utf-8"))
    except Exception as e:
        print("FAIL_CONFIG params: %s" % type(e).__name__)
        return 2
    node = args.node or ((p.get("epg") or {}).get("node") or "")
    try:
        host, port = split_hostport(node)
    except ValueError as e:
        print("FAIL_CONFIG %s" % e)
        return 2
    if not p.get("tempKey") or not (p.get("form") or {}).get("Authenticator"):
        print("FAIL_CONFIG missing tempKey/Authenticator")
        return 2

    os.makedirs(args.workdir, exist_ok=True)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    cookie = os.path.join(args.workdir, "cj.txt")
    auth_html = os.path.join(args.workdir, "auth.html")
    for f in (cookie, auth_html, args.out):
        try:
            os.remove(f)
        except OSError:
            pass

    body = build_auth_body(p)
    form = p.get("form") or {}
    uid_list = urllib.parse.quote(form.get("UserID", ""), safe="")
    stbid6 = form.get("stbid") or (form.get("STBID", "") or "")[-6:]
    tempkey = p.get("tempKey", "")

    base = f"http://{host}:{port}"
    rule_add = ["ip", "rule", "add", "to", host, "lookup", str(args.table),
                "priority", str(args.prio)]
    cleanup_rules(host, args.table)  # 先清残留（含改过配置后旧 prio 的规则）
    rc, out, err = run(rule_add, timeout=10)
    if rc != 0:
        print("FAIL_RULE %s" % (err.strip()[:120] or "ip rule add rc=%d" % rc))
        return 2

    # POST 凭据文件：0600 建立并只传路径给 wget --post-file（不进 argv）
    auth_post = os.path.join(args.workdir, "auth_post.txt")
    list_post = os.path.join(args.workdir, "list_post.txt")

    def write_post_file(path, content):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)

    rc_total = 1
    try:
        wget = shutil.which("wget") or "/usr/bin/wget"
        write_post_file(auth_post, body)
        rc, out, err = run([
            wget, "-T", str(args.timeout), "-q", "-O", auth_html,
            "--save-cookies", cookie, "--keep-session-cookies",
            "--header=Content-Type: application/x-www-form-urlencoded",
            "--post-file=" + auth_post,
            base + "/EPG/jsp/ValidAuthenticationHWCTC.jsp",
        ], timeout=int(args.timeout) + 15)
        try:
            txt = open(auth_html, encoding="utf-8", errors="replace").read()
        except Exception:
            txt = ""
        if rc != 0 or "isSucessed = true" not in txt:
            print("FAIL_AUTH rc=%d size=%d" % (rc, len(txt)))
            return 1
        m = re.search(r"CTCSetConfig\('UserToken','([^']+)'", txt)
        if not m:
            print("FAIL_AUTH no UserToken")
            return 1
        ut = m.group(1)
        print("AUTH_OK=1")
        post = (
            "conntype=4&UserToken=%s&tempKey=%s&stbid=%s&SupportHD=1&UserID=%s&Lang=1"
            % (ut, tempkey, stbid6, uid_list)
        )
        write_post_file(list_post, post)
        rc, out, err = run([
            wget, "-T", str(args.timeout), "-q", "-O", args.out,
            "--load-cookies", cookie,
            "--header=Content-Type: application/x-www-form-urlencoded",
            "--post-file=" + list_post,
            base + "/EPG/jsp/getchannellistHWCTC.jsp",
        ], timeout=int(args.timeout) + 20)
        try:
            ltxt = open(args.out, encoding="utf-8", errors="replace").read()
        except Exception:
            ltxt = ""
        size = len(ltxt.encode("utf-8", "ignore"))
        print("SIZE=%d" % size)
        if rc != 0 or size < 1000 or "resignon" in ltxt or "ChannelCount" not in ltxt:
            print("FAIL_LIST rc=%d size=%d" % (rc, size))
            return 3
        mc = re.search(r"ChannelCount','(\d+)'", ltxt)
        print("CHANNELCOUNT=%s" % (mc.group(1) if mc else "?"))
        print("FETCH_OK=1")
        rc_total = 0
        return 0
    finally:
        cleanup_rules(host, args.table)
        for f in (cookie, auth_html, auth_post, list_post):
            try:
                os.remove(f)
            except OSError:
                pass
        if rc_total != 0:
            try:
                os.remove(args.out)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
