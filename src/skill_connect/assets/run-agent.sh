#!/bin/sh
set -eu

# 通过 ~/.skill-connect/server 下的链接启动时，保留链接所在目录作为服务端
# 配置目录；源码树直接启动时回退到默认的 ~/.skill-connect。
LINK_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SELF=$(readlink -f "$0")
ASSETS=$(CDPATH= cd -- "$(dirname -- "$SELF")" && pwd)

if [ ! -x "$LINK_DIR/run-python.sh" ]; then
    LINK_DIR=${SKILL_CONNECT_HOME:-$HOME/.skill-connect}/server
fi
if [ ! -x "$LINK_DIR/run-python.sh" ]; then
    echo "skill-connect: run-python.sh not found; run skill-connect-server install" >&2
    exit 1
fi

PYTHONPATH="$ASSETS/../..${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec "$LINK_DIR/run-python.sh" -P -m skill_connect.agent "$@"
