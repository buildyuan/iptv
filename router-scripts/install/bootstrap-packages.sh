#!/bin/sh
# bootstrap-packages.sh — 在 OpenWrt 路由器上准备定时数据任务依赖（幂等，可重复执行）
#
# 用法：sh bootstrap-packages.sh
# 作用：
#   - 安装 python3-light / python3-urllib / python3-xml / python3-openssl / python3-idna（含依赖）与 curl / ca-bundle
#   - 若现有 wget 不支持 --save-cookies（非 GNU wget），补装 wget-ssl
#   - 校验运行时需要的 Python 标准库模块、命令行工具、ip rule 支持与 overlay 余量
# 注意：
#   - 固件升级（sysupgrade）后软件包通常不会保留，升级后重新执行本脚本
#   - 不修改任何网络配置；只装包并做只读检查
set -eu

log() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

command -v opkg >/dev/null 2>&1 || die "未找到 opkg，本脚本仅适用于 OpenWrt"
[ "$(id -u)" = "0" ] || die "请以 root 运行"

log "== opkg update =="
opkg update

install_if_missing() {
    pkg="$1"
    if opkg list-installed 2>/dev/null | awk '{print $1}' | grep -qx "$pkg"; then
        log "already installed: $pkg"
    else
        log "installing: $pkg"
        opkg install "$pkg"
    fi
}

for pkg in python3-light python3-urllib python3-xml python3-openssl python3-idna curl ca-bundle; do
    install_if_missing "$pkg"
done

if ! wget --help 2>&1 | grep -q -- '--save-cookies'; then
    log "wget 不支持 --save-cookies，安装 wget-ssl"
    install_if_missing wget-ssl
fi

log "== verify python stdlib =="
python3 - <<'PY'
import importlib.util as u
import sys

mods = [
    "argparse", "base64", "collections", "datetime", "gzip", "hashlib",
    "json", "os", "pathlib", "re", "shutil", "subprocess", "sys",
    "time", "urllib.parse", "urllib.request", "http.client", "ssl",
    "xml.etree.ElementTree",
]
missing = [m for m in mods if u.find_spec(m) is None]
if missing:
    raise SystemExit("missing python modules: %s" % ", ".join(missing))
print("python %s stdlib OK (%d modules)" % (sys.version.split()[0], len(mods)))
PY

log "== verify tools =="
for c in curl wget ip logger crontab; do
    command -v "$c" >/dev/null 2>&1 || die "missing command: $c"
done
wget --help 2>&1 | grep -q -- '--save-cookies' || die "wget 缺少 cookie 支持"
# R5-P3-8：fetch-channels.py 的 POST 凭据走 0600 文件 + --post-file（Kimi R4-P2-1），
# 新装环境的 wget 必须两者都支持（GNU wget 均内置，属防御性校验）
wget --help 2>&1 | grep -q -- '--post-file' || die "wget 缺少 --post-file 支持（POST 凭据需要）"
ip rule >/dev/null 2>&1 || die "ip rule 不可用（需要支持策略路由的 ip 工具）"
crontab -l >/dev/null 2>&1 || true   # 无人值守时 crontab -l 可能返回非零，仅探测可用性
command -v crond >/dev/null 2>&1 || [ -x /usr/sbin/crond ] || die "未找到 crond"

log "== filesystem =="
df -k /overlay 2>/dev/null | tail -1 || df -k / | tail -1
free 2>/dev/null | head -2 || cat /proc/meminfo | head -3

log "DONE"
