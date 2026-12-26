#!/bin/sh
# 模拟真实 run-python.sh：安全路径由入口脚本自己设置，而非调用方传入。
export PYTHONSAFEPATH=1
if [ "$1" = "-m" ] && [ "$2" = "skill_connect.agent" ]; then
    if [ "${PYTHONSAFEPATH:-}" != "1" ]; then
        echo "missing PYTHONSAFEPATH=1" >&2
        exit 3
    fi
    printf 'HELLO {"instance":"FAKE1234","code":"FAKE1234","label":"fake label","pid":1,"ciw_pid":1,"workdir":".","runtime":"/fake-runtime","log_code":true}\n'
    while IFS= read -r line; do
        [ "$line" = "SHUTDOWN" ] && exit 0
    done
    exit 0
fi
exec python3 "$@"
