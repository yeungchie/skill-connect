#!/bin/sh
set -eu

# 与 run-agent.sh 相同：解释器由服务端 server/run-python.sh 决定，客户端
# 只执行这个稳定入口，不传任何服务端配置。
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
exec "$LINK_DIR/run-python.sh" -P -m skill_connect.bridge "$@"
