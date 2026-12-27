#!/bin/sh
# Compatibility entry point for existing macOS checkouts.
set -eu
umask 077
unset CDPATH
cd -P "$(/usr/bin/dirname "$0")/.."
case "$#:${1:-}" in
    0:) action=install ;;
    1:--print-plist) action=print-plist ;;
    1:--uninstall) action=uninstall ;;
    *) echo '用法：scripts/install_launchagent.sh [--print-plist] 或 scripts/uninstall_launchagent.sh' >&2; exit 2 ;;
esac
if [ ! -x "$PWD/.venv/bin/python" ]; then
    echo '缺少项目虚拟环境，请先在项目目录执行 uv sync --frozen。' >&2
    exit 1
fi
exec "$PWD/.venv/bin/python" -B -E -s -m app --home "$PWD" service "$action"
