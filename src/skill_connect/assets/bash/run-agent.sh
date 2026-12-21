#!/bin/sh
set -eu

# 通过 ~/.skill-connect/server/bash 下的链接启动时，server 目录在其上一级；
# 同时兼容旧的 server 根链接。源码树直接启动时回退到默认的 ~/.skill-connect。
LINK_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SELF=$(readlink -f "$0")
BASH_DIR=$(CDPATH= cd -- "$(dirname -- "$SELF")" && pwd)

if [ -x "$LINK_DIR/../run-python.sh" ]; then
    SERVER_DIR=$(CDPATH= cd -- "$LINK_DIR/.." && pwd)
elif [ -x "$LINK_DIR/run-python.sh" ]; then
    SERVER_DIR=$LINK_DIR
else
    SERVER_DIR=${SKILL_CONNECT_HOME:-$HOME/.skill-connect}/server
fi
if [ ! -x "$SERVER_DIR/run-python.sh" ]; then
    echo "skill-connect: run-python.sh not found; run skill-connect-server install" >&2
    exit 1
fi

PYTHONPATH="$BASH_DIR/../../..${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
# Python 3.11+ 生效，旧版本忽略；避免把 cwd 注入模块搜索路径。
export PYTHONSAFEPATH=1
exec "$SERVER_DIR/run-python.sh" -m skill_connect.agent "$@"
