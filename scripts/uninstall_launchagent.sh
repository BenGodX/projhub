#!/bin/sh
# The installer delegates to the same service command for both actions.
set -eu
unset CDPATH
if [ "$#" -ne 0 ]; then
    echo '用法：scripts/uninstall_launchagent.sh' >&2
    exit 2
fi
cd -P "$(/usr/bin/dirname "$0")"
exec /bin/sh "$PWD/install_launchagent.sh" --uninstall
