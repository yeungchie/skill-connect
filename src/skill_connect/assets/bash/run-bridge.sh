#!/bin/sh
set -eu

# 与 run-agent.sh 相同：解释器由服务端 server/run-python.sh 决定，客户端
# 只执行这个稳定入口，不传任何服务端配置。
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
exec "$SERVER_DIR/run-python.sh" -m skill_connect.bridge "$@"
